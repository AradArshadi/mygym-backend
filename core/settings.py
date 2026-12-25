import sys
from pathlib import Path
from urllib.parse import urlsplit

from decouple import config, Csv
from django.core.exceptions import ImproperlyConfigured

IMGBB_API_KEY = config("IMGBB_API_KEY", default="")

BASE_DIR = Path(__file__).resolve().parent.parent

RUNNING_TESTS = any(arg == 'test' for arg in sys.argv)

IS_VERCEL = config('VERCEL', default=False, cast=bool)
VERCEL_ENV = config('VERCEL_ENV', default='')
IS_HOSTED_VERCEL = IS_VERCEL and VERCEL_ENV in {'production', 'preview'}
ENVIRONMENT = config('ENVIRONMENT', default='production' if IS_HOSTED_VERCEL else 'development')
IS_PRODUCTION = IS_HOSTED_VERCEL or ENVIRONMENT.lower() in {'production', 'prod'}

SECRET_KEY = config('SECRET_KEY', default='')
if not SECRET_KEY:
    if IS_PRODUCTION:
        raise ImproperlyConfigured('SECRET_KEY must be set when ENVIRONMENT=production.')
    SECRET_KEY = 'dev-secret-key-change-me'
elif IS_PRODUCTION and SECRET_KEY == 'dev-secret-key-change-me':
    raise ImproperlyConfigured('Production cannot use the development SECRET_KEY fallback.')

DEBUG = config('DEBUG', default=not IS_PRODUCTION, cast=bool)
deployment_hosts = []
if IS_VERCEL:
    deployment_hosts.append(config('VERCEL_URL', default=''))
    if VERCEL_ENV == 'production':
        deployment_hosts.append(config('VERCEL_PROJECT_PRODUCTION_URL', default=''))
default_hosts = ','.join(dict.fromkeys(filter(None, deployment_hosts)))
ALLOWED_HOSTS = config('ALLOWED_HOSTS', default=default_hosts or '127.0.0.1,localhost', cast=Csv())
if IS_PRODUCTION:
    if DEBUG:
        raise ImproperlyConfigured('DEBUG must be disabled in production.')
    local_only_hosts = {'127.0.0.1', 'localhost', ''}
    if not ALLOWED_HOSTS or set(ALLOWED_HOSTS).issubset(local_only_hosts) or any(
        not host or host.startswith('.') or any(char in host for char in '*/:@ ') for host in ALLOWED_HOSTS
    ):
        raise ImproperlyConfigured('Production ALLOWED_HOSTS must contain explicit deployed hostnames.')

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'rest_framework',
    'drf_spectacular',
    'drf_spectacular_sidecar',
    'apps.accounts',
    'apps.catalogue',
    'apps.training',
    'apps.gyms',
    'apps.bookings',
    'apps.reviews',
    'apps.analytics',
    'apps.dashboard',
    'apps.fitness',
    'apps.notifications',
    'apps.controlpanel',
    'apps.emails',
    'apps.systemlogs',
    'apps.api',
]

MIDDLEWARE = [
    'apps.systemlogs.qr.QRResponseProtection',
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    'apps.systemlogs.middleware.RequestLoggingMiddleware',
]

ROOT_URLCONF = 'core.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'core.wsgi.application'

DB_ENGINE = config('DB_ENGINE', default='sqlite')
DATABASE_URL = config('DATABASE_URL', default='')
USE_SQLITE_FOR_TESTS = config('USE_SQLITE_FOR_TESTS', default=True, cast=bool)
if IS_PRODUCTION and RUNNING_TESTS:
    raise ImproperlyConfigured('Tests cannot run under production settings.')
if IS_PRODUCTION and (not DATABASE_URL or urlsplit(DATABASE_URL).scheme not in {'postgres', 'postgresql'}):
    raise ImproperlyConfigured('Production requires a PostgreSQL DATABASE_URL.')

# Tests should be isolated from the developer/production database.
# By default, `python manage.py test ...` uses an in-memory SQLite database, even if
# the application itself is configured for MySQL. This prevents broken or leftover
# MySQL test schemas from causing migration errors such as
# "Table 'gyms_importbatch' already exists".
# Set USE_SQLITE_FOR_TESTS=False only against a disposable database server.
if RUNNING_TESTS and USE_SQLITE_FOR_TESTS:
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': ':memory:',
        }
    }
