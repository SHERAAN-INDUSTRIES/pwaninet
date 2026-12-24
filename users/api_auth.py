"""
users/api_auth.py — additive JSON authentication contracts under /api/v1/auth/.

These endpoints expose the EXISTING Django authentication flows (session
cookies + CSRF, PwaniAuthenticationForm/PwaniSignupForm, the shared
users.services.auth_challenge / recovery_flow / session_service state
machines) to the React frontend. They do not replace or bypass the legacy
HTML views; both surfaces share the same services and session-key contract.

Response conventions (see docs/react-migration/wp2/wp2.2/AUTH_API_CONTRACT.md):
  * Success → 200 + {"state": ...} payloads; no redirects, no HTML.
  * Failure → 4xx/5xx + {"error": {"code": ..., "message": ...}} JSON.
  * Every response is Cache-Control: private, no-store.
  * Unsafe methods require the Django CSRF token (X-CSRFToken header or
    form field) exactly like the rest of the site; anonymous callers obtain
    one from GET /api/v1/auth/csrf/.
"""
import json
import logging

from django.contrib.auth import (
    get_user_model, login as django_auth_login, logout as django_auth_logout,
)
from django.core.cache import cache
from django.http import QueryDict
from django.urls import reverse
from django.utils.encoding import force_str
from django.utils.http import urlsafe_base64_decode
from django.views.decorators.http import require_GET, require_POST

from users.forms import PwaniAuthenticationForm, PwaniSignupForm
from users.models import BRANDING_CACHE_KEY
from users.services import auth_challenge, recovery_flow
from users.views import (
    _safe_login_next, _login_url_with_next, get_client_ip,
)

logger = logging.getLogger('users.auth')
User = get_user_model()

# ──────────────────────────────────────────────────────────────────────────────
# Response helpers
# ──────────────────────────────────────────────────────────────────────────────

def _json(data, status=200):
    from django.http import JsonResponse
    response = JsonResponse(data, status=status)
    response['Cache-Control'] = 'private, no-store'
    response['Vary'] = 'Cookie'
    return response


def _error(code, message, status=400, **extra):
    payload = {'error': {'code': code, 'message': message}}
    payload['error'].update(extra)
    return _json(payload, status=status)


def _body(request):
    """Return request parameters as a plain dict (JSON body or form POST)."""
    if request.content_type == 'application/json' or (
            request.body and not request.POST):
        try:
            parsed = json.loads(request.body or b'{}')
            if isinstance(parsed, dict):
                return parsed
        except (ValueError, TypeError):
            pass
    return dict(request.POST.items())


def _account_payload(user):
    """Minimum identity surface — never session keys, hashes, or secrets."""
    return {
        'id': str(user.pk),
        'username': user.username,
        'display_name': user.get_full_name() or user.username,
        'first_name': user.first_name or '',
        'email_verified': bool(getattr(user, 'email_verified', False)),
    }


def _challenge_payload(state):
    return {
        'type': 'two_factor',
        'methods': ['totp', 'recovery_code'],
        'challenge_id': state.get('challenge_id', ''),
    }


# VPERF-E4: the hero payload is public, user-independent branding. The
# random-set selection is preserved but resolved at most once per TTL
# instead of once per session poll. LocMemCache is process-local, so the
# choice resets on restart — same effective behavior as before for admins
# rotating the showcase (bounded staleness of _BRANDING_TTL seconds).
_BRANDING_TTL = 300


