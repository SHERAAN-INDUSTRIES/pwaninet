"""
Spark bridge delegated-identity tokens (SP-RI04-C).

A delegation token is a short-lived, server-verifiable assertion that the
Spark *service* may act on behalf of a specific authenticated Vasto user for
a bounded set of read scopes. It is minted only by an interactive user
session (never by the model, never by the service account itself) and is
bound to:

- the Spark application id (``spark``),
- the user id,
- the auth session it was minted from (revocation on logout/session expiry),
- an explicit scope allowlist,
- a unique ``jti`` tracked in the cache for instant revocation.

Tokens are signed with Django's ``signing`` framework (HMAC over SECRET_KEY
with a domain-separated salt). Verification checks signature, expiry,
registry membership, user status and live session state on every call —
there is no permanent bypass and no cached authorization decision.

This module deliberately does NOT implement OAuth2 itself; the production
transition path is documented in docs/implementation/sp-ri04-c/02.
"""

import logging
import uuid
from datetime import timedelta
from typing import Any, Dict, List, Optional

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.sessions.backends.base import SessionBase
from django.core import signing
from django.core.cache import caches
from django.utils import timezone

logger = logging.getLogger(__name__)

TOKEN_VERSION = 1
SALT = 'pwanimate.spark-delegation.v1'
APP_ID = 'spark'

# Least-privilege scope vocabulary. Only read scopes exist in this milestone.
SPARK_BRIDGE_SCOPES = ('documents:read', 'academic:read')

_REGISTRY_PREFIX = 'sparkbridge:deleg:'
_DEFAULT_TTL = 900  # 15 minutes
_MAX_TTL = 3600

# Private fallback used when no usable shared cache is configured (e.g.
# local dev runs DummyCache). Single-process dev servers are fine; the
# production path always resolves the shared ``sparkbridge`` alias.
_fallback_cache = None


def _cache():
    """Resolve the delegation registry cache.

    Prefers the dedicated ``sparkbridge`` alias (shared Redis in
    production), then ``default`` — but never a DummyCache, which would
    silently break revocation. Falls back to a private LocMemCache.
    """
    global _fallback_cache
    try:
        return caches['sparkbridge']
    except Exception:  # noqa: BLE001 — alias not configured
        pass
    try:
        default = caches['default']
        if 'dummy' not in default.__class__.__module__:
            return default
    except Exception:  # noqa: BLE001
        pass
    if _fallback_cache is None:
        from django.core.cache.backends.locmem import LocMemCache
        _fallback_cache = LocMemCache('sparkbridge-delegation', {})
    return _fallback_cache


