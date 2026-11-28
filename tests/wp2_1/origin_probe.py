"""Print origin-related settings as JSON for subprocess-based settings tests.

Usage: DJANGO_SETTINGS_MODULE=<module> python -m tests.wp2_1.origin_probe
Never connects to any service; settings import only.
"""
import json

import django

django.setup()

from django.conf import settings

print(json.dumps({
    'DEBUG': settings.DEBUG,
    'CSRF_TRUSTED_ORIGINS': sorted(settings.CSRF_TRUSTED_ORIGINS),
    'CORS_ALLOWED_ORIGINS': sorted(settings.CORS_ALLOWED_ORIGINS),
    'CORS_ALLOWED_ORIGIN_REGEXES': list(settings.CORS_ALLOWED_ORIGIN_REGEXES),
    'CORS_ALLOW_ALL_ORIGINS': getattr(settings, 'CORS_ALLOW_ALL_ORIGINS', False),
    'CORS_ALLOW_CREDENTIALS': getattr(settings, 'CORS_ALLOW_CREDENTIALS', False),
    'WS_ALLOWED_ORIGINS': list(getattr(settings, 'WS_ALLOWED_ORIGINS', []) or []),
    'SESSION_COOKIE_SAMESITE': getattr(settings, 'SESSION_COOKIE_SAMESITE', None),
    'CSRF_COOKIE_SAMESITE': getattr(settings, 'CSRF_COOKIE_SAMESITE', None),
    'SESSION_COOKIE_SECURE': getattr(settings, 'SESSION_COOKIE_SECURE', None),
    'CSRF_COOKIE_SECURE': getattr(settings, 'CSRF_COOKIE_SECURE', None),
}))
