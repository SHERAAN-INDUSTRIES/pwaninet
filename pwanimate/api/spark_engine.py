"""
SP-LIVE-01 — authenticated Vasto gateway to the independent Spark Engine.

Path: React Spark page → ``/api/spark/engine/v0/...`` (Django session +
CSRF, same as every other ``/api/pwanimate`` surface) → this gateway →
Spark API (Fastify ``/v0/*``) → native unified runtime.

Security model
--------------
- The browser only ever holds its normal Vasto session. No Spark service
  credential, delegation token or assertion ever reaches the client.
- Per proxied request the gateway mints a SHORT-LIVED delegated identity
  (``spark_delegation.issue_delegation_token`` anchored to the live Django
  session) and wraps it in an HMAC-SHA256 principal assertion signed with
  ``SPARK_ENGINE_ASSERTION_SECRET`` — the same secret the Spark event
  server verifies. Identity comes only from ``request.user``; no client
  header is trusted.
- The assertion binds app id ``spark``, the stable user id, an expiry
  (~120s) and a nonce. The delegated Vasto credential travels inside the
  signed meta so the Spark runtime can call the authorized capability
  bridge as that user.
- SSE responses are streamed through unbuffered
  (``X-Accel-Buffering: no``); the event protocol is passed through
  byte-for-byte — this gateway never parses or fabricates run events.
- When ``SPARK_ENGINE_ENABLED`` is false every endpoint returns 404 so
  the legacy Pwanimate path remains the only surface (controlled
  rollback).
"""

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import time
import uuid

import requests
from django.conf import settings
from django.core.cache import cache as django_cache
from django.db import DatabaseError
from django.http import HttpResponse, StreamingHttpResponse
from rest_framework import permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView

from pwanimate.services import spark_delegation as delegation
from pwanimate.services.spark_delegation import DelegationError

logger = logging.getLogger(__name__)

BRIDGE_APP_ID = 'spark'
ASSERTION_VERSION = 'v1'
# Hop-by-hop headers never forwarded in either direction.
_HOP_BY_HOP = {
    'connection', 'keep-alive', 'proxy-authenticate', 'proxy-authorization',
    'te', 'trailer', 'transfer-encoding', 'upgrade', 'host', 'content-length',
}
# The engine needs both read scopes for its academic/document tools.
ENGINE_SCOPES = ['academic:read', 'documents:read']

# Persistent keep-alive connection pool to the engine (Fastify). Reused
# across requests so we avoid per-call TCP/TLS setup and connection churn.
_ENGINE_SESSION = requests.Session()
try:
    _adapter = requests.adapters.HTTPAdapter(
        pool_connections=32, pool_maxsize=32, max_retries=0)
    _ENGINE_SESSION.mount('http://', _adapter)
    _ENGINE_SESSION.mount('https://', _adapter)
except Exception:  # pragma: no cover - defensive
    pass
# Upstream timeouts: connect is short; reads are long because a run's SSE
# stream legitimately stays open for minutes.
_CONNECT_TIMEOUT = 5
_STREAM_READ_TIMEOUT = (10, None)  # (connect, read) — read=None blocks on stream
_REQUEST_TIMEOUT = 30



def proxy_stream_response(method, url, headers, data=None, params=None,
                          on_status=None):
    """Stream one upstream Spark response back to the browser.

    Shared by the user engine proxy (run event streams) and the admin BFF
    (streaming playground turns). The upstream read is blocking urllib3,
    so chunks are pumped from a worker thread onto the ASGI event loop and
    yielded as they arrive: Django's StreamingHttpResponse would otherwise
    drain a sync iterator completely before sending a single byte.

    ``on_status`` receives the upstream HTTP status once headers arrive
    (used for auditing); error bodies stay small and are returned whole.
    """
    upstream = _ENGINE_SESSION.request(
        method=method,
        url=url,
        headers=headers,
        data=data,
        params=params,
        stream=True,
        timeout=_STREAM_READ_TIMEOUT,
    )
    if on_status is not None:
        try:
            on_status(upstream.status_code)
        except Exception:  # pragma: no cover - audit must not break the stream
            logger.warning('spark stream status callback failed', exc_info=True)
    if upstream.status_code >= 400:
        # Error responses are small — read fully and return as passthrough
        # instead of holding a stream open. HttpResponse (not DRF Response):
        # event-stream clients send Accept: text/event-stream, which DRF
        # content negotiation would reject with 406 and mask the real error.
        payload = upstream.content
        upstream.close()
        logger.warning('spark engine stream upstream %s: %s',
                       upstream.status_code, payload[:500])
        return HttpResponse(
            payload, status=upstream.status_code,
            content_type=upstream.headers.get('Content-Type',
                                              'application/json'))

    async def _events():
        loop = asyncio.get_running_loop()
        queue = asyncio.Queue()
        sentinel = object()

        def _put(item):
            try:
                loop.call_soon_threadsafe(queue.put_nowait, item)
            except RuntimeError:
                pass  # event loop already closed during shutdown

        def _pump():
            try:
                for chunk in upstream.raw.stream(4096, decode_content=True):
                    _put(chunk)
            except BaseException as exc:
                _put(exc)
            finally:
                upstream.close()
                _put(sentinel)

        pump = loop.run_in_executor(None, _pump)
        try:
            while True:
                item = await queue.get()
                if item is sentinel:
                    break
                if isinstance(item, BaseException):
                    raise item
                yield item
        finally:
            # Client disconnected or upstream ended: closing the upstream
            # response unblocks the pump thread's socket read.
            if not pump.done():
                try:
                    upstream.close()
                except Exception:
                    pass

    response = StreamingHttpResponse(
        _events(),
        content_type=upstream.headers.get(
            'Content-Type', 'text/event-stream'))
    response['Cache-Control'] = 'no-cache'
    response['X-Accel-Buffering'] = 'no'
    return response

