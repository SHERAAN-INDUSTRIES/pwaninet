"""
Signed opaque cursors for SARA capabilities (SP-RI04-A reconciliation).

Wire format matches the SARA-C02 canonical contract
(``packages/contracts/src/cursor.ts``)::

    <kind>v<version>.<payload_b64url>.<hmac_b64url>

The signed payload is the canonical ``CursorPayload``:

    {
      "state": {...},                      # capability resumable state
      "binding": {
        "principal_id": "principal:...",   # optional
        "application_id": "app:...",
        "tenant_id": "tenant:...",         # optional
        "session_id": "sess:...",
        "jti": "<nonce>",
        "issued_at": "<iso8601>",
        "expires_at": "<iso8601>"
      },
      "document_id": "doc:...",            # optional version pins
      "document_version_id": "docver:...",
      "index_version_id": "idxver:..."
    }

Security properties:
- HMAC-SHA256 over ``kind.vN.<payload_b64>`` with constant-time compare.
- Binding to principal / application / tenant / session — a cursor minted
  for one context cannot be replayed in another.
- Version pins travel inside the signed payload, so a cursor cannot be
  replayed against a reindexed document.
- Expiry is enforced from ``binding.expires_at``.
- The payload MUST NOT embed confidential content (document text, section
  headings, usernames). Callers pass only opaque ids, indexes and digests
  in ``state``.

This module is the Python half of the cross-language cursor contract; the
TypeScript reference verifier lives in ``@spark/contracts`` (cursor.ts).
Fixtures under ``tests/fixtures/cursor/`` prove both directions.
"""

import base64
import hashlib
import hmac
import json
import logging
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from django.conf import settings

logger = logging.getLogger(__name__)

CURSOR_VERSION = 1
# Canonical cursor kinds (SARA-C02): trv=traversal, pg=pagination, lst=list.
_KINDS = {'trv', 'pg', 'lst'}
DEFAULT_TTL_SECONDS = 30 * 60

# Payload keys allowed by CursorPayloadSchema (strict object). Anything
# else would fail canonical validation — keep the payload minimal.
_PAYLOAD_KEYS = {
    'state', 'binding',
    'document_id', 'document_version_id', 'index_version_id',
}
_BINDING_KEYS = {
    'principal_id', 'application_id', 'tenant_id', 'session_id',
    'jti', 'issued_at', 'expires_at',
}


def _secret() -> bytes:
    return (getattr(settings, 'SECRET_KEY', '') or 'sara-cursor').encode()


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b'=').decode('ascii')


def _b64d(data: str) -> bytes:
    pad = '=' * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + pad)


def _canonical_json(payload: Dict[str, Any]) -> bytes:
    """Canonical JSON matching the TS ``canonicalJson`` (sorted keys,
    no whitespace, unescaped non-ASCII)."""
    return json.dumps(payload, sort_keys=True, separators=(',', ':'),
                      ensure_ascii=False).encode('utf-8')


def _sign(head: str) -> str:
    return _b64e(hmac.new(_secret(), head.encode('utf-8'),
                          hashlib.sha256).digest())


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace('+00:00', 'Z')


def mint_cursor(kind: str, state: Dict[str, Any],
                binding: Dict[str, Any],
                document_id: Optional[str] = None,
                document_version_id: Optional[str] = None,
                index_version_id: Optional[str] = None,
                ttl_seconds: int = DEFAULT_TTL_SECONDS) -> str:
    """
    Mint an opaque cursor token.

    ``state`` is the resumable position — opaque ids, indexes and digests
    ONLY; never document content, headings, or user identifiers.

    ``binding`` is the authenticated context the token is valid under:
    ``application_id`` and ``session_id`` are required; ``principal_id`` and
    ``tenant_id`` optional. Version pins are passed via the dedicated
    arguments (contract id strings, e.g. ``doc:``, ``docver:``, ``idxver:``).
    """
    if kind not in _KINDS:
        raise ValueError(f"unknown cursor kind: {kind}")
    for required in ('application_id', 'session_id'):
        if not binding.get(required):
            raise ValueError(f"cursor binding requires {required}")

    now = datetime.now(timezone.utc)
    payload: Dict[str, Any] = {
        'state': state,
        'binding': {
            'jti': uuid.uuid4().hex,
            'issued_at': _iso(now),
            'expires_at': _iso(now + timedelta(seconds=int(ttl_seconds))),
            **{k: v for k, v in binding.items() if k in _BINDING_KEYS and v},
        },
    }
    for key, value in (('document_id', document_id),
                       ('document_version_id', document_version_id),
                       ('index_version_id', index_version_id)):
        if value:
            payload[key] = value
    # Defensive: never emit keys outside the canonical payload shape.
    payload = {k: v for k, v in payload.items() if k in _PAYLOAD_KEYS}
    payload['binding'] = {k: v for k, v in payload['binding'].items()
                          if k in _BINDING_KEYS}

    body = _b64e(_canonical_json(payload))
    head = f"{kind}v{CURSOR_VERSION}.{body}"
    return f"{head}.{_sign(head)}"