def _branding_payload():
    """Public auth-page branding: the admin-managed login showcase imagery.

    A deterministic active HeroShowcaseSet is selected (not random). Exactly
    one set must have ``is_active`` True; if multiple are active the first by
    ``id`` is used. If none are active the fallbacks below are used. The set
    is chosen per request exactly like the HTML view, bounded by the cache TTL.
    """
    try:
        from django.core.cache import cache
        cached = cache.get(BRANDING_CACHE_KEY)
        if cached is not None:
            return cached
    except Exception:
        cached = None
    from users.models import HeroShowcaseSet
    # Deterministic selection: first active set by id, not random.
    # If multiple active records exist (legacy), use the lowest id to avoid
    # silently switching on every request. If none are active, hero is None
    # and static fallbacks are used.
    hero = (
        HeroShowcaseSet.objects.filter(is_active=True)
        .order_by("id")
        .first()
    )

    def _url(field, fallback):
        image = getattr(hero, field, None) if hero else None
        if image:
            try:
                return image.url
            except Exception:
                # A storage/CDN misconfiguration must not take down the public
                # session endpoint. The static placeholder keeps the page
                # usable and the traceback makes the failure visible.
                logger.exception(
                    "Hero showcase image %s unavailable; using fallback", field
                )
        return fallback

    payload = {
        'hero': {
            'doc_repo': _url('doc_repo', '/static/images/default_group.jpg'),
            'pwanimate': _url(
                'pwanimate', '/static/images/pwanimate/pwanimate.png'),
            'center_reel': _url(
                'center_reel', '/static/images/default_cover.jpg'),
            'pwani_gate': _url(
                'pwani_gate', '/static/images/group_profile.jpg'),
        },
    }
    try:
        from django.core.cache import cache
        cache.set(BRANDING_CACHE_KEY, payload, timeout=_BRANDING_TTL)
    except Exception:
        pass
    return payload


def _session_state(request):
    """Current authentication state as a plain dict (shared by payload + merges)."""
    if request.user.is_authenticated:
        state = {
            'state': 'authenticated',
            'account': _account_payload(request.user),
            'has_completed_onboarding': bool(
                getattr(request.user, 'has_completed_onboarding', False)),
            'just_onboarded': bool(request.session.get('just_onboarded')),
        }
    else:
        challenge = auth_challenge.pending_state(request)
        if isinstance(challenge, dict):
            state = {
                'state': 'challenge_pending',
                'challenge': _challenge_payload(challenge),
            }
        else:
            state = {'state': 'anonymous'}
    state['branding'] = _branding_payload()
    return state


def _session_payload(request):
    """Current authentication state for GET /session/ and post-transition replies."""
    return _json(_session_state(request))


def _fixed_window_limited(request, key, limit, window):
    """Atomic fixed-window counter shared shape with recovery_flow's limiter."""
    full_key = f'vasto:ratelimit:{key}:{get_client_ip(request)}'
    cache.add(full_key, 0, timeout=window)
    try:
        attempts = cache.incr(full_key)
    except (ValueError, NotImplementedError):
        attempts = cache.get(full_key, 0) + 1
        cache.set(full_key, attempts, timeout=window)
    return attempts > limit


# ──────────────────────────────────────────────────────────────────────────────
# Maintenance status API
# ──────────────────────────────────────────────────────────────────────────────

from django.contrib.contenttypes.models import ContentType


def _maintenance_lock_to_dict(lock: dict) -> dict:
    """Convert a PageMaintenance values()-dict to the API response dict.

    The ``lock`` argument is expected to contain keys returned by
    ``PageMaintenance.objects.values()``: ``name``, ``path_prefix``,
    ``headline``, ``message``, ``eta``, ``show_eta``.
    """
    eta_display = None
    retry_after = 3600
    et = lock.get("eta")
    if et:
        from django.utils import timezone
        local_eta = timezone.localtime(et)
        eta_display = local_eta.strftime("%d %b · %H:%M %Z").strip()
        retry_after = max(int((et - timezone.now()).total_seconds()), 60)
    return {
        "name": lock["name"],
        "path_prefix": lock["path_prefix"],
        "headline": lock["headline"],
        "message": lock["message"],
        "eta": et.isoformat() if et else None,
        "show_eta": lock["show_eta"],
        "eta_display": eta_display,
        "retry_after": retry_after,
    }


