"""Operation contracts for the mounted Django REST Framework routes."""

import re
from dataclasses import dataclass

from drf_spectacular.openapi import AutoSchema
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse

from . import contract_shapes as shapes
from .contract_shapes import BOOL, DATE, DATETIME, INTEGER, NUMBER, TEXT, array, extend, fields, object_schema
from .serializers import WorkoutLogSerializer


@dataclass(frozen=True)
class Contract:
    response: object
    status: int = 200
    request: object = None
    errors: tuple = ()
    access: str = 'Authenticated account. Private resources are scoped to this account.'
    query: tuple = ()
    multipart: bool = False


PUBLIC = 'Public. Authentication is optional.'
OWNER = 'Gym owner scoped to their gyms, or staff/platform administrator.'
ADMIN = 'Django staff, superuser or platform administrator.'
OWNER_MEDIA = 'Owning gym account, Django staff or platform administrator.'
PAGE = OpenApiParameter('page', int, description='Page number (20 items per page). Out-of-range values are clamped.')
BAD_INPUT = {'anyOf': [shapes.DETAIL, shapes.FIELD_ERRORS, array(TEXT), shapes.FORM_ERRORS]}
ERRORS = {
    400: OpenApiResponse(BAD_INPUT, 'Invalid request, invalid resource or disallowed state transition.'),
    401: OpenApiResponse(shapes.DETAIL, 'Missing or invalid authentication.'),
    403: OpenApiResponse(shapes.DETAIL, 'Insufficient permissions or failed session CSRF validation.'),
    404: OpenApiResponse(shapes.DETAIL, 'Object missing or outside the caller’s scope.'),
    409: OpenApiResponse(shapes.DETAIL, 'An existing record conflicts with this request.'),
    429: OpenApiResponse(shapes.DETAIL, 'Too many requests. See Retry-After.'),
    502: OpenApiResponse(shapes.DETAIL, 'Image hosting failed.'),
}

