from django.db.models import Max
from django.utils import timezone

from apps.accounts.idempotency import NORMALIZER, fingerprint
from apps.catalogue.models import Exercise, Sport
from apps.catalogue.services import catalog_snapshot
from apps.api.v2 import ContractError, parse_id, invalid
from apps.catalogue.views import revision_changed

from .models import MAX_REVISION, ExercisePrescription, PlanVersion, TrainingDay, TrainingPlan
from .representations import detail_rows, metrics, plan_body, plan_tag, version_body, version_headers, version_tag
from .transport import check_tag, conflict


def _not_found():
    return ContractError(404, 'not_found', 'Training resource not found.')


def plans(owner):
    return TrainingPlan.objects.filter(owner_id=owner).select_related('latest_published_version', 'current_draft_version')


def get_plan(owner, id, *, lock=True):
    rows = plans(owner)
    if lock:
        rows = rows.select_for_update(of=('self',))
    plan = rows.filter(pk=parse_id(id)).first()
    if plan is None:
        raise _not_found()
    return plan


def get_version(owner, id, *, lock=True):
    version_id = parse_id(id)
    versions = PlanVersion.objects.filter(pk=version_id, owner_id=owner, plan__owner_id=owner)
    plan_id = versions.values_list('plan_id', flat=True).first()
    if plan_id is None:
        raise _not_found()
    plan = get_plan(owner, str(plan_id), lock=lock)
    if lock:
        versions = versions.select_for_update(of=('self',))
    return plan, versions.get()


def _next(value):
    if value >= MAX_REVISION:
        raise conflict('invalid_state', 'Revision limit reached.')
    return value + 1


def _bump_plan(plan, *fields):
    plan.revision = _next(plan.revision)
    plan.save(update_fields=['revision', *fields])


def _bump_version(version, *fields):
    version.revision = _next(version.revision)
    version.save(update_fields=['revision', *fields])


def _create_fingerprint(kind, target, body):
    return fingerprint({'kind': kind, 'target': target, 'body': body})


def _check_identity(item, digest):
    if item.normalizer_version != NORMALIZER or item.create_fingerprint != digest:
        raise conflict('client_id_conflict', 'This client ID already identifies a different creation.')


def create_plan(owner, target, tag, body):
    digest = _create_fingerprint('plan', None, body)
    plan = plans(owner).filter(client_id=body['client_id']).first()
    status = 200
    if plan is not None:
        _check_identity(plan, digest)
    else:
        sport = Sport.objects.filter(slug='strength', archived_at__isnull=True).first()
        if sport is None:
            raise ContractError(404, 'not_found', 'Strength training is unavailable.')
        plan = TrainingPlan.objects.create(
            owner_id=owner, client_id=body['client_id'], sport=sport, initial_title=body['title'],
            create_fingerprint=digest, normalizer_version=NORMALIZER,
        )
        status = 201
    return status, plan_body(plan), {'Location': f'/api/v2/training-plans/{plan.pk}/', 'ETag': plan_tag(plan)}


def _require_active(plan):
    if plan.archived_at is not None:
        raise conflict('invalid_state', 'This plan is archived.')


def _require_draft(plan, version):
    if version.state != PlanVersion.State.DRAFT or plan.current_draft_version_id != version.pk:
        raise conflict('invalid_state', 'This version is no longer an editable draft.')


def _draft_exists(plan):
    if plan.current_draft_version_id:
        raise conflict('draft_exists', 'Recover the existing draft before continuing.', meta={
            'draft_version_id': str(plan.current_draft_version_id),
            'draft_client_id': str(plan.current_draft_version.client_id),
            'revision': plan.revision,
        })


def archive_plan(owner, plan, tag, body):
    check_tag(tag, plan_tag(plan))
    archived = body['archived']
    if archived:
        _draft_exists(plan)
    if archived != (plan.archived_at is not None):
        plan.archived_at = timezone.now() if archived else None
        _bump_plan(plan, 'archived_at')
    return 200, plan_body(plan), {'ETag': plan_tag(plan)}


def _version_created(status, plan, version):
    return status, version_body(version), {**version_headers(plan, version), 'Location': f'/api/v2/plan-versions/{version.pk}/'}


def create_version(owner, plan, tag, body):
    digest = _create_fingerprint('version', str(plan.pk), body)
    found = PlanVersion.objects.filter(owner_id=owner, client_id=body['client_id']).first()
    if found is not None:
        _check_identity(found, digest)
        return _version_created(200, plan, found)
    check_tag(tag, plan_tag(plan))
    _require_active(plan)
    _draft_exists(plan)
    previous = plan.latest_published_version
    if body['previous_version_id'] != (str(previous.pk) if previous else None):
        raise conflict('base_version_changed', 'Use the current latest published version.')
    next_number = _next(plan.versions.aggregate(last=Max('version_number'))['last'] or 0)
    version = PlanVersion.objects.create(
        plan=plan, owner_id=owner, client_id=body['client_id'], create_fingerprint=digest,
        normalizer_version=NORMALIZER, version_number=next_number, base_version=previous,
        title=previous.title if previous else plan.initial_title,
        catalog_revision_id=previous.catalog_revision_id if previous else None,
    )
    if previous:
        for old_day in detail_rows(previous):
            day = TrainingDay.objects.create(
                version=version, client_id=old_day.client_id, day_number=old_day.day_number,
                title=old_day.title, preferred_weekdays=old_day.preferred_weekdays,
            )
            ExercisePrescription.objects.bulk_create([
                ExercisePrescription(
                    version=version, day=day, client_id=item.client_id, exercise_id=item.exercise_id,
                    exercise_revision_id=item.exercise_revision_id, position=item.position, schema=item.schema,
                    sets=item.sets, reps=item.reps, hold_seconds=item.hold_seconds, load_kg=item.load_kg, rest_s=item.rest_s,
                )
                for item in old_day.prescriptions.all()
            ])
    plan.current_draft_version = version
    _bump_plan(plan, 'current_draft_version')
    return _version_created(201, plan, version)