elif DATABASE_URL:
    import dj_database_url
    DATABASES = {'default': dj_database_url.parse(DATABASE_URL, conn_max_age=0)}
    if IS_PRODUCTION:
        # Preserve provider options such as channel binding and stronger TLS verification.
        options = DATABASES['default'].setdefault('OPTIONS', {})
        if options.get('sslmode') not in {'require', 'verify-ca', 'verify-full'}:
            options['sslmode'] = 'require'
elif DB_ENGINE == 'mysql':
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.mysql',
            'NAME': config('DB_NAME'),
            'USER': config('DB_USER'),
            'PASSWORD': config('DB_PASSWORD'),
            'HOST': config('DB_HOST', default='localhost'),
            'PORT': config('DB_PORT', default='3306'),
            'TEST': {
                'NAME': config('TEST_DB_NAME', default='test_' + config('DB_NAME')),
            },
        }
    }
else:
    db_name = config('DB_NAME', default='db.sqlite3')
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': db_name if db_name == ':memory:' else BASE_DIR / db_name,
        }
    }

AUTH_USER_MODEL = 'accounts.User'

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'Europe/Berlin'
USE_I18N = True
USE_TZ = True

STATIC_URL = '/static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'
STATICFILES_DIRS = [BASE_DIR / 'static']
WHITENOISE_USE_FINDERS = IS_VERCEL
STORAGES = {
    'default': {
        'BACKEND': 'django.core.files.storage.FileSystemStorage',
    },
    'staticfiles': {
        'BACKEND': 'whitenoise.storage.CompressedManifestStaticFilesStorage' if IS_PRODUCTION and not IS_VERCEL else 'django.contrib.staticfiles.storage.StaticFilesStorage',
    },
}
MEDIA_URL = '/media/'
MEDIA_ROOT = BASE_DIR / 'media'

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

EMAIL_BACKEND = config('EMAIL_BACKEND', default='django.core.mail.backends.console.EmailBackend')
EMAIL_HOST = config('EMAIL_HOST', default='')
EMAIL_PORT = config('EMAIL_PORT', default=587, cast=int)
EMAIL_USE_TLS = config('EMAIL_USE_TLS', default=True, cast=bool)
EMAIL_USE_SSL = config('EMAIL_USE_SSL', default=False, cast=bool)
EMAIL_HOST_USER = config('EMAIL_HOST_USER', default='')
EMAIL_HOST_PASSWORD = config('EMAIL_HOST_PASSWORD', default='')
EMAIL_TIMEOUT = config('EMAIL_TIMEOUT', default=20, cast=int)
DEFAULT_FROM_EMAIL = config('DEFAULT_FROM_EMAIL', default='myGym <noreply@mygym.local>')
SERVER_EMAIL = config('SERVER_EMAIL', default=DEFAULT_FROM_EMAIL)
SUPPORT_EMAIL = config('SUPPORT_EMAIL', default=DEFAULT_FROM_EMAIL)
SITE_URL = config('SITE_URL', default='http://127.0.0.1:8000')
DEMO_TOOLS_ENABLED = config('DEMO_TOOLS_ENABLED', default=not IS_PRODUCTION, cast=bool)
MAX_GYM_IMAGE_UPLOAD_MB = config('MAX_GYM_IMAGE_UPLOAD_MB', default=5, cast=int)
ALLOWED_GYM_IMAGE_EXTENSIONS = [ext.lower().strip() for ext in config('ALLOWED_GYM_IMAGE_EXTENSIONS', default='jpg,jpeg,png,webp', cast=Csv()) if ext.strip()]

if RUNNING_TESTS:
    EMAIL_BACKEND = 'django.core.mail.backends.locmem.EmailBackend'
    PASSWORD_HASHERS = ['django.contrib.auth.hashers.MD5PasswordHasher']