HOME = object_schema(
    user=shapes.SESSION_USER, active_visit=shapes.nullable(shapes.VISIT), upcoming_sessions=array(shapes.SESSION),
    active_memberships=array(shapes.SUBSCRIPTION), recent_bookings=array(shapes.CUSTOMER_BOOKING),
    favorites=array(shapes.FAVORITE), recommended=array(extend(shapes.CUSTOMER_GYM, rating=NUMBER, is_favorite=BOOL)),
    stats=object_schema(**fields(INTEGER, 'bookings pending_bookings upcoming_sessions active_memberships favorites reviews workouts minutes week_count weekly_target streak progress_percent')),
)
VISIT_DASHBOARD = object_schema(
    active_visit=shapes.nullable(shapes.VISIT), active_memberships=array(shapes.SUBSCRIPTION), closed_memberships=array(shapes.SUBSCRIPTION),
    **fields(array(shapes.SESSION), 'upcoming_sessions previous_sessions cancelled_sessions'),
)
PROFILE = object_schema(
    user=shapes.SESSION_USER, stats=object_schema(**fields(INTEGER, 'total_workouts week_count weekly_target streak total_minutes')),
    favorites=array(shapes.FAVORITE), reviews=array(extend(shapes.REVIEW, gym=shapes.CUSTOMER_GYM)), bookings=array(shapes.CUSTOMER_BOOKING),
)
PROFILE_INPUT = object_schema(optional=('email', 'first_name', 'last_name', 'phone'), **fields(TEXT, 'username email first_name last_name phone'))
PAGED_BOOKINGS = shapes.page(shapes.OWNER_BOOKING)
OWNER_DASHBOARD = object_schema(
    stats=object_schema(**fields(INTEGER, 'gyms pending_bookings active_members active_visits checkins_today')),
    gyms=array(shapes.OWNER_GYM), pending_requests=array(shapes.OWNER_BOOKING), bookings=PAGED_BOOKINGS,
    members=array(object_schema(id=INTEGER, customer=shapes.PERSON, gym=TEXT, plan=TEXT, end_date=DATE)),
    visits=array(extend(shapes.OWNER_ARRIVAL, duration_minutes=INTEGER)), checkins=array(extend(shapes.OWNER_ARRIVAL, type=TEXT)),
)
GYM_METADATA = object_schema(facilities=array(shapes.ID_NAME), trainers=array(shapes.PERSON))
OWNER_GYM_DETAILS = extend(
    GYM_METADATA, gym=shapes.OWNER_GYM, plans=array(extend(shapes.PLAN, price=NUMBER)),
    trainers_assigned=array(object_schema(id=INTEGER, name=TEXT, specialties=TEXT)), images=array(shapes.PHOTO),
)
FORM_AMOUNT = {'anyOf': [NUMBER, TEXT]}
NULLABLE_AMOUNT = {'anyOf': [NUMBER, shapes.nullable(TEXT)]}
GYM_INPUT = object_schema(
    optional=('email', 'phone', 'website', 'latitude', 'longitude', 'facilities'),
    **fields(TEXT, 'name slug description city address email phone website'),
    latitude=NULLABLE_AMOUNT, longitude=NULLABLE_AMOUNT,
    starting_price=FORM_AMOUNT, facilities=array(INTEGER),
)
PLAN_INPUT = object_schema(optional=('description', 'is_trial'), title=TEXT, description=TEXT, price=FORM_AMOUNT, duration_days=INTEGER, is_trial=BOOL)
TRAINER_INPUT = object_schema(
    optional=('hourly_rate', 'is_available'),
    user=INTEGER, bio=TEXT, specialties=TEXT, hourly_rate=NULLABLE_AMOUNT, is_available=BOOL,
)
CONTROL_METRICS = object_schema(**fields(INTEGER, (
    'total_users total_customers total_owners total_trainers total_gyms pending_gyms approved_gyms '
    'total_bookings pending_bookings confirmed_bookings total_reviews hidden_reviews total_views '
    'today_signups today_bookings today_views'
)))
CONTROL_REVIEW = object_schema(id=INTEGER, customer=shapes.PERSON, gym=TEXT, rating=INTEGER, comment=TEXT, is_visible=BOOL)
CONTROL_PAGE = {'anyOf': [
    shapes.page(item) for item in (shapes.PERSON, shapes.OWNER_GYM, shapes.OWNER_BOOKING, CONTROL_REVIEW, extend(shapes.LOG, actor=TEXT))
]}
DISCOVERY = extend(
    shapes.page(extend(shapes.GYM_SUMMARY, one_time_visit_price=shapes.nullable(shapes.MONEY))),
    page_size=INTEGER, has_next=BOOL, has_previous=BOOL, filters=object_schema(cities=array(TEXT), facilities=array(shapes.ID_NAME)),
)
GYM_DETAIL = extend(shapes.GYM_SUMMARY, **shapes.GYM_DETAILS)
V1_GYM_DETAIL = extend(
    shapes.PUBLIC_CARD, **shapes.GYM_DETAILS,
    trainers=array(object_schema(id=INTEGER, name=TEXT, specialties=array(TEXT), bio=TEXT, hourly_rate=shapes.nullable(shapes.MONEY), is_available=BOOL)),
    reviews=array(extend(shapes.REVIEW, user=TEXT, is_mine=BOOL)),
    popular_times=object_schema(days=INTEGER, hours={**array(shapes.HOUR), 'minItems': 24, 'maxItems': 24}),
)
FITNESS = object_schema(
    **fields(INTEGER, 'weekly_target week_count active_days_this_week total_workouts total_minutes weekly_streak progress_percent'),
    activity=shapes.ACTIVITY,
)
ANALYTICS_GYM = object_schema(
    gym=shapes.GYM_SUMMARY, range=object_schema(days=INTEGER, start=DATE, end=DATE),
    totals=object_schema(
        estimated_income=shapes.MONEY, peak_label=TEXT,
        **fields(INTEGER, 'checkins views favorites active_members bookings'),
        **fields(NUMBER, 'conversion_rate handled_conversion_rate'),
    ),
    income_streams=array(object_schema(key=TEXT, label=TEXT, amount=shapes.MONEY, count=INTEGER, description=TEXT)),
    peak_hours=array(shapes.HOUR), peak=array(shapes.HOUR), weekday_traffic=array(object_schema(label=TEXT, count=INTEGER, width=INTEGER)),
    growth=object_schema(
        **fields(INTEGER, 'new_members previous_new_members active_members'), change_pct=shapes.nullable(TEXT),
        change_pct_known=BOOL, trend=array(object_schema(label=TEXT, count=INTEGER, height=INTEGER)),
    ),
    conversion=object_schema(**fields(INTEGER, 'total confirmed pending rejected cancelled'), rate=NUMBER, handled_rate=NUMBER),
    recent_checkins=array(object_schema(id=INTEGER, customer=shapes.PUBLIC_USER, checked_in_at=DATETIME, type=TEXT, notes=TEXT)),
)
ANALYTICS_PORTFOLIO = object_schema(
    owner=shapes.PUBLIC_USER, range=object_schema(days=INTEGER),
    totals=object_schema(estimated_income=shapes.MONEY, **fields(INTEGER, 'gyms checkins active_members bookings favorites')),
    gyms=array(ANALYTICS_GYM), top_by_checkins=array(object_schema(gym_id=INTEGER, gym_name=TEXT, checkins=INTEGER, share=INTEGER)),
    top_by_income=array(object_schema(gym_id=INTEGER, gym_name=TEXT, estimated_income=shapes.MONEY, share=INTEGER)),
)
DEMO_OPTIONS = object_schema(
    **fields(INTEGER, 'days customers subscriptions_per_gym bookings_per_gym checkins_per_gym favorites_per_gym workouts_per_customer seed'),
    **fields(TEXT, 'owner_username traffic_profile'), reset_demo=BOOL, dry_run=BOOL,
)
COUNTS = {'type': 'object', 'additionalProperties': INTEGER}
DEMO_RESULT = object_schema(
    **fields(INTEGER, 'gyms customers subscriptions bookings checkins favorites workouts reset_deleted days'),
    traffic_profile=TEXT, dry_run=BOOL, hour_distribution=shapes.nullable(COUNTS), weekday_distribution=shapes.nullable(COUNTS),
)

