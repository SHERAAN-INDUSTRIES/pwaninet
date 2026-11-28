"""WP2.2 auth API contract tests: CSRF bootstrap, session state, login,
logout, registration — run only via the disposable runner:

    .venv/bin/python -m tests.wp2_2.run tests.wp2_2.test_auth_api
"""
import json

from django.contrib.auth import get_user_model
from django.conf import settings
from django.test import TestCase, override_settings

from tests.wp2_2.helpers import (
    API, api_client, bootstrap_csrf, get_api, make_user, post_json,
)

User = get_user_model()


class CsrfBootstrapTests(TestCase):
    def test_csrf_endpoint_returns_token_and_cookie(self):
        client = api_client()
        response = client.get(f'{API}/csrf/')
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertIn('csrfToken', body)
        self.assertTrue(body['csrfToken'])
        self.assertIn('csrftoken', client.cookies)
        # The body token is a fresh masked token (64 chars); the cookie holds
        # the 32-char secret. Django accepts either on unsafe requests.
        self.assertEqual(len(body['csrfToken']), 64)
        self.assertIn('no-store', response['Cache-Control'])

    def test_session_anonymous_by_default(self):
        client = api_client()
        response = get_api(client, '/session/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'state': 'anonymous'})
        self.assertIn('no-store', response['Cache-Control'])


class LoginContractTests(TestCase):
    def setUp(self):
        self.user = make_user('api-login-user', password='CorrectPass1!')
        self.client = api_client()

    def test_login_success_returns_authenticated_state(self):
        response = post_json(self.client, '/login/', {
            'username': 'api-login-user', 'password': 'CorrectPass1!',
        })
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body['state'], 'authenticated')
        self.assertEqual(body['account']['username'], 'api-login-user')
        self.assertEqual(body['account']['id'], str(self.user.pk))
        # Account payload must not leak internals.
        for forbidden in ('password', 'session_key', 'is_staff', 'is_superuser', 'groups'):
            self.assertNotIn(forbidden, body['account'])
        self.assertIn('no-store', response['Cache-Control'])

    def test_login_invalid_credentials_uniform_401(self):
        response = post_json(self.client, '/login/', {
            'username': 'api-login-user', 'password': 'wrong',
        })
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()['error']['code'], 'invalid_credentials')

    def test_login_unknown_account_same_error_shape(self):
        response = post_json(self.client, '/login/', {
            'username': 'no-such-user', 'password': 'whatever1!',
        })
        self.assertEqual(response.status_code, 401)
        body = response.json()
        self.assertEqual(body['error']['code'], 'invalid_credentials')
        self.assertNotIn('account', body)

    def test_login_disabled_account_rejected(self):
        disabled = make_user('api-disabled', password='CorrectPass1!', is_active=False)
        response = post_json(self.client, '/login/', {
            'username': 'api-disabled', 'password': 'CorrectPass1!',
        })
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()['error']['code'], 'invalid_credentials')

    def test_login_missing_fields_validation(self):
        response = post_json(self.client, '/login/', {'username': 'x'})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['error']['code'], 'validation_failed')

    def test_login_case_insensitive_and_email_identifier(self):
        make_user('api-mixed', password='CorrectPass1!', email='Mixed@Example.com')
        for identifier in ('API-MIXED', 'mixed@example.com'):
            client = api_client()
            response = post_json(client, '/login/', {
                'username': identifier, 'password': 'CorrectPass1!',
            })
            self.assertEqual(response.status_code, 200, identifier)
            self.assertEqual(response.json()['state'], 'authenticated')

    def test_session_reflects_authenticated_user(self):
        post_json(self.client, '/login/', {
            'username': 'api-login-user', 'password': 'CorrectPass1!',
        })
        response = get_api(self.client, '/session/')
        self.assertEqual(response.json()['state'], 'authenticated')
        self.assertEqual(response.json()['account']['username'], 'api-login-user')

    def test_login_unsafe_next_rejected(self):
        response = post_json(self.client, '/login/', {
            'username': 'api-login-user', 'password': 'CorrectPass1!',
            'next': 'https://evil.example.com/phish',
        })
        self.assertEqual(response.status_code, 200)
        # Unsafe continuation must not be echoed back.
        self.assertNotIn('evil.example.com', response.content.decode())

    def test_session_cookie_rotates_on_login(self):
        # Establish a pre-auth session (recovery start mutates session state).
        post_json(self.client, '/recovery/start/', {'username': 'api-login-user'})
        before = self.client.cookies.get('sessionid')
        self.assertIsNotNone(before)
        post_json(self.client, '/login/', {
            'username': 'api-login-user', 'password': 'CorrectPass1!',
        })
        after = self.client.cookies.get('sessionid')
        self.assertIsNotNone(after)
        self.assertNotEqual(before.value, after.value)


