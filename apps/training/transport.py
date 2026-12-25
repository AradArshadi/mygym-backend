import json
import re
from functools import lru_cache, wraps
from unicodedata import category
from uuid import uuid4

import yaml
from django.conf import settings
from django.core.exceptions import RequestDataTooBig
from django.db import OperationalError, connection, transaction
from django.http import Http404, HttpResponse
from django.views.decorators.common import no_append_slash
from django.views.decorators.csrf import csrf_exempt
from jsonschema import Draft202012Validator, validators
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012
from rest_framework.authentication import CSRFCheck

from apps.accounts.generation import GenerationRejected, account_write
from apps.accounts.idempotency import IdempotencyConflict, canonical_json, execute_once, set_command_lock_timeout
from apps.accounts.models import AthletePreference, User
from apps.catalogue.models import CurrentCatalog
from apps.api.v2 import ContractError, error_response, validate_query, invalid

BODY_LIMIT = 2 * 1024 * 1024
BASE = 'https://mygym.invalid/jcc-local'
CLIENT_UUID = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}', re.ASCII | re.IGNORECASE)
STRONG_ETAG = re.compile(r'"[!#-~]+"')
CommandValidator = validators.extend(
    Draft202012Validator,
    type_checker=Draft202012Validator.TYPE_CHECKER.redefine('integer', lambda checker, value: type(value) is int),
)


def client_uuid(value):
    if not isinstance(value, str) or not CLIENT_UUID.fullmatch(value):
        raise invalid('Use a v4 UUID.')
    return value.lower()


def conflict(code, message, *, meta=None):
    return ContractError(409, code, message, meta=meta)


def check_tag(submitted, expected):
    if submitted != expected:
        raise ContractError(412, 'stale_revision', 'The resource was changed. Fetch its current ETag.')


def _precondition(request, conditional):
    tag = request.headers.get('If-Match')
    if not conditional:
        if tag is not None:
            raise ContractError(400, 'invalid_precondition', 'This operation does not accept If-Match.')
        return None
    if tag is None:
        raise ContractError(428, 'precondition_required', 'If-Match is required.')
    if len(tag) > 128 or not STRONG_ETAG.fullmatch(tag):
        raise ContractError(400, 'invalid_precondition', 'Use a single strong ETag.')
    return tag


@lru_cache(maxsize=1)
def _body_validators():
    source = yaml.safe_load((settings.BASE_DIR / 'openapi/mygym-v2-local.yaml').read_text(encoding='utf-8'))
    registry = Registry().with_resource(BASE, Resource.from_contents(source, default_specification=DRAFT202012))
    result = {}
    for methods in source['paths'].values():
        for operation in methods.values():
            if 'requestBody' in operation:
                schema = operation['requestBody']['content']['application/json']['schema']
                if '$ref' in schema:
                    schema = {'$ref': BASE + schema['$ref']}
                result[operation['operationId']] = CommandValidator(schema, registry=registry)
    return result


def _pairs(entries):
    result = {}
    for key, value in entries:
        if key in result:
            raise ValueError('Duplicate JSON object key.')
        result[key] = value
    return result


def _invalid_constant(value):
    raise ValueError('Non-finite JSON number.')


def _safe_text(value, *, allow_notes=False):
    if isinstance(value, str):
        return not any(category(char) in {'Cc', 'Cs'} for char in value)
    if isinstance(value, dict):
        return all(_safe_text(key) and _safe_text(
            item.replace('\n', '').replace('\t', '')
            if allow_notes and key == 'notes' and isinstance(item, str) else item
        ) for key, item in value.items())
    if isinstance(value, list):
        return all(map(_safe_text, value))
    return True


def _json(request, operation):
    content_type = request.content_type
    charset = request.content_params.get('charset', 'utf-8').lower()
    if (content_type != 'application/json' or charset != 'utf-8'
            or request.headers.get('Content-Encoding', 'identity').lower() != 'identity'):
        raise ContractError(415, 'unsupported_media_type', 'Use uncompressed UTF-8 application/json.')
    try:
        raw = request.body
        if len(raw) > BODY_LIMIT:
            raise RequestDataTooBig
        body = json.loads(raw.decode('utf-8'), object_pairs_hook=_pairs, parse_constant=_invalid_constant)
        if not _safe_text(body, allow_notes=operation in {'create_workout', 'create_manual_activity'}):
            raise ValueError('Invalid text characters.')
    except RequestDataTooBig as error:
        raise ContractError(413, 'payload_too_large', 'Request exceeds the local application body limit.') from error
    except (ValueError, RecursionError) as error:
        raise invalid('Invalid JSON body.') from error

    errors = _body_validators()[operation].iter_errors(body)
    fields = {}
    for error in errors:
        path = '.'.join(map(str, error.absolute_path)) or 'body'
        fields[path[:160]] = ['invalid']
        if len(fields) >= 100:
            break
    if fields:
        raise ContractError(400, 'validation_error', 'The request does not match the command schema.', fields=fields)
    return body


