"""Read-only Operations Center BFF — ``/api/v1/ops/*``.

Every endpoint: session auth (shared gate, pending-2FA aware) →
``ops.view_ops`` permission → per-user rate limit → allowlisted agent
call.  Query parameters are strictly validated before forwarding; the
agent token never leaves the server.
"""

from __future__ import annotations

import re

from django.http import JsonResponse
from django.urls import path
from django.views.decorators.http import require_GET

from users.api_auth import _error

from .agent_client import (AGENT_ENDPOINTS, SERVICE_ID_RE, WINDOWS,
                           AgentError, agent_get)
from .permissions import ops_error, ops_gate

_SERVICE_ID_RE = re.compile(SERVICE_ID_RE)


def _ok(data) -> JsonResponse:
    response = JsonResponse(data)
    response['Cache-Control'] = 'private, no-store'
    response['Vary'] = 'Cookie'
    return response


def _param(request, name, allowed: frozenset, default: str) -> str | JsonResponse:
    value = request.GET.get(name, default)
    if value not in allowed:
        return _error('invalid_params',
                      f'Invalid {name}; expected one of {sorted(allowed)}.',
                      status=400)
    return value


def _service_id(raw: str) -> str | JsonResponse:
    if not _SERVICE_ID_RE.match(raw):
        return _error('invalid_params', 'Invalid service identifier.',
                      status=400)
    return raw


def _dispatch(request, route, service_id=None):
    denied = ops_gate(request)
    if denied is not None:
        return denied
    params = {}
    _, allowed_params, _ = AGENT_ENDPOINTS[route]
    for name in allowed_params:
        allowed = WINDOWS.get(route)
        if allowed is not None:
            value = _param(request, name, allowed, '1h')
            if isinstance(value, JsonResponse):
                return value
            params[name] = value
    try:
        body = agent_get(route, service_id=service_id, params=params)
    except AgentError as exc:
        return ops_error(exc)
    except Exception:
        return ops_error(None)
    return _ok(body)


# ------------------------------------------------------------------ views

@require_GET
def overview(request):
    return _dispatch(request, 'overview')


@require_GET
def services(request):
    return _dispatch(request, 'services')


@require_GET
def service_detail(request, service_id):
    sid = _service_id(service_id)
    if isinstance(sid, JsonResponse):
        return sid
    return _dispatch(request, 'service_detail', service_id=sid)


@require_GET
def service_history(request, service_id):
    sid = _service_id(service_id)
    if isinstance(sid, JsonResponse):
        return sid
    return _dispatch(request, 'service_history', service_id=sid)


@require_GET
def host_info(request):
    return _dispatch(request, 'host_info')


@require_GET
def host_metrics(request):
    return _dispatch(request, 'host_metrics')


@require_GET
def celery_overview(request):
    return _dispatch(request, 'celery_overview')


@require_GET
def celery_series(request):
    return _dispatch(request, 'celery_series')


@require_GET
def capabilities(request):
    return _dispatch(request, 'capabilities')


urlpatterns = [
    path('overview/', overview, name='ops_overview'),
    path('services/', services, name='ops_services'),
    path('services/<str:service_id>/', service_detail, name='ops_service_detail'),
    path('services/<str:service_id>/history/', service_history,
         name='ops_service_history'),
    path('host/info/', host_info, name='ops_host_info'),
    path('host/metrics/', host_metrics, name='ops_host_metrics'),
    path('celery/overview/', celery_overview, name='ops_celery_overview'),
    path('celery/series/', celery_series, name='ops_celery_series'),
    path('capabilities/', capabilities, name='ops_capabilities'),
]
