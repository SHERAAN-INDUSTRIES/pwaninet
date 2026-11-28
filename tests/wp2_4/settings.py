"""Standalone WP2.4 settings; never imports local/base or loads .env.

Includes the real CSRF middleware so cookie-authenticated mutation tests
exercise production-equivalent protection. Database and cache are isolated:
PostgreSQL comes from the disposable manifest and the cache is in-process
(locmem), so no shared Redis is touched.
"""
import ast
import json
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[2]
manifest = json.loads(Path(os.environ['WP2_4_MANIFEST']).read_text())
if (manifest.get('host') != '127.0.0.1' or manifest.get('database') != 'wp2_4'
        or manifest.get('user') != 'wp2_4' or not 1024 < int(manifest['port']) < 65536
        or not manifest.get('container', '').startswith('wp2-4-')):
    raise RuntimeError('Refusing non-disposable database manifest')
SECRET_KEY = 'isolated-wp2-4-test-only'
DEBUG = False
ALLOWED_HOSTS = ['testserver', 'localhost']
# Reuse the declared app list without executing base.py or reading credentials.
tree = ast.parse((BASE_DIR / 'pwaninet/settings/base.py').read_text())
INSTALLED_APPS = ast.literal_eval(next(n.value for n in tree.body if isinstance(n, ast.Assign)
    and any(isinstance(t, ast.Name) and t.id == 'INSTALLED_APPS' for t in n.targets)))
# Password validation must match production; without this the isolated
# settings silently fall back to Django's empty validator list.
AUTH_PASSWORD_VALIDATORS = ast.literal_eval(next(n.value for n in tree.body if isinstance(n, ast.Assign)
    and any(isinstance(t, ast.Name) and t.id == 'AUTH_PASSWORD_VALIDATORS' for t in n.targets)))
DATABASES = {'default': {'ENGINE': 'django.db.backends.postgresql',
    'NAME': 'wp2_4', 'USER': 'wp2_4', 'PASSWORD': manifest['password'],
    'HOST': '127.0.0.1', 'PORT': manifest['port'], 'CONN_MAX_AGE': 60,
    'OPTIONS': {'connect_timeout': 5}, 'TEST': {'NAME': 'test_wp2_4'}}}
AUTH_USER_MODEL = 'users.User'
AUTHENTICATION_BACKENDS = [
    'users.backends.CaseInsensitiveAuthBackend',
    'django.contrib.auth.backends.ModelBackend',
]
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'
USE_TZ = True
TIME_ZONE = 'UTC'
ROOT_URLCONF = 'pwaninet.urls'
MIDDLEWARE = [
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
]
TEMPLATES = [{'BACKEND': 'django.template.backends.django.DjangoTemplates',
    'APP_DIRS': True, 'DIRS': [BASE_DIR / 'templates'], 'OPTIONS': {'context_processors': [
 'django.template.context_processors.request', 'django.contrib.auth.context_processors.auth',
 'django.contrib.messages.context_processors.messages',
 'notifications.context_processors.notification_count',
 'uploads.context_processors.upload_flags',
 'pwaninet.context_processors.release_metadata',
 'pwaninet.context_processors.session_identity',
 'groups.context_processors.groups_nav_context',
 'messaging.context_processors.messaging_nav_context',
 'workspace.context_processors.workspace_notification',
 'calling.context_processors.calling_configuration']}}]
MEDIA_ROOT = manifest['scratch'] + '/media'
STATIC_ROOT = manifest['scratch'] + '/static'
STATIC_URL = '/static/'
STORAGES = {'default': {'BACKEND': 'django.core.files.storage.InMemoryStorage'},
            'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'}}
CACHES = {'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}}
CHANNEL_LAYERS = {'default': {'BACKEND': 'channels.layers.InMemoryChannelLayer'}}
EMAIL_BACKEND = 'django.core.mail.backends.locmem.EmailBackend'
PASSWORD_HASHERS = ['django.contrib.auth.hashers.PBKDF2PasswordHasher']
# Mirror the real DRF configuration (schema class, pagination, versioning,
# throttles) — required for faithful OpenAPI generation and contract tests.
REST_FRAMEWORK = ast.literal_eval(next(n.value for n in tree.body if isinstance(n, ast.Assign)
    and any(isinstance(t, ast.Name) and t.id == 'REST_FRAMEWORK' for t in n.targets)))
CELERY_BROKER_URL = 'memory://'
CELERY_RESULT_BACKEND = 'cache+memory://'
CELERY_TASK_ALWAYS_EAGER = False
PWANIMATE_DEFAULT_LLM_PROVIDER = 'mock'
PWANIMATE_EMBEDDING_PROVIDER = 'mock'
PWANIMATE_LLM_FALLBACK_CHAIN = [{'provider': 'mock', 'model': 'mock-llm-v1'}]
CALLING_ENABLED = False
LIVEKIT_URL = ''
LIVEKIT_API_KEY = ''
LIVEKIT_API_SECRET = ''
GOOGLE_LOGIN_ENABLED = False
GOOGLE_WEB_CLIENT_ID = ''
GOOGLE_ALLOWED_HD = ''
GOOGLE_JWKS_URL = 'https://www.googleapis.com/oauth2/v3/certs'
GOOGLE_JWKS_CACHE_TIMEOUT = 3600
GOOGLE_COMPLETE_RATELIMIT_ATTEMPTS = 20
GOOGLE_COMPLETE_RATELIMIT_WINDOW = 300
LOGGING_CONFIG = None

# Origin policy under test: only the test origin is a trusted browser origin.
CSRF_TRUSTED_ORIGINS = ['http://testserver']
CORS_ALLOWED_ORIGINS = ['http://testserver']
CORS_ALLOWED_ORIGIN_REGEXES = []
CORS_ALLOW_CREDENTIALS = True
WS_ALLOWED_ORIGINS = ['http://testserver']
SESSION_COOKIE_SECURE = False
CSRF_COOKIE_SECURE = False
SESSION_COOKIE_SAMESITE = 'Lax'
CSRF_COOKIE_SAMESITE = 'Lax'
CSRF_FAILURE_VIEW = 'pwaninet.api_errors.csrf_failure'