OPERATIONS = {
    ('DemoStatusAPIView', 'GET'): Contract(object_schema(
        demo_tools_enabled=BOOL, environment=TEXT,
        counts=object_schema(**fields(INTEGER, 'demo_customers demo_bookings demo_subscriptions demo_checkins demo_favorites demo_workouts')),
    ), access=ADMIN),
    ('DemoSeedAnalyticsAPIView', 'POST'): Contract(extend(shapes.OK, options=DEMO_OPTIONS, result=DEMO_RESULT),
                                                     errors=(400,), access=ADMIN),
    ('DemoResetAnalyticsAPIView', 'POST'): Contract(extend(shapes.OK, deleted=object_schema(total_objects=INTEGER)), access=ADMIN),
    ('OwnerPortfolioAnalyticsAPIView', 'GET'): Contract(ANALYTICS_PORTFOLIO, errors=(404,), access=OWNER),
    ('OwnerGymAnalyticsAPIView', 'GET'): Contract(ANALYTICS_GYM, errors=(404,), access=OWNER),
    ('EmailConfigAPIView', 'GET'): Contract(object_schema(
        **fields(TEXT, 'EMAIL_BACKEND EMAIL_HOST EMAIL_HOST_USER DEFAULT_FROM_EMAIL SERVER_EMAIL SUPPORT_EMAIL SITE_URL'),
        EMAIL_HOST_PASSWORD={
            **TEXT, 'enum': ['SET', 'EMPTY'],
            'description': 'Indicates whether a password is configured. The credential is never returned.',
        },
        EMAIL_PORT=INTEGER, EMAIL_USE_TLS=BOOL, EMAIL_USE_SSL=BOOL,
    ), access=ADMIN),
    ('EmailProbeAPIView', 'POST'): Contract(extend(shapes.OK, to_email=TEXT, backend=TEXT, host=TEXT), errors=(400,), access=ADMIN),
    ('SecurityStatusAPIView', 'GET'): Contract(object_schema(
        environment=TEXT, allowed_hosts=array(TEXT), csrf_trusted_origins=array(TEXT), failed_emails_today=INTEGER,
        **fields(BOOL, 'debug secure_ssl_redirect session_cookie_secure csrf_cookie_secure demo_tools_enabled'),
        recent_errors=array(shapes.LOG),
    ), access=ADMIN),
    ('GymListAPIView', 'GET'): Contract(DISCOVERY, errors=(400,), access=PUBLIC),
    ('GymDetailAPIView', 'GET'): Contract(GYM_DETAIL, errors=(404,), access=PUBLIC),
    ('V1GymDetailAPIView', 'GET'): Contract(V1_GYM_DETAIL, errors=(404,), access=PUBLIC),
    ('GymFavoriteAPIView', 'POST'): Contract(extend(shapes.OK, created=BOOL, gym=shapes.GYM_SUMMARY), errors=(404,)),
    ('GymFavoriteAPIView', 'DELETE'): Contract(extend(shapes.OK, deleted=INTEGER)),
    ('GymImageListCreateAPIView', 'GET'): Contract(
        shapes.results(shapes.REMOTE_PHOTO), errors=(404,), access='Authenticated account. Approved gym images are visible.',
    ),
    ('GymImageListCreateAPIView', 'POST'): Contract(
        shapes.REMOTE_PHOTO, 201, object_schema(optional=('alt_text', 'is_cover'), image={'type': 'string', 'format': 'binary'}, alt_text=TEXT, is_cover=BOOL),
        (400, 404, 502), OWNER_MEDIA, multipart=True,
    ),
    ('GymImageDeleteAPIView', 'DELETE'): Contract(None, 204, errors=(404,), access=OWNER_MEDIA),
    ('CustomerHomeAPIView', 'GET'): Contract(HOME),
    ('CustomerVisitAPIView', 'GET'): Contract(VISIT_DASHBOARD),
    ('CheckoutVisitAPIView', 'POST'): Contract(extend(shapes.CHANGED, visit=shapes.VISIT), errors=(404,)),
    ('RefreshMembershipAPIView', 'POST'): Contract(extend(shapes.OK, membership=shapes.SUBSCRIPTION), errors=(400, 404)),
    ('CancelSessionAPIView', 'POST'): Contract(shapes.OK, errors=(400, 404)),
    ('CancelBookingAPIView', 'POST'): Contract(shapes.OK, errors=(400, 404)),
    ('ProfileAPIView', 'GET'): Contract(PROFILE),
    ('CustomerBookingsAPIView', 'GET'): Contract(shapes.results(shapes.CUSTOMER_BOOKING)),
    ('CustomerFavoritesAPIView', 'GET'): Contract(shapes.results(shapes.FAVORITE)),
    ('CustomerNotificationsAPIView', 'GET'): Contract(
        extend(shapes.results(object_schema(id=INTEGER, created_at=DATETIME, is_read=BOOL, **fields(TEXT, 'kind title message url'))), unread_count=INTEGER),
    ),
    ('CustomerNotificationReadAPIView', 'POST'): Contract(shapes.OK, errors=(404,)),
    ('CustomerNotificationsReadAllAPIView', 'POST'): Contract(extend(shapes.OK, updated=INTEGER)),
    ('CustomerSettingsAPIView', 'GET'): Contract(object_schema(user=shapes.SESSION_USER)),
    ('CustomerSettingsAPIView', 'PATCH'): Contract(extend(shapes.OK, user=shapes.SESSION_USER), request=PROFILE_INPUT, errors=(400,)),
    ('GymBookingAPIView', 'POST'): Contract(
        extend(shapes.OK, booking=shapes.CUSTOMER_BOOKING), 201,
        object_schema(optional=('plan', 'customer_note'), plan=shapes.nullable(INTEGER), customer_note=TEXT,
          booking_datetime={**TEXT, 'description': 'ISO date and time. An offset-free value uses the booking timezone.'}),
        (400, 404, 409),
    ),
    ('GymReviewAPIView', 'POST'): Contract(
        extend(shapes.OK, review=extend(shapes.REVIEW, username=TEXT)), 201,
        object_schema(rating={**INTEGER, 'minimum': 1, 'maximum': 5}, comment={**TEXT, 'minLength': 10}), (400, 404, 409),
    ),
    ('FitnessSummaryAPIView', 'GET'): Contract(FITNESS),
    ('FitnessActivityAPIView', 'GET'): Contract(shapes.ACTIVITY),
    ('WorkoutLogListCreateAPIView', 'GET'): Contract(shapes.results(object_schema(
        id=INTEGER, duration_minutes=INTEGER, logged_at=DATETIME, created_at=DATETIME, **fields(TEXT, 'title workout_type notes source'),
    )), errors=(400,)),
    ('WorkoutLogListCreateAPIView', 'POST'): Contract(WorkoutLogSerializer, 201, WorkoutLogSerializer, (400,)),
    ('BookingActionAPIView', 'POST'): Contract(
        extend(shapes.CHANGED, booking=shapes.OWNER_BOOKING), request=object_schema(action={**TEXT, 'enum': ['confirm', 'reject', 'cancel']}),
        errors=(400, 404), access=OWNER,
    ),
    ('OwnerDashboardAPIView', 'GET'): Contract(
        OWNER_DASHBOARD, errors=(400, 404), access=OWNER,
        query=(PAGE, OpenApiParameter('gym_id', int, description='Limit dashboard activity to one accessible gym.')),
    ),
    ('OwnerCheckoutAPIView', 'POST'): Contract(shapes.CHANGED, errors=(404,), access=OWNER),
    ('OwnerCheckInAPIView', 'POST'): Contract(
        extend(shapes.OK, created=BOOL, customer=shapes.PERSON, gym=TEXT, visit_id=INTEGER),
        request=object_schema(token={**TEXT, 'description': 'Credential UUID or full legacy check-in URL.'}),
        errors=(400, 404), access=OWNER,
    ),
    ('ControlOverviewAPIView', 'GET'): Contract(
        object_schema(metrics=CONTROL_METRICS, security=array(object_schema(label=TEXT, value=TEXT, ok=BOOL, hint=TEXT))), access=ADMIN,
    ),
    ('ControlListAPIView', 'GET'): Contract(
        CONTROL_PAGE, errors=(400,), access=ADMIN, query=(
            PAGE, OpenApiParameter('q', str, description='Search text in the selected collection.'),
            OpenApiParameter('status', str, description='Role, booking or gym status, log level, or review visibility.'),
        ),
    ),
    ('ControlUserAPIView', 'POST'): Contract(shapes.PERSON, request=object_schema(
        optional=('role', 'is_active'), action={**TEXT, 'enum': ['role', 'active']},
        role={**TEXT, 'enum': ['CUSTOMER', 'OWNER', 'TRAINER', 'ADMIN']}, is_active=BOOL,
    ), errors=(400, 404), access=ADMIN + ' Protected operators require a superuser.'),
    ('ControlGymAPIView', 'POST'): Contract(
        extend(shapes.OK, status=TEXT), request=object_schema(status={**TEXT, 'enum': ['APPROVED', 'REJECTED']}), errors=(400, 404), access=ADMIN,
    ),
    ('ControlReviewAPIView', 'POST'): Contract(
        extend(shapes.OK, is_visible=BOOL), request=object_schema(is_visible=BOOL), errors=(400, 404), access=ADMIN,
    ),
}