def auth_maintenance_locks(request):
    """Return all currently active maintenance locks.

    GET /api/v1/auth/maintenance/locks/
    Returns 200 with a JSON list of active locks, or 200 with an empty
    list if no locks are active. Cache-Control: private, no-store.
    Staff and superusers always see an empty list (bypass).
    """
    user = getattr(request, "user", None)
    if user is not None and (user.is_staff or user.is_superuser):
        return _json({"locks": []})
    from admin_dashboard.models import PageMaintenance
    locks = list(
        PageMaintenance.objects.filter(is_active=True).values(
            "name", "path_prefix", "headline", "message", "eta", "show_eta"
        )
    )
    result = [_maintenance_lock_to_dict(lock) for lock in locks]
    return _json({"locks": result})


# ──────────────────────────────────────────────────────────────────────────────
# CSRF bootstrap + session state
# ──────────────────────────────────────────────────────────────────────────────

@require_GET
def auth_csrf(request):
    """Issue/refresh the CSRF token for cookie-less API clients.

    Returns the token in the JSON body AND sets the standard Django CSRF
    cookie via get_token(); clients may send it back as the X-CSRFToken
    header or the csrfmiddlewaretoken field. GET is safe — it mutates no
    server state beyond issuing the token cookie.
    """
    from django.middleware.csrf import get_token
    token = get_token(request)
    return _json({'csrfToken': token})


@require_GET
def auth_google_config(request):
    from django.conf import settings
    return _json({
        'clientId': settings.GOOGLE_WEB_CLIENT_ID if settings.GOOGLE_LOGIN_ENABLED else '',
    })


@require_GET
def auth_session(request):
    """Return the current authentication state (anonymous / challenge / authenticated)."""
    return _session_payload(request)


# ──────────────────────────────────────────────────────────────────────────────
# Login / logout / registration
# ──────────────────────────────────────────────────────────────────────────────

_LOGIN_LIMIT = 30
_LOGIN_WINDOW = 300


@require_POST
def auth_login(request):
    """JSON login. Shares PwaniAuthenticationForm + the 2FA challenge machine
    with the HTML login view. Never logs the user in before mandatory 2FA."""
    if request.user.is_authenticated:
        return _session_payload(request)

    if _fixed_window_limited(request, 'authlogin', _LOGIN_LIMIT, _LOGIN_WINDOW):
        logger.warning(f"[SECURITY-RATELIMIT] BLOCKED: auth login rate limit exceeded for IP={get_client_ip(request)}")
        response = _error('rate_limited',
                          'Too many sign-in attempts. Please wait a few minutes and try again.',
                          status=429)
        response['Retry-After'] = '300'
        return response

    data = _body(request)
    username = (data.get('username') or data.get('identifier') or '').strip()
    password = data.get('password') or ''
    if not username or not password:
        return _error('validation_failed', 'Username and password are required.', status=400,
                      fields={'username': ['This field is required.'],
                              'password': ['This field is required.']})

    form = PwaniAuthenticationForm(
        data={'username': username, 'password': password}, request=request,
    )
    if not form.is_valid():
        ip = get_client_ip(request)
        logger.warning(f"[AUTH-LOGIN] FAILED: API login failed for identifier='{username}' from IP={ip}")
        # Deliberately uniform: unknown account, wrong password and disabled
        # accounts are indistinguishable to the caller.
        return _error('invalid_credentials',
                      'Invalid username, email, or password.', status=401)

    user = form.get_user()
    ip = get_client_ip(request)
    logger.info(f"[AUTH-LOGIN] SUCCESS: API credentials verified for '{user.username}' (id={user.id}) from IP={ip}")

    next_url = _safe_login_next(request, data.get('next', ''))

    from users.services import two_factor_service
    if two_factor_service.is_two_factor_enabled(user):
        challenge_id = auth_challenge.stash_pending(
            request, user, next_url=next_url or reverse('posts:home'),
            device_id=data.get('device_id'),
            backend=getattr(user, 'backend', None),
        )
        logger.info(f"[SECURITY-2FA] CHALLENGE: API login pending 2FA for '{user.username}' from IP={ip}")
        return _json({
            'state': 'challenge_pending',
            'challenge': {
                'type': 'two_factor',
                'methods': ['totp', 'recovery_code'],
                'challenge_id': challenge_id,
            },
        })

    # No 2FA — complete login immediately (same post-steps as the HTML view).
    request.session.pop('registered_username', None)
    request.session.pop('_google_pending_link', None)
    request.session.pop('_google_pending_link_sub', None)
    request.session['_show_2fa_nudge'] = True
    django_auth_login(request, user, backend=getattr(user, 'backend', None) or 'users.backends.CaseInsensitiveAuthBackend')
    body = _session_state(request)
    body['next'] = next_url
    return _json(body)


