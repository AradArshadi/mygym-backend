import re
from datetime import UTC
from functools import wraps
from unicodedata import category
from uuid import uuid4

from django.conf import settings
from django.core import signing
from django.db import OperationalError
from django.db.models import Count, Exists, OuterRef, Prefetch, Q
from django.http import Http404, JsonResponse

from .models import (
    AnatomyRegionMap, CurrentCatalog, Exercise, ExerciseAssetPlacement, ExerciseEquipment,
    ExerciseMuscle, ExerciseRevision, MuscleGroup, Sport,
)
from .services import catalog_snapshot


MAX_ID = 2**63 - 1
SLUG = re.compile(r'[a-z0-9]+(?:[-_][a-z0-9]+)*')
CURSOR_SALT = 'mygym.catalogue.keyset.v2'
PAGE_FIELDS = {'catalog_revision', 'limit', 'cursor'}
FILTER_FIELDS = {'q', 'sport', 'muscle', 'equipment', 'primary_only'}


class ContractError(Exception):
    def __init__(self, status, code, message, *, meta=None):
        self.status, self.code, self.message = status, code, message
        self.meta = meta or {}


def invalid(message):
    return ContractError(400, 'validation_error', message)


def not_found():
    return ContractError(404, 'not_found', 'Catalogue item not found.')


def revision_changed(revision):
    return ContractError(409, 'catalog_revision_changed', 'Catalogue revision changed.', meta={'current_revision': str(revision.pk)})


