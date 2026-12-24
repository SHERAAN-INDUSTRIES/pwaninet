"""Isolated HTTPS-facing React dev adapter; never used by legacy port 8000."""
from .local import *  # noqa: F403
from django.core.exceptions import ImproperlyConfigured

# Fail closed if an operator points this development adapter off the workstation.
if DATABASES['default']['HOST'] not in ('127.0.0.1', 'localhost', '::1'):
    raise ImproperlyConfigured('hosted_dev requires a loopback development database')
if DATABASES['default']['NAME'] != 'pwaninet_db':
    raise ImproperlyConfigured('hosted_dev requires the inspected pwaninet_db development database')
if SECRET_KEY == 'django-insecure-change-this-in-production':
    raise ImproperlyConfigured('Configure the existing development SECRET_KEY first')

MIDDLEWARE = [
    middleware for middleware in MIDDLEWARE
    if middleware != 'pwaninet.middleware.csrf_exempt.CSRFExemptMiddleware'
]
DEBUG = False
ALLOWED_HOSTS = ['app-dev.pwaninet.app']
CSRF_TRUSTED_ORIGINS = ['https://app-dev.pwaninet.app']
# The hosted React app owns the Workspace sync/consent pages; the Django
# adapter redirects the validated /o/authorize/ consent request to it.
VASTO_REACT_APP_URL = 'https://app-dev.pwaninet.app'
# This adapter is served at the app-dev origin, so its OIDC issuer must be
# that origin for discovery/ID-token iss to stay consistent.
OAUTH2_PROVIDER = {
    **OAUTH2_PROVIDER,
    'OIDC_ISS_ENDPOINT': 'https://app-dev.pwaninet.app/o',
}
CORS_ALLOW_ALL_ORIGINS = False
CORS_ALLOWED_ORIGINS = []
CORS_ALLOW_CREDENTIALS = False
SESSION_COOKIE_NAME = '__Host-vasto_app_dev_sessionid'
CSRF_COOKIE_NAME = '__Host-vasto_app_dev_csrftoken'
SESSION_COOKIE_DOMAIN = None
CSRF_COOKIE_DOMAIN = None
SESSION_COOKIE_PATH = '/'
CSRF_COOKIE_PATH = '/'
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = 'Lax'
CSRF_COOKIE_SAMESITE = 'Lax'
SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
USE_X_FORWARDED_HOST = False
USE_X_FORWARDED_PORT = False
SECURE_SSL_REDIRECT = True
# The ops readiness probe is a minimal public JSON endpoint; exempting only
# this path lets the loopback agent verify DB/Redis without an HTTPS hop.
SECURE_REDIRECT_EXEMPT = [r'^api/health/ready/$']
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = 'same-origin'
# Do not send includeSubDomains or preload policy to sibling hosts.
SECURE_HSTS_SECONDS = 0
MIDDLEWARE = [item for item in MIDDLEWARE if item != 'pwaninet.middleware.csrf_exempt.CSRFExemptMiddleware']
# One worker only: atomic local counters are real, unlike local DummyCache.
# Nginx also applies persistent-in-process edge rate limits to unsafe auth calls.
CACHES = {'default': {
    'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
    'LOCATION': 'vasto-hosted-dev',
    'KEY_PREFIX': 'hosted-dev',
}}
# No production object storage, email delivery or remote async services.
# Protected Home media may READ the exact storage used by existing dev Django.
# Default uploads remain isolated; the API exposes no bucket/key or write operation.
_home_media_reader = STORAGES.get('default', {'BACKEND': 'django.core.files.storage.FileSystemStorage'}).copy()
if _home_media_reader['BACKEND'] == 'django.core.files.storage.FileSystemStorage':
    # Resolve the legacy media directory before the isolated upload root changes.
    _home_media_reader['OPTIONS'] = {
        'location': MEDIA_ROOT,
        **_home_media_reader.get('OPTIONS', {}),
    }
