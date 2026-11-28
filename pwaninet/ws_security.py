"""WebSocket transport security for the ASGI entrypoint.

Two narrowly scoped controls, applied only to ``websocket`` scopes:

1. ``WebSocketOriginPolicy`` — browser connections must present an Origin
   header that matches ``settings.WS_ALLOWED_ORIGINS`` (channels-style origin
   patterns). Connections without an Origin header are non-browser clients
   and pass through to the consumer-level authentication checks. Denied
   origins are closed before any consumer or credential code runs.

2. ``TokenAuthMiddleware`` — the legacy ``?token=<DRF token>`` query-string
   credential is a compatibility path for native/Capacitor clients that have
   no session cookie. It is now ignored for ordinary browser origins: a
   browser page on an allowed origin must authenticate with the Django
   session cookie like every other web request. The compatibility path is
   preserved for requests with no Origin header (non-browser clients) and
   for loopback/``capacitor://`` WebView origins.

``WS_ALLOWED_ORIGINS`` semantics (channels ``OriginValidator`` patterns):
``None`` derives patterns from ``ALLOWED_HOSTS`` + ``CORS_ALLOWED_ORIGINS`` +
``capacitor://localhost``; an explicit list replaces derivation entirely so
production can fail closed without inheriting development origins.
"""
import logging
from urllib.parse import parse_qs, urlparse

from channels.middleware import BaseMiddleware
from channels.security.websocket import OriginValidator, WebsocketDenier
from django.conf import settings

logger = logging.getLogger(__name__)

_LOOPBACK_HOSTS = {'localhost', '127.0.0.1', '::1', '0.0.0.0', '10.0.2.2'}

# Browser origins that may still use the ?token= compatibility credential:
# native WebViews and local development. Real site origins are excluded so a
# web page can never authenticate a socket with a reusable URL token.
_TOKEN_COMPAT_SCHEMES = {'capacitor'}


def ws_allowed_origin_patterns():
    """Resolve the effective WebSocket origin allowlist for this process."""
    explicit = getattr(settings, 'WS_ALLOWED_ORIGINS', None)
    if explicit is not None:
        return [pattern for pattern in explicit if pattern]
    patterns = ['capacitor://localhost']
    for host in getattr(settings, 'ALLOWED_HOSTS', []) or []:
        host = str(host).split(':')[0].strip().lstrip('.')
        if not host or host == '*':
            continue
        patterns += [f'https://{host}', f'http://{host}',
                     f'https://.{host}', f'http://.{host}']
    for origin in getattr(settings, 'CORS_ALLOWED_ORIGINS', []) or []:
        if origin and origin != '*':
            patterns.append(origin)
    return patterns


def _origin_header(scope):
    for name, value in scope.get('headers', []):
        if name == b'origin':
            try:
                return urlparse(value.decode('latin1'))
            except (UnicodeDecodeError, ValueError):
                return None
    return 'absent'


class WebSocketOriginPolicy:
    """ASGI middleware enforcing the browser-origin allowlist for sockets."""

    def __init__(self, application):
        self.application = application
        self._validator = OriginValidator(application, ws_allowed_origin_patterns())

    async def __call__(self, scope, receive, send):
        if scope.get('type') != 'websocket':
            return await self.application(scope, receive, send)
        parsed = _origin_header(scope)
        if parsed == 'absent':
            # Non-browser client (no Origin header): consumer auth decides.
            return await self.application(scope, receive, send)
        if parsed is not None and self._validator.validate_origin(parsed):
            return await self.application(scope, receive, send)
        logger.info('ws.origin.denied path=%s', scope.get('path', '?'))
        denier = WebsocketDenier()
        return await denier(scope, receive, send)


def _token_compat_origin_allowed(parsed_origin):
    """True when ?token= auth may be used for this connection's origin."""
    if parsed_origin == 'absent':
        return True
    if parsed_origin is None:
        return False
    if parsed_origin.scheme in _TOKEN_COMPAT_SCHEMES:
        return True
    host = (parsed_origin.hostname or '').lower()
    return host in _LOOPBACK_HOSTS


async def _get_user_from_token(token_key):
    try:
        from asgiref.sync import sync_to_async
        from rest_framework.authtoken.models import Token

        @sync_to_async
        def lookup():
            return Token.objects.select_related('user').get(key=token_key).user

        return await lookup()
    except Exception:
        from django.contrib.auth.models import AnonymousUser
        return AnonymousUser()


class TokenAuthMiddleware(BaseMiddleware):
    """Accept ?token=<DRF token> only for non-browser/loopback origins."""

    async def __call__(self, scope, receive, send):
        if scope.get('type') == 'websocket' and not scope.get('user'):
            parsed = _origin_header(scope)
            if _token_compat_origin_allowed(parsed):
                qs = parse_qs(scope.get('query_string', b'').decode())
                token = (qs.get('token') or [None])[0]
                if token:
                    scope['user'] = await _get_user_from_token(token)
        return await super().__call__(scope, receive, send)
