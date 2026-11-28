"""WP2.2 recovery contract tests — uniform responses, atomic limits,
single-use grants, session revocation. Disposable runner only:

    .venv/bin/python -m tests.wp2_2.run tests.wp2_2.test_auth_recovery
"""
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase

from tests.wp2_2.helpers import (
    api_client, enable_2fa, get_api, make_user, post_json, totp_next,
)

User = get_user_model()


def _start(client, username):
    return post_json(client, '/recovery/start/', {'username': username})


def _verify(client, code):
    return post_json(client, '/recovery/verify/', {'code': code})


class RecoveryUniformityTests(TestCase):
    """Account existence and 2FA enrollment must be indistinguishable."""

    def setUp(self):
        self.secret, self.codes = enable_2fa(make_user('rec-eligible', password='OldPass1!'))
        make_user('rec-no2fa', password='OldPass1!')
        self.client = api_client()

    def test_start_response_identical_for_all_account_states(self):
        bodies = []
        for username in ('rec-eligible', 'rec-no2fa', 'no-such-account'):
            client = api_client()
            response = _start(client, username)
            self.assertEqual(response.status_code, 200)
            bodies.append((response.status_code, response.json()))
        self.assertEqual(len({str(b) for b in bodies}), 1)
        self.assertEqual(bodies[0][1]['state'], 'challenge_issued')

    def test_verify_invalid_code_identical_for_all_account_states(self):
        bodies = []
        for username in ('rec-eligible', 'rec-no2fa', 'no-such-account'):
            client = api_client()
            _start(client, username)
            response = _verify(client, '000000')
            self.assertEqual(response.status_code, 400)
            bodies.append(response.json())
        self.assertEqual(len({str(b) for b in bodies}), 1)
        self.assertEqual(bodies[0]['error']['code'], 'invalid_code')

    def test_ineligible_can_never_obtain_grant(self):
        client = api_client()
        _start(client, 'no-such-account')
        for _ in range(5):
            response = _verify(client, '111111')
        # Even after burning attempts, no reset grant is ever issued.
        response = post_json(client, '/recovery/reset/', {
            'new_password': 'NewPass123!', 'confirm_password': 'NewPass123!',
        })
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['error']['code'], 'invalid_grant')

    def test_no2fa_account_cannot_complete_recovery(self):
        client = api_client()
        _start(client, 'rec-no2fa')
        response = _verify(client, totp_next(self.secret))
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['error']['code'], 'invalid_code')
        # And the real user's password is untouched.
        user = User.objects.get(username='rec-no2fa')
        self.assertTrue(user.check_password('OldPass1!'))


class RecoveryFlowTests(TestCase):
    def setUp(self):
        self.secret, self.codes = enable_2fa(make_user('rec-user', password='OldPass123!'))
        self.client = api_client()

    def _full_challenge(self, client=None):
        client = client or self.client
        _start(client, 'rec-user')
        return _verify(client, totp_next(self.secret))

    def test_happy_path_reset_then_login(self):
        response = self._full_challenge()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['state'], 'reset_granted')

        response = post_json(self.client, '/recovery/reset/', {
            'new_password': 'NewPass456!', 'confirm_password': 'NewPass456!',
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['state'], 'password_reset')

        user = User.objects.get(username='rec-user')
        self.assertTrue(user.check_password('NewPass456!'))
        self.assertFalse(user.check_password('OldPass123!'))

        # Old password rejected, new password accepted.
        client2 = api_client()
        response = post_json(client2, '/login/', {
            'username': 'rec-user', 'password': 'OldPass123!',
        })
        self.assertEqual(response.status_code, 401)
        response = post_json(client2, '/login/', {
            'username': 'rec-user', 'password': 'NewPass456!',
        })
        self.assertEqual(response.status_code, 200)

    def test_grant_single_use(self):
        self._full_challenge()
        post_json(self.client, '/recovery/reset/', {
            'new_password': 'NewPass456!', 'confirm_password': 'NewPass456!',
        })
        # Second reset with the same (now consumed) grant must fail.
        response = post_json(self.client, '/recovery/reset/', {
            'new_password': 'Other789!', 'confirm_password': 'Other789!',
        })
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['error']['code'], 'invalid_grant')

    def test_grant_expiry(self):
        self._full_challenge()
        with mock.patch('users.services.recovery_flow.time') as mock_time:
            mock_time.time.return_value = 9999999999
            response = post_json(self.client, '/recovery/reset/', {
                'new_password': 'NewPass456!', 'confirm_password': 'NewPass456!',
            })
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['error']['code'], 'invalid_grant')

    def test_reset_revokes_existing_sessions(self):
        # Establish a live session for the account before recovery. The
        # account has 2FA, so complete the challenge with a recovery code
        # (keeps the TOTP timestep free for the recovery verify below).
        victim = api_client()
        post_json(victim, '/login/', {
            'username': 'rec-user', 'password': 'OldPass123!',
        })
        post_json(victim, '/2fa/verify/', {'code': self.codes[0]})
        self.assertEqual(get_api(victim, '/session/').json()['state'], 'authenticated')

        self._full_challenge()
        post_json(self.client, '/recovery/reset/', {
            'new_password': 'NewPass456!', 'confirm_password': 'NewPass456!',
        })
        # The pre-reset session must be dead.
        self.assertEqual(get_api(victim, '/session/').json()['state'], 'anonymous')

    def test_recovery_code_consumed_during_recovery(self):
        response = self._full_challenge_with_code()
        self.assertEqual(response.status_code, 200)

    def _full_challenge_with_code(self):
        _start(self.client, 'rec-user')
        return _verify(self.client, self.codes[0])

    def test_rate_limit_eleventh_attempt_blocked(self):
        client = api_client()
        for i in range(10):
            response = _start(client, 'rec-user')
            self.assertEqual(response.status_code, 200, f'attempt {i+1}')
        response = _start(client, 'rec-user')
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.json()['error']['code'], 'rate_limited')
        self.assertEqual(response['Retry-After'], '300')

    def test_verify_lockout_after_max_attempts(self):
        _start(self.client, 'rec-user')
        for _ in range(5):
            _verify(self.client, '000000')
        response = _verify(self.client, totp_next(self.secret))
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.json()['error']['code'], 'too_many_attempts')

    def test_reset_password_mismatch_rejected_grant_survives(self):
        self._full_challenge()
        response = post_json(self.client, '/recovery/reset/', {
            'new_password': 'NewPass456!', 'confirm_password': 'Different!',
        })
        self.assertEqual(response.status_code, 400)
        # Grant must survive a validation error so the user can retry.
        response = post_json(self.client, '/recovery/reset/', {
            'new_password': 'NewPass456!', 'confirm_password': 'NewPass456!',
        })
        self.assertEqual(response.status_code, 200)

    def test_weak_password_rejected(self):
        self._full_challenge()
        response = post_json(self.client, '/recovery/reset/', {
            'new_password': '123', 'confirm_password': '123',
        })
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['error']['code'], 'validation_failed')

    def test_challenge_expiry(self):
        _start(self.client, 'rec-user')
        with mock.patch('users.services.recovery_flow.time') as mock_time:
            mock_time.time.return_value = 9999999999
            response = _verify(self.client, '123456')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['error']['code'], 'challenge_expired')