class LogoutTests(TestCase):
    def setUp(self):
        self.user = make_user('api-logout-user', password='CorrectPass1!')
        self.client = api_client()
        post_json(self.client, '/login/', {
            'username': 'api-logout-user', 'password': 'CorrectPass1!',
        })

    def test_logout_returns_anonymous_and_kills_session(self):
        response = post_json(self.client, '/logout/', {})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['state'], 'anonymous')
        # The old session must be dead server-side.
        response = get_api(self.client, '/session/')
        self.assertEqual(response.json()['state'], 'anonymous')

    def test_logout_anonymous_is_harmless(self):
        client = api_client()
        response = post_json(client, '/logout/', {})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['state'], 'anonymous')


class CsrfEnforcementTests(TestCase):
    def setUp(self):
        make_user('api-csrf-user', password='CorrectPass1!')

    @override_settings(MIDDLEWARE=[
        'pwaninet.middleware.csrf_exempt.CSRFExemptMiddleware',
        *settings.MIDDLEWARE,
    ])
    def test_missing_csrf_rejected_with_json_403(self):
        client = api_client()
        client.get(f'{API}/csrf/')  # cookie only, no header token sent
        response = client.post(
            f'{API}/login/',
            data=json.dumps({'username': 'api-csrf-user', 'password': 'x'}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 403)
        body = response.json()
        self.assertEqual(body['error']['code'], 'csrf_failed')

    def test_invalid_csrf_rejected(self):
        client = api_client()
        bootstrap_csrf(client)
        response = client.post(
            f'{API}/login/',
            data=json.dumps({'username': 'api-csrf-user', 'password': 'x'}),
            content_type='application/json',
            HTTP_X_CSRFTOKEN='bogus-token-value',
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()['error']['code'], 'csrf_failed')

    def test_login_with_valid_csrf_succeeds(self):
        client = api_client()
        token = bootstrap_csrf(client)
        response = client.post(
            f'{API}/login/',
            data=json.dumps({'username': 'api-csrf-user', 'password': 'CorrectPass1!'}),
            content_type='application/json',
            HTTP_X_CSRFTOKEN=token,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['state'], 'authenticated')


class RegisterContractTests(TestCase):
    def setUp(self):
        self.client = api_client()

    def _register(self, **overrides):
        payload = {
            'username': 'api_new_user',
            'password1': 'Str0ng!Passw0rd',
            'password2': 'Str0ng!Passw0rd',
        }
        payload.update(overrides)
        return post_json(self.client, '/register/', payload)

    def test_register_success_does_not_login(self):
        response = self._register()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['state'], 'registered')
        self.assertIn('/login', response.json()['next'])
        self.assertTrue(User.objects.filter(username='api_new_user').exists())
        # Registration must not establish a session (parity with HTML flow).
        session = get_api(self.client, '/session/')
        self.assertEqual(session.json()['state'], 'anonymous')

    def test_register_duplicate_username_rejected(self):
        make_user('api_dup_user')
        response = self._register(username='api_dup_user')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['error']['code'], 'validation_failed')
        self.assertIn('username', response.json()['error']['fields'])

    def test_register_password_mismatch_rejected(self):
        response = self._register(password2='different')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['error']['code'], 'validation_failed')

    def test_register_invalid_username_rejected(self):
        response = self._register(username='bad name!')
        self.assertEqual(response.status_code, 400)

    def test_register_with_email_derives_username(self):
        response = self._register(username='newperson@example.com')
        self.assertEqual(response.status_code, 200)
        user = User.objects.get(email='newperson@example.com')
        self.assertTrue(user.username)
