"""WP2.2 2FA challenge contract tests — run only via the disposable runner:

    .venv/bin/python -m tests.wp2_2.run tests.wp2_2.test_auth_2fa
"""
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase

from tests.wp2_2.helpers import (
    api_client, enable_2fa, get_api, make_user, post_json, totp_next,
)

User = get_user_model()


class TwoFactorLoginTests(TestCase):
    def setUp(self):
        self.secret, self.recovery_codes = enable_2fa(
            make_user('api-2fa-user', password='CorrectPass1!')
        )
        self.client = api_client()

    def _login(self):
        return post_json(self.client, '/login/', {
            'username': 'api-2fa-user', 'password': 'CorrectPass1!',
        })

    def test_password_alone_never_authenticates(self):
        response = self._login()
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body['state'], 'challenge_pending')
        self.assertEqual(body['challenge']['type'], 'two_factor')
        self.assertIn('challenge_id', body['challenge'])
        # The password step must NOT produce an authenticated session.
        session = get_api(self.client, '/session/')
        self.assertEqual(session.json()['state'], 'challenge_pending')

    def test_totp_verify_completes_login(self):
        self._login()
        response = post_json(self.client, '/2fa/verify/', {'code': totp_next(self.secret)})
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body['state'], 'authenticated')
        self.assertEqual(body['account']['username'], 'api-2fa-user')

    def test_wrong_code_invalid_then_eventual_lockout(self):
        self._login()
        for i in range(4):
            response = post_json(self.client, '/2fa/verify/', {'code': '000000'})
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json()['error']['code'], 'invalid_code')
            self.assertEqual(
                response.json()['error']['remaining_attempts'], 4 - i)
        # 5th wrong code exhausts attempts; the NEXT attempt locks out.
        response = post_json(self.client, '/2fa/verify/', {'code': '000000'})
        self.assertEqual(response.status_code, 400)
        response = post_json(self.client, '/2fa/verify/', {'code': totp_next(self.secret)})
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.json()['error']['code'], 'too_many_attempts')

    def test_recovery_code_single_use(self):
        self._login()
        code = self.recovery_codes[0]
        response = post_json(self.client, '/2fa/verify/', {'code': code})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['state'], 'authenticated')

        # A fresh challenge cannot reuse the consumed code.
        client2 = api_client()
        post_json(client2, '/login/', {
            'username': 'api-2fa-user', 'password': 'CorrectPass1!',
        })
        response = post_json(client2, '/2fa/verify/', {'code': code})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['error']['code'], 'invalid_code')

    def test_verify_without_challenge_rejected(self):
        response = post_json(self.client, '/2fa/verify/', {'code': '123456'})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['error']['code'], 'no_challenge')

    def test_expired_challenge_rejected(self):
        self._login()
        with mock.patch('users.services.auth_challenge.time') as mock_time:
            mock_time.time.return_value = 9999999999
            response = post_json(self.client, '/2fa/verify/', {'code': '123456'})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['error']['code'], 'challenge_expired')

    def test_challenge_cancel_clears_pending(self):
        self._login()
        response = post_json(self.client, '/2fa/cancel/', {})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['state'], 'anonymous')
        session = get_api(self.client, '/session/')
        self.assertEqual(session.json()['state'], 'anonymous')
        # The cancelled challenge can no longer be completed.
        response = post_json(self.client, '/2fa/verify/', {'code': totp_next(self.secret)})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['error']['code'], 'no_challenge')

    def test_challenge_bound_to_initiating_session(self):
        # A second client cannot complete the first client's challenge.
        self._login()
        other = api_client()
        response = post_json(other, '/2fa/verify/', {'code': totp_next(self.secret)})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['error']['code'], 'no_challenge')

    def test_non_2fa_user_logs_in_directly(self):
        make_user('api-plain-user', password='CorrectPass1!')
        response = post_json(self.client, '/login/', {
            'username': 'api-plain-user', 'password': 'CorrectPass1!',
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['state'], 'authenticated')