# REST API / OpenAPI documentation
REST_FRAMEWORK = {
    'NUM_PROXIES': 0,
    'DEFAULT_SCHEMA_CLASS': 'apps.api.openapi.MyGymSchema',
    'DEFAULT_AUTHENTICATION_CLASSES': [
        'rest_framework.authentication.BasicAuthentication',
        'rest_framework.authentication.SessionAuthentication',
    ],
    'DEFAULT_PERMISSION_CLASSES': [
        'rest_framework.permissions.IsAuthenticated',
    ],
    'DEFAULT_THROTTLE_RATES': {
        'login': config(
            'API_LOGIN_THROTTLE_RATE',
            default='5/min',
        ),
    },
}

SPECTACULAR_SETTINGS = {
    'TITLE': 'myGym API',
    'DESCRIPTION': (
        'Internal and future-facing API layer for myGym. '
        'Dangerous demo/control endpoints require staff/admin access and DEMO_TOOLS_ENABLED=True. '
        'Use Swagger for testing, demo seeding, owner analytics inspection, fitness debugging, and email diagnostics.'
    ),
    'VERSION': '0.9.3.0',
    'POSTPROCESSING_HOOKS': [
        'drf_spectacular.hooks.postprocess_schema_enums',
        'apps.api.openapi.document_django_api_routes',
    ],
    'SERVE_INCLUDE_SCHEMA': False,
    'SWAGGER_UI_DIST': 'SIDECAR',
    'SWAGGER_UI_FAVICON_HREF': 'SIDECAR',
    'REDOC_DIST': 'SIDECAR',
    'SWAGGER_UI_SETTINGS': {
        'deepLinking': True,
        'persistAuthorization': True,
        'displayOperationId': False,
        'filter': True,
        'defaultModelsExpandDepth': 1,
        'defaultModelExpandDepth': 2,
        'docExpansion': 'none',
        'tagsSorter': 'alpha',
        'operationsSorter': 'alpha',
    },
    'TAGS': [
        {'name': 'Demo Tools', 'description': 'Admin-only testing/demo operations. Must be disabled for real production.'},
        {'name': 'Owner Analytics', 'description': 'Owner portfolio and per-gym analytics backed by bookings, subscriptions, and QR check-ins.'},
        {'name': 'Gyms', 'description': 'Gym exploration and detail APIs.'},
        {'name': 'Favorites', 'description': 'Customer favorite gym actions.'},
        {'name': 'Fitness', 'description': 'Workout logs, activity map, and customer fitness home data.'},
        {'name': 'Security', 'description': 'Sanitized deployment and safety diagnostics.'},
        {'name': 'Email Diagnostics', 'description': 'Sanitized email config and SMTP/API probe actions.'},
    ],
}

LOGIN_REDIRECT_URL = 'fitness_home'
LOGOUT_REDIRECT_URL = 'gym_list'

# Production security switches. Defaults remain local-dev friendly unless ENVIRONMENT=production.
USE_X_FORWARDED_HOST = config('USE_X_FORWARDED_HOST', default=IS_PRODUCTION, cast=bool)
SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https') if config('SECURE_PROXY_SSL_HEADER_ENABLED', default=IS_PRODUCTION, cast=bool) else None
SECURE_SSL_REDIRECT = config('SECURE_SSL_REDIRECT', default=IS_PRODUCTION, cast=bool)
SESSION_COOKIE_SECURE = config('SESSION_COOKIE_SECURE', default=IS_PRODUCTION, cast=bool)
CSRF_COOKIE_SECURE = config('CSRF_COOKIE_SECURE', default=IS_PRODUCTION, cast=bool)
SECURE_HSTS_SECONDS = config('SECURE_HSTS_SECONDS', default=31536000 if IS_PRODUCTION else 0, cast=int)
SECURE_HSTS_INCLUDE_SUBDOMAINS = config('SECURE_HSTS_INCLUDE_SUBDOMAINS', default=IS_PRODUCTION, cast=bool)
SECURE_HSTS_PRELOAD = config('SECURE_HSTS_PRELOAD', default=IS_PRODUCTION, cast=bool)
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = 'DENY'
CSRF_TRUSTED_ORIGINS = [origin for origin in config('CSRF_TRUSTED_ORIGINS', default='', cast=Csv()) if origin]
if IS_PRODUCTION:
    if not (SECURE_SSL_REDIRECT and SESSION_COOKIE_SECURE and CSRF_COOKIE_SECURE):
        raise ImproperlyConfigured('Production requires HTTPS redirect and secure session/CSRF cookies.')
    for origin in CSRF_TRUSTED_ORIGINS:
        value = urlsplit(origin)
        if (value.scheme != 'https' or not value.hostname or '*' in origin or value.username
                or value.password or value.path or value.query or value.fragment):
            raise ImproperlyConfigured('Production CSRF_TRUSTED_ORIGINS must contain exact HTTPS origins.')


