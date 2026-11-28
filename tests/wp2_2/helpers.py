"""Shared helpers for WP2.2 auth API tests."""
import json

from django.contrib.auth import get_user_model
from django.test import Client

User = get_user_model()

API = '/api/v1/auth'


def api_client(**kwargs):
    """Test client with CSRF enforcement, like a real browser.

    Also clears the locmem cache so fixed-window rate-limit counters never
    leak between tests (all requests share REMOTE_ADDR=127.0.0.1).
    """
    from django.core.cache import cache
    cache.clear()
    return Client(enforce_csrf_checks=True, **kwargs)


def bootstrap_csrf(client):
    """Exercise the real CSRF bootstrap endpoint; returns the token."""
    response = client.get(f'{API}/csrf/')
    assert response.status_code == 200, response.content
    return response.json()['csrfToken']


def post_json(client, path, payload, token=None):
    """POST a JSON body with the CSRF header (token defaults to bootstrap)."""
    if token is None:
        token = bootstrap_csrf(client)
    return client.post(
        f'{API}{path}',
        data=json.dumps(payload),
        content_type='application/json',
        HTTP_X_CSRFTOKEN=token,
    )


def get_api(client, path):
    return client.get(f'{API}{path}')


def make_user(username, password='TestPass123!', **kwargs):
    return User.objects.create_user(username=username, password=password, **kwargs)


def enable_2fa(user):
    """Enable TOTP 2FA for user; returns (plaintext_secret, recovery_codes)."""
    import pyotp
    from users.services.two_factor_service import (
        initialize_two_factor, confirm_and_enable_two_factor,
    )
    from users.services.recovery_code_service import generate_recovery_codes
    tf, secret = initialize_two_factor(user)
    confirm_and_enable_two_factor(user, pyotp.TOTP(secret).now())
    codes = generate_recovery_codes(user)
    return secret, codes


def totp_now(secret):
    import pyotp
    return pyotp.TOTP(secret).now()


def totp_next(secret):
    """TOTP code for the NEXT 30s timestep.

    enroll/confirm consumes the current timestep via last_used_timestep
    replay protection, so a same-window code is always rejected as a replay.
    Generating for current+1 yields a timestep strictly greater than any
    previously consumed one while staying inside the service's ±1 drift.
    """
    import time
    import pyotp
    totp = pyotp.TOTP(secret)
    timestep = int(time.time()) // 30 + 1
    return totp.at(for_time=timestep * 30)
