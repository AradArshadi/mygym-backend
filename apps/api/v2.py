import re
from datetime import UTC

from django.http import JsonResponse


MAX_ID = 2**63 - 1


class ContractError(Exception):
    def __init__(self, status, code, message, *, meta=None, fields=None):
        self.status, self.code, self.message = status, code, message
        self.meta = meta or {}
        self.fields = fields or {}


def invalid(message):
    return ContractError(400, 'validation_error', message)


def error_response(error, request_id):
    return JsonResponse({'error': {
        'code': error.code, 'message': error.message, 'fields': error.fields, 'meta': error.meta, 'request_id': request_id,
    }}, status=error.status)


def parse_id(value):
    if not re.fullmatch(r'[1-9][0-9]{0,18}', value) or int(value) > MAX_ID:
        raise invalid('Use a positive decimal string identifier.')
    return int(value)


def validate_query(query, allowed, *, arrays=()):
    if set(query) - allowed or any(len(values) != 1 for key, values in query.lists() if key not in arrays):
        raise invalid('Unknown or repeated query parameter.')


def utc_timestamp(value):
    return value.astimezone(UTC).isoformat(timespec='milliseconds').replace('+00:00', 'Z') if value else None


def wire_id(value):
    return str(value) if value is not None else None


