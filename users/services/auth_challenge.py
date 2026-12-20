"""
users/services/auth_challenge.py

Shared pending-2FA challenge state machine used by both the legacy HTML
login flow (users.views.login_2fa_challenge_view) and the JSON auth API
(users.api_auth). Keeping the session-key contract and verification logic in
one place prevents the two surfaces from drifting apart.

Session keys (contract — do not rename without updating both callers):
    _2fa_pending_user_id   – pk of the credential-verified, not-yet-logged-in user
    _2fa_pending_ts        – unix timestamp when the challenge was created
    _2fa_next              – safe same-host continuation URL
    _2fa_attempts          – failed verification attempts in this challenge
    _2fa_device_id         – optional device fingerprint carried through login
    _2fa_backend           – auth backend path used to complete login()
    _2fa_challenge_id      – opaque server-issued challenge identifier
    _google_pending_link   – deferred Google account link (sub/email/claims)
    _google_pending_link_sub
"""
import logging
import secrets
import time

from django.contrib.auth import login as auth_login
from django.urls import reverse

logger = logging.getLogger('users.auth')

CHALLENGE_TIMEOUT = 900   # seconds; matches the legacy HTML challenge window
MAX_ATTEMPTS = 5          # wrong codes before the challenge is revoked

_PENDING_KEYS = (
    '_2fa_pending_user_id', '_2fa_pending_ts', '_2fa_next', '_2fa_attempts',
    '_2fa_device_id', '_2fa_backend', '_2fa_challenge_id',
    '_google_pending_link', '_google_pending_link_sub',
    '_github_pending_link', '_github_pending_link_uid',
)

DEFAULT_BACKEND = 'users.backends.CaseInsensitiveAuthBackend'
GOOGLE_BACKEND = 'users.backends.CaseInsensitiveAuthBackend'


def clear_pending(request):
    """Remove every pending-challenge key from the session."""
    for key in _PENDING_KEYS:
        request.session.pop(key, None)


def stash_pending(request, user, *, next_url='', device_id=None, backend=None,
                  google_link=None, github_link=None):
    """Begin a pending 2FA challenge for a credential-verified user.

    Returns the opaque challenge id. The user is NOT logged in; only after
    verify_and_complete() succeeds does auth_login() establish the session.
    """
    request.session['_2fa_pending_user_id'] = user.pk
    request.session['_2fa_pending_ts'] = int(time.time())
    request.session['_2fa_backend'] = backend or DEFAULT_BACKEND
    request.session['_2fa_next'] = next_url or reverse('posts:home')
    request.session['_2fa_attempts'] = 0
    challenge_id = secrets.token_urlsafe(16)
    request.session['_2fa_challenge_id'] = challenge_id
    if device_id:
        request.session['_2fa_device_id'] = device_id
    else:
        request.session.pop('_2fa_device_id', None)
    if google_link is not None:
        request.session['_google_pending_link'] = google_link
        request.session['_google_pending_link_sub'] = google_link.get('sub')
    else:
        request.session.pop('_google_pending_link', None)
        request.session.pop('_google_pending_link_sub', None)
    if github_link is not None:
        request.session['_github_pending_link'] = github_link
        request.session['_github_pending_link_uid'] = github_link.get('provider_uid')
    else:
        request.session.pop('_github_pending_link', None)
        request.session.pop('_github_pending_link_uid', None)
    return challenge_id


def pending_state(request):
    """Return the pending challenge dict, 'expired', or None.

    Expired or malformed pending state is cleared so a stale challenge can
    never be completed later.
    """
    user_id = request.session.get('_2fa_pending_user_id')
    if not user_id:
        return None
    ts = request.session.get('_2fa_pending_ts', 0)
    if int(time.time()) - int(ts) > CHALLENGE_TIMEOUT:
        clear_pending(request)
        return 'expired'
    return {
        'user_id': user_id,
        'ts': int(ts),
        'next': request.session.get('_2fa_next', ''),
        'attempts': int(request.session.get('_2fa_attempts', 0)),
        'device_id': request.session.get('_2fa_device_id'),
        'backend': request.session.get('_2fa_backend', DEFAULT_BACKEND),
        'challenge_id': request.session.get('_2fa_challenge_id', ''),
    }