def _selected_exercises(rows):
    return Exercise.objects.filter(
        pk__in=rows, archived_at__isnull=True, sport__archived_at__isnull=True, sport__slug='strength',
        current_revision__isnull=False,
    ).select_related('current_revision').in_bulk()


def _draft_input(version, days):
    return {
        'title': version.title,
        'catalog_revision': str(version.catalog_revision_id) if version.catalog_revision_id else None,
        'days': [
            {'client_id': str(day.client_id), 'day_number': day.day_number, 'title': day.title,
             'preferred_weekdays': day.preferred_weekdays, 'prescriptions': [
                 {'client_id': str(p.client_id), 'exercise_id': str(p.exercise_id), 'position': p.position,
                  'schema': p.schema, 'prescription': metrics(p)}
                 for p in day.prescriptions.all()
             ]}
            for day in days
        ],
    }


def _replace_children(version, incoming, prior):
    old_days = {str(day.client_id): day.pk for day in prior}
    old_items = {
        str(item.client_id): (item.pk, str(day.client_id), item.exercise_id)
        for day in prior for item in day.prescriptions.all()
    }
    selected = _selected_exercises({
        int(item['exercise_id']) for day in incoming for item in day['prescriptions']
    })
    for day in incoming:
        for item in day['prescriptions']:
            exercise = selected.get(int(item['exercise_id']))
            if not exercise or exercise.schema != item['schema']:
                raise invalid('Use an active strength exercise and its matching prescription schema.')
            existing = old_items.get(item['client_id'])
            if existing and existing[1:] != (day['client_id'], exercise.pk):
                raise invalid('Use a new client UUID for a different prescription or day.')

    # Draft rows have no external references. Reinsert surviving IDs atomically so
    # position swaps obey immediate uniqueness constraints on both databases.
    version.prescriptions.all().delete()
    version.days.all().delete()
    prescriptions = []
    for data in incoming:
        day = TrainingDay(
            pk=old_days.get(data['client_id']), version=version, client_id=data['client_id'],
            day_number=data['day_number'], title=data['title'], preferred_weekdays=data['preferred_weekdays'],
        )
        # Save new rows individually so SQLite and PostgreSQL return their IDs.
        day.save(force_insert=True)
        for item in data['prescriptions']:
            exercise = selected[int(item['exercise_id'])]
            existing = old_items.get(item['client_id'])
            prescriptions.append(ExercisePrescription(
                pk=existing[0] if existing else None, version=version, day=day, client_id=item['client_id'],
                exercise=exercise, exercise_revision=exercise.current_revision, position=item['position'],
                schema=item['schema'], **item['prescription'],
            ))
    ExercisePrescription.objects.bulk_create(prescriptions)


def put_draft(owner, target, tag, body):
    plan, version = target
    check_tag(tag, version_tag(version))
    _require_active(plan)
    _require_draft(plan, version)
    with catalog_snapshot() as current:
        if int(body['catalog_revision']) != current.pk:
            raise revision_changed(current)
        prior = detail_rows(version)
        if body != _draft_input(version, prior):
            _replace_children(version, body['days'], prior)
            version.title = body['title']
            version.catalog_revision = current
            _bump_version(version, 'title', 'catalog_revision')
    return 200, version_body(version), version_headers(plan, version)


def publish_version(owner, target, tag, body):
    plan, version = target
    check_tag(tag, version_tag(version))
    _require_active(plan)
    _require_draft(plan, version)
    with catalog_snapshot() as current:
        days = detail_rows(version)
        if not days or not version.catalog_revision_id or any(not day.prescriptions.all() for day in days):
            raise invalid('Publication requires reviewed exercises on every day.')
        items = [item for day in days for item in day.prescriptions.all()]
        active = _selected_exercises({item.exercise_id for item in items})
        if any(not active.get(item.exercise_id)
               or active[item.exercise_id].current_revision_id != item.exercise_revision_id for item in items):
            raise revision_changed(current)
        version.state = PlanVersion.State.PUBLISHED
        version.published_at = timezone.now()
        _bump_version(version, 'state', 'published_at')
        plan.latest_published_version = version
        plan.current_draft_version = None
        _bump_plan(plan, 'latest_published_version', 'current_draft_version')
    return 200, version_body(version), version_headers(plan, version)


def abandon_version(owner, target, tag, body):
    plan, version = target
    check_tag(tag, version_tag(version))
    _require_draft(plan, version)
    version.state = PlanVersion.State.ABANDONED
    version.abandoned_at = timezone.now()
    _bump_version(version, 'state', 'abandoned_at')
    plan.current_draft_version = None
    _bump_plan(plan, 'current_draft_version')
    return 200, version_body(version), version_headers(plan, version)
