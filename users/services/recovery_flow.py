"""
users/services/recovery_flow.py

Shared account-recovery (password reset via 2FA / single-use recovery code)
state machine used by BOTH the legacy HTML views
(users.views.password_recovery_*) and the JSON auth API
(users.api_auth). One implementation guarantees the two surfaces expose
identical challenge semantics.

Enumeration resistance (WP2.2 / approved WP2.1 deferral remediation):
    `begin_recovery` NEVER reveals whether the submitted username exists or
    whether the account has 2FA enabled. Every non-empty username produces a
    pending challenge session; ineligible accounts get a sentinel pending
    record that behaves identically at the verify stage (same invalid-code
    responses, same attempt counting, same lockout) but can never produce a
    reset grant.

    Public outcome of begin/verify is therefore independent of account
    existence, 2FA enrollment, or configured recovery methods. Residual
    timing differences (a real TOTP verify vs. a dummy comparison for the
    sentinel path) are microseconds-scale and are documented, not hidden.

Session keys (contract — do not rename without updating both callers):
    _pw_recovery_user_id        – pk of eligible user, or -1 sentinel (ineligible)
    _pw_recovery_ts             – unix timestamp of challenge creation
    _pw_recovery_attempts       – failed verify attempts in this challenge
    _pw_recovery_ineligible     – True when the challenge is a sentinel
    _pw_recovery_display        – username string to echo back to the client
    _pw_reset_grant_user_id     – pk bound to the single-use reset grant
    _pw_reset_grant_ts          – grant creation timestamp
    _pw_reset_grant_token       – opaque grant secret (session-bound)
"""
import hmac
import logging
import secrets
import time

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.cache import cache
from django.core.exceptions import ValidationError

logger = logging.getLogger('users.auth')

User = get_user_model()

RECOVERY_TIMEOUT = 900        # pending challenge lifetime (15 min)
GRANT_TIMEOUT = 900           # reset-grant lifetime after verification
MAX_ATTEMPTS = 5              # wrong codes before the challenge is revoked
IDENTIFY_LIMIT = 10           # recovery/start attempts per IP per window
IDENTIFY_WINDOW = 300         # seconds

# Sentinel user id: real primary keys are positive, so -1 can never resolve.
INELIGIBLE_USER_ID = -1

_IDENTIFY_CACHE_PREFIX = 'vasto:ratelimit:pwidentify:'

_RECOVERY_KEYS = (
    '_pw_recovery_user_id', '_pw_recovery_ts', '_pw_recovery_attempts',
    '_pw_recovery_ineligible', '_pw_recovery_display',
)
_GRANT_KEYS = ('_pw_reset_grant_user_id', '_pw_reset_grant_ts', '_pw_reset_grant_token')


def _client_ip(request):
    xff = request.META.get('HTTP_X_FORWARDED_FOR')
    if xff:
        return xff.split(',')[0].strip()
    return request.META.get('REMOTE_ADDR', 'unknown')


def identify_rate_limited(request):
    """Atomic fixed-window limiter shared by HTML and JSON recovery starts.

    Returns True when the caller has exceeded IDENTIFY_LIMIT attempts in the
    current IDENTIFY_WINDOW window. Uses cache.add/incr so concurrent
    requests cannot lose increments; backends without atomic incr fall back
    to a non-atomic get/set (locmem in tests).
    """
    ip = _client_ip(request)
    key = f'{_IDENTIFY_CACHE_PREFIX}{ip}'
    cache.add(key, 0, timeout=IDENTIFY_WINDOW)
    try:
        attempts = cache.incr(key)
    except (ValueError, NotImplementedError):
        attempts = cache.get(key, 0) + 1
        cache.set(key, attempts, timeout=IDENTIFY_WINDOW)
    if attempts > IDENTIFY_LIMIT:
        logger.warning(
            f"[SECURITY-RATELIMIT] BLOCKED: Password recovery lookup rate limit "
            f"exceeded for IP={ip}"
        )
        return True
    return False


def clear_recovery_pending(request):
    for key in _RECOVERY_KEYS:
        request.session.pop(key, None)


def clear_reset_grant(request):
    for key in _GRANT_KEYS:
        request.session.pop(key, None)


def clear_all(request):
    clear_recovery_pending(request)
    clear_reset_grant(request)


def begin_recovery(request, username):
    """Start (or uniformly simulate) a recovery challenge.

    Returns 'started'. The public result is identical whether the account
    exists, lacks 2FA, or does not exist at all — only internal session state
    differs. Callers must NOT branch on account existence for the response.
    """
    clean = (username or '').strip()
    clear_recovery_pending(request)
    clear_reset_grant(request)

    target_user = User.objects.filter(username__iexact=clean).first() if clean else None
    eligible = bool(target_user) and _two_factor_enabled(target_user)

    if eligible:
        user_id = target_user.pk
        display = target_user.username
    else:
        user_id = INELIGIBLE_USER_ID
        display = clean[:150]

    request.session['_pw_recovery_user_id'] = user_id
    request.session['_pw_recovery_ts'] = int(time.time())
    request.session['_pw_recovery_attempts'] = 0
    request.session['_pw_recovery_ineligible'] = not eligible
    request.session['_pw_recovery_display'] = display

    # Uniform audit logging: never log whether the account was eligible.
    logger.info(
        f"[SECURITY-RECOVERY] INITIATED: recovery challenge created from "
        f"IP={_client_ip(request)}"
    )
    return 'started'


