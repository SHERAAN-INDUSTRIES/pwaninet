"""
SP-ADMIN-01 — staff-only BFF for the Spark Engine administrative API.

Path: React admin → ``/api/v1/admin/spark/v0/<path>`` (Django session +
staff gate + CSRF) → this view → Spark API ``/v0/admin/<path>``.

Security model
--------------
- Authorization is TWO independent layers: Django verifies the caller is
  staff (``is_staff``/``is_superuser``), then mints a DISTINCT
  administrative assertion for Spark. Ordinary ``/api/spark/engine/v0/*``
  user assertions carry no admin claim and can never reach ``/v0/admin/*``
  upstream — the engine rejects them regardless of what Django forwards.
- The admin assertion reuses the SP-LIVE-01 HMAC scheme and shared secret
  but binds a signed ``meta.admin`` claim
  ``{aud: "spark-admin", scope, actor}``. GET requests carry
  ``admin:read`` — plus ``admin:usage`` for ``v0/admin/usage/*``
  accounting reads; POST requests carry ``admin:read admin:config`` —
  the engine independently requires the config scope for every
  mutation and the usage scope for every usage read.
  Spark verifies signature, audience, scope, expiry and nonce
  single-use itself; a ``/admin/`` URL prefix or the Django staff gate
  alone authorizes nothing upstream.
- Admin assertions carry NO delegated Vasto credential — they are
  minted fresh per request (never cached) because the engine treats
  admin nonces as single-use.
- Mutations (POST) are restricted to the ``v0/admin/families/``
  configuration subtree; CSRF is enforced by DRF SessionAuthentication
  for session-authenticated callers.
- Every forwarded request publishes an ``admin.spark.api.accessed``
  audit event (actor, endpoint, method, upstream status, version
  identifiers where present, timestamp) — no credentials or assertion
  material is ever logged.
"""

import base64
import hashlib
import hmac
import json
import logging
import time
import uuid

import requests
from django.http import HttpResponse
from django.urls import path
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from admin_dashboard.api import _staff_gate

from . import spark_engine

logger = logging.getLogger(__name__)

ADMIN_ASSERTION_AUDIENCE = 'spark-admin'
ADMIN_READ_SCOPE = 'admin:read'
ADMIN_CONFIG_SCOPE = 'admin:config'
ADMIN_USAGE_SCOPE = 'admin:usage'
ADMIN_MODELS_SCOPE = 'admin:models'
MAX_ADMIN_BODY_BYTES = 256 * 1024


def _admin_get_scope(upstream_path: str) -> str:
    """Scope set for a GET forward — usage data needs admin:usage."""
    if upstream_path.startswith('v0/admin/usage'):
        return f'{ADMIN_READ_SCOPE} {ADMIN_USAGE_SCOPE}'
    return ADMIN_READ_SCOPE


def _admin_post_scope(upstream_path: str) -> str:
    """Scope set for a POST forward — each mutation subtree mints its
    own dedicated scope; the engine enforces it independently."""
    if (upstream_path.startswith('v0/admin/models/')
            or upstream_path.startswith('v0/admin/playground/')):
        return f'{ADMIN_READ_SCOPE} {ADMIN_MODELS_SCOPE}'
    return f'{ADMIN_READ_SCOPE} {ADMIN_CONFIG_SCOPE}'


def _is_playground_stream(upstream_path: str) -> bool:
    """True only for the playground message stream.

    Long model turns must not be buffered behind the 30s admin request
    timeout: this one path is streamed verbatim (SSE) while every other
    admin route keeps its buffered, audited passthrough.
    """
    return (upstream_path.startswith('v0/admin/playground/sessions/')
            and upstream_path.endswith('/message/stream'))


def _unavailable() -> Response:
    return Response(
        {'error': {'code': 'unavailable',
                   'message': 'spark engine is not enabled'}},
        status=status.HTTP_404_NOT_FOUND)


def _admin_upstream_path(path: str) -> str:
    """Only plain segments under ``v0/admin/`` are forwarded upstream."""
    clean = 'v0/admin/' + (path or '').strip('/')
    segments = clean.split('/')
    for i, seg in enumerate(segments):
        last = i == len(segments) - 1
        if seg == '' and last:
            continue
        if seg in ('', '.', '..') or '\\' in seg or '\x00' in seg:
            raise spark_engine.DelegationError(
                'invalid_request', 'invalid admin engine path')
    return clean


