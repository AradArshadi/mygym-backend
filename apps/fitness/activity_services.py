from datetime import datetime, timedelta, timezone as utc_timezone
from decimal import Decimal, ROUND_HALF_UP
import re

from django.utils import timezone

from apps.accounts.idempotency import fingerprint
from apps.api.v2 import ContractError, invalid, utc_timestamp, wire_id
from apps.catalogue.models import Sport
from apps.training.transport import client_uuid, conflict

from .models import ActivityMetric, ActivityRecord, LegacyActivityLink, ManualActivity, MetricDefinition, WorkoutLog


MANUAL_FIELDS = {
    'running': ('distance_m',), 'cycling': ('distance_m',),
    'tennis': ('games_won', 'games_lost'), 'football': ('goals',), 'other': (),
}
DECIMAL_FIELDS = {'distance_m', 'pool_length_m'}
NORMALIZER_VERSION = 1  # jcc-norm-1


def parse_timestamp(value):
    if not isinstance(value, str) or not re.fullmatch(
        r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,3})?(?:Z|[+-]\d{2}:\d{2})', value,
    ) or value.endswith('-00:00'):
        raise invalid('Use a timestamp with a known UTC offset and at most milliseconds.')
    try:
        if not value.endswith('Z') and int(value[-2:]) >= 60:
            raise ValueError
        parsed = datetime.fromisoformat(value)
        if parsed.year < 1900 or abs(parsed.utcoffset()) > timedelta(hours=14):
            raise ValueError
        normalized = parsed.astimezone(utc_timezone.utc)
        if normalized.year < 1900:
            raise ValueError
        return normalized
    except (ValueError, OverflowError) as error:
        raise invalid('Invalid timestamp.') from error


def decimal_value(value, maximum, minimum=0):
    if value is None:
        return None
    amount = Decimal(value)
    if not minimum <= amount <= maximum:
        raise invalid('Metric is outside its supported range.')
    return format(amount, '.3f')


def normalize_manual(body):
    sport = body['sport']
    raw = body['metrics']
    mode = raw.get('mode')
    names = (('lengths', 'pool_length_m') if mode == 'pool' else ('distance_m',)) if sport == 'swimming' else MANUAL_FIELDS[sport]
    metrics = {name: raw.get(name) for name in names}
    if sport != 'other':
        metrics['mode'] = mode
    for name in DECIMAL_FIELDS & metrics.keys():
        metrics[name] = decimal_value(metrics[name], 1000 if name == 'pool_length_m' else 10000000,
                                      1 if name == 'pool_length_m' else 0)
    if mode == 'pool':
        lengths, length = metrics['lengths'], metrics['pool_length_m']
        if (lengths is None) != (length is None) or (length is not None and lengths * Decimal(length) > 10000000):
            raise invalid('Enter both pool measurements within the supported distance, or leave both unknown.')
    title = body.get('title')
    if title is not None:
        title = title.strip()
        if not title:
            raise invalid('A supplied title must not be blank.')
    return {**body, 'client_id': client_uuid(body['client_id']),
            'start_at': utc_timestamp(parse_timestamp(body['start_at'])), 'title': title,
            'notes': body.get('notes') or '', 'metrics': metrics}


def ensure_not_future(start, duration):
    try:
        if start + timedelta(seconds=duration) > timezone.now() + timedelta(minutes=5):
            raise invalid('Activity end is too far in the future.')
    except OverflowError as error:
        raise invalid('Activity end is out of range.') from error


def locate(queryset, **filters):
    item = queryset.filter(**filters).first()
    if item is None:
        raise ContractError(404, 'not_found', 'Resource not found.')
    return item


def create_digest(kind, body):
    return fingerprint({'kind': kind, 'target': None, 'body': body})


def verify_duplicate(item, digest):
    if item.normalizer_version != NORMALIZER_VERSION or item.create_fingerprint != digest:
        raise conflict('client_id_conflict', 'This activity identifier already has different content.')


def create_activity(*, owner, sport, start, duration, title, notes, **source):
    activity = ActivityRecord.objects.create(
        owner_id=owner, sport=sport, start_at=start, duration_seconds=duration, title=title, notes=notes,
        inclusion='EXERCISE', precision='EXACT_SECONDS', **source,
    )
    projection = WorkoutLog.objects.create(
        user_id=owner, title=title[:120], notes=notes, workout_type=sport.canonical_name[:80],
        logged_at=start, duration_minutes=duration // 60, source=WorkoutLog.Source.MANUAL,
    )
    LegacyActivityLink.objects.create(activity=activity, workout_log=projection, evidence_code='V2_PROJECTION')
    return activity


