import re
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.core import signing
from django.db.models import Count, OuterRef, Q, Subquery
from django.utils.timezone import now

from apps.api.v2 import ContractError, invalid, parse_id, utc_timestamp, validate_query
from apps.catalogue.models import Exercise
from apps.training.transport import client_uuid
from apps.training.views import Command

from . import activity_services as activity, workout_services as workout
from .execution_models import ActivityRecord, ExerciseMovement, ExerciseResult, WorkoutExecution

CURSOR_SALT = 'mygym.activity.keyset.v2'


def authorize_owner(owner):
    return None


create_workout = Command('create_workout', workout.workout_write, authorize_owner, workout.normalize_workout, False)
create_manual_activity = Command('create_manual_activity', activity.manual_write, authorize_owner, activity.normalize_manual, False)


def bounded_integer(value, minimum, maximum):
    if not re.fullmatch(r'[0-9]{1,16}', value) or not minimum <= int(value) <= maximum:
        raise invalid(f'Expected an integer between {minimum} and {maximum}.')
    return int(value)


def history_bounds(query):
    if 'date' in query:
        if 'timezone' not in query or {'from', 'to'} & query.keys():
            raise invalid('A local date requires a timezone and excludes from/to.')
        try:
            day = date.fromisoformat(query['date'])
            if day.year < 1900 or day.isoformat() != query['date'] or len(query['timezone']) > 64:
                raise ValueError
            zone = ZoneInfo(query['timezone'])
            start = datetime.combine(day, time.min, zone)
            end = datetime.combine(day + timedelta(days=1), time.min, zone)
            return start.astimezone(timezone.utc), end.astimezone(timezone.utc)
        except (ValueError, ZoneInfoNotFoundError, OverflowError) as error:
            raise invalid('Invalid date or timezone.') from error
    if 'timezone' in query:
        raise invalid('A timezone requires a local date.')
    start = activity.parse_timestamp(query['from']) if 'from' in query else None
    end = activity.parse_timestamp(query['to']) if 'to' in query else None
    if start is not None and end is not None and not timedelta() < end - start <= timedelta(days=366):
        raise invalid('The from/to range must be positive and at most 366 days.')
    return start, end


def activity_rows(owner):
    return ActivityRecord.objects.filter(owner_id=owner).select_related(
        'sport', 'execution', 'manual_activity', 'legacy_link__workout_log',
    )


def workout_rows(owner):
    def count_rows(model):
        return Subquery(model.objects.filter(execution_id=OuterRef('pk')).order_by()
                        .values('execution_id').annotate(total=Count('pk')).values('total'))

    return WorkoutExecution.objects.filter(owner_id=owner).select_related(
        'activityrecord__legacy_link',
    ).annotate(summary_results=count_rows(ExerciseResult), summary_movements=count_rows(ExerciseMovement))


def history_page(request, preference, *, workouts):
    query = request.GET
    exact = {'client_id': 'client_id'} if workouts else {
        'client_id': 'manual_activity__client_id', 'execution_client_id': 'execution__client_id',
    }
    allowed = {'limit', 'cursor', 'from', 'to', 'date', 'timezone'} | exact.keys()
    if not workouts:
        allowed |= {'sport', 'include_corrected'}
    validate_query(query, allowed)
    limit = bounded_integer(query.get('limit', '20'), 1, 50)
    rows = (workout_rows if workouts else activity_rows)(preference.user_id)
    represent = workout.workout_summary if workouts else activity.activity_summary
    exact_keys = exact.keys() & query.keys()
    if exact_keys:
        if len(exact_keys) != 1 or set(query) - exact_keys - {'limit'} or ('limit' in query and limit != 1):
            raise invalid('Exact reconciliation accepts one client UUID and an optional limit of one.')
        key = next(iter(exact_keys))
        row = rows.filter(**{exact[key]: client_uuid(query[key])}).first()
        return {'items': [represent(row)] if row else [], 'next_cursor': None}, {}
    start, end = history_bounds(query)
    sport = query.get('sport')
    corrected = query.get('include_corrected', 'false')
    if corrected not in ('true', 'false') or sport is not None and sport not in {
        'strength', 'running', 'cycling', 'swimming', 'tennis', 'football', 'other',
    }:
        raise invalid('Invalid sport or include_corrected filter.')
    if corrected == 'false':
        rows = rows.filter(**{'activityrecord__state' if workouts else 'state': 'RECORDED'})
    if sport:
        rows = rows.filter(sport__slug=sport)
    stamp = 'started_at' if workouts else 'start_at'
    if start:
        rows = rows.filter(**{f'{stamp}__gte': start})
    if end:
        rows = rows.filter(**{f'{stamp}__lt': end})
    scope = [
        str(preference.user_id), str(preference.data_generation), request.get_host(), stamp,
        start.isoformat() if start else None, end.isoformat() if end else None, sport, corrected, limit,
    ]
    token = query.get('cursor')
    if token is not None:
        try:
            if not token or len(token) > 2048:
                raise ValueError
            saved_scope, timestamp, item_id = signing.loads(token, salt=CURSOR_SALT)
            if saved_scope != scope:
                raise ValueError
            timestamp = datetime.fromisoformat(timestamp)
        except (signing.BadSignature, TypeError, ValueError) as error:
            raise ContractError(400, 'invalid_cursor', 'Invalid history cursor.') from error
        rows = rows.filter(Q(**{f'{stamp}__lt': timestamp}) | Q(**{stamp: timestamp, 'pk__lt': item_id}))
    page = list(rows.order_by(f'-{stamp}', '-pk')[:limit + 1])
    next_cursor = None
    if len(page) > limit:
        page.pop()
        last = page[-1]
        next_cursor = signing.dumps([scope, getattr(last, stamp).isoformat(), last.pk], salt=CURSOR_SALT, compress=True)
    return {'items': [represent(row) for row in page], 'next_cursor': next_cursor}, {}