def _admin_assertion_headers(request, scope: str = ADMIN_READ_SCOPE) -> dict:
    """Fresh admin-scoped assertion — never cached, never delegated.

    The engine burns each admin nonce on first use, so every request
    mints a new nonce/expiry/signature. No ``delegation`` claim is
    included: admin operations never act as the user toward Vasto.
    ``scope`` is chosen per method/path: ``admin:read`` for GET,
    ``admin:read admin:config`` for family-config/provider POSTs and
    ``admin:read admin:models`` for model and playground POSTs — the
    engine enforces each mutation scope independently of this BFF.
    """
    user = request.user
    ttl = spark_engine._assertion_ttl()
    now = int(time.time())
    exp = now + ttl
    nonce = uuid.uuid4().hex
    meta = {
        'username': getattr(user, 'username', ''),
        'displayName': (user.get_full_name() or '')[:256],
        'admin': {
            'aud': ADMIN_ASSERTION_AUDIENCE,
            'scope': scope,
            'actor': getattr(user, 'username', '')[:256] or str(user.pk),
        },
    }
    meta_b64 = base64.urlsafe_b64encode(
        json.dumps(meta, separators=(',', ':')).encode()).decode().rstrip('=')
    exp_raw = str(exp)
    message = '\n'.join(
        [spark_engine.ASSERTION_VERSION, spark_engine.BRIDGE_APP_ID,
         str(user.pk), exp_raw, nonce, meta_b64])
    secret = spark_engine._assertion_secret()
    if not secret:
        raise spark_engine.DelegationError(
            'unavailable',
            'spark engine assertion secret is not configured')
    sig = hmac.new(secret.encode(), message.encode(),
                   hashlib.sha256).hexdigest()
    return {
        'x-spark-app': spark_engine.BRIDGE_APP_ID,
        'x-spark-user': str(user.pk),
        'x-spark-exp': exp_raw,
        'x-spark-nonce': nonce,
        'x-spark-meta': meta_b64,
        'x-spark-assertion': sig,
    }


def _response_version(upstream) -> int | None:
    """Best-effort version identifier from an upstream JSON body."""
    try:
        data = json.loads(upstream.content or b'{}')
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    for key in ('version', 'activeVersion'):
        value = data.get(key)
        if isinstance(value, int):
            return value
    return None


def _audit_access(request, endpoint: str, upstream_status: int,
                  method: str = 'GET', version: int | None = None) -> None:
    """Durable audit of privileged engine operations — actor + endpoint."""
    try:
        from notifications.events.publisher import EventPublisher
        from notifications.events.registry import (
            EventActions, EventSources, EventTypes)
        EventPublisher.publish(
            event_type=EventTypes.ADMIN_SPARK_API_ACCESSED.value,
            source=EventSources.ADMIN.value,
            action=EventActions.ACCESSED.value,
            target_type='SparkEngineAdmin',
            target_id=endpoint[:128],
            actor=request.user,
            context_type='SparkEngine',
            context_id=endpoint[:128],
            metadata={'endpoint': endpoint[:128], 'method': method,
                      'upstream_status': upstream_status,
                      **({'version': version} if version is not None else {})},
        )
    except Exception:
        logger.warning('spark admin audit publish failed', exc_info=True)


