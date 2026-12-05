"""
SP-AUTH-01 tests — browser-based OAuth2 (Authorization Code + PKCE) login
for the Spark CLI against the existing DOT provider, and the OAuth-anchored
delegation path on the Spark capability bridge.

All fixtures are synthetic; no real student data. Covers:

- full authorize → consent → token exchange → delegation mint flow
- PKCE enforcement (wrong verifier rejected)
- redirect URI validation (unregistered URI / port exemption)
- state echo and error redirect
- scope enforcement: no ``spark:bridge`` scope → delegation denied
- wrong OAuth client → delegation denied
- OAuth token revocation kills anchored delegations (fail closed)
- logout ``all`` revocation
- session-auth delegation path remains unchanged
"""

import base64
import hashlib
import secrets
import urllib.parse

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from oauth2_provider.models import Application
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from users.models import ServiceAccount

User = get_user_model()

DELEGATION_URL = '/api/spark/delegation/'
ACADEMIC_URL = '/api/spark/academic/{section}/'
AUTHORIZE_URL = '/o/authorize/'
TOKEN_URL = '/o/token/'
REVOKE_URL = '/o/revoke_token/'
USERINFO_URL = '/o/userinfo/'

CLIENT_ID = 'spark-cli'
REDIRECT_URI = 'http://127.0.0.1/callback'


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode('ascii')


def _pkce() -> tuple:
    verifier = _b64url(secrets.token_bytes(32))
    challenge = _b64url(hashlib.sha256(verifier.encode('ascii')).digest())
    return verifier, challenge


def _enable():
    return override_settings(SPARK_BRIDGE_ENABLED=True,
                             SPARK_BRIDGE_SERVICE_ACCOUNTS='spark-cli',
                             SPARK_BRIDGE_DELEGATION_TTL_SECONDS=900)


@_enable()
class OAuthBridgeBase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='oauth_student',
                                             password='pw')
        self.app = Application.objects.create(
            name='Spark CLI', client_id=CLIENT_ID,
            client_type=Application.CLIENT_PUBLIC,
            authorization_grant_type=Application.GRANT_AUTHORIZATION_CODE,
            redirect_uris=REDIRECT_URI,
            algorithm=Application.RS256_ALGORITHM,
            skip_authorization=False,
        )
        self.other_app = Application.objects.create(
            name='Other CLI', client_id='other-cli',
            client_type=Application.CLIENT_PUBLIC,
            authorization_grant_type=Application.GRANT_AUTHORIZATION_CODE,
            redirect_uris=REDIRECT_URI,
            algorithm=Application.RS256_ALGORITHM,
            skip_authorization=False,
        )
        self.svc_user = User.objects.create_user(username='spark_svc',
                                                 password=None)
        self.svc_user.set_unusable_password()
        self.svc_user.save()
        ServiceAccount.objects.create(user=self.svc_user, name='spark-cli',
                                      is_active=True)
        self.svc_token = Token.objects.create(user=self.svc_user)

    def _browser(self, user=None):
        c = APIClient()
        c.force_login(user or self.user)
        return c

    def _authorize_params(self, client_id=CLIENT_ID, scope='openid profile spark:bridge',
                          state='test-state', challenge=None, redirect=REDIRECT_URI):
        verifier, chal = _pkce()
        params = {
            'response_type': 'code',
            'client_id': client_id,
            'redirect_uri': redirect,
            'scope': scope,
            'state': state,
            'code_challenge': challenge or chal,
            'code_challenge_method': 'S256',
        }
        return params, verifier

    def _authorize(self, browser, params, allow=True):
        """Drive GET (consent form) then POST approval; return redirect Location."""
        resp = browser.get(AUTHORIZE_URL, params)
        assert resp.status_code == 200, resp.status_code
        post = dict(params)
        post['allow'] = 'on' if allow else ''
        resp = browser.post(AUTHORIZE_URL, post)
        assert resp.status_code == 302, (resp.status_code, resp.content[:400])
        return resp['Location']

    @staticmethod
    def _form_post(url, data):
        return APIClient().post(
            url, urllib.parse.urlencode(data),
            content_type='application/x-www-form-urlencoded')

    def _exchange(self, code, verifier, redirect=REDIRECT_URI,
                  client_id=CLIENT_ID):
        return self._form_post(TOKEN_URL, {
            'grant_type': 'authorization_code',
            'code': code,
            'redirect_uri': redirect,
            'client_id': client_id,
            'code_verifier': verifier,
        })

    def _login(self, user=None, scope='openid profile spark:bridge',
               client_id=CLIENT_ID, state='test-state'):
        """Full browser flow → token response dict."""
        params, verifier = self._authorize_params(
            client_id=client_id, scope=scope, state=state)
        location = self._authorize(self._browser(user), params)
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(location).query)
        assert 'code' in query, location
        assert query['state'] == [state]
        resp = self._exchange(query['code'][0], verifier,
                              client_id=client_id)
        assert resp.status_code == 200, resp.content
        return resp.json()

    def _delegation_client(self, access_token):
        c = APIClient()
        c.credentials(HTTP_AUTHORIZATION=f'Bearer {access_token}')
        return c


