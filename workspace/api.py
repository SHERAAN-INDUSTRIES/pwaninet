"""workspace/api.py — JSON contracts for the React Workspace Sync surface.

These endpoints expose the same state and actions as the Django HTML views
(workspace_sync / workspace_dismiss / workspace_revoke) plus a read-only
consent-context contract for the React OAuth consent page. They never
issuue tokens, never bypass DOT validation, and never expose client
secrets, session keys or token material.

Mounted at /api/v1/workspace/ (see pwaninet/urls.py).
"""
from django.conf import settings
from django.urls import path
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from pwaninet.api_bootstrap import _auth_gate
from users.api_auth import _error, _json

from .models import WorkspaceSyncState
from .views import (
    user_has_workspace_authorization,
    workspaces_application,
)

app_name = 'workspace_api'


def _account_section(user):
    from pwaninet.default_assets import resolve_avatar
    return {
        'username': user.get_username(),
        'avatar_url': resolve_avatar(user, bundled_default=False)['url'],
    }


def _workspace_app_url():
    return getattr(settings, 'VASTO_WORKSPACE_APP_URL', '') or None


def _sync_payload(request):
    workspace_base_url = getattr(
        settings, 'VASTO_WORKSPACE_BASE_URL', '').rstrip('/')
    app = workspaces_application()
    state = WorkspaceSyncState.objects.filter(user=request.user).first()
    show_notification = state is None or not state.notification_dismissed
    return {
        'configured': bool(workspace_base_url),
        'authorization_url': (
            f'{workspace_base_url}/api/auth/vasto/start/'
            if workspace_base_url else None
        ),
        'is_authorized': user_has_workspace_authorization(request.user, app),
        'workspace_app_url': _workspace_app_url(),
        'account': _account_section(request.user),
        'notification': {'show': bool(show_notification)},
    }


@require_GET
def sync_status(request):
    """GET /api/v1/workspace/sync/ — Workspace connection state."""
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    return _json(_sync_payload(request))


@require_POST
def dismiss(request):
    """POST /api/v1/workspace/dismiss/ — dismiss the sync notification."""
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    state, _ = WorkspaceSyncState.objects.get_or_create(user=request.user)
    state.dismissed_at = timezone.now()
    state.save(update_fields=['dismissed_at', 'updated_at'])
    from pwaninet.api_bootstrap import invalidate_workspace_sync_flag
    invalidate_workspace_sync_flag(request.user)
    return _json({'ok': True})


@require_POST
def revoke(request):
    """POST /api/v1/workspace/revoke/ — revoke Workspaces authorization.

    Mirrors workspace_revoke: deletes access tokens, revokes refresh
    tokens and removes grants for the Workspaces application only.
    """
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    app = workspaces_application()
    if app is not None:
        from oauth2_provider.models import AccessToken, Grant, RefreshToken
        AccessToken.objects.filter(user=request.user, application=app).delete()
        RefreshToken.objects.filter(
            user=request.user, application=app
        ).update(revoked=timezone.now())
        Grant.objects.filter(user=request.user, application=app).delete()
    return _json({
        'ok': True,
        'is_authorized': False,
    })


def _consent_context(request):
    """Workspace-flavored consent context on top of the shared builder.

    ``pwaninet.oauth_consent.consent_context`` re-validates the OAuth
    authorization request exactly like DOT's AuthorizationView.get() and
    returns only display-safe fields plus the server-side client
    presentation. The React page never decides authorization itself:
    approval still submits a real form POST to /o/authorize/, where DOT
    re-validates and issues the redirect.
    """
    from pwaninet.oauth_consent import consent_context
    payload, error = consent_context(request)
    if error is not None:
        code, message, status = error
        return None, _error(code, message, status=status)
    payload['workspace_app_url'] = _workspace_app_url()
    return payload, None


@require_GET
def authorize_context(request):
    """GET /api/v1/workspace/authorize-context/ — consent display context.

    Accepts the same query parameters as GET /o/authorize/. Returns the
    validated application identity, scope descriptions, token state and
    the hidden form fields the React page must echo back on approval.
    """
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    payload, error = _consent_context(request)
    if error is not None:
        return error
    return _json(payload)


urlpatterns = [
    path('sync/', sync_status, name='sync_status'),
    path('dismiss/', dismiss, name='dismiss'),
    path('revoke/', revoke, name='revoke'),
    path('authorize-context/', authorize_context, name='authorize_context'),
]
