from datetime import datetime, time, timedelta

from django.core import signing
from django.db.models import Case, DateField, F, Q, Value, When
from django.db.models.functions import TruncDate
from django.utils import timezone

from apps.api.v2 import ContractError, invalid, parse_id, utc_timestamp, validate_query, wire_id
from apps.training.models import MAX_REVISION, PlanVersion, TrainingDay
from apps.training.services import get_version
from apps.training.transport import check_tag, client_uuid, conflict
from apps.training.views import Command

from .activity_services import create_digest, locate, parse_timestamp, verify_duplicate
from .calendar import bounded_integer, calendar_range, local_date, reporting_zone, utc_envelope
from .schedule_models import ScheduledTraining

CURSOR_SALT = 'mygym.schedule.keyset.v2'
DATE_FIELDS = ('planned_date', 'timezone', 'local_time', 'planned_for')


def normalize_schedule(body):
    if 'status' in body:
        return body
    day = local_date(body['planned_date'])
    zone = reporting_zone(body['timezone'])
    stamp = body['planned_for']
    normalized = {**body}
    if stamp is not None:
        instant = parse_timestamp(stamp)
        submitted = datetime.fromisoformat(stamp)
        want = datetime.combine(day, time.fromisoformat(body['local_time']))
        wall = instant.astimezone(zone)
        if wall.replace(tzinfo=None) != want or wall.utcoffset() != submitted.utcoffset():
            raise invalid('The planned time and offset must match the original local date and timezone.')
        normalized['planned_for'] = utc_timestamp(instant)
    if 'client_id' in body:
        normalized['client_id'] = client_uuid(body['client_id'])
        for key in ('plan_version_id', 'training_day_id'):
            parse_id(body[key])
    return normalized


def schedule_fields(body):
    day = local_date(body['planned_date'])
    zone = reporting_zone(body['timezone'])
    today = timezone.now().astimezone(zone).date()
    if not 0 <= (day - today).days <= 365:
        raise invalid('Schedule between today and 365 days ahead in the original timezone.')
    return {**{key: body[key] for key in DATE_FIELDS}, 'planned_date': day,
            'local_time': time.fromisoformat(body['local_time']) if body['local_time'] is not None else None,
            'planned_for': parse_timestamp(body['planned_for']) if body['planned_for'] is not None else None}


def schedule_rows(owner):
    return ScheduledTraining.objects.filter(owner_id=owner).select_related(
        'plan_version', 'training_day', 'effective_execution',
    )


def find_schedule(owner, id, *, lock=True):
    rows = schedule_rows(owner)
    if lock:
        rows = rows.select_for_update(of=('self',))
    return locate(rows, pk=parse_id(id))


def schedule_body(row):
    return {
        'id': str(row.pk), 'client_id': str(row.client_id), 'plan_version_id': str(row.plan_version_id),
        'training_day_id': str(row.training_day_id), 'plan_title': row.plan_version.title,
        'day_title': row.training_day.title, 'planned_date': row.planned_date.isoformat(), 'timezone': row.timezone,
        'local_time': row.local_time.isoformat(timespec='minutes') if row.local_time is not None else None,
        'planned_for': utc_timestamp(row.planned_for), 'status': row.status,
        'execution_id': wire_id(row.effective_execution_id),
        'actual_start_at': utc_timestamp(row.effective_execution.started_at) if row.effective_execution_id else None,
        'revision': row.revision,
    }


def schedule_tag(row):
    return f'"schedule-{row.pk}-{row.revision}"'


def schedule_response(row):
    return schedule_body(row), {'ETag': schedule_tag(row)}


def get_schedule(request, preference, id):
    validate_query(request.GET, set())
    return schedule_response(find_schedule(preference.user_id, id, lock=False))


def assert_unique_day(owner, version, day, date, excluding=None):
    if ScheduledTraining.objects.filter(owner_id=owner, plan_version_id=version, training_day_id=day,
                                        planned_date=date, status__in=('PLANNED', 'COMPLETED')).exclude(pk=excluding).exists():
        raise conflict('schedule_exists', 'This plan day already has an occurrence on the selected date.')


def apply_create(owner, target, tag, body):
    digest = create_digest('scheduled_training', body)
    row = schedule_rows(owner).filter(client_id=body['client_id']).first()
    status = 200
    if row:
        verify_duplicate(row, digest)
    else:
        plan, version = get_version(owner, body['plan_version_id'])
        day = locate(TrainingDay.objects.all(), version__owner_id=owner, pk=body['training_day_id'])
        if day.version_id != version.pk:
            raise conflict('reference_mismatch', 'The day does not belong to this version.')
        if (plan.archived_at is not None or version.state != PlanVersion.State.PUBLISHED
                or plan.latest_published_version_id != version.pk):
            raise conflict('invalid_state', 'Select the latest published version of an unarchived plan.')
        fields = schedule_fields(body)
        assert_unique_day(owner, version.pk, day.pk, fields['planned_date'])
        row = ScheduledTraining.objects.create(owner_id=owner, client_id=body['client_id'], plan_version=version,
                                               training_day=day, create_fingerprint=digest, **fields)
        status = 201
    payload, headers = schedule_response(row)
    return status, payload, {**headers, 'Location': f'/api/v2/scheduled-trainings/{row.pk}/'}


