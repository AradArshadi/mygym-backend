import re
from dataclasses import dataclass

from django.core import signing
from django.db.models import Q

from apps.accounts.models import AthletePreference
from apps.api.v2 import ContractError, validate_query, invalid
from apps.fitness.calendar import reporting_zone

from . import services, validation
from .models import MAX_REVISION, PlanVersion
from .representations import plan_body, plan_tag, preference_tag, version_body, version_headers, version_summary
from .transport import check_tag, client_uuid, conflict


CURSOR_SALT = 'mygym.training.keyset.v2'


@dataclass(frozen=True)
class Command:
    operation: str
    apply: object
    authorize: object
    normalize: object
    conditional: bool = True


def _unchanged(body):
    return body


def _self(owner):
    return None


create_plan = Command('create_plan', services.create_plan, _self, validation.plan_create, conditional=False)
archive_plan = Command('archive_plan', services.archive_plan, services.get_plan, _unchanged)
create_version = Command('create_version', services.create_version, services.get_plan, validation.version_create)
put_draft = Command('put_draft', services.put_draft, services.get_version, validation.draft_put)
publish_version = Command('publish_version', services.publish_version, services.get_version, _unchanged)
abandon_version = Command('abandon_version', services.abandon_version, services.get_version, _unchanged)


def preference_body(preference):
    return {
        'actor_id': str(preference.user_id), 'reporting_timezone': preference.reporting_timezone,
        'data_generation': str(preference.data_generation), 'revision': preference.revision,
    }, {'ETag': preference_tag(preference)}


def get_preferences(request, preference):
    validate_query(request.GET, set())
    return preference_body(preference)


def apply_preferences(owner, target, tag, body):
    preference = AthletePreference.objects.get(user_id=owner)
    check_tag(tag, preference_tag(preference))
    zone = body['reporting_timezone']
    if preference.reporting_timezone != zone:
        if preference.revision >= MAX_REVISION:
            raise conflict('invalid_state', 'Revision limit reached.')
        preference.reporting_timezone = zone
        preference.revision += 1
        preference.save(update_fields=['reporting_timezone', 'revision', 'updated_at'])
    return 200, *preference_body(preference)


def normalize_preferences(body):
    reporting_zone(body['reporting_timezone'])
    return body


patch_preferences = Command('patch_preferences', apply_preferences, _self, normalize_preferences)


def get_plan(request, preference, id):
    validate_query(request.GET, set())
    plan = services.get_plan(preference.user_id, id, lock=False)
    return plan_body(plan), {'ETag': plan_tag(plan)}


def get_version(request, preference, id):
    validate_query(request.GET, set())
    plan, version = services.get_version(preference.user_id, id, lock=False)
    return version_body(version), version_headers(plan, version)


def _page(request, preference, rows, *, entity, filter_name, filter_value, represent, parent=None):
    query = request.GET
    validate_query(query, {'client_id', 'limit', 'cursor', filter_name})
    limit = query.get('limit', '20')
    if not re.fullmatch(r'[0-9]{1,2}', limit) or not 1 <= int(limit) <= 50:
        raise invalid('Limit must be between 1 and 50.')
    limit = int(limit)
    if 'client_id' in query:
        if 'cursor' in query or filter_name in query or ('limit' in query and limit != 1):
            raise invalid('Exact reconciliation accepts only client_id and an optional limit of one.')
        row = rows.filter(client_id=client_uuid(query['client_id'])).first()
        return {'items': [represent(row)] if row is not None else [], 'next_cursor': None}, {}

    is_version = entity == 'versions'
    if is_version:
        if filter_value is not None:
            rows = rows.filter(state=filter_value)
        rows = rows.order_by('-version_number', '-id')
    else:
        rows = rows.filter(archived_at__isnull=filter_value == 'false').order_by('-id')
    scope = [
        str(preference.user_id), str(preference.data_generation), request.get_host(),
        entity, parent, filter_value, limit,
    ]
    token = query.get('cursor')
    if token is not None:
        try:
            if not token or len(token) > 2048:
                raise ValueError
            cursor_scope, number, item_id = signing.loads(token, salt=CURSOR_SALT)
            if cursor_scope != scope:
                raise ValueError
        except (signing.BadSignature, TypeError, ValueError) as error:
            raise ContractError(400, 'invalid_cursor', 'Invalid training cursor.') from error
        if is_version:
            rows = rows.filter(Q(version_number__lt=number) | Q(version_number=number, pk__lt=item_id))
        else:
            rows = rows.filter(pk__lt=item_id)

    page = list(rows[:limit + 1])
    next_cursor = None
    if len(page) > limit:
        page.pop()
        last = page[-1]
        next_cursor = signing.dumps([scope, last.version_number if is_version else None, last.pk], salt=CURSOR_SALT, compress=True)
    return {'items': [represent(row) for row in page], 'next_cursor': next_cursor}, {}


def list_plans(request, preference):
    archived = request.GET.get('archived', 'false')
    if archived not in ('true', 'false'):
        raise invalid('Archived must be true or false.')
    return _page(request, preference, services.plans(preference.user_id), entity='plans',
                 filter_name='archived', filter_value=archived, represent=plan_body)


def list_versions(request, preference, id):
    plan = services.get_plan(preference.user_id, id, lock=False)
    state = request.GET.get('state')
    if state is not None and state not in PlanVersion.State.values:
        raise invalid('Unknown version state.')
    return _page(request, preference, plan.versions.all(), entity='versions', parent=str(plan.pk),
                 filter_name='state', filter_value=state, represent=version_summary)