def route_contract(view, method, path):
    if view == 'OwnerGymAPIView':
        detail = '{gym_id}' in path
        if method == 'GET':
            return Contract(OWNER_GYM_DETAILS if detail else GYM_METADATA, errors=(404,) if detail else (), access=OWNER)
        if method == 'POST' and not detail:
            return Contract(shapes.OWNER_GYM, 201, GYM_INPUT, (400,), OWNER)
        if method == 'PUT' and detail:
            return Contract(shapes.OWNER_GYM, request=GYM_INPUT, errors=(400, 404), access=OWNER)
        return Contract(array(TEXT), 400, access=OWNER)
    if view == 'OwnerGymResourceAPIView':
        detail = '{resource_id}' in path
        if method == 'POST' and not detail:
            return Contract(object_schema(id=INTEGER), 201, {'anyOf': [PLAN_INPUT, TRAINER_INPUT]}, (400, 404), OWNER)
        if method == 'DELETE' and detail:
            return Contract(None, 204, errors=(400, 404), access=OWNER)
        return Contract(array(TEXT), 400, access=OWNER)
    return OPERATIONS.get((view, method))


class MyGymSchema(AutoSchema):
    @property
    def contract(self):
        return route_contract(type(self.view).__name__, self.method, self.path)

    def get_tags(self):
        if self.path.startswith('/api/v1/'):
            return ['v1']
        return super().get_tags()

    def get_operation_id(self):
        path = re.sub(r'\{(\w+)\}', r'by_\1', self.path)
        return '_'.join([self.method.lower(), *path.strip('/').split('/')]).replace('-', '_')

    def get_request_serializer(self):
        contract = self.contract
        if contract is None:
            return super().get_request_serializer()
        if isinstance(contract.request, dict):
            if contract.multipart:
                return {'multipart/form-data': contract.request}
            return {media: contract.request for media in self.map_parsers()}
        return contract.request

    def get_response_serializers(self):
        contract = self.contract
        if contract is None:
            return super().get_response_serializers()
        responses = {contract.status: contract.response}
        responses.update({code: ERRORS[code] for code in contract.errors})
        if contract.access != PUBLIC:
            responses.update({401: ERRORS[401], 403: ERRORS[403]})
        return responses

    def get_override_parameters(self):
        contract = self.contract
        return list(contract.query) if contract else []

    def get_auth(self):
        auth = super().get_auth()
        if self.contract and self.contract.access == PUBLIC:
            return auth if {} in auth else [*auth, {}]
        if self.contract:
            return [requirement for requirement in auth if requirement]
        if type(self.view).__name__ in {'CsrfAPIView', 'MeAPIView', 'LogoutAPIView'} and {} not in auth:
            return [*auth, {}]
        return auth

    def get_operation(self, path, path_regex, path_prefix, method, registry):
        operation = super().get_operation(path, path_regex, path_prefix, method, registry)
        if operation is None:
            return None
        contract = self.contract
        view = type(self.view).__name__
        if contract:
            operation['description'] = '\n\n'.join(filter(None, (operation.get('description'), contract.access)))
            if isinstance(contract.request, dict) and contract.request.get('required'):
                operation['requestBody']['required'] = True
        if view == 'GymImageListCreateAPIView' and method == 'GET':
            operation['description'] += ' Draft gym lists are restricted to the owning account and administrators.'
        if view == 'CustomerGoalAPIView':
            operation['requestBody']['required'] = True
            operation['responses']['400'] = self._get_response_for_code(
                OpenApiResponse({'anyOf': [shapes.FIELD_ERRORS, object_schema(errors=shapes.FIELD_ERRORS)]}, 'Invalid weekly target.'), '400',
            )
            for code in ('401', '403'):
                operation['responses'][code] = self._get_response_for_code(ERRORS[int(code)], code)
        if method in {'POST', 'PUT', 'PATCH', 'DELETE'}:
            anonymous_csrf = view in {'LoginAPIView', 'RegisterAPIView'}
            operation.setdefault('parameters', []).append({
                'name': 'X-CSRFToken', 'in': 'header', 'schema': TEXT, 'required': anonymous_csrf,
                'description': 'Send with the CSRF cookie from /api/v1/auth/csrf/. Required for session-authenticated requests.',
            })
            if anonymous_csrf:
                operation['responses']['403'] = {
                    'description': 'Missing or invalid CSRF cookie/header.',
                    'content': {'text/html': {'schema': TEXT}},
                }
                operation['responses']['429'] = self._get_response_for_code(ERRORS[429], '429')
            elif view == 'LogoutAPIView':
                operation['responses']['403'] = self._get_response_for_code(ERRORS[403], '403')
        return operation


