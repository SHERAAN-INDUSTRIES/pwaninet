"""pwaninet/oauth_consent.py — shared OAuth consent context + client presentation.

SP-AUTH-02 generalizes the Workspace Sync consent-context contract so any
registered OAuth client can render the React consent experience. The React
page never decides authorization: it echoes the validated hidden form fields
back to ``/o/authorize/`` where DOT re-validates client, transaction, scopes,
redirect URI, PKCE and consent decision.

Client branding and permission text come from ``OAUTH_CONSENT_CLIENTS`` — a
server-side registry keyed by the *validated* ``client_id`` — never from URL
parameters, so a request cannot manufacture another client's presentation.
"""
import json
import logging

from django.middleware.csrf import get_token
from oauth2_provider.exceptions import OAuthToolkitError
from oauth2_provider.models import Application
from oauth2_provider.scopes import get_scopes_backend

from workspace.views import (
    WORKSPACES_CLIENT_ID,
    VastoWorkspaceAuthorizationView,
    token_state_for,
)

logger = logging.getLogger('pwaninet.oauth_consent')

# Public OAuth client registered for the Spark CLI (SP-AUTH-01).
SPARK_CLI_CLIENT_ID = 'spark-cli'


def _workspaces_presentation():
    return {
        'key': 'workspaces',
        'name': 'Vasto Workspaces',
        'product': 'Workspaces',
        'logo': 'workspaces',
        'tagline': 'Connect your Vasto account to Workspaces',
        'description': (
            'Workspaces uses your Vasto identity to sign you in and sync '
            'the academic content you choose to share.'
        ),
        'permissions': [
            {'scope': 'openid', 'label': 'Confirm your Vasto identity'},
            {'scope': 'profile', 'label': 'Read your name and profile picture'},
            {
                'scope': 'email',
                'label': 'Read your account email address',
            },
        ],
        'security_note': (
            'Workspaces receives delegated access that you can revoke at any '
            'time from your Vasto account settings.'
        ),
        'completion': {
            'title': "You're connected!",
            'body': (
                'Your Vasto account has been successfully connected to '
                'Workspaces. You can now return to Workspaces.'
            ),
        },
    }


def _spark_presentation():
    return {
        'key': 'spark',
        'name': 'Spark CLI',
        'product': 'Spark',
        'logo': 'spark',
        'tagline': 'Sync with Spark CLI',
        'description': (
            'Spark CLI is the Spark academic assistant for your terminal. '
            'It uses your Vasto identity to answer questions grounded in '
            'your authorized academic records.'
        ),
        'permissions': [
            {'scope': 'openid', 'label': 'Confirm your Vasto identity'},
            {'scope': 'profile', 'label': 'Read your name and profile picture'},
            {
                'scope': 'spark:bridge',
                'label': (
                    'Use your authorized academic capabilities — enrolled '
                    'units, documents, timetable and planner — through the '
                    'Spark bridge'
                ),
            },
        ],
        'security_note': (
            'Spark CLI stores tokens only in your operating system keyring, '
            'requests delegated access scoped to academic capabilities, and '
            'you can revoke this connection at any time.'
        ),
        'completion': {
            'title': 'Successfully connected',
            'body': (
                'Your Vasto account has been securely connected to '
                'Spark. You can now return to your Spark app or CLI.'
            ),
        },
    }


def _generic_presentation(application):
    """Fallback for registered clients without bespoke branding."""
    return {
        'key': None,
        'name': application.name,
        'product': application.name,
        'logo': None,
        'tagline': f'Connect your Vasto account to {application.name}',
        'description': (
            f'{application.name} is requesting access to your Vasto account.'
        ),
        'permissions': [],
        'security_note': (
            'This application receives delegated access that you can revoke '
            'at any time from your Vasto account.'
        ),
        'completion': {
            'title': "You're connected!",
            'body': (
                'Your Vasto account has been successfully connected. You '
                'can now return to the application.'
            ),
        },
    }


OAUTH_CONSENT_CLIENTS = {
    WORKSPACES_CLIENT_ID: _workspaces_presentation,
    SPARK_CLI_CLIENT_ID: _spark_presentation,
}


def client_presentation(application):
    """Server-side presentation block for a validated DOT Application."""
    factory = OAUTH_CONSENT_CLIENTS.get(application.client_id)
    if factory is not None:
        return factory()
    return _generic_presentation(application)


def consent_context(request):
    """Re-validate the OAuth authorization request exactly like DOT's
    ``AuthorizationView.get()`` and return ``(payload, error)``.

    ``error`` is an ``(code, message, status)`` tuple translated by the
    caller into the shared API error envelope; ``payload`` contains only
    display-safe fields: validated application identity, scope descriptions,
    token state, hidden form fields for the consent POST, CSRF token and
    the authenticated account section.
    """
    view = VastoWorkspaceAuthorizationView()
    try:
        scopes, credentials = view.validate_authorization_request(request)
    except OAuthToolkitError as error:
        description = getattr(error, 'description', '') or str(error)
        return None, (
            'invalid_authorization_request',
            description or 'The authorization request is invalid.',
            400,
        )
    except Exception:
        logger.exception('oauth authorize-context validation failed')
        return None, (
            'invalid_authorization_request',
            'The authorization request could not be validated.',
            400,
        )

    client_id = credentials.get('client_id')
    try:
        application = Application.objects.get(client_id=client_id)
    except (Application.DoesNotExist, Application.MultipleObjectsReturned,
            TypeError):
        return None, (
            'unknown_client',
            'The requesting application is not registered.',
            400,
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

    from pwaninet.default_assets import resolve_avatar
    return {
        'state': 'consent',
        'client': client_presentation(application),
        'application': {
            'name': application.name,
            'client_id': application.client_id,
        },
        'scopes': scope_descriptions,
        'is_already_authorized': has_active or has_refresh,
        'has_active_tokens': has_active,
        'has_refresh_tokens': has_refresh,
        'form': form,
        'authorize_url': request.build_absolute_uri('/o/authorize/'),
        'csrf_token': get_token(request),
        'account': {
            'username': request.user.get_username(),
            'avatar_url': resolve_avatar(
                request.user, bundled_default=False
            )['url'],
        },
    }, None
