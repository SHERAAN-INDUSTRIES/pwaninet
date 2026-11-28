"""Shared helpers for WP2.3 bootstrap API tests."""
import json

from django.contrib.auth import get_user_model
from django.test import Client

User = get_user_model()

BOOTSTRAP = '/api/v1/bootstrap'
AUTH = '/api/v1/auth'


def api_client(**kwargs):
    """Test client with CSRF enforcement, like a real browser.

    Clears the locmem cache so cached unread counters and rate-limit state
    never leak between tests.
    """
    from django.core.cache import cache
    cache.clear()
    return Client(enforce_csrf_checks=True, **kwargs)


def auth_csrf(client):
    response = client.get(f'{AUTH}/csrf/')
    assert response.status_code == 200, response.content
    return response.json()['csrfToken']


def login(client, username, password='TestPass123!', device_id=None):
    """Real JSON login; returns the response (assert 200 at call site)."""
    headers = {'HTTP_X_CSRFTOKEN': auth_csrf(client)}
    if device_id:
        headers['HTTP_X_DEVICE_ID'] = device_id
    return client.post(
        f'{AUTH}/login/',
        data=json.dumps({'username': username, 'password': password}),
        content_type='application/json',
        **headers,
    )


def make_user(username, password='TestPass123!', **kwargs):
    return User.objects.create_user(username=username, password=password, **kwargs)


def enable_2fa(user):
    import pyotp
    from users.services.two_factor_service import (
        initialize_two_factor, confirm_and_enable_two_factor,
    )
    from users.services.recovery_code_service import generate_recovery_codes
    tf, secret = initialize_two_factor(user)
    confirm_and_enable_two_factor(user, pyotp.TOTP(secret).now())
    codes = generate_recovery_codes(user)
    return secret, codes


def totp_next(secret):
    import time
    import pyotp
    totp = pyotp.TOTP(secret)
    timestep = int(time.time()) // 30 + 1
    return totp.at(for_time=timestep * 30)


def get_bootstrap(client):
    return client.get(f'{BOOTSTRAP}/')


def get_unread(client):
    return client.get(f'{BOOTSTRAP}/unread/')
