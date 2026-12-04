"""
SP-RI04-D evaluation settings.

Identical to ``pwaninet.settings.local`` except the Django cache uses the
production-shaped ``FallbackRedisCache`` (Redis at ``REDIS_URL``, locmem
fallback) instead of ``DummyCache``. Required to measure the RAG-I03
L1–L4 cache layers, which are no-ops under the dev-default DummyCache.

Isolated to this campaign; not used by any runtime path.
"""
from .local import *  # noqa: F401,F403

CACHES = {
    'default': {
        'BACKEND': 'pwaninet.cache_backends.FallbackRedisCache',
        'LOCATION': os.environ.get('REDIS_URL', 'redis://127.0.0.1:6379/1'),
        'TIMEOUT': 300,
        'KEY_PREFIX': 'pwaninet',
    },
    'fallback': {
        'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
        'LOCATION': 'pwaninet-fallback-cache',
    },
}