@require_POST
def auth_logout(request):
    """JSON logout. CSRF-protected like every unsafe request; revokes the
    server-side session record via the user_logged_out signal."""
    if request.user.is_authenticated:
        django_auth_logout(request)
    auth_challenge.clear_pending(request)
    recovery_flow.clear_all(request)
    request.session.pop('_show_2fa_nudge', None)
    return _json({'state': 'anonymous'})


@require_POST
def auth_register(request):
    """JSON registration over PwaniSignupForm — identical validation, invite
    handling and post-registration session markers as the HTML view."""
    if request.user.is_authenticated:
        return _session_payload(request)

    data = _body(request)
    # Accept an invite token the same way the HTML flow does (?ref= / session).
    ref_token = data.get('ref') or data.get('invite_token') or request.session.get('invite_token')

    form_data = QueryDict(mutable=True)
    for key in ('username', 'password1', 'password2',
                'first_name', 'second_name', 'last_name'):
        value = data.get(key)
        if value is not None:
            form_data[key] = str(value)

    form = PwaniSignupForm(form_data)
    if not form.is_valid():
        return _error('validation_failed', 'Please correct the errors below.',
                      status=400, fields=form.errors.get_json_data())

    try:
        user = form.save()
    except Exception:
        logger.exception("[AUTH-REGISTER] API registration failed")
        return _error('server_error', 'Account creation failed. Please try again.', status=500)

    logger.info(f"[AUTH-REGISTER] SUCCESS: API user created id={user.id} username='{user.username}' from IP={get_client_ip(request)}")

    if ref_token:
        try:
            from users.services.invite_service import process_invite_conversion
            process_invite_conversion(ref_token, user)
            for key in ('invite_token', 'inviter_username', 'inviter_id'):
                request.session.pop(key, None)
        except Exception as exc:
            logger.warning(f"[AUTH-REGISTER] invite conversion failed: {exc}")

    request.session['registered_username'] = user.email or user.username

    next_url = _safe_login_next(request, data.get('next', ''))
    return _json({
        'state': 'registered',
        'next': _login_url_with_next(request, next_url),
    })


# ──────────────────────────────────────────────────────────────────────────────
# 2FA challenge
# ──────────────────────────────────────────────────────────────────────────────

@require_POST
def auth_2fa_verify(request):
    """Verify the pending login 2FA challenge (TOTP or single-use recovery code)."""
    data = _body(request)
    code = (data.get('code') or '').strip()

    state = auth_challenge.pending_state(request)
    if state is None:
        return _error('no_challenge', 'No authentication challenge is in progress.', status=400)
    if state == 'expired':
        return _error('challenge_expired', 'The authentication challenge has expired. Please log in again.', status=400)

    pending_user = auth_challenge.load_pending_user(request, state)
    if pending_user is None:
        return _error('challenge_expired', 'The authentication challenge is no longer valid.', status=400)

    if auth_challenge.attempts_exceeded(state):
        auth_challenge.clear_pending(request)
        logger.warning(
            f"[SECURITY-2FA] LOCKOUT: API challenge exceeded attempts for '{pending_user.username}' "
            f"from IP={get_client_ip(request)}"
        )
        return _error('too_many_attempts', 'Too many incorrect attempts. Please log in again.', status=429)

    if not code:
        return _error('validation_failed', 'A verification code is required.', status=400,
                      fields={'code': ['This field is required.']})

    verified, used_recovery_code = auth_challenge.verify_code(pending_user, code)
    if not verified:
        attempts = auth_challenge.register_failed_attempt(request, state)
        remaining = auth_challenge.MAX_ATTEMPTS - attempts
        logger.warning(
            f"[SECURITY-2FA] FAILED: invalid API 2FA code for '{pending_user.username}' "
            f"from IP={get_client_ip(request)} (attempt {attempts}/{auth_challenge.MAX_ATTEMPTS})"
        )
        return _error('invalid_code', 'Invalid verification code.', status=400,
                      remaining_attempts=remaining)

    next_url = _safe_login_next(request, state.get('next', ''))
    _, warnings = auth_challenge.complete_login(
        request, pending_user, state, used_recovery_code=used_recovery_code
    )
    logger.info(
        f"[AUTH-LOGIN] SUCCESS: '{pending_user.username}' completed API 2FA from IP={get_client_ip(request)}"
        + (" [RECOVERY CODE]" if used_recovery_code else "")
    )
    return _json({
        'state': 'authenticated',
        'account': _account_payload(pending_user),
        'next': next_url,
        'warnings': warnings,
    })