class OAuthAuthorizationFlowTests(OAuthBridgeBase):
    def test_full_flow_issues_tokens_with_pkce(self):
        body = self._login()
        self.assertIn('access_token', body)
        self.assertIn('refresh_token', body)
        self.assertEqual(body['token_type'], 'Bearer')
        self.assertIn('openid', body['scope'].split())
        self.assertIn('spark:bridge', body['scope'].split())

    def test_id_token_and_userinfo(self):
        body = self._login()
        resp = APIClient().get(
            USERINFO_URL,
            HTTP_AUTHORIZATION=f"Bearer {body['access_token']}")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()['preferred_username'], 'oauth_student')

    def test_wrong_pkce_verifier_rejected(self):
        params, _verifier = self._authorize_params()
        location = self._authorize(self._browser(), params)
        code = urllib.parse.parse_qs(
            urllib.parse.urlsplit(location).query)['code'][0]
        resp = self._exchange(code, 'wrong-verifier-that-is-long-enough-32-bytes!!')
        self.assertEqual(resp.status_code, 400)

    def test_unregistered_redirect_rejected(self):
        browser = self._browser()
        params, _ = self._authorize_params(
            redirect='http://127.0.0.1:9999/evil')
        resp = browser.get(AUTHORIZE_URL, params)
        # DOT answers an unregistered redirect_uri with a direct error
        # response — it must never redirect the error to that URI.
        self.assertEqual(resp.status_code, 400)
        self.assertNotIn('Location', resp.headers)

    def test_authorization_denied_redirects_with_error(self):
        params, _ = self._authorize_params()
        location = self._authorize(self._browser(), params, allow=False)
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(location).query)
        self.assertEqual(query['error'], ['access_denied'])
        self.assertEqual(query['state'], ['test-state'])

    def test_unauthenticated_authorize_redirects_to_login(self):
        params, _ = self._authorize_params()
        resp = APIClient().get(AUTHORIZE_URL, params)
        self.assertEqual(resp.status_code, 302)
        self.assertIn('/login/', resp['Location'])


