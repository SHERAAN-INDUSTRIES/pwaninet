"""Read-only Operations Center BFF — ``/api/v1/ops/*``.

Every endpoint: session auth (shared gate, pending-2FA aware) →
``ops.view_ops`` permission → per-user rate limit → allowlisted agent
call.  Query parameters are strictly validated before forwarding; the
agent token never leaves the server.
"""

from __future__ import annotations

import json
import re

from django.http import JsonResponse
from django.urls import path
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods

from users.api_auth import _error

from .agent_client import (AGENT_ENDPOINTS, SERVICE_ID_RE, WINDOWS,
                           AgentError, agent_get, agent_post)
from .models import OpsActionRecord, OpsIncidentAck
from .permissions import ops_error, ops_gate, ops_manage_gate

_SERVICE_ID_RE = re.compile(SERVICE_ID_RE)
_SOURCE_ID_RE = re.compile(r'^[a-z0-9][a-z0-9_-]{0,31}$')
_ACTION_RE = re.compile(r'^[a-z][a-z0-9_-]{0,31}$')
_RECORD_ID_RE = re.compile(r'^[a-z0-9_-]{6,64}$')
_CURSOR_RE = re.compile(r'^[A-Za-z0-9:.,+\-]{1,200}$')
_LOG_MODES = frozenset({'tail', 'since', 'before'})


def _ok(data, status: int = 200) -> JsonResponse:
    response = JsonResponse(data, status=status)
    response['Cache-Control'] = 'private, no-store'
    response['Vary'] = 'Cookie'
    return response


def _verify_csrf(request) -> JsonResponse | None:
    """Enforce Django CSRF for privileged writes under /api/v1/ops/*.

    The shared middleware exempts all of /api/ (except /api/v1/auth/), so
    unsafe ops endpoints verify the token explicitly with the same
    masked-token logic the middleware uses.
    """
    from django.middleware.csrf import CsrfViewMiddleware
    mw = CsrfViewMiddleware(lambda r: None)
    # The ops middleware already flagged this request exempt; clear the
    # flags for the duration of the check only.
    flags = {}
    for attr in ('_dont_enforce_csrf_checks', 'csrf_processing_done'):
        if hasattr(request, attr):
            flags[attr] = getattr(request, attr)
            delattr(request, attr)
    try:
        result = mw.process_view(request, None, (), {})
    finally:
        for attr, value in flags.items():
            setattr(request, attr, value)
    if result is not None:
        return _error('csrf_failed',
                      'CSRF token missing or invalid for this request.',
                      status=403)
    return None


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


# ================================================================ VOPS-02
# Service control plane, live logs, incidents and the audit trail.
#
# Every endpoint still flows session auth → ops.* permission → rate limit
# → fixed agent allowlist.  Browser input is limited to identifiers and
# numeric bounds; the agent executes only registry-declared argv.