def catalogue_view(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if not settings.T1_CATALOGUE_ENABLED:
            raise Http404
        request_id = str(uuid4())
        try:
            if not request.user.is_authenticated:
                raise ContractError(401, 'authentication_required', 'Authentication required.')
            if request.method != 'GET':
                raise ContractError(405, 'method_not_allowed', 'Use GET for this endpoint.')
            if request.headers.get('Content-Encoding', 'identity').lower() != 'identity':
                raise invalid('Compressed requests are unsupported.')
            with catalog_snapshot() as revision:
                response = JsonResponse(view(request, revision, *args, **kwargs))
        except (OperationalError, CurrentCatalog.DoesNotExist):
            response = _error_response(
                ContractError(503, 'temporarily_unavailable', 'Catalogue temporarily unavailable.'), request_id,
            )
            response['Retry-After'] = '2'
        except ContractError as error:
            response = _error_response(error, request_id)
            if error.status == 405:
                response['Allow'] = 'GET'
        response['Cache-Control'] = 'private, no-store'
        response['X-Request-ID'] = request_id
        return response

    return wrapped


def _error_response(error, request_id):
    return JsonResponse({'error': {
        'code': error.code, 'message': error.message, 'fields': {}, 'meta': error.meta, 'request_id': request_id,
    }}, status=error.status)


def _id(value):
    if not re.fullmatch(r'[1-9][0-9]{0,18}', value) or int(value) > MAX_ID:
        raise invalid('Use a positive decimal string identifier.')
    return int(value)


def _query(query, allowed, *, arrays=()):
    if set(query) - allowed or any(len(values) != 1 for key, values in query.lists() if key not in arrays):
        raise invalid('Unknown or repeated query parameter.')


def _timestamp(value):
    return value.astimezone(UTC).isoformat(timespec='milliseconds').replace('+00:00', 'Z') if value else None


def _catalog_metadata(revision):
    return {'catalog_revision': str(revision.pk), 'as_of': _timestamp(revision.created_at)}


def _pin(query, revision):
    if 'catalog_revision' in query and _id(query['catalog_revision']) != revision.pk:
        raise revision_changed(revision)


def _sid(value):
    return str(value) if value is not None else None


def _taxon(item):
    result = {
        'id': str(item.pk), 'slug': item.slug, 'name': item.canonical_name,
        'active': item.archived_at is None, 'archived_at': _timestamp(item.archived_at),
    }
    if isinstance(item, (Sport, MuscleGroup)):
        result['parent_id'] = _sid(item.parent_id)
    if isinstance(item, MuscleGroup):
        result.update(
            region_slug=item.region_slug,
            anatomy_regions=[{'view': row.view, 'key': row.key} for row in item.anatomy_regions.all()],
        )
    return result


def _asset(placement):
    value = placement.asset
    return {
        'id': str(value.identity_id), 'revision': str(value.revision_id),
        'kind': value.kind, 'delivery': 'bundle' if value.bundle_key else 'https',
        'bundle_key': value.bundle_key, 'url': value.url, 'alt_text': value.alt_text,
        'credit': value.credit, 'license_code': value.license_code,
        'access': value.access, 'position': placement.position,
    }


def _exercise(exercise, snapshot, revision_id):
    return {
        **_taxon(exercise), 'name': snapshot.name, 'sport': exercise.sport.slug,
        'modality': snapshot.modality, 'schema': snapshot.schema, 'instructions': snapshot.instructions,
        'muscles': [{'id': str(row.muscle_id), 'primary': row.primary} for row in snapshot.muscles.all()],
        'equipment_ids': [str(row.equipment_id) for row in snapshot.equipment.all()],
        'asset_refs': [_asset(placement) for placement in snapshot.asset_placements.all()],
        'catalog_revision': str(revision_id), 'exercise_revision_id': str(snapshot.pk),
    }


def _snapshot_relations(prefix=''):
    return (
        Prefetch(f'{prefix}muscles', queryset=ExerciseMuscle.objects.order_by('muscle_id')),
        Prefetch(f'{prefix}equipment', queryset=ExerciseEquipment.objects.order_by('equipment_id')),
        Prefetch(f'{prefix}asset_placements', queryset=ExerciseAssetPlacement.objects.filter(
            asset__identity__revoked_at__isnull=True,
        ).select_related('asset').order_by('position')),
    )


def _filters(query):
    q = query.get('q', '')
    sport = query.get('sport')
    primary = query.get('primary_only', 'false')
    if len(q) > 120 or any(category(char) == 'Cc' for char in q):
        raise invalid('Invalid search text.')
    if sport is not None and (len(sport) > 80 or not SLUG.fullmatch(sport)):
        raise invalid('Invalid sport slug.')
    if primary not in ('true', 'false') or 'primary_only' in query and 'muscle' not in query:
        raise invalid('primary_only requires a muscle filter and a boolean value.')
    filters = {'q': q.strip().casefold(), 'sport': sport, 'primary_only': primary == 'true'}
    for key in ('muscle', 'equipment'):
        values = query.getlist(key)
        if len(values) > 20:
            raise invalid('At most twenty IDs are allowed per filter.')
        filters[key] = sorted({_id(value) for value in values})
    return filters


def _exercise_rows(rows, filters):
    rows = rows.filter(sport__archived_at__isnull=True, current_revision__isnull=False).select_related(
        'sport', 'current_revision',
    ).prefetch_related(*_snapshot_relations('current_revision__'))
    if filters['q']:
        q = filters['q']
        rows = rows.filter(Q(slug__icontains=q) | Q(current_revision__name__icontains=q) | Q(current_revision__instructions__icontains=q))
    if filters['sport']:
        rows = rows.filter(sport__slug=filters['sport'])
    if filters['muscle']:
        if MuscleGroup.objects.filter(pk__in=filters['muscle']).count() != len(filters['muscle']):
            return rows.none()
        muscles = ExerciseMuscle.objects.filter(exercise_revision_id=OuterRef('current_revision_id'), muscle_id__in=filters['muscle'])
        rows = rows.filter(Exists(muscles.filter(primary=True) if filters['primary_only'] else muscles))
    if filters['equipment']:
        equipment = ExerciseEquipment.objects.filter(
            exercise_revision_id=OuterRef('current_revision_id'), equipment_id__in=filters['equipment'],
        ).values('exercise_revision').annotate(matches=Count('equipment_id')).filter(matches=len(filters['equipment']))
        rows = rows.filter(Exists(equipment))
    return rows


@catalogue_view
def catalog_revision(request, revision):
    _query(request.GET, set())
    return _catalog_metadata(revision)


@catalogue_view
def catalog_list(request, revision, model):
    query = request.GET
    exercise_list = model is Exercise
    _query(query, PAGE_FIELDS | (FILTER_FIELDS if exercise_list else set()), arrays=('muscle', 'equipment') if exercise_list else ())
    _pin(query, revision)
    raw_limit = query.get('limit', '20')
    if not re.fullmatch(r'[0-9]{1,2}', raw_limit) or not 1 <= int(raw_limit) <= 50:
        raise invalid('Limit must be between 1 and 50.')
    limit = int(raw_limit)
    filters = _filters(query) if exercise_list else {}
    scope = [str(request.user.pk), request.get_host(), model._meta.label_lower, filters, limit]
    rows = model.objects.filter(archived_at__isnull=True).order_by('slug', 'id')
    if 'cursor' in query:
        cursor = query['cursor']
        if not cursor or len(cursor) > 2048:
            raise ContractError(400, 'invalid_cursor', 'Invalid catalogue cursor.')
        try:
            cursor_scope, cursor_revision, slug, item_id = signing.loads(cursor, salt=CURSOR_SALT)
            if cursor_scope != scope:
                raise ValueError
        except (signing.BadSignature, ValueError, TypeError) as error:
            raise ContractError(400, 'invalid_cursor', 'Invalid catalogue cursor.') from error
        if cursor_revision != revision.pk:
            raise revision_changed(revision)
        rows = rows.filter(Q(slug__gt=slug) | Q(slug=slug, pk__gt=item_id))
    if exercise_list:
        rows = _exercise_rows(rows, filters)
    elif model is MuscleGroup:
        rows = rows.prefetch_related(Prefetch('anatomy_regions', queryset=AnatomyRegionMap.objects.order_by('view', 'key')))
    page = list(rows[:limit + 1])
    next_cursor = None
    if len(page) > limit:
        page.pop()
        last = page[-1]
        next_cursor = signing.dumps([scope, revision.pk, last.slug, last.pk], salt=CURSOR_SALT, compress=True)
    return {
        **_catalog_metadata(revision), 'next_cursor': next_cursor,
        'items': [_exercise(row, row.current_revision, revision.pk) if exercise_list else _taxon(row) for row in page],
    }


@catalogue_view
def exercise_detail(request, revision, id):
    query = request.GET
    _query(query, {'catalog_revision', 'exercise_revision_id'})
    if 'catalog_revision' in query and 'exercise_revision_id' in query:
        raise invalid('Specify only one exercise revision selector.')
    _pin(query, revision)
    exercise = Exercise.objects.select_related('sport').filter(pk=_id(id)).first()
    if exercise is None:
        raise not_found()
    historical = 'exercise_revision_id' in query
    snapshot_id = _id(query['exercise_revision_id']) if historical else exercise.current_revision_id
    snapshot = ExerciseRevision.objects.prefetch_related(*_snapshot_relations()).filter(pk=snapshot_id).first()
    if snapshot is None:
        raise ContractError(409, 'catalog_reference_unavailable', 'Exercise revision unavailable.')
    if snapshot.exercise_id != exercise.pk:
        raise not_found()
    return _exercise(exercise, snapshot, snapshot.effective_from_revision_id if historical else revision.pk)
