"""
Signed opaque cursors for SARA capabilities (RAG-I02-A).

Format matches the SARA-C01 ``OpaqueCursor`` contract:
``<kind>v<version>.<payload_b64url>.<hmac_b64url>``

The payload is server-minted state bound to the principal, application,
tenant, retrieval scope and pinned document/index versions. Clients treat
the token as opaque; any tampering, expiry or binding mismatch fails
verification and surfaces as ``invalid_cursor``.
"""

import base64
import hashlib
import hmac
import json
import logging
import time
from typing import Any, Dict, Optional

from django.conf import settings

logger = logging.getLogger(__name__)

CURSOR_VERSION = 1
# Traversal/retrieval cursors are short-lived resume tokens, not storage.
DEFAULT_TTL_SECONDS = 30 * 60
_KINDS = {'trv', 'ret', 'lst'}


def _secret() -> bytes:
    return (getattr(settings, 'SECRET_KEY', '') or 'sara-cursor').encode()


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b'=').decode('ascii')


def _b64d(data: str) -> bytes:
    pad = '=' * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + pad)


def _sign(kind: str, payload_b64: str) -> str:
    msg = f"{kind}v{CURSOR_VERSION}.{payload_b64}".encode()
    return _b64e(hmac.new(_secret(), msg, hashlib.sha256).digest())


def mint_cursor(kind: str, state: Dict[str, Any],
                binding: Dict[str, Any],
                ttl_seconds: int = DEFAULT_TTL_SECONDS) -> str:
    """
    Mint an opaque cursor token.

    ``state`` is the resumable position (e.g. last chunk index, section path).
    ``binding`` pins the token to principal/application/tenant/scope/versions
    so a cursor minted for one context cannot be replayed in another.
    """
    if kind not in _KINDS:
        raise ValueError(f"unknown cursor kind: {kind}")
    payload = {
        'v': CURSOR_VERSION,
        'iat': int(time.time()),
        'exp': int(time.time()) + int(ttl_seconds),
        'binding': binding,
        'state': state,
    }
    payload_b64 = _b64e(json.dumps(payload, separators=(',', ':'),
                                   sort_keys=True).encode())
    return f"{kind}v{CURSOR_VERSION}.{payload_b64}.{_sign(kind, payload_b64)}"


class CursorError(Exception):
    """Raised for malformed, tampered, expired or mismatched cursors."""


def verify_cursor(token: str, kind: Optional[str] = None,
                  binding: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    Verify and decode a cursor. Returns the payload dict.

    Raises ``CursorError`` on any failure — callers map this to the
    ``invalid_cursor`` capability error.
    """
    if not token or not isinstance(token, str):
        raise CursorError('empty cursor')
    parts = token.split('.')
    if len(parts) != 3:
        raise CursorError('malformed cursor')
    head, payload_b64, sig = parts
    if not head.startswith(tuple(f'{k}v' for k in _KINDS)):
        raise CursorError('unknown cursor kind')
    # Kinds may themselves contain 'v' (e.g. 'trv'), so match the longest
    # known kind prefix rather than splitting on the first 'v'.
    token_kind = None
    version = None
    for k in sorted(_KINDS, key=len, reverse=True):
        prefix = f'{k}v'
        if head.startswith(prefix):
            try:
                version = int(head[len(prefix):])
                token_kind = k
                break
            except ValueError:
                continue
    if token_kind is None or version is None:
        raise CursorError('malformed cursor version')
    if version != CURSOR_VERSION:
        raise CursorError('unsupported cursor version')
    if kind and token_kind != kind:
        raise CursorError('cursor kind mismatch')
    expected = _sign(token_kind, payload_b64)
    if not hmac.compare_digest(expected, sig):
        raise CursorError('cursor signature mismatch')
    try:
        payload = json.loads(_b64d(payload_b64))
    except Exception as exc:  # noqa: BLE001
        raise CursorError('cursor payload undecodable') from exc
    now = int(time.time())
    if int(payload.get('exp', 0)) < now:
        raise CursorError('cursor expired')
    if binding is not None:
        minted = payload.get('binding') or {}
        for key, expected_value in binding.items():
            if minted.get(key) != expected_value:
                raise CursorError(f'cursor binding mismatch: {key}')
    return payload


def cursor_state(token: str, kind: str,
                 binding: Dict[str, Any]) -> Dict[str, Any]:
    """Convenience: verify and return only the resumable state dict."""
    payload = verify_cursor(token, kind=kind, binding=binding)
    state = payload.get('state')
    return state if isinstance(state, dict) else {}
