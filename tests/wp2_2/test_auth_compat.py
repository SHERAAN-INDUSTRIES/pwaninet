"""WP2.2 compatibility tests: legacy HTML auth flows must keep working after
the shared-service refactor, plus device accounts, account switching, email
verification and the Google-disabled contract.

    .venv/bin/python -m tests.wp2_2.run tests.wp2_2.test_auth_compat
"""
import json

from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import default_token_generator
from django.test import Client, TestCase
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from tests.wp2_2.helpers import (
    API, api_client, bootstrap_csrf, enable_2fa, get_api, make_user, post_json,
    totp_next,
)

User = get_user_model()


def html_client():
    return Client(enforce_csrf_checks=True)


def html_csrf(client):
    client.get('/accounts/login/')
    return client.cookies['csrftoken'].value


class LegacyHtmlLoginTests(TestCase):
    """The Django frontend login must be unaffected by the API layer."""

    def test_html_login_still_works(self):
        user = make_user('html-user', password='CorrectPass1!')
        self.user_id = user.pk
        client = html_client()
        token = html_csrf(client)
        response = client.post('/accounts/login/', {
            'username': 'html-user', 'password': 'CorrectPass1!',
        }, HTTP_X_CSRFTOKEN=token)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(client.session.get('_auth_user_id'), str(self.user_id))

    def test_html_login_2fa_challenge_still_works(self):
        secret, _ = enable_2fa(make_user('html-2fa', password='CorrectPass1!'))
        client = html_client()
        token = html_csrf(client)
        response = client.post('/accounts/login/', {
            'username': 'html-2fa', 'password': 'CorrectPass1!',
        }, HTTP_X_CSRFTOKEN=token)
        self.assertEqual(response.status_code, 302)
        self.assertIn('/login/2fa', response['Location'])
        # Complete the challenge through the HTML endpoint.
        response = client.post('/login/2fa/', {'code': totp_next(secret)},
                               HTTP_X_CSRFTOKEN=token)
        self.assertEqual(response.status_code, 302)


class LegacyRecoveryHtmlTests(TestCase):
    """Uniform recovery responses apply to the HTML flow too."""

    def setUp(self):
        self.secret, _ = enable_2fa(make_user('html-rec', password='OldPass1!'))
        make_user('html-nr', password='OldPass1!')

    def test_identify_no_longer_distinguishes_accounts(self):
        client = html_client()
        token = html_csrf(client)
        # Non-existent and non-2FA users now get the same challenge redirect
        # as eligible users — no enumeration via response shape.
        for username in ('html-rec', 'html-nr', 'ghost-user'):
            c = html_client()
            t = html_csrf(c)
            response = c.post('/users/password_reset/', {'username': username},
                              HTTP_X_CSRFTOKEN=t)
            self.assertEqual(response.status_code, 302, username)
            self.assertIn('/users/password_reset/verify/', response['Location'], username)

    def test_eligible_user_completes_html_recovery(self):
        client = html_client()
        token = html_csrf(client)
        client.post('/users/password_reset/', {'username': 'html-rec'},
                    HTTP_X_CSRFTOKEN=token)
        response = client.post('/users/password_reset/verify/',
                               {'code': totp_next(self.secret)},
                               HTTP_X_CSRFTOKEN=token)
        self.assertEqual(response.status_code, 302)
        self.assertIn('set-password', response['Location'])
        response = client.post('/users/password_reset/set-password/', {
            'new_password': 'NewPass999!', 'confirm_password': 'NewPass999!',
        }, HTTP_X_CSRFTOKEN=token)
        self.assertEqual(response.status_code, 302)
        user = User.objects.get(username='html-rec')
        self.assertTrue(user.check_password('NewPass999!'))


