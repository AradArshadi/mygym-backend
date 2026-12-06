"""Wire shapes for the v1 JSON dictionaries returned by APIViews."""

TEXT = {'type': 'string'}
INTEGER = {'type': 'integer', 'format': 'int64'}
NUMBER = {'type': 'number'}
BOOL = {'type': 'boolean'}
DATE = {'type': 'string', 'format': 'date'}
DATETIME = {'type': 'string', 'format': 'date-time'}
MONEY = {'type': 'string', 'pattern': r'^-?\d+\.\d{2}$'}


def array(item):
    return {'type': 'array', 'items': item}


def nullable(shape):
    return {**shape, 'nullable': True}


def object_schema(*, optional=(), **properties):
    required = [name for name in properties if name not in optional]
    return {
        'type': 'object', 'properties': properties,
        **({'required': required} if required else {}),
    }


def fields(shape, names):
    return dict.fromkeys(names.split(), shape)


def extend(shape, **properties):
    return object_schema(**{**shape['properties'], **properties})


def results(item):
    return object_schema(results=array(item))


def page(item):
    return extend(results(item), count=INTEGER, page=INTEGER, num_pages=INTEGER)


OK = object_schema(ok=BOOL)
CHANGED = extend(OK, changed=BOOL)
DETAIL = object_schema(detail=TEXT)
FIELD_ERRORS = {'type': 'object', 'additionalProperties': array(TEXT)}
FORM_ERRORS = extend(DETAIL, errors=FIELD_ERRORS)

ID_NAME = object_schema(id=INTEGER, name=TEXT)
FACILITY = extend(ID_NAME, icon=TEXT)
PHOTO = object_schema(id=INTEGER, url=TEXT, is_cover=BOOL, alt_text=TEXT)
REMOTE_PHOTO = extend(PHOTO, source=TEXT, width=nullable(INTEGER), height=nullable(INTEGER), size=nullable(INTEGER))
PRICE_PLAN = object_schema(id=INTEGER, title=TEXT, price=MONEY)
MEMBERSHIP_PLAN = extend(PRICE_PLAN, duration_days=INTEGER)
PLAN = extend(MEMBERSHIP_PLAN, description=TEXT, is_trial=BOOL)
CUSTOMER_GYM = extend(ID_NAME, slug=TEXT, city=TEXT, address=TEXT, starting_price=MONEY, cover_image=TEXT)
PUBLIC_CARD = extend(
    CUSTOMER_GYM, description=TEXT, rating=NUMBER, review_count=INTEGER, favorite_count=INTEGER,
    is_favorite=BOOL, latitude=nullable(TEXT), longitude=nullable(TEXT),
)
GYM_SUMMARY = extend(PUBLIC_CARD, status=TEXT, status_label=TEXT, facilities=array(FACILITY), detail_url=TEXT)
GYM_DETAILS = dict(email=TEXT, phone=TEXT, website=TEXT, facilities=array(FACILITY), plans=array(PLAN), images=array(PHOTO))
HOUR = object_schema(
    **fields(INTEGER, 'hour count previous_count delta current_height previous_height'),
    **fields(TEXT, 'label short_label trend'), is_peak=BOOL, show_label=BOOL,
)

CUSTOMER_BOOKING = object_schema(
    id=INTEGER, gym=CUSTOMER_GYM, plan=nullable(PRICE_PLAN), status=TEXT,
    booking_datetime=DATETIME, created_at=DATETIME,
)
ACCESS = dict(id=INTEGER, gym=CUSTOMER_GYM, status=TEXT, qr_url=TEXT, qr_data_uri=TEXT)
SESSION = object_schema(**ACCESS, start_time=DATETIME, end_time=nullable(DATETIME), plan=nullable(TEXT))
SUBSCRIPTION = object_schema(
    **ACCESS, start_date=DATE, end_date=DATE, days_remaining=INTEGER, plan=nullable(MEMBERSHIP_PLAN),
)
VISIT = object_schema(
    id=INTEGER, gym=CUSTOMER_GYM, status=TEXT, entry_method=TEXT, checked_in_at=DATETIME,
    checked_out_at=nullable(DATETIME), duration_minutes=INTEGER, session_id=nullable(INTEGER),
    subscription_id=nullable(INTEGER), access_label=TEXT,
)
FAVORITE = object_schema(id=INTEGER, gym=CUSTOMER_GYM)
REVIEW = object_schema(id=INTEGER, rating=INTEGER, comment=TEXT, created_at=DATETIME)
PUBLIC_USER = object_schema(id=INTEGER, username=TEXT, email=TEXT, name=TEXT, role=TEXT)
SESSION_USER = extend(
    PUBLIC_USER, first_name=TEXT, last_name=TEXT, is_staff=BOOL, is_superuser=BOOL,
    phone=TEXT, member_since=nullable(DATE),
)
PERSON = extend(PUBLIC_USER, is_staff=BOOL, is_superuser=BOOL, is_active=BOOL)
OWNER_GYM = extend(
    ID_NAME, owner=PERSON, starting_price=MONEY, facilities=array(INTEGER),
    **fields(TEXT, 'slug description city address email phone website latitude longitude status'),
)
OWNER_BOOKING = object_schema(
    id=INTEGER, customer=PERSON, gym=ID_NAME, status=TEXT,
    plan=nullable(TEXT), booking_datetime=DATETIME, customer_note=TEXT,
)
OWNER_ARRIVAL = object_schema(id=INTEGER, customer=PERSON, gym=TEXT, checked_in_at=DATETIME)
LOG = object_schema(id=INTEGER, created_at=DATETIME, **fields(TEXT, 'level category event message'))
ACTIVITY = object_schema(
    **fields(INTEGER, 'days range_workouts range_active_days total_weeks'),
    today=DATE, requested_start=DATE, month_labels=array(object_schema(label=TEXT, column=INTEGER)),
    cells=array(object_schema(
        date=DATE, weekday=TEXT, **fields(INTEGER, 'count intensity'), **fields(BOOL, 'is_today is_in_range is_muted'),
    )),
)