def _csrf(request):
    check = CSRFCheck(lambda request: None)
    check.process_request(request)
    token = request.headers.get('X-CSRFToken', '')
    if not token or len(token) > 256 or check.process_view(request, lambda request: None, (), {}):
        raise ContractError(403, 'csrf_failed', 'A valid CSRF cookie and header are required.')


def account_read(actor_id, *, lock=True):
    # Lock ordinary reads so details and their ETags agree with concurrent writes.
    preferences = AthletePreference.objects.all()
    if lock:
        preferences = preferences.select_for_update()
    preference = preferences.filter(user_id=actor_id).first()
    if preference is None or not User.objects.filter(pk=actor_id, is_active=True).exists():
        raise ContractError(401, 'authentication_required', 'Authentication required.')
    if preference.write_blocked:
        raise ContractError(403, 'permission_denied', 'Account data is temporarily blocked.')
    return preference


def endpoint(read=None, write=None, *, write_method=None, feature='T2_TRAINING_PLANS_ENABLED',
             write_feature=None, snapshot=False):
    operations = {}
    if read:
        operations['get'] = read.__name__
    if write:
        operations[write_method.lower()] = write.operation

    @no_append_slash
    @csrf_exempt
    def view(request, **path):
        if not getattr(settings, feature):
            raise Http404
        request_id = str(uuid4())
        can_write = write and (write_feature is None or getattr(settings, write_feature))
        try:
            if not request.user.is_authenticated:
                raise ContractError(401, 'authentication_required', 'Authentication required.')
            if request.method == 'GET' and read:
                with transaction.atomic():
                    if snapshot and connection.vendor == 'postgresql':
                        with connection.cursor() as cursor:
                            cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
                    set_command_lock_timeout()
                    preference = account_read(request.user.pk, lock=not snapshot)
                    payload, headers = read(request, preference, **path)
                    response = HttpResponse(canonical_json(payload), content_type='application/json', headers=headers)
            elif request.method == write_method and can_write:
                _csrf(request)
                validate_query(request.GET, set())
                key = client_uuid(request.headers.get('Idempotency-Key'))
                tag = _precondition(request, write.conditional)
                body = write.normalize(_json(request, write.operation))
                with transaction.atomic():
                    set_command_lock_timeout()
                    with account_write(request.user.pk, request.headers.get('X-Data-Generation')) as preference:
                        target = write.authorize(preference.user_id, **path)
                        status, content, headers = execute_once(
                            preference, key=key, method=request.method, route=request.path, tag=tag, body=body,
                            execute=lambda: write.apply(preference.user_id, target, tag, body),
                        )
                    response = HttpResponse(content, status=status, content_type='application/json', headers=headers)
            else:
                raise ContractError(405, 'method_not_allowed', 'Method not permitted.')
        except IdempotencyConflict:
            response = error_response(conflict('idempotency_conflict', 'This key already acknowledged a different command.'), request_id)
        except GenerationRejected as error:
            status = {'authentication_required': 401, 'validation_error': 400}.get(error.code, 409)
            response = error_response(ContractError(status, error.code, 'Account generation is missing, invalid or no longer current.'), request_id)
        except (OperationalError, CurrentCatalog.DoesNotExist) as error:
            cause = getattr(error, '__cause__', None)
            blocked = request.method != 'GET' and getattr(cause, 'sqlstate', None) == '55P03'
            code = 'command_in_progress' if blocked else 'temporarily_unavailable'
            response = error_response(ContractError(503, code, 'Try again after the current operation finishes.'), request_id)
        except ContractError as error:
            response = error_response(error, request_id)
            if error.status == 405:
                response['Allow'] = ', '.join(method.upper() for method in operations if method == 'get' or can_write)
        if response.status_code == 503:
            response['Retry-After'] = '2'
        response['Cache-Control'] = 'private, no-store'
        response['X-Request-ID'] = request_id
        return response

    view.jcc_operations = operations
    return view
