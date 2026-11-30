"""Authorization gate and error mapping for the Operations Center BFF.

Rules (VOPS-01/02 §5):

* Anonymous and pending-2FA sessions get 401 via the shared auth gate.
* The caller must hold the dedicated ``ops.view_ops`` Django permission.
  ``is_staff`` alone does NOT grant infrastructure access; superusers pass
  only because Django grants them every permission implicitly.
* Future management actions will check ``ops.manage_services`` /
  ``ops.emergency``; this read-only stage exposes none.
"""

from __future__ import annotations

import os

from django.conf import settings
from django.core.cache import cache

from pwaninet.api_bootstrap import _auth_gate
from users.api_auth import _error

OPS_VIEW_PERMISSION = 'ops.view_ops'
OPS_MANAGE_PERMISSION = 'ops.manage_services'

# Per-user fixed-window rate limit for ops reads (audit 2.2).  Generous
# for dashboard polling (5 pages x ~12 rpm) but bounded against abuse.
OPS_RATE_LIMIT = int(os.environ.get('VOPS_OPS_RATE_PER_MINUTE', '240'))
OPS_RATE_WINDOW = 60


def _setting(name, default):
    return getattr(settings, name, default)


def ops_gate(request):
    """Return a denial response, or None when the caller may read ops data."""
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    user = request.user
    if not user.has_perm(OPS_VIEW_PERMISSION):
        return _error(
            'permission_denied',
            'Operations access is required for this workspace.',
            status=403,
        )
    return _rate_limit(request)


def ops_manage_gate(request):
    """Gate for privileged service actions — view perm is NOT enough."""
    denied = ops_gate(request)
    if denied is not None:
        return denied
    if not request.user.has_perm(OPS_MANAGE_PERMISSION):
        return _error(
            'permission_denied',
            'Service management permission is required for this action.',
            status=403,
        )
    return None


def _rate_limit(request):
    """Fixed-window per-user counter in the shared cache (atomic incr)."""
    limit = _setting('VOPS_OPS_RATE_PER_MINUTE', OPS_RATE_LIMIT)
    key = f'ops:rl:{request.user.pk}'
    try:
        if cache.add(key, 1, OPS_RATE_WINDOW):
            return None
        count = cache.incr(key)
    except Exception:
        return None  # cache failure must not take the API down
    if count > limit:
        response = _error(
            'rate_limited',
            'Too many operations requests; retry shortly.',
            status=429,
        )
        response['Retry-After'] = str(OPS_RATE_WINDOW)
        return response
    return None


def ops_error(exc) -> JsonResponse:
    """Map :class:`ops.agent_client.AgentError` to a JSON response."""
    from .agent_client import AgentError
    if not isinstance(exc, AgentError):
        exc = AgentError(500, 'internal', 'Unexpected operations error.')
    response = _error(exc.code, exc.message, status=exc.status)
    if exc.retry_after:
        response['Retry-After'] = str(exc.retry_after)
    return response