# Logging / observability
LOG_DIR = BASE_DIR / 'logs'
if not IS_VERCEL:
    LOG_DIR.mkdir(exist_ok=True)
LOG_LEVEL = config('LOG_LEVEL', default='INFO')
LOG_ALL_REQUESTS = config('LOG_ALL_REQUESTS', default=False, cast=bool)

LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'filters': {
        'redact_qr': {'()': 'apps.systemlogs.qr.RedactQRLogFilter'},
    },
    'formatters': {
        'verbose': {
            'format': '[{asctime}] {levelname} {name} {module}:{lineno} - {message}',
            'style': '{',
        },
        'simple': {
            'format': '{levelname} {name}: {message}',
            'style': '{',
        },
    },
    'handlers': {
        'console': {
            'class': 'logging.StreamHandler',
            'formatter': 'simple',
            'filters': ['redact_qr'],
        },
        'app_file': {
            'class': 'logging.handlers.RotatingFileHandler',
            'filename': LOG_DIR / 'mygym.log',
            'maxBytes': 1024 * 1024 * 5,
            'backupCount': 5,
            'formatter': 'verbose',
            'filters': ['redact_qr'],
        },
        'email_file': {
            'class': 'logging.handlers.RotatingFileHandler',
            'filename': LOG_DIR / 'emails.log',
            'maxBytes': 1024 * 1024 * 5,
            'backupCount': 5,
            'formatter': 'verbose',
            'filters': ['redact_qr'],
        },
    },
    'loggers': {
        'django.server': {
            'handlers': ['console'] if IS_VERCEL else ['console', 'app_file'],
            'level': LOG_LEVEL,
            'propagate': False,
        },
        'django': {
            'handlers': ['console'] if IS_VERCEL else ['console', 'app_file'],
            'level': LOG_LEVEL,
            'propagate': True,
        },
        'mygym.events': {
            'handlers': ['console'] if IS_VERCEL else ['console', 'app_file'],
            'level': LOG_LEVEL,
            'propagate': False,
        },
        'mygym.requests': {
            'handlers': ['console'] if IS_VERCEL else ['console', 'app_file'],
            'level': LOG_LEVEL,
            'propagate': False,
        },
        'mygym.emails': {
            'handlers': ['console'] if IS_VERCEL else ['console', 'email_file'],
            'level': LOG_LEVEL,
            'propagate': False,
        },
    },
}
if IS_VERCEL:
    del LOGGING['handlers']['app_file']
    del LOGGING['handlers']['email_file']

# Local T1 pilot. Enable only in an explicitly configured non-production environment.
T1_CATALOGUE_ENABLED = not IS_PRODUCTION and config('T1_CATALOGUE_ENABLED', default=False, cast=bool)
T2_TRAINING_PLANS_ENABLED = T1_CATALOGUE_ENABLED and config('T2_TRAINING_PLANS_ENABLED', default=False, cast=bool)
T3_ACTIVITY_ENABLED = T2_TRAINING_PLANS_ENABLED and config('T3_ACTIVITY_ENABLED', default=False, cast=bool)
T3_LEGACY_DUAL_WRITE_ENABLED = T3_ACTIVITY_ENABLED and config('T3_LEGACY_DUAL_WRITE_ENABLED', default=False, cast=bool)

T4_STATISTICS_ENABLED = T3_ACTIVITY_ENABLED and config('T4_STATISTICS_ENABLED', default=False, cast=bool)
T4_SCHEDULING_ENABLED = T3_ACTIVITY_ENABLED and config('T4_SCHEDULING_ENABLED', default=False, cast=bool)
T4_PREFERENCES_ENABLED = T2_TRAINING_PLANS_ENABLED and config('T4_PREFERENCES_ENABLED', default=False, cast=bool)
