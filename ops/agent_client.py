"""Server-side client for the independent vops-agent (loopback only).

Security contract:

* The agent base URL comes from settings/env (``VOPS_AGENT_URL``), never
  from request input.  Only paths in :data:`AGENT_PATHS` may be requested —
  this is a fixed allowlist, not a proxy.
* The bearer token is read from ``VOPS_AGENT_TOKEN_FILE`` (default
  ``~/.config/vops-agent/token``) on the server and is never returned to
  the browser, logged, or embedded in responses.
* Bounded behavior: connect/read timeouts, a per-process concurrency
  semaphore, a short per-endpoint response cache so browser polling does
  not translate into fresh agent work, and a per-user rate limit applied
  by the API layer.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from pathlib import Path

import requests
from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger(__name__)

# Fixed allowlist of agent endpoints the BFF may call.  Keys are the BFF
# route suffixes; values are (agent path, allowed query params, cache TTL).
AGENT_ENDPOINTS = {
    'overview': ('/v1/overview', frozenset(), 3),
    'services': ('/v1/services', frozenset(), 3),
    'service_detail': ('/v1/services/{id}', frozenset({'window'}), 3),
    'service_history': ('/v1/services/{id}/history', frozenset({'window'}), 10),
    'host_info': ('/v1/host/info', frozenset(), 5),
    'host_metrics': ('/v1/host/metrics', frozenset({'window'}), 5),
    'celery_overview': ('/v1/celery/overview', frozenset(), 10),
    'celery_series': ('/v1/celery/series', frozenset({'window'}), 15),
    'capabilities': ('/v1/capabilities', frozenset(), 30),
}

SERVICE_ID_RE = r'^[a-z0-9][a-z0-9_-]{0,63}$'
WINDOWS = {
    'service_detail': frozenset({'5m', '1h', '24h', '7d'}),
    'service_history': frozenset({'5m', '1h', '24h', '7d'}),
    'host_metrics': frozenset({'5m', '15m', '1h', '24h', '7d'}),
    'celery_series': frozenset({'5m', '1h'}),
}

# Per-process concurrency cap on in-flight agent requests.
_sem = threading.BoundedSemaphore(
    int(os.environ.get('VOPS_AGENT_MAX_CONCURRENCY', '4')))

# Token cache keyed by (path, mtime, size) so rotation is picked up without
# re-reading the file on every request.
_token_cache: dict = {'key': None, 'value': None}


def _setting(name, default):
    return getattr(settings, name, default)


def agent_base_url() -> str:
    return _setting('VOPS_AGENT_URL',
                    os.environ.get('VOPS_AGENT_URL',
                                   'http://127.0.0.1:8471')).rstrip('/')


def _token_file() -> Path:
    return Path(os.path.expanduser(
        _setting('VOPS_AGENT_TOKEN_FILE',
                 os.environ.get('VOPS_AGENT_TOKEN_FILE',
                                '~/.config/vops-agent/token'))))


def _agent_token() -> str | None:
    path = _token_file()
    try:
        st = path.stat()
    except OSError:
        return None
    key = (str(path), st.st_mtime_ns, st.st_size)
    if _token_cache['key'] == key:
        return _token_cache['value']
    try:
        token = path.read_text(encoding='utf-8').strip()
    except OSError:
        return None
    _token_cache['key'] = key
    _token_cache['value'] = token or None
    return _token_cache['value']


def _cache_key(route: str, service_id: str | None, params: dict) -> str:
    raw = json.dumps({'r': route, 's': service_id, 'q': params},
                     sort_keys=True)
    return 'ops:agent:' + hashlib.sha256(raw.encode()).hexdigest()[:32]


class AgentError(Exception):
    """Agent call failed; ``status``/``code`` shape the BFF response."""

    def __init__(self, status: int, code: str, message: str,
                 retry_after: int | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.retry_after = retry_after


def agent_get(route: str, *, service_id: str | None = None,
              params: dict | None = None) -> dict:
    """GET one allowlisted agent endpoint and return its JSON body.

    Raises :class:`AgentError` for transport failures, auth problems and
    agent-side errors; the API layer maps them to JSON responses.
    """
    spec = AGENT_ENDPOINTS.get(route)
    if spec is None:
        raise AgentError(400, 'invalid_endpoint', 'Unknown operations endpoint.')
    agent_path_tpl, allowed_params, ttl = spec
    params = dict(params or {})
    extra = set(params) - allowed_params
    if extra:
        raise AgentError(400, 'invalid_params',
                         f'Unsupported query parameters: {sorted(extra)}.')

    agent_path = agent_path_tpl.format(id=service_id or '')
    if '{id}' in agent_path_tpl and not service_id:
        raise AgentError(400, 'invalid_params', 'Missing service id.')
    # Defense in depth: the rendered path must stay inside /v1/.
    if not agent_path.startswith('/v1/') or '..' in agent_path:
        raise AgentError(400, 'invalid_endpoint', 'Refusing agent path.')

    token = _agent_token()
    if not token:
        raise AgentError(503, 'agent_unavailable',
                         'Operations agent credentials are not available.')

    cache_key = _cache_key(route, service_id, params)
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    url = agent_base_url() + agent_path
    if params:
        url += '?' + _encode_params(params)

    timeout = _setting('VOPS_AGENT_TIMEOUT',
                       float(os.environ.get('VOPS_AGENT_TIMEOUT', '8')))
    try:
        with _sem:
            resp = requests.get(
                url,
                headers={'Authorization': f'Bearer {token}',
                         'Accept': 'application/json'},
                timeout=(2.0, float(timeout)),
                allow_redirects=False,
            )
    except requests.Timeout:
        raise AgentError(503, 'agent_timeout',
                         'Operations agent did not respond in time.')
    except requests.RequestException as exc:
        logger.warning('vops-agent request failed: %s', type(exc).__name__)
        raise AgentError(503, 'agent_unavailable',
                         'Operations agent is unreachable.')

    if resp.status_code == 401:
        # Server-side credential mismatch — never expose details.
        logger.error('vops-agent rejected the BFF token')
        raise AgentError(502, 'agent_auth_failed',
                         'Operations agent authentication failed.')
    if resp.status_code == 429:
        retry = resp.headers.get('Retry-After')
        raise AgentError(503, 'agent_busy',
                         'Operations agent is busy; retry shortly.',
                         retry_after=int(retry) if retry and retry.isdigit()
                         else None)
    if resp.status_code >= 500:
        raise AgentError(503, 'agent_unavailable',
                         'Operations agent returned an error.')
    try:
        body = resp.json()
    except ValueError:
        raise AgentError(502, 'agent_bad_response',
                         'Operations agent returned a non-JSON response.')
    if not isinstance(body, dict):
        raise AgentError(502, 'agent_bad_response',
                         'Operations agent returned an unexpected payload.')

    if resp.status_code != 200:
        # Pass through the agent's structured error (e.g. 404 not_found,
        # 400 invalid window) without caching it.
        err = body.get('error') if isinstance(body.get('error'), dict) else {}
        raise AgentError(
            resp.status_code,
            err.get('code') or 'agent_error',
            err.get('message') or 'Operations agent rejected the request.',
        )

    if ttl:
        try:
            cache.set(cache_key, body, ttl)
        except Exception:
            pass  # cache is best-effort; never fail the request on it
    return body


def _encode_params(params: dict) -> str:
    from urllib.parse import urlencode
    return urlencode({k: v for k, v in params.items() if v is not None})