class DeviceAccountsAndSwitchTests(TestCase):
    DEVICE = 'a' * 64  # plausible device fingerprint (>=20 chars)

    def setUp(self):
        self.user_a = make_user('switch-a', password='PassA123!')
        self.user_b = make_user('switch-b', password='PassB123!')

    def _login_with_device(self, username, password):
        client = api_client()
        response = client.post(
            f'{API}/login/',
            data=json.dumps({'username': username, 'password': password}),
            content_type='application/json',
            HTTP_X_CSRFTOKEN=bootstrap_csrf(client),
            HTTP_X_DEVICE_ID=self.DEVICE,
        )
        assert response.status_code == 200, response.content
        return client

    def test_accounts_list_and_switch(self):
        client_a = self._login_with_device('switch-a', 'PassA123!')
        client_b = self._login_with_device('switch-b', 'PassB123!')

        # Account A sees both device accounts.
        response = client_a.get(f'{API}/accounts/', HTTP_X_DEVICE_ID=self.DEVICE)
        self.assertEqual(response.status_code, 200)
        ids = {a['id'] for a in response.json()['accounts']}
        self.assertEqual(ids, {self.user_a.id, self.user_b.id})

        # A switches to B; the session cookie is replaced.
        response = client_a.post(
            f'{API}/accounts/switch/',
            data=json.dumps({'account_id': self.user_b.id}),
            content_type='application/json',
            HTTP_X_CSRFTOKEN=bootstrap_csrf(client_a),
            HTTP_X_DEVICE_ID=self.DEVICE,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['account']['username'], 'switch-b')
        session = get_api(client_a, '/session/')
        self.assertEqual(session.json()['account']['username'], 'switch-b')

        # Switching back restores A's persistent session.
        response = client_a.post(
            f'{API}/accounts/switch/',
            data=json.dumps({'account_id': self.user_a.id}),
            content_type='application/json',
            HTTP_X_CSRFTOKEN=bootstrap_csrf(client_a),
            HTTP_X_DEVICE_ID=self.DEVICE,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['account']['username'], 'switch-a')

    def test_switch_to_foreign_account_rejected(self):
        outsider = make_user('switch-outsider', password='PassO123!')
        client = self._login_with_device('switch-a', 'PassA123!')
        response = client.post(
            f'{API}/accounts/switch/',
            data=json.dumps({'account_id': outsider.id}),
            content_type='application/json',
            HTTP_X_CSRFTOKEN=bootstrap_csrf(client),
            HTTP_X_DEVICE_ID=self.DEVICE,
        )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()['error']['code'], 'account_not_available')

    def test_accounts_requires_authentication(self):
        client = api_client()
        response = client.get(f'{API}/accounts/', HTTP_X_DEVICE_ID=self.DEVICE)
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()['error']['code'], 'authentication_required')


class EmailVerificationTests(TestCase):
    def setUp(self):
        self.user = make_user('mail-user', password='Pass123!', email='mail@example.com')
        self.client = api_client()
        post_json(self.client, '/login/', {
            'username': 'mail-user', 'password': 'Pass123!',
        })

    def test_resend_returns_uniform_state(self):
        with self.settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend'):
            response = post_json(self.client, '/email/resend/', {})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['state'], 'verification_sent')

    def test_resend_rate_limited(self):
        response = post_json(self.client, '/email/resend/', {})
        self.assertEqual(response.status_code, 200)
        # Second immediate resend still returns the same public state —
        # the limiter only suppresses the actual send, never the response.
        response = post_json(self.client, '/email/resend/', {})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['state'], 'verification_sent')

    def test_resend_requires_auth(self):
        client = api_client()
        response = post_json(client, '/email/resend/', {})
        self.assertEqual(response.status_code, 401)

    def test_verify_token(self):
        # Token embeds last_login — refresh so the signed value matches the
        # fresh user row the verifier loads.
        self.user.refresh_from_db()
        token = default_token_generator.make_token(self.user)
        uid = urlsafe_base64_encode(force_bytes(self.user.pk))
        response = self.client.get(f'{API}/email/verify/{uid}/{token}/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['state'], 'verified')
        self.user.refresh_from_db()
        self.assertTrue(self.user.email_verified)

    def test_verify_bad_token_uniform_error(self):
        uid = urlsafe_base64_encode(force_bytes(self.user.pk))
        response = self.client.get(f'{API}/email/verify/{uid}/bogus/')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['error']['code'], 'invalid_token')


class GoogleContractTests(TestCase):
    """Google sign-in stays on the existing provider flow; with the provider
    disabled the contract reports unavailability rather than breaking."""

    def test_google_complete_disabled_returns_403_json(self):
        client = api_client()
        response = client.post(
            '/users/google/complete/',
            data=json.dumps({'credential': 'fake'}),
            content_type='application/json',
            HTTP_X_CSRFTOKEN=bootstrap_csrf(client),
        )
        self.assertEqual(response.status_code, 403)
        self.assertIn('unavailable', response.json()['message'])

    def test_google_redirect_endpoint_still_exists(self):
        # The GIS redirect-mode endpoint must remain reachable (it is the
        # documented provider-controlled browser flow, not a JSON API).
        response = api_client().post('/users/google/redirect/', {})
        self.assertNotEqual(response.status_code, 404)