def document_django_api_routes(result, generator, request, public):
    """Include API routes served outside DRF's view introspection."""
    for path, unavailable in (('/api/health/', False), ('/api/ready/', True)):
        for method in ('get', 'head'):
            responses = {}
            for code, state, description in (
                [('200', 'ok', 'Available.')]
                + ([('503', 'unavailable', 'Database unavailable.')] if unavailable else [])
            ):
                response = {
                    'description': description,
                    'headers': {'Cache-Control': {'schema': TEXT, 'description': 'Includes no-store.'}},
                }
                if method == 'get':
                    response['content'] = {'application/json': {'schema': object_schema(status={**TEXT, 'enum': [state]})}}
                responses[code] = response
            result['paths'].setdefault(path, {})[method] = {
                'operationId': f'{method}_api_{path.strip("/").split("/")[-1]}',
                'tags': ['Health'],
                'security': [],
                'responses': responses,
            }
    for path, content in (
        ('schema', {
            'application/vnd.oai.openapi': {'schema': TEXT},
            'application/vnd.oai.openapi+json': {'schema': {'type': 'object'}},
            'application/yaml': {'schema': TEXT},
            'application/json': {'schema': {'type': 'object'}},
        }),
        ('docs', {'text/html': {'schema': TEXT}}),
        ('redoc', {'text/html': {'schema': TEXT}}),
    ):
        for method in ('get', 'head'):
            response = {'description': 'API schema or documentation.'}
            if method == 'get':
                response['content'] = content
            result['paths'].setdefault(f'/api/{path}/', {})[method] = {
                'operationId': f'{method}_api_{path}',
                'tags': ['Documentation'],
                'description': 'Requires an active Django staff session.',
                'security': [{'cookieAuth': []}],
                'responses': {
                    '200': response,
                    '302': {'description': 'Redirect to Django admin login.'},
                },
            }
    return result
