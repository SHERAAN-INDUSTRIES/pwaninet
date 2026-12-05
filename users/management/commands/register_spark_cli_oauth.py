"""
Register the Spark CLI public OAuth2 client (SP-AUTH-01).

Creates a DOT ``Application`` for browser-based Authorization Code + PKCE
(S256) login used by ``spark login``. The client is PUBLIC — no client
secret exists or is needed; PKCE provides the proof-of-possession binding
and the loopback redirect URI is port-agnostic per RFC 8252 §7.3 (DOT
exempts the port for http://127.0.0.1 callbacks).

Idempotent: if the ``spark-cli`` application already exists it is verified
and left untouched (never rotates or rewrites it).

Usage:
    python manage.py register_spark_cli_oauth [--issuer http://127.0.0.1:8010]
"""
from django.core.management.base import BaseCommand, CommandError
from oauth2_provider.models import Application

CLIENT_ID = 'spark-cli'
CLIENT_NAME = 'Spark CLI'
# Loopback redirect per RFC 8252: path must match exactly; the port is
# exempted at request time for 127.0.0.1/::1 loopback callbacks.
REDIRECT_URIS = 'http://127.0.0.1/callback'


class Command(BaseCommand):
    help = 'Register the Spark CLI public OAuth2 client (authorization code + PKCE).'

    def add_arguments(self, parser):
        parser.add_argument('--issuer', default=None,
                            help='OIDC issuer base URL for the discovery doc '
                                 '(default: current OAUTH2_PROVIDER issuer).')

    def handle(self, *args, **opts):
        existing = Application.objects.filter(client_id=CLIENT_ID).first()
        if existing is not None:
            problems = []
            if existing.client_type != Application.CLIENT_PUBLIC:
                problems.append('client_type is not public')
            if existing.authorization_grant_type != Application.GRANT_AUTHORIZATION_CODE:
                problems.append('grant type is not authorization-code')
            if 'http://127.0.0.1/callback' not in (existing.redirect_uris or ''):
                problems.append('loopback redirect URI missing')
            if problems:
                raise CommandError(
                    f'{CLIENT_ID!r} exists but is misconfigured: {"; ".join(problems)}. '
                    'Refusing to modify it automatically.')
            self.stdout.write(self.style.SUCCESS(
                f'{CLIENT_ID!r} already registered correctly; nothing changed.'))
            return

        app = Application.objects.create(
            name=CLIENT_NAME,
            client_id=CLIENT_ID,
            client_type=Application.CLIENT_PUBLIC,
            authorization_grant_type=Application.GRANT_AUTHORIZATION_CODE,
            redirect_uris=REDIRECT_URIS,
            algorithm=Application.RS256_ALGORITHM,
            skip_authorization=False,
        )
        self.stdout.write(self.style.SUCCESS(
            f'Registered public OAuth2 client {app.client_id!r} '
            f'(authorization code + PKCE, redirect {REDIRECT_URIS}).'))
        self.stdout.write(
            'Endpoints: /o/authorize/ /o/token/ /o/revoke_token/ /o/userinfo/ '
            'and /.well-known/oauth-authorization-server/')