def _two_factor_enabled(user):
    from users.services import two_factor_service
    return two_factor_service.is_two_factor_enabled(user)


def pending_state(request):
    """Return pending challenge dict, 'expired', or None."""
    user_id = request.session.get('_pw_recovery_user_id')
    if not user_id:
        return None
    ts = request.session.get('_pw_recovery_ts', 0)
    if int(time.time()) - int(ts) > RECOVERY_TIMEOUT:
        clear_recovery_pending(request)
        return 'expired'
    return {
        'user_id': int(user_id),
        'ts': int(ts),
        'attempts': int(request.session.get('_pw_recovery_attempts', 0)),
        'ineligible': bool(request.session.get('_pw_recovery_ineligible')),
        'display': request.session.get('_pw_recovery_display', ''),
    }


def attempts_exceeded(state):
    return state['attempts'] >= MAX_ATTEMPTS


def verify_code(request, state, code):
    """Verify a TOTP or recovery code against the pending challenge.

    Returns one of: 'verified', 'invalid', 'locked', 'expired'.
    Ineligible (sentinel) challenges always return 'invalid' until locked —
    identical observable behavior to a wrong code on a real account.
    """
    if attempts_exceeded(state):
        clear_recovery_pending(request)
        return 'locked'

    clean_code = (code or '').strip()
    verified = False
    used_recovery_code = False

    if state['ineligible'] or state['user_id'] == INELIGIBLE_USER_ID:
        # Sentinel path: burn the same attempt budget with a constant-work
        # dummy comparison so response timing stays in the same class as a
        # real TOTP/recovery-code verification.
        hmac.compare_digest(str(clean_code).encode(), b'0' * 64)
    else:
        user = User.objects.filter(pk=state['user_id']).first()
        if user is None:
            clear_recovery_pending(request)
            return 'expired'
        from users.services import two_factor_service, recovery_code_service
        if two_factor_service.verify_totp(user, clean_code):
            verified = True
        elif recovery_code_service.consume_recovery_code(user, clean_code):
            verified = True
            used_recovery_code = True

    if not verified:
        attempts = state['attempts'] + 1
        request.session['_pw_recovery_attempts'] = attempts
        logger.warning(
            f"[SECURITY-RECOVERY] FAILED: invalid recovery code "
            f"(attempt {attempts}/{MAX_ATTEMPTS}) from IP={_client_ip(request)}"
        )
        return 'invalid'

    if state['ineligible'] or state['user_id'] == INELIGIBLE_USER_ID:
        # Unreachable: sentinel never verifies. Defensive only.
        return 'invalid'

    user = User.objects.get(pk=state['user_id'])
    clear_recovery_pending(request)
    grant_token = secrets.token_urlsafe(32)
    request.session['_pw_reset_grant_user_id'] = user.pk
    request.session['_pw_reset_grant_ts'] = int(time.time())
    request.session['_pw_reset_grant_token'] = grant_token

    logger.info(
        f"[SECURITY-RECOVERY] VERIFIED: user '{user.username}' identity verified "
        f"via {'Recovery Code' if used_recovery_code else 'TOTP'} from "
        f"IP={_client_ip(request)}. Reset grant issued."
    )
    return 'verified'


def grant_state(request):
    """Return the bound user for a valid, unexpired grant, else None.

    A grant is single-use: it is cleared by complete_password_reset (or by
    expiry checks in pending_grant_state). Callers must not consume it twice.
    """
    user_id = request.session.get('_pw_reset_grant_user_id')
    token = request.session.get('_pw_reset_grant_token')
    ts = request.session.get('_pw_reset_grant_ts', 0)
    if not user_id or not token:
        return None
    if int(time.time()) - int(ts) > GRANT_TIMEOUT:
        clear_reset_grant(request)
        return None
    user = User.objects.filter(pk=user_id).first()
    if user is None:
        clear_reset_grant(request)
        return None
    return user


def complete_password_reset(request, user, new_password, confirm_password=None):
    """Set the new password, consume the grant, and revoke prior sessions.

    Returns a list of human-readable error strings (empty on success).
    On success every other session/device for the account is revoked so a
    stolen session cannot survive a recovery-driven password change.
    """
    errors = []
    if not new_password:
        errors.append('Please enter a new password.')
    elif confirm_password is not None and new_password != confirm_password:
        errors.append('The two password fields did not match.')
    else:
        try:
            validate_password(new_password, user=user)
        except ValidationError as exc:
            errors.extend(exc.messages)
    if errors:
        return errors

    user.set_password(new_password)
    user.save(update_fields=['password'])
    clear_reset_grant(request)

    # Revoke all existing sessions for the account — the recovering client is
    # anonymous, so no current session needs preserving. Broadcast the revoked
    # keys so open tabs drop immediately instead of discovering it lazily.
    try:
        from users.services.session_service import revoke_all_user_sessions
        from users.services.device_alert_service import (
            dispatch_force_logout, revoke_session_keys,
        )
        doomed_keys = revoke_session_keys(user)
        revoked = revoke_all_user_sessions(user)
        dispatch_force_logout(user.pk, doomed_keys)
        logger.info(
            f"[SECURITY-RECOVERY] SUCCESS: password reset for user '{user.username}' "
            f"from IP={_client_ip(request)}; {revoked} prior session(s) revoked"
        )
    except Exception as exc:  # never fail the reset on revocation plumbing
        logger.error(f"[SECURITY-RECOVERY] session revocation after reset failed: {exc}")

    return []