def _engine_enabled() -> bool:
    return bool(getattr(settings, 'SPARK_ENGINE_ENABLED', False))


def _engine_base() -> str:
    return str(getattr(settings, 'SPARK_ENGINE_URL',
                       'http://127.0.0.1:3100')).rstrip('/')


def _assertion_secret() -> str:
    return str(getattr(settings, 'SPARK_ENGINE_ASSERTION_SECRET', '') or '')


def _assertion_ttl() -> int:
    return int(getattr(settings, 'SPARK_ENGINE_ASSERTION_TTL_SECONDS', 120))


def _unavailable() -> Response:
    return Response(
        {'error': {'code': 'unavailable',
                   'message': 'spark engine is not enabled'}},
        status=status.HTTP_404_NOT_FOUND)


def _assertion_headers(request, dev_persona: bool = False) -> dict:
    """Signed principal assertion headers for the authenticated user.

    C4: reuse a minted assertion within a short window per (user, session)
    so a single turn's admission + stream + snapshot calls share one token
    instead of minting on every hop. Persona-bearing staff requests mint
    FRESH assertions carrying the devTools claim — a cached plain
    assertion must never be reused for an authorized persona request.
    """
    user = request.user
    session = getattr(request, 'session', None)
    session_key = getattr(session, 'session_key', None) or ''
    if dev_persona and _is_staff_user(user):
        return _mint_assertion_headers(request, user, session,
                                       dev_tools=True)
    cache_key = f'pwaninet:spark:assertion:{user.pk}:{session_key}'
    cached = django_cache.get(cache_key)
    if isinstance(cached, dict):
        return dict(cached)
    issued_headers = _mint_assertion_headers(request, user, session)
    django_cache.set(cache_key, issued_headers, timeout=60)
    return issued_headers


def _is_staff_user(user) -> bool:
    """Same staff predicate as the admin workspace gate."""
    return bool(user.is_authenticated and (user.is_staff or user.is_superuser))


def _persona_run_request(request, upstream_path: str) -> bool:
    """POST run admission/regeneration whose JSON body carries `persona`.

    Mirrors the path matching in ``_run_body_with_preferences`` — the
    only two entry points that admit runs.
    """
    if request.method != 'POST':
        return False
    path = upstream_path.rstrip('/')
    segments = path.split('/')
    is_admission = path == 'v0/runs'
    is_regeneration = (
        len(segments) == 4
        and segments[0] == 'v0'
        and segments[1] == 'conversations'
        and segments[3] == 'regenerate'
    )
    if not (is_admission or is_regeneration):
        return False
    try:
        payload = json.loads(request.body)
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
        return False
    return isinstance(payload, dict) and 'persona' in payload


