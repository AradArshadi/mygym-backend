from apps.api.v2 import wire_id, utc_timestamp

from .models import PlanVersion


def plan_tag(plan):
    return f'"plan-{plan.pk}-{plan.revision}"'


def version_tag(version):
    return f'"version-{version.pk}-{version.revision}"'


def preference_tag(preference):
    return f'"preference-{preference.pk}-{preference.revision}"'


def plan_body(plan):
    return {
        'id': str(plan.pk), 'client_id': str(plan.client_id), 'sport': 'strength',
        'title': plan.latest_published_version.title if plan.latest_published_version_id else plan.initial_title,
        'archived_at': utc_timestamp(plan.archived_at), 'revision': plan.revision,
        'latest_published_version_id': wire_id(plan.latest_published_version_id),
        'current_draft_version_id': wire_id(plan.current_draft_version_id),
        'current_draft_client_id': str(plan.current_draft_version.client_id) if plan.current_draft_version_id else None,
    }


def version_summary(version):
    return {
        'id': str(version.pk), 'client_id': str(version.client_id), 'version': version.version_number,
        'base_version_id': wire_id(version.base_version_id), 'state': version.state, 'title': version.title,
        'revision': version.revision, 'published_at': utc_timestamp(version.published_at),
        'abandoned_at': utc_timestamp(version.abandoned_at),
    }


def metrics(item):
    result = {'sets': item.sets, 'rest_s': item.rest_s}
    if item.schema == 'timed_hold.v1':
        result['hold_seconds'] = item.hold_seconds
    else:
        result['reps'] = item.reps
        if item.schema == 'weighted_reps.v1':
            result['load_kg'] = format(item.load_kg, '.3f') if item.load_kg is not None else None
    return result


def detail_rows(version):
    return list(
        PlanVersion.objects.prefetch_related('days__prescriptions__exercise_revision')
        .get(pk=version.pk).days.all()
    )


def version_body(version):
    days, day_map, prescription_map = [], [], []
    for day in detail_rows(version):
        day_identity = {'client_id': str(day.client_id), 'id': str(day.pk)}
        day_map.append(day_identity)
        prescriptions = []
        for item in day.prescriptions.all():
            identity = {'client_id': str(item.client_id), 'id': str(item.pk)}
            prescription_map.append(identity)
            snapshot = item.exercise_revision
            prescriptions.append({
                **identity, 'exercise_id': str(item.exercise_id), 'position': item.position,
                'schema': item.schema, 'prescription': metrics(item),
                'exercise_snapshot': {
                    'exercise_id': str(item.exercise_id), 'exercise_revision_id': str(snapshot.pk),
                    'catalog_revision': str(version.catalog_revision_id),
                    'name': snapshot.name, 'modality': snapshot.modality, 'schema': snapshot.schema,
                },
            })
        days.append({
            **day_identity, 'day_number': day.day_number, 'title': day.title,
            'preferred_weekdays': day.preferred_weekdays, 'prescriptions': prescriptions,
        })
    return {
        **version_summary(version), 'plan_id': str(version.plan_id), 'catalog_revision': wire_id(version.catalog_revision_id),
        'days': days, 'day_id_map': day_map, 'prescription_id_map': prescription_map,
    }


def version_headers(plan, version):
    return {'ETag': version_tag(version), 'X-Parent-ETag': plan_tag(plan)}