def manual_write(owner, target, tag, body):
    digest = create_digest('manual_activity', body)
    manual = ManualActivity.objects.filter(owner_id=owner, client_id=body['client_id']).first()
    status = 200
    if manual:
        verify_duplicate(manual, digest)
        activity = manual.activityrecord
    else:
        status = 201
        start = parse_timestamp(body['start_at'])
        ensure_not_future(start, body['duration_seconds'])
        sport = locate(Sport.objects.all(), slug=body['sport'])
        mode = body['metrics'].get('mode')
        manual = ManualActivity.objects.create(
            owner_id=owner, sport=sport, client_id=body['client_id'], mode=mode,
            create_fingerprint=digest, normalizer_version=NORMALIZER_VERSION,
        )
        activity = create_activity(
            owner=owner, sport=sport, start=start, duration=body['duration_seconds'],
            title=body['title'] or sport.slug.capitalize(), notes=body['notes'],
            source='MANUAL', manual_activity=manual, timestamp_basis='SELF_REPORTED_START',
        )
        for key, value in body['metrics'].items():
            if key == 'mode':
                continue
            decimal = key in DECIMAL_FIELDS
            definition, _ = MetricDefinition.objects.get_or_create(
                schema_version=f'{sport.slug}.{mode or "default"}.v1', key=key,
                defaults={'sport': sport, 'mode': mode, 'unit': 'm' if decimal else 'count',
                          'value_kind': 'DECIMAL' if decimal else 'INTEGER'},
            )
            ActivityMetric.objects.create(
                activity=activity, definition=definition, is_unknown=value is None,
                **{('value_decimal' if decimal else 'value_integer'): value},
            )
    return status, manual_detail(activity), {'Location': f'/api/v2/activities/{activity.pk}/', **activity_headers(activity)}


def effective_fields(activity):
    return {'state': activity.state, 'correction_id': None, 'replaces_activity_id': None,
            'replacement_activity_id': None, 'voided_at': utc_timestamp(activity.voided_at)}


def activity_summary(activity):
    log = activity.legacy_link.workout_log
    return {
        'id': str(activity.pk), 'client_id': str(activity.manual_activity.client_id) if activity.manual_activity_id else None,
        'execution_id': wire_id(activity.execution_id),
        'execution_client_id': str(activity.execution.client_id) if activity.execution_id else None,
        'legacy_workout_id': str(log.pk), 'legacy_source': log.source,
        'sport': activity.sport.slug if activity.sport_id else None, 'source': activity.source,
        'inclusion': activity.inclusion, 'precision': activity.precision, 'timestamp_basis': activity.timestamp_basis,
        'start_at': utc_timestamp(activity.start_at), 'duration_seconds': activity.duration_seconds,
        'title': activity.title, **effective_fields(activity),
    }


def activity_headers(activity):
    return {'ETag': f'"activity-{activity.pk}-{activity.revision}"'}


def manual_detail(activity):
    sport = activity.sport.slug
    mode = activity.manual_activity.mode
    metrics = {
        row.definition.key: format(row.value_decimal, '.3f') if row.value_decimal is not None else row.value_integer
        for row in activity.metrics.select_related('definition')
    }
    if sport != 'other':
        metrics['mode'] = mode
    if sport == 'swimming' and mode == 'pool':
        metrics['distance_m'] = (format(metrics['lengths'] * Decimal(metrics['pool_length_m']), '.3f')
                                 if metrics['lengths'] is not None else None)
    if sport in {'running', 'cycling'}:
        distance = Decimal(metrics['distance_m']) if metrics['distance_m'] is not None else None
        duration = Decimal(activity.duration_seconds)
        def rounded(value):
            return str(value.quantize(Decimal('.001'), rounding=ROUND_HALF_UP))
        metrics['average_speed_m_per_s'] = rounded(distance / duration) if distance else None
        if sport == 'running':
            metrics['pace_s_per_km'] = rounded(duration * 1000 / distance) if distance else None
    return {**activity_summary(activity), 'notes': activity.notes,
            'metrics': metrics, 'created_at': utc_timestamp(activity.created_at)}
