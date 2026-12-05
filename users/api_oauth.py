"""users/api_oauth.py — generic OAuth consent-context JSON endpoint.

SP-AUTH-02: ``GET /api/v1/oauth/authorize-context/`` serves the React
consent experience for ANY registered OAuth client (Spark CLI today,
Workspaces keeps its dedicated endpoint for backward compatibility).

The endpoint re-validates the authorization request through DOT's own
validator, resolves the client presentation from the server-side registry
in ``pwaninet.oauth_consent`` and returns the hidden form fields the React
page must echo back on approval. It never issues codes, never exposes
client secrets and never trusts URL-supplied branding.
"""
from django.urls import path
from django.views.decorators.http import require_GET

from pwaninet.api_bootstrap import _auth_gate
from pwaninet.oauth_consent import consent_context
from users.api_auth import _error, _json

app_name = 'oauth_api'


@require_GET
def authorize_context(request):
    """GET /api/v1/oauth/authorize-context/ — consent display context.

    Accepts the same query parameters as GET /o/authorize/. Returns the
    validated client presentation, scope descriptions, token state and
    the hidden form fields the React page must echo back on approval.
    """
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    payload, error = consent_context(request)
    if error is not None:
        code, message, status = error
        return _error(code, message, status=status)
    return _json(payload)


urlpatterns = [
    path('authorize-context/', authorize_context, name='authorize_context'),
]