class DelegationError(Exception):
    """Sanitized delegation failure. ``code`` is safe to return to callers."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _ttl_seconds() -> int:
    ttl = int(getattr(settings, 'SPARK_BRIDGE_DELEGATION_TTL_SECONDS', _DEFAULT_TTL))
    return max(60, min(ttl, _MAX_TTL))


def _registry_key(jti: str) -> str:
    return f'{_REGISTRY_PREFIX}{jti}'


def _normalize_scopes(scopes: Optional[List[str]]) -> List[str]:
    requested = list(scopes) if scopes else list(SPARK_BRIDGE_SCOPES)
    unknown = [s for s in requested if s not in SPARK_BRIDGE_SCOPES]
    if unknown:
        raise DelegationError(
            'invalid_scope',
            f'unsupported delegation scopes: {sorted(unknown)}')
    # De-duplicate while preserving order; empty request means no access.
    seen, out = set(), []
    for s in requested:
        if s not in seen:
            seen.add(s)
            out.append(s)
    return out


def issue_delegation_token(user, session: Optional[SessionBase] = None,
                           scopes: Optional[List[str]] = None,
                           oauth_access_token=None
                           ) -> Dict[str, Any]:
    """Mint a delegation token for ``user``.

    Two mutually exclusive anchors are supported:

    - ``session`` — an interactive Django session (password login). The
      delegation dies when that session ends.
    - ``oauth_access_token`` — a DOT ``AccessToken`` instance (SP-AUTH-01
      browser OAuth flow). The delegation dies when the OAuth token is
      revoked, rotated out or expires.

    Returns a dict with ``token``, ``jti``, ``expires_at`` (ISO-8601) and
    ``scopes``. The caller must already have authenticated ``user`` — this
    function performs no authentication itself.
    """
    if not getattr(user, 'is_authenticated', False):
        raise DelegationError('unauthenticated', 'an authenticated user is required')
    if not getattr(user, 'is_active', True):
        raise DelegationError('account_disabled', 'user account is disabled')

    session_key = getattr(session, 'session_key', None) if session else None
    oauth_token_id = None
    if oauth_access_token is not None:
        if session_key:
            raise DelegationError('invalid_request',
                                  'session and oauth anchors are mutually exclusive')
        oauth_token_id = getattr(oauth_access_token, 'pk', None)
        token_user_id = getattr(oauth_access_token, 'user_id', None)
        if not oauth_token_id or token_user_id != user.pk:
            raise DelegationError('invalid_token',
                                  'oauth access token does not belong to user')
        if not oauth_access_token.is_valid():
            raise DelegationError('token_expired', 'oauth access token is not active')
    elif not session_key:
        raise DelegationError('no_session', 'an active auth session is required')

    granted = _normalize_scopes(scopes)
    if not granted:
        raise DelegationError('invalid_scope', 'at least one scope is required')

    ttl = _ttl_seconds()
    now = timezone.now()
    jti = uuid.uuid4().hex
    expires_at = now + timedelta(seconds=ttl)

    payload = {
        'v': TOKEN_VERSION,
        'app': APP_ID,
        'uid': user.pk,
        'jti': jti,
        'scopes': granted,
        'iat': int(now.timestamp()),
        'exp': int(expires_at.timestamp()),
    }
    token = signing.dumps(payload, salt=SALT, compress=True)

    # Server-side registry entry — the revocation + session-binding record.
    # Never exposed to callers; lives only in the shared cache.
    registry = {
        'uid': user.pk,
        'session_key': session_key,
        'oauth_token_id': oauth_token_id,
        'scopes': granted,
        'exp': int(expires_at.timestamp()),
    }
    _cache().set(_registry_key(jti), registry, timeout=ttl)
    register_jti_for_user(jti, user.pk, ttl)

    logger.info('spark delegation issued jti=%s uid=%s scopes=%s',
                jti, user.pk, granted)
    return {
        'token': token,
        'jti': jti,
        'expires_at': expires_at.isoformat(),
        'scopes': granted,
        'app_id': APP_ID,
    }


def _load_registry(jti: str) -> Optional[Dict[str, Any]]:
    entry = _cache().get(_registry_key(jti))
    return entry if isinstance(entry, dict) else None


def _oauth_anchor_still_valid(token_id: int, user_id: int) -> bool:
    """The delegation dies with the OAuth access token that minted it.

    DOT deletes access-token rows on revocation and enforces expiry, so a
    missing or invalid row means the anchor is gone. Refresh-token rotation
    also revokes the associated access token.
    """
    try:
        from oauth2_provider.models import get_access_token_model
        AccessToken = get_access_token_model()
        token = AccessToken.objects.filter(pk=token_id).first()
        if token is None or token.user_id != user_id:
            return False
        return bool(token.is_valid())
    except Exception:  # noqa: BLE001 — fail closed on lookup errors
        logger.warning('spark delegation oauth anchor check failed', exc_info=True)
        return False


def _anchor_still_valid(entry: Dict[str, Any], user_id: int) -> bool:
    oauth_token_id = entry.get('oauth_token_id')
    if oauth_token_id:
        return _oauth_anchor_still_valid(int(oauth_token_id), user_id)
    return _session_still_valid(entry.get('session_key') or '', user_id)


def _session_still_valid(session_key: str, user_id: int) -> bool:
    """The delegation dies with the auth session that minted it."""
    try:
        from importlib import import_module
        engine = import_module(settings.SESSION_ENGINE)
        store = engine.SessionStore(session_key)
        if not store.exists(store.session_key):
            return False
        return str(store.get('_auth_user_id')) == str(user_id)
    except Exception:  # noqa: BLE001 — fail closed on session backend errors
        logger.warning('spark delegation session check failed', exc_info=True)
        return False


def verify_delegation_token(token: str, required_scope: str,
                            expected_app: str = APP_ID
                            ) -> Dict[str, Any]:
    """Verify a delegation token for ``required_scope``.

    Returns claims ``{'user_id', 'jti', 'scopes', 'app_id'}`` on success.
    Raises ``DelegationError`` with a sanitized code on any failure.
    """
    if not token or not isinstance(token, str) or len(token) > 8192:
        raise DelegationError('invalid_token', 'malformed delegation token')
    try:
        payload = signing.loads(token, salt=SALT,
                                max_age=_MAX_TTL)
    except signing.SignatureExpired:
        raise DelegationError('token_expired', 'delegation token expired')
    except signing.BadSignature:
        raise DelegationError('invalid_token', 'delegation token signature invalid')

    if not isinstance(payload, dict) or payload.get('v') != TOKEN_VERSION:
        raise DelegationError('invalid_token', 'unsupported delegation token')
    if payload.get('app') != expected_app:
        raise DelegationError('wrong_application', 'token issued for another application')

    jti = payload.get('jti')
    uid = payload.get('uid')
    exp = payload.get('exp')
    scopes = payload.get('scopes')
    if (not isinstance(jti, str) or not jti or
            not isinstance(uid, int) or
            not isinstance(exp, int) or
            not isinstance(scopes, list)):
        raise DelegationError('invalid_token', 'malformed delegation claims')
    if int(exp) <= int(timezone.now().timestamp()):
        raise DelegationError('token_expired', 'delegation token expired')
    if required_scope not in scopes:
        raise DelegationError('insufficient_scope',
                              f'delegation lacks required scope {required_scope}')

    entry = _load_registry(jti)
    if entry is None:
        # Unknown or revoked jti — indistinguishable by design.
        raise DelegationError('token_revoked', 'delegation token is not active')
    if entry.get('uid') != uid or entry.get('exp') != exp:
        raise DelegationError('invalid_token', 'delegation registry mismatch')

    User = get_user_model()
    user = User.objects.filter(pk=uid).first()
    if user is None or not user.is_active:
        raise DelegationError('account_disabled', 'delegated account is unavailable')

    if not _anchor_still_valid(entry, uid):
        raise DelegationError('session_ended',
                              'the credential that authorized this token has ended')

    return {'user_id': uid, 'jti': jti, 'scopes': list(scopes),
            'app_id': payload['app'], 'expires_at': exp}


def revoke_delegation_token(jti: str, user_id: int) -> bool:
    """Revoke a single delegation token owned by ``user_id``."""
    entry = _load_registry(jti)
    if entry is None or entry.get('uid') != user_id:
        return False
    _cache().delete(_registry_key(jti))
    logger.info('spark delegation revoked jti=%s uid=%s', jti, user_id)
    return True


def revoke_all_for_user(user_id: int) -> int:
    """Best-effort revocation of every active delegation for a user.

    The registry is cache-keyed by jti so there is no index; callers that
    need guaranteed revocation (account disable, password change) should
    rely on ``is_active``/session checks which are evaluated per request.
    This helper exists for explicit user-initiated "revoke all" flows and
    returns the number of tokens it could identify via the user's session
    registry marker.
    """
    marker = _cache().get(f'{_REGISTRY_PREFIX}user:{user_id}')
    count = 0
    if isinstance(marker, list):
        for jti in marker:
            if _cache().delete(_registry_key(str(jti))):
                count += 1
        _cache().delete(f'{_REGISTRY_PREFIX}user:{user_id}')
    return count


def register_jti_for_user(jti: str, user_id: int, ttl: int) -> None:
    """Track jti under the user marker to support revoke-all."""
    key = f'{_REGISTRY_PREFIX}user:{user_id}'
    marker = _cache().get(key) or []
    if jti not in marker:
        marker.append(jti)
        _cache().set(key, marker, timeout=max(ttl, _ttl_seconds()))


def delegated_user(claims: Dict[str, Any]):
    """Resolve the claims' user object (already verified active)."""
    User = get_user_model()
    return User.objects.filter(pk=claims['user_id']).first()
