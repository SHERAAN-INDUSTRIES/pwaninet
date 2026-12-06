"""
SP-AUTH-02 tests — React consent surface for the Spark CLI OAuth client.

Covers:

- ``/o/authorize/`` GET for ``spark-cli`` redirects to the React
  ``/spark/sync`` route (and Workspaces still goes to ``/workspace/authorize``)
- ``GET /api/v1/oauth/authorize-context/`` returns the validated client
  presentation, hidden form fields, CSRF token and account section
- client branding comes from the server-side registry, never URL params
- unknown/unregistered clients and malformed requests fail closed
- Workspace Sync authorize-context keeps working (regression)
- consent POST still issues the protocol redirect to the loopback URI
"""

import base64
import hashlib
import secrets
import urllib.parse

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from oauth2_provider.models import Application
from rest_framework.test import APIClient

from workspace.views import WORKSPACES_CLIENT_ID

User = get_user_model()

AUTHORIZE_URL = '/o/authorize/'
OAUTH_CONTEXT_URL = '/api/v1/oauth/authorize-context/'
WORKSPACE_CONTEXT_URL = '/api/v1/workspace/authorize-context/'

SPARK_CLIENT_ID = 'spark-cli'
REDIRECT_URI = 'http://127.0.0.1/callback'
REACT_APP_URL = 'https://app-dev.pwaninet.app'


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode('ascii')


def _pkce() -> tuple:
    verifier = _b64url(secrets.token_bytes(32))
    challenge = _b64url(hashlib.sha256(verifier.encode('ascii')).digest())
    return verifier, challenge


def _react_app():
    return override_settings(VASTO_REACT_APP_URL=REACT_APP_URL)


class ConsentContextBase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='sync_student',
                                             password='pw')
        self.spark_app = Application.objects.create(
            name='Spark CLI', client_id=SPARK_CLIENT_ID,
            client_type=Application.CLIENT_PUBLIC,
            authorization_grant_type=Application.GRANT_AUTHORIZATION_CODE,
            redirect_uris=REDIRECT_URI,
            algorithm=Application.RS256_ALGORITHM,
            skip_authorization=False,
        )
        self.ws_app = Application.objects.create(
            name='Vasto Workspaces', client_id=WORKSPACES_CLIENT_ID,
            client_type=Application.CLIENT_CONFIDENTIAL,
            client_secret='ws-secret',
            authorization_grant_type=Application.GRANT_AUTHORIZATION_CODE,
            redirect_uris='https://workspaces.example.com/callback',
            algorithm=Application.RS256_ALGORITHM,
            skip_authorization=False,
        )

    def _browser(self, user=None):
        c = APIClient()
        c.force_login(user or self.user)
        return c

    def _params(self, client_id=SPARK_CLIENT_ID, scope='openid profile spark:bridge',
                redirect=REDIRECT_URI, state='st-123'):
        _verifier, challenge = _pkce()
        return {
            'response_type': 'code',
            'client_id': client_id,
            'redirect_uri': redirect,
            'scope': scope,
            'state': state,
            'code_challenge': challenge,
            'code_challenge_method': 'S256',
        }


@_react_app()
class ReactConsentRedirectTests(ConsentContextBase):
    def test_spark_cli_authorize_redirects_to_spark_sync(self):
        resp = self._browser().get(
            AUTHORIZE_URL, self._params(client_id=SPARK_CLIENT_ID))
        self.assertEqual(resp.status_code, 302)
        location = resp['Location']
        self.assertTrue(location.startswith(f'{REACT_APP_URL}/spark/sync'))
        # The OAuth transaction parameters survive the handoff.
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(location).query)
        self.assertEqual(query['client_id'], [SPARK_CLIENT_ID])
        self.assertEqual(query['state'], ['st-123'])
        self.assertIn('code_challenge', query)

    def test_workspaces_authorize_still_redirects_to_workspace_authorize(self):
        params = self._params(
            client_id=WORKSPACES_CLIENT_ID,
            redirect='https://workspaces.example.com/callback',
            scope='openid profile')
        resp = self._browser().get(AUTHORIZE_URL, params)
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(
            resp['Location'].startswith(
                f'{REACT_APP_URL}/workspace/authorize'))

    def test_unregistered_client_gets_no_react_redirect(self):
        params = self._params(client_id='not-a-client')
        resp = self._browser().get(AUTHORIZE_URL, params)
        # DOT rejects unknown clients before any consent render — the
        # response must never be a React redirect carrying the request.
        self.assertNotEqual(resp.status_code, 302)
        if resp.status_code == 302:
            self.assertNotIn('/spark/sync', resp['Location'])

    def test_unauthenticated_authorize_redirects_to_login_not_react(self):
        resp = APIClient().get(AUTHORIZE_URL, self._params())
        self.assertEqual(resp.status_code, 302)
        self.assertIn('/login/', resp['Location'])
        self.assertNotIn('/spark/sync', resp['Location'])