@require_POST
def auth_2fa_cancel(request):
    """Abandon the pending 2FA challenge (e.g. user backs out)."""
    had_pending = bool(request.session.get('_2fa_pending_user_id'))
    auth_challenge.clear_pending(request)
    return _json({'state': 'anonymous', 'cancelled': had_pending})


# ──────────────────────────────────────────────────────────────────────────────
# Account recovery (uniform, enumeration-resistant — see recovery_flow)
# ──────────────────────────────────────────────────────────────────────────────

@require_POST
def auth_recovery_start(request):
    """Begin a recovery challenge. Response is identical whether or not the
    account exists or has 2FA — challenge semantics are uniform by design."""
    data = _body(request)
    username = (data.get('username') or '').strip()
    if not username:
        return _error('validation_failed', 'Username is required.', status=400,
                      fields={'username': ['This field is required.']})

    if recovery_flow.identify_rate_limited(request):
        response = _error('rate_limited',
                          'Too many recovery attempts. Please wait 5 minutes before trying again.',
                          status=429)
        response['Retry-After'] = '300'
        return response

    recovery_flow.begin_recovery(request, username)
    return _json({'state': 'challenge_issued', 'challenge': {'type': 'recovery_2fa'}})


@require_POST
def auth_recovery_verify(request):
    """Verify the recovery challenge code; issues a single-use reset grant."""
    data = _body(request)
    code = (data.get('code') or '').strip()

    state = recovery_flow.pending_state(request)
    if state is None:
        return _error('no_challenge', 'No recovery challenge is in progress.', status=400)
    if state == 'expired':
        return _error('challenge_expired', 'The recovery challenge has expired. Please start over.', status=400)

    if recovery_flow.attempts_exceeded(state):
        recovery_flow.clear_recovery_pending(request)
        return _error('too_many_attempts', 'Too many incorrect attempts. Please start over.', status=429)

    if not code:
        return _error('validation_failed', 'A verification code is required.', status=400,
                      fields={'code': ['This field is required.']})

    outcome = recovery_flow.verify_code(request, state, code)
    if outcome == 'locked':
        return _error('too_many_attempts', 'Too many incorrect attempts. Please start over.', status=429)
    if outcome == 'expired':
        return _error('challenge_expired', 'The recovery challenge is no longer valid.', status=400)
    if outcome != 'verified':
        remaining = recovery_flow.MAX_ATTEMPTS - (state['attempts'] + 1)
        return _error('invalid_code', 'Invalid verification code.', status=400,
                      remaining_attempts=remaining)

    return _json({'state': 'reset_granted'})