USE_S3 = False
STORAGES = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
}
# Authorized Home-media reads may come from EITHER the configured development
# object storage (files uploaded while USE_S3 was enabled) OR the legacy local
# media directory. The hybrid reader tries each backend in order.
STORAGES['home_media_s3'] = _home_media_reader
STORAGES['home_media_disk'] = {
    'BACKEND': 'django.core.files.storage.FileSystemStorage',
    'OPTIONS': {'location': str(BASE_DIR / '.cache' / 'hosted-dev' / 'media')},
}
STORAGES['home_media_read'] = {'BACKEND': 'pwaninet.hybrid_storage.FallbackMediaStorage'}
HOME_MEDIA_READ_STORAGE = 'home_media_read'
HOME_MEDIA_FALLBACK_STORAGES = ('home_media_s3', 'home_media_disk')
# Public showcase storage: the R2 bucket/CDN without the dev prefix, so
# hero images uploaded through the admin are served by the CDN. The
# fallback reader above remains the source for legacy Home media.
if _home_media_reader.get('BACKEND', '').endswith('S3Boto3Storage'):
    _hero_showcase_s3 = _home_media_reader.copy()
    _hero_showcase_s3['OPTIONS'] = {
        **_home_media_reader.get('OPTIONS', {}),
        'location': 'media',
    }
    STORAGES['hero_showcase'] = _hero_showcase_s3

# VMS-04E-FINAL — restricted (private-first) media exists ONLY in the
# private bucket. Authorized Home-media reads resolve it as a last
# fallback so no public copy is ever required. Object names still come
# from the already-authorized post, so this exposes nothing new.
# PRIVATE_MEDIA_BUCKET / PRIVATE_MEDIA_LOCATION come from base.py so every
# settings module resolves the same bucket names (VSTORE-01).
if PRIVATE_MEDIA_BUCKET and AWS_S3_ENDPOINT_URL:
    STORAGES['home_media_private'] = {
        'BACKEND': 'storages.backends.s3boto3.S3Boto3Storage',
        'OPTIONS': {
            'bucket_name':       PRIVATE_MEDIA_BUCKET,
            'endpoint_url':      AWS_S3_ENDPOINT_URL,
            'region_name':       AWS_S3_REGION_NAME,
            'access_key':        AWS_ACCESS_KEY_ID,
            'secret_key':        AWS_SECRET_ACCESS_KEY,
            'location':          PRIVATE_MEDIA_LOCATION or 'media',
            'default_acl':       None,
            'file_overwrite':    False,
            'custom_domain':     None,
            'object_parameters': {'CacheControl': 'private, no-store'},
            'signature_version': 's3v4',
            'addressing_style':  'path',
            'client_config':     AWS_S3_CLIENT_CONFIG,
        },
    }
    HOME_MEDIA_FALLBACK_STORAGES = (
        'home_media_s3', 'home_media_disk', 'home_media_private',
    )
MEDIA_ROOT = BASE_DIR / '.cache' / 'hosted-dev' / 'media'
PWANIMATE_PRIVATE_MEDIA_ROOT = str(BASE_DIR / '.cache' / 'hosted-dev' / 'private_media')
PWANIMATE_PRIVATE_MEDIA_BUCKET = ''
EMAIL_BACKEND = 'django.core.mail.backends.locmem.EmailBackend'
CHANNEL_LAYERS = {'default': {'BACKEND': 'channels.layers.InMemoryChannelLayer'}}
# VPS-02: hosted_dev intentionally shares the local Celery worker pool
# (redis db 0, local settings). Celery resolves its broker from the
# CELERY_BROKER_URL environment variable loaded by .env, which takes
# precedence over this setting — so tasks published by the :8010 adapter
# are consumed by the shared local workers. This is required for correct
# media placement: post media is served by nginx from the shared
# pwaninet/media directory, not the isolated hosted-dev media root, so
# finalize/transcode tasks must run under local settings. A dedicated
# hosted_dev worker must NOT be run against db 0 (it would write media
# into the unserved hosted-dev root) nor db 1 (env override makes the
# broker db 0 regardless).
CELERY_BROKER_URL = os.environ.get('CELERY_BROKER_URL', 'redis://127.0.0.1:6379/0')
CELERY_RESULT_BACKEND = os.environ.get(
    'CELERY_RESULT_BACKEND', 'redis://127.0.0.1:6379/0')
WHITENOISE_AUTOREFRESH = False
WHITENOISE_USE_FINDERS = False
WS_ALLOWED_ORIGINS = ['https://app-dev.pwaninet.app']
