from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST
from oauth2_provider.views.base import AuthorizationView
from oauth2_provider.models import AccessToken, RefreshToken, Application

from .models import WorkspaceSyncState

# OAuth2 application client_id registered for Vasto Workspaces.
WORKSPACES_CLIENT_ID = 'ltC7TdAlzIzQAPw0Xcz9nPe0tMkm5EVjY25WVRuY'

# SP-AUTH-02: registered OAuth clients that render the React consent
# experience. client_id → React route path (relative to VASTO_REACT_APP_URL).
# Clients absent from this map keep the django-oauth-toolkit template.
REACT_CONSENT_PATHS = {
    WORKSPACES_CLIENT_ID: '/workspace/authorize',
    'spark-cli': '/spark/sync',
}


def workspaces_application():
    """Return the registered Workspaces OAuth application, or None."""
    try:
        return Application.objects.get(client_id=WORKSPACES_CLIENT_ID)
    except Application.DoesNotExist:
        return None


def user_has_workspace_authorization(user, application):
    """True when the user holds an unexpired access token or live refresh
    token for the Workspaces application — the same predicate the sync page
    and the consent context use."""
    if application is None:
        return False
    now = timezone.now()
    return (
        AccessToken.objects.filter(
            user=user, application=application, expires__gt=now
        ).exists()
        or RefreshToken.objects.filter(
            user=user, application=application, revoked__isnull=True
        ).exists()
    )


def token_state_for(user, application):
    """Granular token presence used by the consent page context."""
    if application is None:
        return False, False
    now = timezone.now()
    has_active = AccessToken.objects.filter(
        user=user, application=application, expires__gt=now
    ).exists()
    has_refresh = RefreshToken.objects.filter(
        user=user, application=application, revoked__isnull=True
    ).exists()
    return has_active, has_refresh


class VastoWorkspaceAuthorizationView(AuthorizationView):
    """Use Vasto's Workspace connection page for the OAuth consent step.

    Only the registered Workspaces client gets the Workspace sync consent
    page. Every other OAuth client (e.g. the Spark CLI public client,
    SP-AUTH-01) falls back to django-oauth-toolkit's standard authorize
    template so CLI authorization works without touching the React app.
    """

    template_name = "workspace/sync.html"
    DOT_TEMPLATE_NAME = "oauth2_provider/authorize.html"

    def _is_workspaces_application(self):
        application = (getattr(self, 'oauth2_data', None) or {}).get(
            'application')
        return (
            getattr(application, 'client_id', None)
            == WORKSPACES_CLIENT_ID
        )

    def get_template_names(self):
        if self._is_workspaces_application():
            return [self.template_name]
        return [self.DOT_TEMPLATE_NAME]

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        if not self._is_workspaces_application():
            return context

        # Check if user has already authorized this application
        application = getattr(self, 'oauth2_request', {}).get('application')
        if application and self.request.user.is_authenticated:
            has_active, has_refresh = token_state_for(
                self.request.user, application
            )
            context['is_already_authorized'] = has_active or has_refresh
            context['has_active_tokens'] = has_active
            context['has_refresh_tokens'] = has_refresh
        else:
            context['is_already_authorized'] = False
            context['has_active_tokens'] = False
            context['has_refresh_tokens'] = False

        context['workspace_app_url'] = getattr(
            settings, "VASTO_WORKSPACE_APP_URL", "http://127.0.0.1:3000"
        )

        return context

    def _react_consent_path(self):
        """React consent route for the validated client, or None."""
        application = (getattr(self, 'oauth2_data', None) or {}).get(
            'application')
        return REACT_CONSENT_PATHS.get(
            getattr(application, 'client_id', None))

    def get(self, request, *args, **kwargs):
        response = super().get(request, *args, **kwargs)
        # When a React app origin is configured, hand the already-validated
        # consent request to the React consent page for this client. Only
        # the rendered consent form is redirected; protocol responses
        # (login redirects, auto-approval redirects, error responses) pass
        # through untouched.
        react_app_url = getattr(settings, 'VASTO_REACT_APP_URL', '') or ''
        react_path = self._react_consent_path()
        if not react_app_url or not react_path:
            return response
        template_name = getattr(response, 'template_name', None)
        templates = (
            [template_name] if isinstance(template_name, str)
            else list(template_name or [])
        )
        rendered_consent = (
            getattr(response, 'status_code', None) == 200
            and (
                self.template_name in templates
                or self.DOT_TEMPLATE_NAME in templates
            )
        )
        if not rendered_consent:
            return response
        from django.http import HttpResponseRedirect
        query = request.GET.urlencode()
        target = f"{react_app_url.rstrip('/')}{react_path}"
        if query:
            target = f"{target}?{query}"
        return HttpResponseRedirect(target)


@login_required
@require_GET
def workspace_sync(request):
    workspace_base_url = getattr(settings, "VASTO_WORKSPACE_BASE_URL", "").rstrip("/")
    app = workspaces_application()
    is_authorized = user_has_workspace_authorization(request.user, app)

    context = {
        "workspace_authorization_url": (
            f"{workspace_base_url}/api/auth/vasto/start/" if workspace_base_url else ""
        ),
        "is_already_authorized": is_authorized,
        "workspace_app_url": getattr(
            settings, "VASTO_WORKSPACE_APP_URL", "http://127.0.0.1:3000"
        ),
    }
    return render(request, "workspace/sync.html", context)


@login_required
@require_POST
def workspace_revoke(request):
    """Revoke user's authorization for Workspaces."""
    app = workspaces_application()
    if app is not None:
        # Delete all access tokens for this user and application
        AccessToken.objects.filter(
            user=request.user,
            application=app
        ).delete()

        # Revoke all refresh tokens for this user and application
        RefreshToken.objects.filter(
            user=request.user,
            application=app
        ).update(revoked=timezone.now())

        # Also revoke any grants
        from oauth2_provider.models import Grant
        Grant.objects.filter(
            user=request.user,
            application=app
        ).delete()

    return redirect("workspace:sync")


@login_required
@require_POST
def workspace_dismiss(request):
    state, _ = WorkspaceSyncState.objects.get_or_create(user=request.user)
    state.dismissed_at = timezone.now()
    state.save(update_fields=["dismissed_at", "updated_at"])
    from pwaninet.api_bootstrap import invalidate_workspace_sync_flag
    invalidate_workspace_sync_flag(request.user)
    return redirect("posts:home")