def _bounded_int(request, name, default, lo, hi):
    raw = request.GET.get(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        return _error('invalid_params', f'Invalid {name}.', status=400)
    if not (lo <= value <= hi):
        return _error('invalid_params', f'Invalid {name}.', status=400)
    return value


def _forward(request, route, service_id=None, path=None):
    """Validated GET passthrough for the VOPS-02 read endpoints."""
    denied = ops_gate(request)
    if denied is not None:
        return denied
    try:
        body = agent_get(route, service_id=service_id, path=path)
    except AgentError as exc:
        return ops_error(exc)
    except Exception:
        return ops_error(None)
    return _ok(body)


# ---------------------------------------------------------- service actions

@require_GET
def service_actions(request, service_id):
    sid = _service_id(service_id)
    if isinstance(sid, JsonResponse):
        return sid
    body = _forward(request, 'service_actions', service_id=sid)
    if not isinstance(body, JsonResponse) or body.status_code != 200:
        return body
    # WP8: enrich with the dependency-impact picture — which services
    # declare this one as a dependency — so the UI can warn before a
    # disruptive action.  Best-effort: never fail the endpoint on it.
    try:
        payload = json.loads(body.content)
        services = agent_get('services')
        dependents = [
            s.get('service_id') or s.get('id')
            for s in services.get('services', [])
            if sid in (s.get('dependencies') or [])
        ]
        payload['dependents'] = dependents
        return _ok(payload)
    except Exception:
        return body


@require_http_methods(['POST'])
def request_action(request, service_id, action):
    """Submit a privileged service action (start/stop/restart).

    Requires ``ops.manage_services`` + a valid CSRF token.  The body may
    only carry ``request_id`` for idempotent correlation — commands,
    paths and service names are never accepted from the client.
    """
    denied = ops_manage_gate(request)
    if denied is not None:
        return denied
    csrf = _verify_csrf(request)
    if csrf is not None:
        return csrf
    sid = _service_id(service_id)
    if isinstance(sid, JsonResponse):
        return sid
    if not _ACTION_RE.match(action):
        return _error('invalid_params', 'Invalid action.', status=400)
    request_id = None
    if request.body:
        try:
            data = json.loads(request.body)
        except ValueError:
            return _error('invalid_params', 'Invalid JSON body.', status=400)
        if not isinstance(data, dict):
            return _error('invalid_params', 'Invalid JSON body.', status=400)
        extra = set(data) - {'request_id'}
        if extra:
            return _error('invalid_params',
                          'Unsupported request fields.', status=400)
        request_id = data.get('request_id')
        if request_id is not None and not isinstance(request_id, str):
            return _error('invalid_params',
                          'Invalid request_id.', status=400)
        request_id = (request_id or '')[:80] or None
    try:
        rec = agent_post('service_action',
                         path={'id': sid, 'action': action},
                         payload={'actor': f'user:{request.user.username}',
                                  'request_id': request_id})
    except AgentError as exc:
        return ops_error(exc)
    except Exception:
        return ops_error(None)
    # Durable audit row — actor-attributed, written before responding.
    OpsActionRecord.objects.create(
        action_id=str(rec.get('action_id', ''))[:64] or 'unknown',
        service_id=sid, action=action,
        actor_username=request.user.username[:150],
        agent_actor=str(rec.get('actor', ''))[:120],
        request_id=(request_id or rec.get('request_id') or '')[:80],
        status=str(rec.get('status', 'requested'))[:16],
        detail='', verification={},
    )
    return _ok(rec, status=202)


def _sync_action_record(action_id: str, rec: dict) -> None:
    """Reconcile the durable audit row with the agent's latest state."""
    try:
        row = OpsActionRecord.objects.get(action_id=action_id)
    except (OpsActionRecord.DoesNotExist, ValueError):
        return
    status = str(rec.get('status', row.status))[:16]
    changed = status != row.status
    row.status = status
    row.exit_code = rec.get('exit_code')
    row.detail = str(rec.get('detail') or rec.get('message') or '')[:4000]
    row.verification = rec.get('verification') or {}
    if status in {'succeeded', 'failed'} and row.finished_at is None:
        row.finished_at = timezone.now()
        changed = True
    if changed:
        row.save(update_fields=['status', 'exit_code', 'detail',
                                'verification', 'finished_at'])


@require_GET
def action_list(request):
    """Recent agent actions annotated with the Django audit actor."""
    denied = ops_gate(request)
    if denied is not None:
        return denied
    limit = _bounded_int(request, 'limit', 50, 1, 100)
    if isinstance(limit, JsonResponse):
        return limit
    try:
        body = agent_get('actions', params={'limit': limit})
    except AgentError as exc:
        return ops_error(exc)
    except Exception:
        return ops_error(None)
    local = {
        r.action_id: r for r in
        OpsActionRecord.objects.filter(
            action_id__in=[a.get('action_id', '')
                           for a in body.get('actions', [])])
    }
    for action in body.get('actions', []):
        row = local.get(action.get('action_id', ''))
        if row is not None:
            action['django_actor'] = row.actor_username
            action['audit_status'] = row.status
    body['audit_records'] = [
        _audit_dict(r) for r in
        OpsActionRecord.objects.all()[:50]
    ]
    return _ok(body)


@require_GET
def action_status(request, action_id):
    if not _RECORD_ID_RE.match(action_id):
        return _error('invalid_params', 'Invalid action id.', status=400)
    denied = ops_gate(request)
    if denied is not None:
        return denied
    try:
        body = agent_get('action_detail', path={'aid': action_id})
    except AgentError as exc:
        return ops_error(exc)
    except Exception:
        return ops_error(None)
    _sync_action_record(action_id, body)
    row = OpsActionRecord.objects.filter(action_id=action_id).first()
    if row is not None:
        body['django_actor'] = row.actor_username
    return _ok(body)


@require_GET
def audit_trail(request):
    """Durable Django-side audit of privileged operations (WP20)."""
    denied = ops_gate(request)
    if denied is not None:
        return denied
    limit = _bounded_int(request, 'limit', 100, 1, 500)
    if isinstance(limit, JsonResponse):
        return limit
    sid = request.GET.get('service_id')
    if sid is not None:
        checked = _service_id(sid)
        if isinstance(checked, JsonResponse):
            return checked
        sid = checked
    rows = OpsActionRecord.objects.all()
    if sid:
        rows = rows.filter(service_id=sid)
    return _ok({'generated_at': timezone.now().isoformat(),
                'entries': [_audit_dict(r) for r in rows[:limit]]})


def _audit_dict(row: OpsActionRecord) -> dict:
    return {
        'action_id': row.action_id,
        'service_id': row.service_id,
        'action': row.action,
        'actor': row.actor_username,
        'agent_actor': row.agent_actor,
        'request_id': row.request_id,
        'status': row.status,
        'exit_code': row.exit_code,
        'detail': row.detail,
        'verification': row.verification,
        'requested_at': row.requested_at.isoformat(),
        'finished_at': (row.finished_at.isoformat()
                        if row.finished_at else None),
    }


# ------------------------------------------------------------- live logs

@require_GET
def service_log_sources(request, service_id):
    sid = _service_id(service_id)
    if isinstance(sid, JsonResponse):
        return sid
    return _forward(request, 'service_logs', service_id=sid)


@require_GET
def service_log_read(request, service_id, source_id):
    """Bounded, sanitized log page — registered sources only."""
    sid = _service_id(service_id)
    if isinstance(sid, JsonResponse):
        return sid
    if not _SOURCE_ID_RE.match(source_id):
        return _error('invalid_params', 'Invalid log source.', status=400)
    denied = ops_gate(request)
    if denied is not None:
        return denied
    mode = request.GET.get('mode', 'tail')
    if mode not in _LOG_MODES:
        return _error('invalid_params', 'Invalid mode.', status=400)
    params = {'mode': mode}
    cursor = request.GET.get('cursor')
    if cursor is not None:
        if not _CURSOR_RE.match(cursor):
            return _error('invalid_params', 'Invalid cursor.', status=400)
        params['cursor'] = cursor
    for name, lo, hi in (('tail', 1, 500), ('limit', 1, 500)):
        raw = request.GET.get(name)
        if raw is not None:
            try:
                value = int(raw)
            except ValueError:
                return _error('invalid_params', f'Invalid {name}.',
                              status=400)
            if not (lo <= value <= hi):
                return _error('invalid_params', f'Invalid {name}.',
                              status=400)
            params[name] = value
    since = request.GET.get('since')
    if since is not None:
        try:
            value = float(since)
        except ValueError:
            return _error('invalid_params', 'Invalid since.', status=400)
        if value < 0 or value > 4_102_444_800:  # 2100-01-01 epoch
            return _error('invalid_params', 'Invalid since.', status=400)
        params['since'] = value
    try:
        body = agent_get('service_log_read', service_id=sid,
                         path={'source': source_id}, params=params)
    except AgentError as exc:
        return ops_error(exc)
    except Exception:
        return ops_error(None)
    return _ok(body)


# -------------------------------------------------------------- incidents

def _ack_map(request, incidents: list[dict]) -> None:
    """Annotate incidents with the caller's acknowledgement state."""
    ids = [i.get('id', '') for i in incidents]
    acked = {
        a.incident_id: a.acknowledged_at.isoformat()
        for a in OpsIncidentAck.objects.filter(
            user=request.user, incident_id__in=ids)
    }
    for inc in incidents:
        inc['acknowledged'] = inc.get('id', '') in acked
        inc['acknowledged_at'] = acked.get(inc.get('id', ''))


@require_GET
def incidents(request):
    denied = ops_gate(request)
    if denied is not None:
        return denied
    status = request.GET.get('status')
    if status is not None and status not in {'open', 'resolved'}:
        return _error('invalid_params', 'Invalid status.', status=400)
    severity = request.GET.get('severity')
    if severity is not None and severity not in {'info', 'warning',
                                                 'critical'}:
        return _error('invalid_params', 'Invalid severity.', status=400)
    sid = request.GET.get('service_id')
    if sid is not None:
        checked = _service_id(sid)
        if isinstance(checked, JsonResponse):
            return checked
        sid = checked
    limit = _bounded_int(request, 'limit', 200, 1, 500)
    if isinstance(limit, JsonResponse):
        return limit
    params = {'limit': limit}
    if status:
        params['status'] = status
    if severity:
        params['severity'] = severity
    if sid:
        params['service_id'] = sid
    try:
        body = agent_get('incidents', params=params)
    except AgentError as exc:
        return ops_error(exc)
    except Exception:
        return ops_error(None)
    _ack_map(request, body.get('incidents', []))
    return _ok(body)


@require_GET
def incident_detail(request, incident_id):
    if not _RECORD_ID_RE.match(incident_id):
        return _error('invalid_params', 'Invalid incident id.', status=400)
    denied = ops_gate(request)
    if denied is not None:
        return denied
    try:
        body = agent_get('incident_detail', path={'iid': incident_id})
    except AgentError as exc:
        return ops_error(exc)
    except Exception:
        return ops_error(None)
    _ack_map(request, [body])
    return _ok(body)


@require_http_methods(['POST'])
def incident_ack(request, incident_id):
    """Acknowledge an incident for the calling user.

    Acknowledgement is per-user presentation state — it never marks the
    underlying condition resolved; the agent resolves on verified
    recovery only.
    """
    denied = ops_gate(request)
    if denied is not None:
        return denied
    csrf = _verify_csrf(request)
    if csrf is not None:
        return csrf
    if not _RECORD_ID_RE.match(incident_id):
        return _error('invalid_params', 'Invalid incident id.', status=400)
    # Verify the incident exists before recording an ack for it.
    try:
        body = agent_get('incident_detail', path={'iid': incident_id})
    except AgentError as exc:
        return ops_error(exc)
    except Exception:
        return ops_error(None)
    OpsIncidentAck.objects.get_or_create(
        incident_id=incident_id, user=request.user)
    _ack_map(request, [body])
    return _ok(body)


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
    # VOPS-02 — control plane, logs, incidents, audit.
    path('services/<str:service_id>/actions/', service_actions,
         name='ops_service_actions'),
    path('services/<str:service_id>/actions/<str:action>/',
         request_action, name='ops_request_action'),
    path('actions/', action_list, name='ops_action_list'),
    path('actions/<str:action_id>/', action_status, name='ops_action_status'),
    path('audit/', audit_trail, name='ops_audit_trail'),
    path('services/<str:service_id>/logs/', service_log_sources,
         name='ops_service_logs'),
    path('services/<str:service_id>/logs/<str:source_id>/',
         service_log_read, name='ops_service_log_read'),
    path('incidents/', incidents, name='ops_incidents'),
    path('incidents/<str:incident_id>/', incident_detail,
         name='ops_incident_detail'),
    path('incidents/<str:incident_id>/ack/', incident_ack,
         name='ops_incident_ack'),
]
