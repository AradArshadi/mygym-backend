from collections import Counter
from datetime import timedelta

from django.db.models import Count, Q, Sum
from django.db.models.functions import TruncDate
from django.utils import timezone

from apps.api.v2 import ContractError, invalid, utc_timestamp, validate_query

from .calendar import calendar_range, days_between, utc_envelope
from .models import ActivityRecord, WorkoutGoal

SPORTS = frozenset(('strength', 'running', 'cycling', 'swimming', 'tennis', 'football', 'other'))
ONE_WEEK = timedelta(days=7)


def get_statistics(request, preference):
    query = request.GET
    validate_query(query, {'start', 'end', 'timezone', 'sport'})
    start, end, zone = calendar_range(query, 366)
    sport = query.get('sport')
    if sport is not None and sport not in SPORTS:
        raise invalid('Use a supported sport.')
    as_of = timezone.now()
    today = as_of.astimezone(zone).date()
    week = today - timedelta(days=today.weekday())
    week_end = week + ONE_WEEK
    earliest_week = week - 51 * ONE_WEEK

    target = WorkoutGoal.objects.filter(user_id=preference.user_id).values_list('weekly_target', flat=True).first()
    if target is None:
        target = 3
    if not 1 <= target <= 14:
        raise ContractError(503, 'temporarily_unavailable', 'The stored weekly goal requires repair.')

    base = ActivityRecord.objects.filter(owner_id=preference.user_id, state='RECORDED', start_at__lte=as_of)
    base = base.annotate(day=TruncDate('start_at', tzinfo=zone))
    eligible = base.filter(inclusion='EXERCISE')

    def restrict_dates(first, exclusive_end):
        low, high = utc_envelope(first, exclusive_end)
        return Q(start_at__range=(low, high), day__gte=first, day__lt=exclusive_end)

    range_filter = restrict_dates(start, end)
    week_filter = restrict_dates(earliest_week, week_end)
    range_rows = eligible.filter(range_filter)
    legacy_rows = base.filter(range_filter, source='LEGACY')
    if sport:
        range_rows = range_rows.filter(sport__slug=sport)
        legacy_rows = legacy_rows.filter(sport__slug=sport)

    def totals(rows):
        return rows.values('day').annotate(count=Count('pk'), seconds=Sum('duration_seconds')).order_by()

    weekly_count = weekly_seconds = weekly_days = 0
    weeks = Counter()
    for row in totals(eligible.filter(week_filter)):
        day = row['day']
        offset = (week_end - day).days
        weeks[(offset - 1) // 7] += row['count']
        if offset <= 7:
            weekly_count += row['count']
            weekly_seconds += row['seconds']
            weekly_days += 1
    streak = 0
    for index in range(0 if weekly_count >= target else 1, 52):
        if weeks[index] < target:
            break
        streak += 1

    daily = {row['day']: (row['count'], row['seconds']) for row in totals(range_rows)}
    buckets = []
    for day in days_between(start, end):
        count, seconds = daily.get(day, (0, 0))
        buckets.append({'date': day.isoformat(), 'count': count, 'duration_seconds': seconds})

    legacy = {key: {} for key in ('EXERCISE', 'ATTENDANCE_ONLY', 'UNCLASSIFIED')}
    legacy_groups = legacy_rows.values('inclusion', 'legacy_link__workout_log__source').annotate(count=Count('pk')).order_by()
    for row in legacy_groups:
        legacy[row['inclusion']][row['legacy_link__workout_log__source']] = row['count']
    return {
        'as_of': utc_timestamp(as_of), 'timezone': zone.key, 'start': start.isoformat(), 'end': end.isoformat(),
        'sport': sport, 'week_start': week.isoformat(), 'week_end': week_end.isoformat(), 'weekly_target': target,
        'weekly_count': weekly_count, 'weekly_duration_seconds': weekly_seconds, 'weekly_active_days': weekly_days,
        'weekly_streak': streak, 'weekly_goal_percent': min(100, 100 * weekly_count // target),
        'range_count': sum(bucket['count'] for bucket in buckets),
        'range_duration_seconds': sum(bucket['duration_seconds'] for bucket in buckets),
        'range_active_days': len(daily), 'buckets': buckets,
        'legacy_counts': legacy, 'legacy_inclusion_policy': 'EXERCISE_ONLY_V1_CANDIDATE',
        'time_basis': 'ELAPSED_START_DAY', 'streak_policy': 'CURRENT_TARGET_MAX_52_WEEKS',
    }, {}
