"""GitHub OAuth 2.0 authorization-code helpers for Vasto sign-in.

Only values returned by authenticated GitHub API requests are trusted. Client
values are never accepted without server-side verification.
"""
import base64
import hashlib
import logging
import secrets
import time

import requests
from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger('users.auth')

GITHUB_OAUTH_STATE_SESSION_KEY = '_github_oauth'
GITHUB_PENDING_SESSION_KEY = '_github_pending'
PENDING_TIMEOUT = 900


class GitHubOAuthError(Exception):
    """Raised when GitHub OAuth cannot be completed. ``code`` is machine-readable."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def get_rate_limit_ip(request):
    """Reuse the validated-IP logic from the Google service."""
    from users.services import google_auth_service

    return google_auth_service.get_rate_limit_ip(request)


def github_oauth_allowed(request):
    """Fixed-window rate limit for GitHub OAuth connect/callback."""
    try:
        limit = int(settings.GITHUB_OAUTH_RATELIMIT_ATTEMPTS)
        window = int(settings.GITHUB_OAUTH_RATELIMIT_WINDOW)
    except (TypeError, ValueError):
        logger.error('[SECURITY-RATELIMIT] Invalid GitHub rate-limit settings; allowing request.')
        return True
    if limit <= 0:
        return True

    key = f'vasto:ratelimit:github_oauth:{get_rate_limit_ip(request)}'
    try:
        try:
            count = cache.incr(key)
        except ValueError:
            if cache.add(key, 1, timeout=window):
                count = 1
            else:
                count = cache.incr(key)
    except Exception as exc:
        logger.warning(f'[SECURITY-RATELIMIT] GitHub limiter cache error, allowing request: {exc}')
        return True
    return count <= limit


def generate_pkce():
    """Return (verifier, S256 challenge)."""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode('ascii')).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b'=').decode('ascii')
    return verifier, challenge


def build_authorize_url(client_id, redirect_uri, state, code_challenge):
    params = {
        'client_id': client_id,
        'redirect_uri': redirect_uri,
        'scope': 'read:user user:email',
        'state': state,
        'code_challenge': code_challenge,
        'code_challenge_method': 'S256',
    }
    from urllib.parse import urlencode

    return f"{settings.GITHUB_OAUTH_AUTHORIZE_URL}?{urlencode(params)}"


def exchange_code(code, redirect_uri, code_verifier):
    if not code:
        raise GitHubOAuthError('missing_code', 'No authorization code was provided.')
    try:
        response = requests.post(
            settings.GITHUB_OAUTH_TOKEN_URL,
            data={
                'client_id': settings.GITHUB_CLIENT_ID,
                'client_secret': settings.GITHUB_CLIENT_SECRET,
                'code': code,
                'redirect_uri': redirect_uri,
                'code_verifier': code_verifier,
            },
            headers={'Accept': 'application/json'},
            timeout=10,
        )
        response.raise_for_status()
        payload = response.json()
    except Exception as exc:
        logger.warning(f'[SECURITY-GITHUB] Token exchange failed: {exc}')
        raise GitHubOAuthError('token_exchange_failed', 'GitHub sign-in could not be completed.')
    if payload.get('error'):
        logger.warning(f"[SECURITY-GITHUB] Token exchange error: {payload.get('error')}")
        raise GitHubOAuthError('token_exchange_failed', 'GitHub sign-in could not be completed.')
    access_token = payload.get('access_token')
    if not access_token or not isinstance(access_token, str):
        raise GitHubOAuthError('token_exchange_failed', 'GitHub sign-in could not be completed.')
    return access_token


def fetch_github_profile(access_token):
    try:
        response = requests.get(
            settings.GITHUB_API_USER_URL,
            headers={
                'Authorization': f'Bearer {access_token}',
                'Accept': 'application/vnd.github+json',
                'X-GitHub-Api-Version': '2022-11-28',
            },
            timeout=10,
        )
        response.raise_for_status()
        profile = response.json()
    except Exception as exc:
        logger.warning(f'[SECURITY-GITHUB] Profile fetch failed: {exc}')
        raise GitHubOAuthError('profile_fetch_failed', 'GitHub sign-in could not be completed.')
    if not isinstance(profile, dict) or not profile.get('id'):
        raise GitHubOAuthError('profile_fetch_failed', 'GitHub sign-in could not be completed.')
    return profile


def fetch_github_emails(access_token):
    try:
        response = requests.get(
            settings.GITHUB_API_USER_EMAILS_URL,
            headers={
                'Authorization': f'Bearer {access_token}',
                'Accept': 'application/vnd.github+json',
                'X-GitHub-Api-Version': '2022-11-28',
            },
            timeout=10,
        )
        response.raise_for_status()
        emails = response.json()
    except Exception as exc:
        logger.warning(f'[SECURITY-GITHUB] Email fetch failed: {exc}')
        raise GitHubOAuthError('email_fetch_failed', 'GitHub sign-in could not be completed.')
    if not isinstance(emails, list):
        raise GitHubOAuthError('email_fetch_failed', 'GitHub sign-in could not be completed.')
    return emails


def get_verified_email(profile, emails):
    """Return (email, verified) using only verified GitHub email records."""
    primary_verified = ''
    any_verified = ''
    for record in emails:
        if not isinstance(record, dict):
            continue
        email = (record.get('email') or '').strip().lower()
        if not email:
            continue
        if record.get('verified'):
            if record.get('primary') and not primary_verified:
                primary_verified = email
            if not any_verified:
                any_verified = email
    if primary_verified:
        return primary_verified, True
    if any_verified:
        return any_verified, True
    # Do not trust unverified profile email fields.
    return '', False


def stash_pending_github(request, profile, email, email_verified):
    request.session[GITHUB_PENDING_SESSION_KEY] = {
        'provider_uid': str(profile.get('id')),
        'login': profile.get('login') or '',
        'name': profile.get('name') or '',
        'email': email,
        'email_verified': bool(email_verified),
        'avatar_url': profile.get('avatar_url') or '',
        'html_url': profile.get('html_url') or '',
        'ts': int(time.time()),
    }


def pop_pending_github(request):
    pending = request.session.get(GITHUB_PENDING_SESSION_KEY)
    if not pending or not pending.get('provider_uid'):
        clear_pending_github(request)
        return None
    if int(time.time()) - int(pending.get('ts', 0)) > PENDING_TIMEOUT:
        clear_pending_github(request)
        return None
    return pending


def clear_pending_github(request):
    request.session.pop(GITHUB_PENDING_SESSION_KEY, None)


def stash_oauth_state(request, state, code_verifier, next_url, linking_user_id=None):
    request.session[GITHUB_OAUTH_STATE_SESSION_KEY] = {
        'state': state,
        'code_verifier': code_verifier,
        'next': next_url,
        'linking_user_id': linking_user_id,
        'ts': int(time.time()),
    }


def pop_oauth_state(request, state):
    pending = request.session.get(GITHUB_OAUTH_STATE_SESSION_KEY)
    request.session.pop(GITHUB_OAUTH_STATE_SESSION_KEY, None)
    if not pending:
        return None
    if int(time.time()) - int(pending.get('ts', 0)) > PENDING_TIMEOUT:
        return None
    if pending.get('state') != state:
        return None
    return pending