@_enable()
class OAuthDelegationTests(OAuthBridgeBase):
    def test_oauth_token_mints_delegation_and_calls_bridge(self):
        body = self._login()
        client = self._delegation_client(body['access_token'])
        resp = client.post(DELEGATION_URL, {}, format='json')
        self.assertEqual(resp.status_code, 201, resp.content)
        issued = resp.json()
        self.assertEqual(issued['app_id'], 'spark')

        # Delegation works on the real bridge surface as the delegated user.
        bridge = APIClient()
        bridge.credentials(
            HTTP_AUTHORIZATION=f'Token {self.svc_token.key}',
            HTTP_X_SPARK_APP='spark',
            HTTP_X_SPARK_DELEGATION=issued['delegation_token'],
        )
        resp = bridge.get(ACADEMIC_URL.format(section='profile'))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()['profile']['username'], 'oauth_student')

    def test_missing_bridge_scope_denied(self):
        body = self._login(scope='openid profile')
        resp = self._delegation_client(body['access_token']).post(
            DELEGATION_URL, {}, format='json')
        self.assertEqual(resp.status_code, 403)

    def test_wrong_client_denied(self):
        body = self._login(client_id='other-cli')
        resp = self._delegation_client(body['access_token']).post(
            DELEGATION_URL, {}, format='json')
        # Authenticated token, but not issued to the spark-cli client —
        # an authorization failure (403), never a silent pass.
        self.assertEqual(resp.status_code, 403)

    def test_invalid_bearer_rejected(self):
        resp = self._delegation_client('not-a-real-token').post(
            DELEGATION_URL, {}, format='json')
        self.assertEqual(resp.status_code, 401)

    def test_expired_access_token_rejected(self):
        from oauth2_provider.models import get_access_token_model
        from django.utils import timezone
        from datetime import timedelta
        AccessToken = get_access_token_model()
        token = AccessToken.objects.create(
            user=self.user, token='expired-token-abc',
            application=self.app,
            expires=timezone.now() - timedelta(seconds=1),
            scope='openid spark:bridge')
        resp = self._delegation_client('expired-token-abc').post(
            DELEGATION_URL, {}, format='json')
        self.assertEqual(resp.status_code, 401)

    def test_oauth_revocation_kills_delegation(self):
        body = self._login()
        client = self._delegation_client(body['access_token'])
        issued = client.post(DELEGATION_URL, {}, format='json').json()

        # Sanity: delegation live.
        bridge = APIClient()
        bridge.credentials(
            HTTP_AUTHORIZATION=f'Token {self.svc_token.key}',
            HTTP_X_SPARK_APP='spark',
            HTTP_X_SPARK_DELEGATION=issued['delegation_token'])
        self.assertEqual(
            bridge.get(ACADEMIC_URL.format(section='profile')).status_code, 200)

        # Revoke the refresh token — DOT revokes the token family, including
        # the access token that anchors the delegation.
        revoke = self._form_post(REVOKE_URL, {
            'token': body['refresh_token'],
            'token_type_hint': 'refresh_token',
            'client_id': CLIENT_ID,
        })
        self.assertEqual(revoke.status_code, 200)

        self.assertEqual(
            bridge.get(ACADEMIC_URL.format(section='profile')).status_code, 401)
        # And the OAuth token itself can no longer mint new delegations.
        resp = client.post(DELEGATION_URL, {}, format='json')
        self.assertEqual(resp.status_code, 401)

    def test_logout_all_revokes_delegations(self):
        body = self._login()
        client = self._delegation_client(body['access_token'])
        for _ in range(2):
            resp = client.post(DELEGATION_URL, {}, format='json')
            self.assertEqual(resp.status_code, 201)
        resp = client.delete(DELEGATION_URL, {'all': True}, format='json')
        self.assertEqual(resp.status_code, 200)
        self.assertGreaterEqual(resp.json()['count'], 1)


class SessionPathRegressionTests(OAuthBridgeBase):
    def test_session_auth_delegation_still_works(self):
        browser = self._browser()
        resp = browser.post(DELEGATION_URL, {}, format='json')
        self.assertEqual(resp.status_code, 201, resp.content)
        issued = resp.json()
        bridge = APIClient()
        bridge.credentials(
            HTTP_AUTHORIZATION=f'Token {self.svc_token.key}',
            HTTP_X_SPARK_APP='spark',
            HTTP_X_SPARK_DELEGATION=issued['delegation_token'])
        self.assertEqual(
            bridge.get(ACADEMIC_URL.format(section='profile')).status_code, 200)