@require_POST
def auth_recovery_reset(request):
    """Consume the reset grant: set a new password, revoke prior sessions."""
    data = _body(request)
    user = recovery_flow.grant_state(request)
    if user is None:
        return _error('invalid_grant',
                      'Your password reset authorization has expired. Please start over.',
                      status=400)

    errors = recovery_flow.complete_password_reset(
        request, user,
        new_password=data.get('new_password') or '',
        confirm_password=data.get('confirm_password'),
    )
    if errors:
        field_errors = {}
        if any('match' in e for e in errors):
            field_errors['confirm_password'] = errors
        elif any('password' in e.lower() for e in errors):
            field_errors['new_password'] = errors
        else:
            field_errors['new_password'] = errors
        return _error('validation_failed', 'Please correct the password errors.',
                      status=400, fields=field_errors)

    logger.info(f"[SECURITY-RECOVERY] SUCCESS: API password reset for '{user.username}' from IP={get_client_ip(request)}")
    return _json({'state': 'password_reset', 'next': _login_url_with_next(request, '')})


# ──────────────────────────────────────────────────────────────────────────────
# Email verification (non-blocking, signed-token protected)
# ──────────────────────────────────────────────────────────────────────────────

_EMAIL_RESEND_WINDOW = 120


@require_POST
def auth_email_resend(request):
    """Resend the verification email to the authenticated user.

    Uniform response regardless of verification state or mail delivery —
    the endpoint never becomes an account oracle (it only ever acts on the
    caller's own session).
    """
    if not request.user.is_authenticated:
        return _error('authentication_required', 'Authentication is required.', status=401)

    user = request.user
    cache_key = f'vasto:ratelimit:emailverify:{user.pk}'
    # cache.add is atomic: only the first request inside the window sends.
    should_send = cache.add(cache_key, 1, timeout=_EMAIL_RESEND_WINDOW)
    if should_send and getattr(user, 'email', ''):
        try:
            from users.services.email_verification_service import send_verification_email
            send_verification_email(user, request=request)
        except Exception as exc:
            logger.warning(f"[AUTH-EMAIL] resend failed for user {user.pk}: {exc}")
    return _json({'state': 'verification_sent'})


@require_GET
def auth_email_verify(request, uidb64, token):
    """Verify an email token (signed, single-purpose capability in the URL —
    the same contract as the legacy /users/verify-email/ link)."""
    try:
        uid = force_str(urlsafe_base64_decode(uidb64))
        user = User.objects.get(pk=uid)
    except (TypeError, ValueError, OverflowError, User.DoesNotExist):
        user = None

    from users.services.email_verification_service import verify_email_token
    if user is not None and verify_email_token(user, token):
        return _json({'state': 'verified'})
    # Uniform failure: never reveal whether the uid or token was the problem.
    return _error('invalid_token', 'The verification link is invalid or has expired.', status=400)


# ──────────────────────────────────────────────────────────────────────────────
# Device accounts + account switching
# ──────────────────────────────────────────────────────────────────────────────

def _request_device_id(request, data=None):
    device_id = request.headers.get('X-Device-ID')
    if not device_id and data:
        device_id = data.get('device_id')
    if not device_id:
        device_id = request.GET.get('device_id') or request.POST.get('device_id')
    return device_id


@require_GET
def auth_accounts(request):
    """List accounts bound to the caller's device (parity with the legacy
    account-switcher endpoint; requires an authenticated session)."""
    if not request.user.is_authenticated:
        return _error('authentication_required', 'Authentication is required.', status=401)

    device_id = _request_device_id(request)
    if not device_id:
        return _error('no_device', 'Unable to identify device.', status=400)

    from users.services.session_service import list_device_accounts
    from users.services.device_service import hash_device_id
    from users.models import DeviceAccount

    # Keep parity with the legacy view: ensure the current user is linked to
    # this device fingerprint so a later switch can persist their session.
    hashed = hash_device_id(device_id)
    try:
        current_da, created = DeviceAccount.objects.get_or_create(
            user=request.user,
            device_id=hashed,
            defaults={'session_key': request.session.session_key},
        )
        if not created and not current_da.session_key and request.session.session_key:
            current_da.session_key = request.session.session_key
            current_da.save(update_fields=['session_key', 'last_used'])
    except Exception as exc:
        logger.warning(f"[AUTH-API] could not link current user to device: {exc}")

    return _json({'accounts': list_device_accounts(device_id, current_user_id=request.user.id)})


