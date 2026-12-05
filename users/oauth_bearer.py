"""
users/oauth_bearer.py — DRF authentication for DOT OAuth2 access tokens.

SP-AUTH-01: lets first-party clients (e.g. the Spark CLI) authenticate API
requests with an OAuth2 ``Authorization: Bearer`` access token issued by the
existing django-oauth-toolkit provider at ``/o/``.

The class is deliberately opt-in per view — it is NOT in
``DEFAULT_AUTHENTICATION_CLASSES`` — so existing session/Token auth surfaces
are unchanged. It performs no authentication of its own beyond resolving the
token exactly the way DOT's own validators do (sha256 checksum lookup), then
checks token validity, user status and returns the DOT ``AccessToken``
instance as ``request.auth`` so callers can inspect scopes/application.
"""
import hashlib

from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import AuthenticationFailed


class InvalidAccessToken(AuthenticationFailed):
    """RFC 6750 ``invalid_token`` — 401, not DRF's default 403."""
    status_code = 401


def _bearer_token(request) -> str:
    header = request.META.get('HTTP_AUTHORIZATION', '')
    parts = header.split(' ', 1)
    if len(parts) != 2 or parts[0].lower() != 'bearer':
        return ''
    return parts[1].strip()


class OAuth2AccessTokenAuthentication(BaseAuthentication):
    """Authenticate ``Authorization: Bearer <oauth2 access token>``.

    Returns ``(user, access_token)``. Raises ``AuthenticationFailed`` on any
    malformed, unknown, expired or disabled-account token — never falls
    through to another identity source.
    """

    def authenticate(self, request):
        raw = _bearer_token(request)
        if not raw:
            return None
        if len(raw) > 8192:
            raise InvalidAccessToken('malformed access token')

        from oauth2_provider.models import get_access_token_model
        AccessToken = get_access_token_model()
        checksum = hashlib.sha256(raw.encode('utf-8')).hexdigest()
        token = (
            AccessToken.objects
            .select_related('user', 'application')
            .filter(token_checksum=checksum)
            .first()
        )
        if token is None or not token.is_valid():
            raise InvalidAccessToken('access token is not active')

        user = token.user
        if user is None or not getattr(user, 'is_active', False):
            raise InvalidAccessToken('token account is unavailable')

        return (user, token)

    def authenticate_header(self, request):
        return 'Bearer'