class OAuthAuthorizeContextTests(ConsentContextBase):
    def test_spark_context_returns_client_presentation(self):
        resp = self._browser().get(OAUTH_CONTEXT_URL, self._params())
        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        self.assertEqual(body['state'], 'consent')
        client = body['client']
        self.assertEqual(client['key'], 'spark')
        self.assertEqual(client['name'], 'Spark CLI')
        self.assertEqual(client['logo'], 'spark')
        self.assertEqual(client['tagline'], 'Sync with Spark CLI')
        scopes = {p['scope'] for p in client['permissions']}
        self.assertIn('spark:bridge', scopes)
        self.assertIn('openid', scopes)
        self.assertTrue(client['security_note'])
        self.assertEqual(
            client['completion']['title'], 'Successfully connected')
        self.assertIn('securely connected to Spark',
                      client['completion']['body'])
        # Validated form fields echo back for the consent POST.
        form = body['form']
        self.assertEqual(form['client_id'], SPARK_CLIENT_ID)
        self.assertEqual(form['redirect_uri'], REDIRECT_URI)
        self.assertEqual(form['response_type'], 'code')
        self.assertTrue(form['code_challenge'])
        self.assertEqual(form['code_challenge_method'], 'S256')
        self.assertTrue(body['csrf_token'])
        self.assertEqual(body['authorize_url'].rstrip('/'),
                         f'http://testserver/o/authorize')
        self.assertEqual(body['account']['username'], 'sync_student')

    def test_branding_cannot_be_injected_via_url_params(self):
        params = self._params()
        params['client'] = 'workspaces'
        params['logo'] = 'evil'
        params['tagline'] = 'spoofed'
        resp = self._browser().get(OAUTH_CONTEXT_URL, params)
        self.assertEqual(resp.status_code, 200, resp.content)
        client = resp.json()['client']
        self.assertEqual(client['key'], 'spark')
        self.assertEqual(client['logo'], 'spark')

    def test_unknown_client_rejected(self):
        resp = self._browser().get(
            OAUTH_CONTEXT_URL, self._params(client_id='ghost'))
        self.assertEqual(resp.status_code, 400)
        # DOT's validator rejects unregistered client_ids before the
        # application lookup runs.
        self.assertEqual(
            resp.json()['error']['code'], 'invalid_authorization_request')

    def test_invalid_redirect_rejected(self):
        resp = self._browser().get(
            OAUTH_CONTEXT_URL,
            self._params(redirect='https://evil.example.com/cb'))
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(
            resp.json()['error']['code'], 'invalid_authorization_request')

    def test_missing_params_rejected(self):
        resp = self._browser().get(OAUTH_CONTEXT_URL, {})
        self.assertEqual(resp.status_code, 400)

    def test_requires_authentication(self):
        resp = APIClient().get(OAUTH_CONTEXT_URL, self._params())
        self.assertEqual(resp.status_code, 401)
        self.assertEqual(
            resp.json()['error']['code'], 'authentication_required')

    def test_workspace_context_still_works(self):
        params = self._params(
            client_id=WORKSPACES_CLIENT_ID,
            redirect='https://workspaces.example.com/callback',
            scope='openid profile')
        resp = self._browser().get(WORKSPACE_CONTEXT_URL, params)
        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        self.assertEqual(body['application']['name'], 'Vasto Workspaces')
        self.assertIn('workspace_app_url', body)
        self.assertEqual(body['client']['key'], 'workspaces')

    def test_consent_post_still_issues_loopback_redirect(self):
        """End-to-end: context → approve POST → redirect carries code+state."""
        browser = self._browser()
        params = self._params(state='e2e-state')
        ctx = browser.get(OAUTH_CONTEXT_URL, params).json()
        post = {
            'allow': 'authorize',
            'csrfmiddlewaretoken': ctx['csrf_token'],
            **{k: v for k, v in ctx['form'].items() if v},
        }
        resp = browser.post(AUTHORIZE_URL, post)
        self.assertEqual(resp.status_code, 302, resp.content[:300])
        location = resp['Location']
        self.assertTrue(location.startswith(REDIRECT_URI))
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(location).query)
        self.assertIn('code', query)
        self.assertEqual(query['state'], ['e2e-state'])
