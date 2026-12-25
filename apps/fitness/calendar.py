import re
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from apps.api.v2 import invalid


def bounded_integer(value, minimum, maximum):
    if not re.fullmatch(r'[0-9]{1,16}', value) or not minimum <= int(value) <= maximum:
        raise invalid(f'Expected an integer between {minimum} and {maximum}.')
    return int(value)


def reporting_zone(value):
    if not value or len(value) > 64 or not re.fullmatch(r'[A-Za-z0-9_+./-]+', value):
        raise invalid('Use a valid IANA timezone.')
    try:
        return ZoneInfo(value)
    except (ValueError, ZoneInfoNotFoundError) as error:
        raise invalid('Use a valid IANA timezone.') from error


def local_date(value):
    try:
        day = date.fromisoformat(value)
        if day.isoformat() != value or day.year < 1900:
            raise ValueError
        return day
    except (TypeError, ValueError) as error:
        raise invalid('Use a valid local date.') from error


def calendar_range(query, max_days):
    start, end = (local_date(query.get(key)) for key in ('start', 'end'))
    if not 1 <= (end - start).days <= max_days:
        raise invalid(f'The date range must span between one and {max_days} days.')
    return start, end, reporting_zone(query.get('timezone'))


def utc_envelope(start, end):
    # Use an indexed superset, then filter by actual local date. Some timezone
    # transitions briefly return to the previous day after local midnight.
    return datetime.combine(start - timedelta(days=1), time.min, UTC), datetime.combine(end, time.max, UTC)


def days_between(start, end):
    return (start + timedelta(days=index) for index in range((end - start).days))