@require_POST
def auth_account_switch(request):
    """Switch the session to another account bound to this device.

    Parity with users.views.switch_account_view: the device_id (header
    X-Device-ID or body field) is the bearer credential for the device's
    account list — it is NOT an authentication factor by itself, matching
    the existing product semantics. Works for anonymous callers exactly like
    the HTML endpoint.
    """
    data = _body(request)
    device_id = _request_device_id(request, data)
    account_id = data.get('account_id') or data.get('user_id')
    try:
        account_id = int(account_id)
    except (TypeError, ValueError):
        return _error('validation_failed', 'A valid account_id is required.', status=400,
                      fields={'account_id': ['A valid account id is required.']})

    from users.services.session_service import (
        DeviceSwitchError, perform_device_account_switch, set_session_cookie,
    )
    try:
        target_user, target_session = perform_device_account_switch(
            request, account_id, device_id
        )
    except DeviceSwitchError as exc:
        if exc.code == 'no_device':
            return _error('no_device', 'Unable to identify device.', status=400)
        return _error('account_not_available', 'Account not found on this device.', status=404)

    if not target_user.is_active:
        return _error('account_not_available', 'This account is disabled.', status=403)

    response = _json({
        'state': 'authenticated',
        'account': _account_payload(target_user),
    })
    return set_session_cookie(response, target_session)


@require_POST
def auth_account_remove(request):
    """Remove an account's binding from this device (parity with
    users.views.remove_account_from_device_view). The account itself is not
    deleted; device_id is the bearer credential, matching the legacy view."""
    data = _body(request)
    device_id = _request_device_id(request, data)
    if not device_id:
        return _error('no_device', 'Unable to identify device.', status=400)
    try:
        account_id = int(data.get('account_id') or data.get('user_id'))
    except (TypeError, ValueError):
        return _error('validation_failed', 'A valid account_id is required.', status=400,
                      fields={'account_id': ['A valid account id is required.']})

    # Prevent removing the currently active account, as the legacy view does.
    if request.user.is_authenticated and account_id == request.user.id:
        return _error('cannot_remove_current',
                      'Cannot remove the currently active account.', status=400)

    from users.models import DeviceAccount
    from users.services.device_service import hash_device_id

    deleted, _ = DeviceAccount.objects.filter(
        user_id=account_id,
        device_id=hash_device_id(device_id),
    ).delete()
    if not deleted:
        return _error('account_not_available', 'Account not found on this device.', status=404)
    return _json({'status': 'success'})


# ──────────────────────────────────────────────────────────────────────────────
# URLconf — mounted at /api/v1/auth/ from pwaninet/urls.py
# ──────────────────────────────────────────────────────────────────────────────

from django.urls import path

urlpatterns = [
    path('csrf/', auth_csrf, name='api_auth_csrf'),
    path('google/config/', auth_google_config, name='api_auth_google_config'),
    path('session/', auth_session, name='api_auth_session'),
    path('login/', auth_login, name='api_auth_login'),
    path('register/', auth_register, name='api_auth_register'),
    path('logout/', auth_logout, name='api_auth_logout'),
    path('2fa/verify/', auth_2fa_verify, name='api_auth_2fa_verify'),
    path('2fa/cancel/', auth_2fa_cancel, name='api_auth_2fa_cancel'),
    path('recovery/start/', auth_recovery_start, name='api_auth_recovery_start'),
    path('recovery/verify/', auth_recovery_verify, name='api_auth_recovery_verify'),
    path('recovery/reset/', auth_recovery_reset, name='api_auth_recovery_reset'),
    path('email/resend/', auth_email_resend, name='api_auth_email_resend'),
    path('email/verify/<uidb64>/<token>/', auth_email_verify, name='api_auth_email_verify'),
    path('maintenance/locks/', auth_maintenance_locks, name='api_auth_maintenance_locks'),
    path('accounts/', auth_accounts, name='api_auth_accounts'),
    path('accounts/switch/', auth_account_switch, name='api_auth_account_switch'),
    path('accounts/remove/', auth_account_remove, name='api_auth_account_remove'),
]
