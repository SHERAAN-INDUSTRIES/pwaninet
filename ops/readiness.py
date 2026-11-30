"""Public JSON readiness endpoint — ``/api/health/ready/``.

Distinguishes liveness (``/api/health/``) from *application readiness*:
this probe verifies the dependencies the app cannot serve requests
without — the database and Redis.  It returns minimal public information
(check names + ok/fail only); detailed diagnostics stay behind the
``ops.*`` permissions.

Intended for the vops-agent readiness probe and load balancers.  It is
unauthenticated by design but reveals nothing beyond dependency health.
"""

from __future__ import annotations

import time

from django.db import connection
from django.http import JsonResponse
from django.views.decorators.http import require_GET


def _check_database() -> bool:
    try:
        with connection.cursor() as cursor:
            cursor.execute('SELECT 1')
            cursor.fetchone()
        return True
    except Exception:
        return False


def _check_redis() -> bool:
    try:
        from pwaninet.redis_client import check_redis_health, get_redis_client
        return bool(check_redis_health(get_redis_client()))
    except Exception:
        return False


@require_GET
def ready(request):
    checks = {
        'database': _check_database(),
        'redis': _check_redis(),
    }
    status = 'ready' if all(checks.values()) else 'not_ready'
    response = JsonResponse({
        'status': status,
        'checks': {name: ('ok' if ok else 'fail')
                   for name, ok in checks.items()},
        'checked_at': time.time(),
    })
    response.status_code = 200 if status == 'ready' else 503
    response['Cache-Control'] = 'no-store'
    return response