class SparkAdminProxyView(APIView):
    """Staff proxy for ``/v0/admin/*`` on the Spark Engine.

    Mounted at ``/api/v1/admin/spark/v0/<path>``. GET forwards read
    endpoints; POST forwards mutations under ``v0/admin/families/``
    (admin:config) and ``v0/admin/models/`` (admin:models) only. Every
    request is a fresh admin-asserted
    call; upstream status and body pass through so the engine's own
    error contract reaches the admin UI. Unsafe methods are CSRF-protected
    by DRF SessionAuthentication for session-authenticated callers.
    """

    # Authorization is delegated to ``_staff_gate`` inside ``get`` so
    # anonymous callers get the workspace-standard 401 (not DRF's 403).
    permission_classes = []

    def perform_content_negotiation(self, request, force=False):
        from rest_framework.renderers import JSONRenderer
        return (JSONRenderer(), 'application/json')

    def dispatch(self, request, *args, **kwargs):
        try:
            return super().dispatch(request, *args, **kwargs)
        except spark_engine.DelegationError as exc:
            http = (status.HTTP_400_BAD_REQUEST
                    if exc.code == 'invalid_request'
                    else status.HTTP_503_SERVICE_UNAVAILABLE)
            return Response({'error': {'code': exc.code,
                                       'message': exc.message}},
                            status=http)
        except requests.RequestException as exc:
            logger.warning('spark admin upstream failure: %s', exc)
            return Response(
                {'error': {'code': 'engine_unavailable',
                           'message': 'spark engine is unavailable'}},
                status=status.HTTP_502_BAD_GATEWAY)

    def get(self, request, path=''):
        denied = _staff_gate(request)
        if denied is not None:
            return denied
        if not spark_engine._engine_enabled():
            return _unavailable()
        upstream_path = _admin_upstream_path(path)
        upstream_url = f'{spark_engine._engine_base()}/{upstream_path}'
        headers = {
            'Accept': 'application/json',
            'Accept-Encoding': 'identity',
            **_admin_assertion_headers(
                request, scope=_admin_get_scope(upstream_path)),
        }
        upstream = spark_engine._ENGINE_SESSION.get(
            upstream_url,
            headers=headers,
            params=request.GET,
            timeout=spark_engine._REQUEST_TIMEOUT,
        )
        _audit_access(request, upstream_path, upstream.status_code)
        content_type = upstream.headers.get('Content-Type', 'application/json')
        return HttpResponse(upstream.content, status=upstream.status_code,
                            content_type=content_type)

    def post(self, request, path=''):
        denied = _staff_gate(request)
        if denied is not None:
            return denied
        if not spark_engine._engine_enabled():
            return _unavailable()
        upstream_path = _admin_upstream_path(path)
        # Mutations are confined to the family-configuration,
        # model-availability, provider-administration and playground
        # subtrees — the engine enforces the admin:config /
        # admin:models scopes independently, this is defense-in-depth
        # at the BFF boundary.
        if not (upstream_path.startswith('v0/admin/families/')
                or upstream_path.startswith('v0/admin/models/')
                or upstream_path.startswith('v0/admin/providers/')
                or upstream_path.startswith('v0/admin/playground/')):
            return Response(
                {'error': {'code': 'not_found', 'message': 'not found'}},
                status=status.HTTP_404_NOT_FOUND)
        body = request.body or b'{}'
        if len(body) > MAX_ADMIN_BODY_BYTES:
            return Response(
                {'error': {'code': 'invalid_request',
                           'message': 'request body too large'}},
                status=status.HTTP_400_BAD_REQUEST)
        try:
            json.loads(body)
        except (ValueError, TypeError):
            return Response(
                {'error': {'code': 'invalid_request',
                           'message': 'request body must be JSON'}},
                status=status.HTTP_400_BAD_REQUEST)
        upstream_url = f'{spark_engine._engine_base()}/{upstream_path}'
        headers = {
            'Accept': 'application/json',
            'Accept-Encoding': 'identity',
            'Content-Type': 'application/json',
            **_admin_assertion_headers(
                request, scope=_admin_post_scope(upstream_path)),
        }
        if _is_playground_stream(upstream_path):
            # Streamed turn: deltas must reach the browser as they are
            # produced, so this path bypasses the buffered request. The
            # assertion/scope/CSRF checks above are unchanged.
            return spark_engine.proxy_stream_response(
                method='POST',
                url=upstream_url,
                headers=headers,
                data=body,
                on_status=lambda code: _audit_access(
                    request, upstream_path, code, method='POST'),
            )
        upstream = spark_engine._ENGINE_SESSION.post(
            upstream_url,
            data=body,
            headers=headers,
            timeout=spark_engine._REQUEST_TIMEOUT,
        )
        _audit_access(request, upstream_path, upstream.status_code,
                      method='POST', version=_response_version(upstream))
        content_type = upstream.headers.get('Content-Type', 'application/json')
        return HttpResponse(upstream.content, status=upstream.status_code,
                            content_type=content_type)


urlpatterns = [
    path('v0/<path:path>', SparkAdminProxyView.as_view(),
         name='spark_admin_proxy'),
    path('v0/', SparkAdminProxyView.as_view(), name='spark_admin_root'),
]