def update_schedule(row, fields):
    if all(getattr(row, field) == value for field, value in fields.items()):
        return
    if row.revision >= MAX_REVISION:
        raise conflict('invalid_state', 'Revision limit reached.')
    row.revision += 1
    for field, value in fields.items():
        setattr(row, field, value)
    row.save(update_fields=['revision', *fields])


def apply_patch(owner, row, tag, body):
    check_tag(tag, schedule_tag(row))
    if row.status != 'PLANNED':
        raise conflict('invalid_state', 'Only a planned occurrence can change.')
    if 'status' in body:
        fields = body
    else:
        fields = schedule_fields(body)
        assert_unique_day(owner, row.plan_version_id, row.training_day_id, fields['planned_date'], row.pk)
    update_schedule(row, fields)
    payload, headers = schedule_response(row)
    return 200, payload, headers


def authorize_self(owner):
    return None


create_schedule = Command('create_schedule', apply_create, authorize_self, normalize_schedule, conditional=False)
patch_schedule = Command('patch_schedule', apply_patch, find_schedule, normalize_schedule)


def list_item(row, now, zone):
    effective = row.status
    if effective == 'PLANNED' and now.astimezone(reporting_zone(row.timezone)).date() > row.planned_date:
        effective = 'MISSED'
    view_date = row.planned_for.astimezone(zone).date() if row.planned_for else row.planned_date
    return {**schedule_body(row), 'view_date': view_date.isoformat(), 'effective_status': effective}


def after_cursor(scope, token):
    try:
        if not token or len(token) > 2048:
            raise ValueError
        saved, day, instant, pk = signing.loads(token, salt=CURSOR_SALT)
        if saved != scope:
            raise ValueError
        day = local_date(day)
        instant = parse_timestamp(instant) if instant is not None else None
    except (signing.BadSignature, ValueError, TypeError, ContractError) as error:
        raise ContractError(400, 'invalid_cursor', 'Invalid schedule cursor.') from error
    later = Q(view_day__gt=day)
    if instant is None:
        same = Q(timed=1) | Q(timed=0, pk__gt=pk)
    else:
        same = Q(timed=1, planned_for__gt=instant) | Q(timed=1, planned_for=instant, pk__gt=pk)
    return later | (Q(view_day=day) & same)


def list_schedule(request, preference):
    query = request.GET
    validate_query(query, {'client_id', 'limit', 'cursor', 'start', 'end', 'timezone'})
    limit = bounded_integer(query.get('limit', '20'), 1, 50)
    rows = schedule_rows(preference.user_id)
    now = timezone.now()
    cursor = None
    if 'client_id' in query:
        if set(query) - {'client_id', 'limit'} or ('limit' in query and limit != 1):
            raise invalid('Exact reconciliation accepts only client_id and an optional limit of one.')
        zone = reporting_zone(preference.reporting_timezone)
        page = list(rows.filter(client_id=client_uuid(query['client_id']))[:1])
    else:
        start, end, zone = calendar_range(query, 90)
        low, high = utc_envelope(start, end)
        rows = rows.filter(
            Q(planned_for__isnull=True, planned_date__gte=start, planned_date__lt=end)
            | Q(planned_for__range=(low, high)),
        ).annotate(
            timed=Case(When(planned_for__isnull=True, then=Value(0)), default=Value(1)),
            view_day=Case(When(planned_for__isnull=True, then=F('planned_date')),
                          default=TruncDate('planned_for', tzinfo=zone), output_field=DateField()),
        ).filter(view_day__gte=start, view_day__lt=end)
        scope = [str(preference.user_id), str(preference.data_generation), request.get_host(),
                 start.isoformat(), end.isoformat(), zone.key, limit]
        if 'cursor' in query:
            rows = rows.filter(after_cursor(scope, query['cursor']))
        page = list(rows.order_by('view_day', 'timed', 'planned_for', 'pk')[:limit + 1])
        if len(page) > limit:
            page.pop()
            last = page[-1]
            cursor = signing.dumps([scope, last.view_day.isoformat(), utc_timestamp(last.planned_for), last.pk],
                                   salt=CURSOR_SALT, compress=True)
    return {'items': [list_item(row, now, zone) for row in page], 'next_cursor': cursor,
            'as_of': utc_timestamp(now), 'timezone': zone.key}, {}