def list_workouts(request, preference):
    return history_page(request, preference, workouts=True)


def list_activities(request, preference):
    return history_page(request, preference, workouts=False)


def get_workout(request, preference, id):
    validate_query(request.GET, set())
    row = activity.locate(workout_rows(preference.user_id), pk=parse_id(id))
    return workout.workout_detail(row), {}


def get_activity(request, preference, id):
    validate_query(request.GET, set())
    row = activity.locate(activity_rows(preference.user_id), pk=parse_id(id))
    if row.source == ActivityRecord.Source.MANUAL:
        return activity.manual_detail(row), activity.activity_headers(row)
    result = {**activity.activity_summary(row), 'notes': row.notes[:4000], 'metrics': {},
              'created_at': utc_timestamp(row.created_at)}
    if row.source == ActivityRecord.Source.LEGACY:
        result.update(notes_length=len(row.notes), notes_next_offset=4000 if len(row.notes) > 4000 else None,
                      legacy_workout_type=row.legacy_link.workout_log.workout_type)
    return result, activity.activity_headers(row)


def get_legacy_notes(request, preference, id):
    validate_query(request.GET, {'offset', 'limit'})
    row = activity.locate(activity_rows(preference.user_id), pk=parse_id(id), source=ActivityRecord.Source.LEGACY)
    length = len(row.notes)
    offset = bounded_integer(request.GET.get('offset', '0'), 0, length)
    limit = bounded_integer(request.GET.get('limit', '4000'), 1, 4000)
    end = offset + limit
    return {'activity_id': str(row.pk), 'offset': offset, 'notes': row.notes[offset:end],
            'length': length, 'next_offset': end if end < length else None}, {}


def get_previous_performance(request, preference, id):
    query = request.GET
    validate_query(query, {'schema', 'before'})
    schema = query.get('schema')
    if schema not in {'weighted_reps.v1', 'bodyweight_reps.v1', 'timed_hold.v1'}:
        raise invalid('A supported strength result schema is required.')
    exercise = activity.locate(Exercise.objects.all(), pk=parse_id(id))
    as_of = now()
    before = activity.parse_timestamp(query['before']) if 'before' in query else as_of
    movement = ExerciseMovement.objects.filter(
        execution__owner_id=preference.user_id, execution__ended_at__lt=before,
        execution__activityrecord__state='RECORDED', exercise=exercise, schema=schema,
        results__isnull=False,
    ).select_related('execution').order_by('-execution__ended_at', '-execution_id', '-position').first()
    previous = None
    truncated = False
    if movement:
        execution = movement.execution
        sets = list(movement.results.order_by('set_number')[:101])
        truncated = len(sets) > 100
        previous = {
            'execution_id': str(execution.pk), 'movement_id': str(movement.movement_id),
            'started_at': utc_timestamp(execution.started_at), 'ended_at': utc_timestamp(execution.ended_at),
            'sets': [{'set_number': row.set_number, 'metrics': workout.result_metrics(row)} for row in sets[:100]],
        }
    return {'schema': schema, 'as_of': utc_timestamp(as_of), 'exercise_id': str(exercise.pk),
            'previous': previous, 'truncated': truncated}, {}