class CursorError(Exception):
    """Raised for malformed, tampered, expired or mismatched cursors."""

    def __init__(self, message: str, code: str = 'invalid_cursor'):
        super().__init__(message)
        self.code = code


def verify_cursor(token: str, kind: Optional[str] = None,
                  expected: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    Verify and decode a cursor. Returns the canonical payload dict
    (``state``, ``binding``, optional version pins).

    ``expected`` mirrors the TS ``ExpectedCursorContext``:
    ``application_id`` and ``session_id`` are always compared; other keys
    (``tenant_id``, ``principal_id``, ``document_id``,
    ``document_version_id``, ``index_version_id``) are compared when present.

    Raises ``CursorError`` — ``code`` is one of ``invalid_cursor``,
    ``cursor_expired``, ``forbidden`` (binding/version mismatch).
    """
    if not token or not isinstance(token, str):
        raise CursorError('empty cursor')
    parts = token.split('.')
    if len(parts) != 3:
        raise CursorError('malformed cursor')
    prefix, payload_b64, sig = parts
    # Signed head is '<kind>v<N>.<payload_b64>' — the first two segments.
    head = f'{prefix}.{payload_b64}'
    # Kinds may contain no 'v' ambiguity: prefix is exactly '<kind>v<N>'.
    token_kind = None
    version = None
    for k in sorted(_KINDS, key=len, reverse=True):
        p = f'{k}v'
        if prefix.startswith(p):
            try:
                version = int(prefix[len(p):])
                token_kind = k
                break
            except ValueError:
                continue
    if token_kind is None or version is None:
        raise CursorError('malformed cursor')
    if version != CURSOR_VERSION:
        raise CursorError('unsupported cursor version')
    if kind and token_kind != kind:
        raise CursorError('cursor kind mismatch')
    if not hmac.compare_digest(_sign(head), sig):
        raise CursorError('cursor signature mismatch')
    try:
        payload = json.loads(_b64d(payload_b64))
    except Exception as exc:  # noqa: BLE001
        raise CursorError('cursor payload undecodable') from exc
    if not isinstance(payload, dict) or not isinstance(payload.get('state'), dict):
        raise CursorError('cursor payload malformed')
    binding = payload.get('binding') or {}
    if not isinstance(binding, dict):
        raise CursorError('cursor payload malformed')

    # Expiry — binding.expires_at is authoritative (ISO-8601, 'Z' allowed).
    expires_at = binding.get('expires_at')
    try:
        exp_dt = datetime.fromisoformat(str(expires_at).replace('Z', '+00:00'))
        if exp_dt.tzinfo is None:
            exp_dt = exp_dt.replace(tzinfo=timezone.utc)
        if exp_dt <= datetime.now(timezone.utc):
            raise CursorError('cursor expired', code='cursor_expired')
    except CursorError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise CursorError('cursor expiry undecodable') from exc

    # Binding / version-pin checks — mirror verifyCursorToken semantics.
    if expected:
        for key in ('application_id', 'session_id'):
            want = expected.get(key)
            if want is not None and binding.get(key) != want:
                raise CursorError(f'cursor binding mismatch: {key}',
                                  code='forbidden')
        for key in ('tenant_id', 'principal_id'):
            want = expected.get(key)
            if want is not None and binding.get(key) != want:
                raise CursorError(f'cursor binding mismatch: {key}',
                                  code='forbidden')
        for key in ('document_id', 'document_version_id', 'index_version_id'):
            want = expected.get(key)
            if want is not None and payload.get(key) != want:
                raise CursorError(f'cursor version pin mismatch: {key}',
                                  code='forbidden')
    return payload


def cursor_state(token: str, kind: str,
                 expected: Dict[str, Any]) -> Dict[str, Any]:
    """Convenience: verify and return only the resumable state dict."""
    payload = verify_cursor(token, kind=kind, expected=expected)
    state = payload.get('state')
    return state if isinstance(state, dict) else {}