def load_pending_user(request, state):
    """Resolve the pending user or clear state and return None."""
    from django.contrib.auth import get_user_model
    User = get_user_model()
    try:
        return User.objects.get(pk=state['user_id'])
    except User.DoesNotExist:
        clear_pending(request)
        return None


def attempts_exceeded(state):
    return state['attempts'] >= MAX_ATTEMPTS


def register_failed_attempt(request, state):
    attempts = state['attempts'] + 1
    request.session['_2fa_attempts'] = attempts
    return attempts


def verify_code(user, code):
    """Try TOTP then a single-use recovery code. Returns (verified, used_recovery)."""
    from users.services import two_factor_service, recovery_code_service
    if two_factor_service.verify_totp(user, code):
        return True, False
    if recovery_code_service.consume_recovery_code(user, code):
        return True, True
    return False, False


def complete_login(request, user, state, used_recovery_code=False):
    """Finish the login: rotate the session, fire auth signals, apply deferred
    Google link, and return human-readable warnings for the caller to surface.

    Returns (user, warnings). Raises nothing for expected flows.
    """
    from users.models import GoogleAccount, SocialAccount
    from users.services import recovery_code_service

    device_id = state.get('device_id')
    if device_id:
        request.device_id = device_id

    clear_pending(request)
    auth_login(request, user, backend=state.get('backend') or DEFAULT_BACKEND)

    warnings = []
    if used_recovery_code:
        remaining_codes = recovery_code_service.get_remaining_recovery_codes_count(user)
        if remaining_codes == 0:
            warnings.append(
                'You used your last recovery code. Please generate new recovery codes '
                'immediately to avoid being locked out.'
            )
        else:
            warnings.append(
                f'You signed in with a recovery code ({remaining_codes} remaining). '
                'Generate new codes now if you have lost access to your authenticator app.'
            )

    pending_link = request.session.pop('_google_pending_link', None)
    request.session.pop('_google_pending_link_sub', None)
    if pending_link and pending_link.get('sub'):
        try:
            GoogleAccount.objects.get_or_create(
                sub=pending_link['sub'],
                defaults={
                    'user': user,
                    'email': pending_link.get('email', ''),
                    'email_verified': bool(pending_link.get('email_verified', False)),
                    'hosted_domain': pending_link.get('hosted_domain', ''),
                    'link_method': pending_link.get('link_method', 'explicit_link'),
                },
            )
            logger.info(
                f"[AUTH-GOOGLE] LINKED: Google sub={pending_link['sub'][:8]}... to user "
                f"'{user.username}' after 2FA"
            )
        except Exception as exc:
            logger.error(f"[AUTH-GOOGLE] Deferred link failed for '{user.username}': {exc}")

    pending_github_link = request.session.pop('_github_pending_link', None)
    request.session.pop('_github_pending_link_uid', None)
    if pending_github_link and pending_github_link.get('provider_uid'):
        try:
            SocialAccount.objects.get_or_create(
                provider='github',
                provider_uid=pending_github_link['provider_uid'],
                defaults={
                    'user': user,
                    'email': pending_github_link.get('email', ''),
                    'email_verified': bool(pending_github_link.get('email_verified', False)),
                    'extra_data': pending_github_link.get('extra_data', {}) or {},
                    'link_method': pending_github_link.get('link_method', 'explicit_link'),
                },
            )
            logger.info(
                f"[AUTH-GITHUB] LINKED: GitHub uid={pending_github_link['provider_uid']} to user "
                f"'{user.username}' after 2FA"
            )
        except Exception as exc:
            logger.error(f"[AUTH-GITHUB] Deferred link failed for '{user.username}': {exc}")

    return user, warnings