def _mint_assertion_headers(request, user, session,
                            dev_tools: bool = False) -> dict:
    issued = delegation.issue_delegation_token(
        user, session, scopes=ENGINE_SCOPES)
    ttl = _assertion_ttl()
    now = int(time.time())
    exp = now + ttl
    nonce = uuid.uuid4().hex
    meta = {
        'username': getattr(user, 'username', ''),
        'displayName': (user.get_full_name() or '')[:256],
        'delegation': {
            'token': issued['token'],
            'jti': issued['jti'],
            'expiresAt': issued['expires_at'],
            'scopes': issued['scopes'],
        },
    }
    if dev_tools:
        # Signed development-tooling claim — the engine honors persona
        # selection only when this claim verifies. Minted exclusively
        # for staff users on persona-bearing run requests; never cached
        # (see _assertion_headers) and never derived from client input.
        meta['devTools'] = {'personaSelection': True}
    meta_b64 = base64.urlsafe_b64encode(
        json.dumps(meta, separators=(',', ':')).encode()).decode().rstrip('=')
    exp_raw = str(exp)
    message = '\n'.join(
        [ASSERTION_VERSION, BRIDGE_APP_ID, str(user.pk), exp_raw, nonce,
         meta_b64])
    secret = _assertion_secret()
    if not secret:
        raise DelegationError('unavailable',
                              'spark engine assertion secret is not configured')
    sig = hmac.new(secret.encode(), message.encode(),
                   hashlib.sha256).hexdigest()
    return {
        'x-spark-app': BRIDGE_APP_ID,
        'x-spark-user': str(user.pk),
        'x-spark-exp': exp_raw,
        'x-spark-nonce': nonce,
        'x-spark-meta': meta_b64,
        'x-spark-assertion': sig,
    }


class SparkEngineConfigView(APIView):
    """GET /api/spark/engine/config/ — server-controlled engine routing flag.

    The React shell asks this once per session; when ``enabled`` is false
    the legacy Pwanimate chat remains the only path (explicit rollback).
    """

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        return Response({
            'enabled': _engine_enabled(),
            'engine': 'spark' if _engine_enabled() else None,
        })


