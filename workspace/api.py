"""workspace/api.py — JSON contracts for the React Workspace Sync surface.

These endpoints expose the same state and actions as the Django HTML views
(workspace_sync / workspace_dismiss / workspace_revoke) plus a read-only
consent-context contract for the React OAuth consent page. They never
issuue tokens, never bypass DOT validation, and never expose client
secrets, session keys or token material.

Mounted at /api/v1/workspace/ (see pwaninet/urls.py).
"""
import json
import logging

from django.conf import settings
from django.urls import path
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from oauth2_provider.exceptions import OAuthToolkitError
from oauth2_provider.models import Application
from oauth2_provider.scopes import get_scopes_backend

from pwaninet.api_bootstrap import _auth_gate
from users.api_auth import _error, _json

from .models import WorkspaceSyncState
from .views import (
    VastoWorkspaceAuthorizationView,
    token_state_for,
    user_has_workspace_authorization,
    workspaces_application,
)

logger = logging.getLogger('workspace.api')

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
    """Re-validate the OAuth authorization request exactly like DOT's
    AuthorizationView.get() and return only display-safe fields.

    The React page never decides authorization itself: approval still
    submits a real form POST to /o/authorize/, where DOT re-validates and
    issues the redirect. This endpoint exists so the React page can render
    the same application/scopes/identity information the Django template
    received through context.
    """
    view = VastoWorkspaceAuthorizationView()
    try:
        scopes, credentials = view.validate_authorization_request(request)
    except OAuthToolkitError as error:
        description = getattr(error, 'description', '') or str(error)
        return None, _error(
            'invalid_authorization_request',
            description or 'The authorization request is invalid.',
            status=400,
        )
    except Exception:
        logger.exception('workspace authorize-context validation failed')
        return None, _error(
            'invalid_authorization_request',
            'The authorization request could not be validated.',
            status=400,
        )

    client_id = credentials.get('client_id')
    try:
        application = Application.objects.get(client_id=client_id)
    except (Application.DoesNotExist, Application.MultipleObjectsReturned,
            TypeError):
        return None, _error(
            'unknown_client',
            'The requesting application is not registered.',
            status=400,
        )

    all_scopes = get_scopes_backend().get_all_scopes()
    scope_descriptions = [
        all_scopes.get(scope, scope) for scope in scopes
    ]

    # Hidden fields required by oauth2_provider.forms.AllowForm on POST.
    form = {
        'redirect_uri': credentials.get('redirect_uri'),
        'scope': ' '.join(scopes),
        'nonce': credentials.get('nonce'),
        'client_id': credentials.get('client_id'),
        'state': credentials.get('state'),
        'response_type': credentials.get('response_type'),
        'code_challenge': credentials.get('code_challenge'),
        'code_challenge_method': credentials.get('code_challenge_method'),
        'claims': (
            json.dumps(credentials['claims'])
            if credentials.get('claims') else None
        ),
        'resource': (
            ' '.join(request.GET.getlist('resource'))
            if 'resource' in request.GET else None
        ),
    }

    has_active, has_refresh = token_state_for(request.user, application)

    from django.middleware.csrf import get_token
    return {
        'state': 'consent',
        'application': {'name': application.name},
        'scopes': scope_descriptions,
        'is_already_authorized': has_active or has_refresh,
        'has_active_tokens': has_active,
        'has_refresh_tokens': has_refresh,
        'form': form,
        'authorize_url': request.build_absolute_uri('/o/authorize/'),
        'csrf_token': get_token(request),
        'workspace_app_url': _workspace_app_url(),
        'account': _account_section(request.user),
    }, None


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
