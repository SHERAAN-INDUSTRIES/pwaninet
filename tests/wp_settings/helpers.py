"""Shared helpers for the /api/v1/settings contract tests."""
import json

from django.contrib.auth import get_user_model
from django.test import Client

User = get_user_model()

API = '/api/v1/settings'
AUTH_API = '/api/v1/auth'


def api_client(**kwargs):
    """Test client with CSRF enforcement + cleared rate-limit cache."""
    from django.core.cache import cache
    cache.clear()
    return Client(enforce_csrf_checks=True, **kwargs)


def bootstrap_csrf(client):
    response = client.get(f'{AUTH_API}/csrf/')
    assert response.status_code == 200, response.content
    return response.json()['csrfToken']


def req(client, method, path, payload=None, token=None, **kwargs):
    """JSON request against the settings API with CSRF header."""
    if token is None:
        token = bootstrap_csrf(client)
    data = None if payload is None else json.dumps(payload)
    return client.generic(
        method,
        f'{API}{path}',
        data=data,
        content_type='application/json' if data is not None else 'application/json',
        HTTP_X_CSRFTOKEN=token,
        **kwargs,
    )


def get(client, path, **kwargs):
    return client.get(f'{API}{path}', **kwargs)


def post(client, path, payload=None, **kwargs):
    return req(client, 'POST', path, payload, **kwargs)


def patch(client, path, payload=None, **kwargs):
    return req(client, 'PATCH', path, payload, **kwargs)


def put(client, path, payload=None, **kwargs):
    return req(client, 'PUT', path, payload, **kwargs)


def delete(client, path, payload=None, **kwargs):
    return req(client, 'DELETE', path, payload, **kwargs)


def make_user(username, password='TestPass123!', **kwargs):
    return User.objects.create_user(username=username, password=password, **kwargs)


def login(client, username, password='TestPass123!'):
    """Log in through the real session auth backend (test client)."""
    assert client.login(username=username, password=password)
    return client