class SparkEngineProxyView(APIView):
    """Catch-all authenticated proxy for the Spark Engine ``/v0/*`` API.

    Mounted at ``/api/spark/engine/v0/<path>``. Every method is forwarded
    verbatim (method, query string, JSON body, content type) to
    ``SPARK_ENGINE_URL`` with fresh signed assertion headers added.
    """

    permission_classes = [permissions.IsAuthenticated]

    def perform_content_negotiation(self, request, force=False):
        # Raw byte passthrough: upstream content types (text/event-stream,
        # arbitrary JSON) are forwarded verbatim, so DRF renderer negotiation
        # must not reject requests whose Accept header matches no renderer.
        # Error paths still render through the default JSON renderer.
        from rest_framework.renderers import JSONRenderer
        return (JSONRenderer(), 'application/json')

    # -- helpers ---------------------------------------------------------

    def _upstream_path(self, path: str) -> str:
        # Mounted under engine/v0/ — ``path`` is everything after the v0/
        # prefix. Only plain path segments are forwarded upstream; anything
        # else is refused before it can touch the Spark API.
        clean = 'v0/' + (path or '').strip('/')
        segments = clean.split('/')
        for i, seg in enumerate(segments):
            last = i == len(segments) - 1
            if seg == '' and last:
                continue  # single trailing slash is fine
            if seg in ('', '.', '..') or '\\' in seg or '\x00' in seg:
                raise DelegationError('invalid_request', 'invalid engine path')
        return clean

    def _forward_headers(self, request, upstream_path: str) -> dict:
        headers = {
            k: v for k, v in request.headers.items()
            if k.lower() not in _HOP_BY_HOP and k.lower() != 'accept-encoding'
        }
        headers['Accept-Encoding'] = 'identity'  # SSE must not be compressed
        # Staff persona requests need a fresh devTools-claimed assertion —
        # never a cached plain one.
        dev_persona = (
            _is_staff_user(request.user)
            and _persona_run_request(request, upstream_path)
        )
        headers.update(_assertion_headers(request, dev_persona=dev_persona))
        return headers

    def _is_event_stream(self, path: str, request) -> bool:
        return path.endswith('/events') or 'text/event-stream' in (
            request.headers.get('Accept') or '')

    def _proxy_stream(self, request, upstream_url: str,
                      upstream_path: str) -> HttpResponse:
        return proxy_stream_response(
            request.method,
            upstream_url,
            headers=self._forward_headers(request, upstream_path),
            data=(request.body
                  if request.method not in ('GET', 'HEAD') else None),
            params=request.GET,
        )

    def _run_body_with_preferences(self, request, upstream_path: str) -> bytes:
        body = request.body
        path = upstream_path.rstrip('/')
        segments = path.split('/')
        is_admission = path == 'v0/runs'
        is_regeneration = (
            len(segments) == 4
            and segments[0] == 'v0'
            and segments[1] == 'conversations'
            and segments[3] == 'regenerate'
        )
        if request.method != 'POST' or not (is_admission or is_regeneration):
            return body
        try:
            payload = json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError):
            return body
        if not isinstance(payload, dict):
            return body

        # Persona overrides are a staff development capability: the field
        # is stripped for ordinary users before forwarding (defense in
        # depth — the engine independently ignores it without the signed
        # devTools claim). Staff values pass through untouched.
        if 'persona' in payload and not _is_staff_user(request.user):
            del payload['persona']

        from pwanimate.models import PwanimatePreferences

        cache_key = f'pwaninet:spark:prefs:{request.user.pk}'
        _MISS = object()
        preferences = django_cache.get(cache_key, _MISS)
        if preferences is _MISS:
            preferences = PwanimatePreferences.objects.filter(
                user=request.user).first()
            django_cache.set(cache_key, preferences, timeout=60)
        if preferences is None:
            payload['preferences'] = {
                'tone': 'neutral',
                'responseDepth': 'standard',
            }
        else:
            response_depth = {
                'concise': 'brief',
                'balanced': 'standard',
                'detailed': 'detailed',
            }.get(preferences.response_style, preferences.response_style)
            authoritative = {
                'tone': preferences.tone,
                'responseDepth': response_depth,
            }
            if preferences.nickname:
                authoritative['nickname'] = preferences.nickname
            if preferences.personal_instructions:
                authoritative['personalInstructions'] = (
                    preferences.personal_instructions)
            payload['preferences'] = authoritative
        return json.dumps(payload, separators=(',', ':')).encode('utf-8')

    def _proxy_json(
        self, request, upstream_url: str, upstream_path: str
    ) -> HttpResponse:
        headers = self._forward_headers(request, upstream_path)
        try:
            body = self._run_body_with_preferences(request, upstream_path)
        except DatabaseError:
            logger.error(
                'spark engine personalization unavailable for user_id=%s',
                request.user.pk,
            )
            return HttpResponse(
                json.dumps({
                    'error': {
                        'code': 'personalization_unavailable',
                        'message': 'Spark could not load account preferences',
                    },
                }),
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
                content_type='application/json',
            )
        upstream = _ENGINE_SESSION.request(
            method=request.method,
            url=upstream_url,
            headers=headers,
            data=body if request.method not in ('GET', 'HEAD') else None,
            params=request.GET,
            timeout=_REQUEST_TIMEOUT,
        )
        content_type = upstream.headers.get('Content-Type', 'application/json')
        # HttpResponse, not DRF Response: upstream bytes must pass through
        # verbatim — DRF would re-serialize the payload as a JSON string.
        return HttpResponse(upstream.content, status=upstream.status_code,
                            content_type=content_type)

    # -- entry point -----------------------------------------------------

    def dispatch(self, request, *args, **kwargs):
        try:
            return super().dispatch(request, *args, **kwargs)
        except DelegationError as exc:
            http = (status.HTTP_400_BAD_REQUEST
                    if exc.code == 'invalid_request'
                    else status.HTTP_503_SERVICE_UNAVAILABLE)
            return Response({'error': {'code': exc.code,
                                       'message': exc.message}},
                            status=http)
        except requests.RequestException as exc:
            logger.warning('spark engine upstream failure: %s', exc)
            return Response(
                {'error': {'code': 'engine_unavailable',
                           'message': 'spark engine is unavailable'}},
                status=status.HTTP_502_BAD_GATEWAY)

    def _handle(self, request, path: str):
        if not _engine_enabled():
            return _unavailable()
        # SP-ADMIN-01: /v0/admin/* is a separate staff-only surface with
        # its own admin-scoped assertions (spark_admin.py). User-scoped
        # assertions must never reach it through this catch-all proxy.
        if (path or '').strip('/').split('/')[0] == 'admin':
            return Response(
                {'error': {'code': 'forbidden',
                           'message': 'administrative engine endpoints '
                                      'require the admin workspace'}},
                status=status.HTTP_403_FORBIDDEN)
        try:
            upstream_path = self._upstream_path(path)
        except DelegationError:
            raise
        upstream_url = f'{_engine_base()}/{upstream_path}'
        if self._is_event_stream(upstream_path, request):
            return self._proxy_stream(request, upstream_url, upstream_path)
        return self._proxy_json(request, upstream_url, upstream_path)

    def get(self, request, path=''):
        return self._handle(request, path)

    def post(self, request, path=''):
        return self._handle(request, path)

    def put(self, request, path=''):
        return self._handle(request, path)

    def patch(self, request, path=''):
        return self._handle(request, path)

    def delete(self, request, path=''):
        return self._handle(request, path)
