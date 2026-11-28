"""Contract tests for /api/v1/settings/* — run via the disposable runner:

    .venv/bin/python -m tests.wp2_2.run tests.wp_settings
"""
import pyotp
from django.test import TestCase

from tests.wp_settings import helpers as h


class AuthGateTests(TestCase):
    def test_anonymous_gets_401(self):
        client = h.api_client()
        for path in ('/profile/', '/academic/', '/privacy/', '/notifications/',
                     '/sessions/', '/blocked-users/', '/hidden-authors/',
                     '/2fa/', '/feedback/categories/'):
            response = h.get(client, path)
            self.assertEqual(response.status_code, 401, path)
            self.assertEqual(response.json()['error']['code'], 'authentication_required')

    def test_anonymous_mutation_gets_401(self):
        client = h.api_client()
        response = h.post(client, '/privacy/update/', {'profile_privacy': 'PRIVATE'})
        self.assertEqual(response.status_code, 401)

    def test_app_info_is_public(self):
        client = h.api_client()
        response = h.get(client, '/app-info/')
        self.assertEqual(response.status_code, 200)
        body = response.json()
        for key in ('apk_url', 'apk_download_path', 'app_invite_url',
                    'app_invite_token', 'qr_url', 'app_version'):
            self.assertIn(key, body)


class ProfileSettingsTests(TestCase):
    def setUp(self):
        self.user = h.make_user('settings-profile-user')
        self.client = h.login(h.api_client(), 'settings-profile-user')

    def test_profile_get_returns_form_state(self):
        response = h.get(self.client, '/profile/')
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body['profile']['username'], 'settings-profile-user')
        self.assertIn('collaboration_status', body['choices'])
        self.assertIn('bio', body['profile'])

    def test_profile_update_persists(self):
        response = h.post(self.client, '/profile/update/', {
            'bio': 'CS student',
            'headline': 'Builder',
            'skills': ['Python', 'Django'],
            'interests': 'AI, Web',
            'github_url': 'https://github.com/example',
        })
        self.assertEqual(response.status_code, 200, response.content)
        self.user.refresh_from_db()
        self.assertEqual(self.user.bio, 'CS student')
        self.assertEqual(self.user.headline, 'Builder')
        self.assertEqual(list(self.user.skills), ['Python', 'Django'])
        self.assertEqual(self.user.interests, 'AI, Web')
        # GET reflects the persisted value (same source Django uses).
        body = h.get(self.client, '/profile/').json()
        self.assertEqual(body['profile']['skills'], ['Python', 'Django'])

    def test_profile_update_validation_error(self):
        response = h.post(self.client, '/profile/update/', {
            'github_url': 'not-a-url',
        })
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['error']['code'], 'validation_failed')
        self.assertIn('fields', response.json()['error'])


class AcademicSettingsTests(TestCase):
    def setUp(self):
        self.user = h.make_user('settings-academic-user')
        self.client = h.login(h.api_client(), 'settings-academic-user')

    def test_academic_get_shape(self):
        response = h.get(self.client, '/academic/')
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertIn('academic', body)
        self.assertIn('options', body)
        self.assertIn('institutions', body['options'])
        self.assertIn('academic_levels', body['options'])
        self.assertIsNone(body['academic']['institution'])

    def test_academic_programmes_requires_scope(self):
        response = h.get(self.client, '/academic/programmes/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['programmes'], [])

    def test_academic_update_without_programme(self):
        response = h.post(self.client, '/academic/update/', {'bio': 'bio text'})
        self.assertEqual(response.status_code, 200, response.content)
        self.user.refresh_from_db()
        self.assertEqual(self.user.bio, 'bio text')


class PrivacySettingsTests(TestCase):
    def setUp(self):
        self.user = h.make_user('settings-privacy-user')
        self.client = h.login(h.api_client(), 'settings-privacy-user')

    def test_privacy_get_defaults(self):
        body = h.get(self.client, '/privacy/').json()
        self.assertEqual(body['profile_privacy'], 'AUTHENTICATED')
        self.assertEqual(body['post_privacy'], 'AUTHENTICATED')
        self.assertTrue(body['profile_privacy_choices'])
        self.assertTrue(body['post_privacy_choices'])

    def test_privacy_update_persists(self):
        response = h.post(self.client, '/privacy/update/', {
            'profile_privacy': 'PRIVATE', 'post_privacy': 'FOLLOWERS'})
        self.assertEqual(response.status_code, 200, response.content)
        self.user.refresh_from_db()
        self.assertEqual(self.user.profile_privacy, 'PRIVATE')
        self.assertEqual(self.user.post_privacy, 'FOLLOWERS')

    def test_privacy_update_rejects_invalid(self):
        response = h.post(self.client, '/privacy/update/', {'profile_privacy': 'PUBLIC'})
        self.assertEqual(response.status_code, 400)
        self.user.refresh_from_db()
        self.assertEqual(self.user.profile_privacy, 'AUTHENTICATED')


class NotificationSettingsTests(TestCase):
    def setUp(self):
        self.user = h.make_user('settings-notif-user')
        self.client = h.login(h.api_client(), 'settings-notif-user')

    def test_notifications_get_shape(self):
        body = h.get(self.client, '/notifications/').json()
        for key in ('email_enabled', 'push_enabled', 'in_app_enabled',
                    'in_app_toast_enabled', 'quiet_hours_enabled',
                    'type_preferences', 'event_groups', 'do_not_disturb_until'):
            self.assertIn(key, body)
        self.assertIn('POSTS_POST_LIKED', body['type_preferences'])
        self.assertTrue(body['event_groups'])

    def test_notifications_update_globals_and_types(self):
        response = h.put(self.client, '/notifications/update/', {
            'email_enabled': False,
            'push_enabled': True,
            'quiet_hours_enabled': True,
            'quiet_hours_start': '22:00',
            'quiet_hours_end': '07:00',
            'type_preferences': {
                'POSTS_POST_LIKED': {'email': False, 'push': True, 'in_app': True},
            },
        })
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertFalse(body['email_enabled'])
        self.assertEqual(body['quiet_hours_start'], '22:00')
        self.assertFalse(body['type_preferences']['POSTS_POST_LIKED']['email'])
        self.assertTrue(body['type_preferences']['POSTS_POST_LIKED']['push'])
        # Persisted server-side (same NotificationPreference the engine reads).
        pref = self.user.notification_preferences
        self.assertFalse(pref.email_enabled)
        self.assertEqual(str(pref.quiet_hours_start), '22:00:00')

    def test_notifications_update_rejects_bad_time(self):
        response = h.put(self.client, '/notifications/update/', {
            'quiet_hours_start': 'not-a-time',
        })
        self.assertEqual(response.status_code, 400)

    def test_dnd_set_and_clear(self):
        response = h.post(self.client, '/notifications/dnd/', {'hours': 8})
        self.assertEqual(response.status_code, 200)
        self.assertIsNotNone(response.json()['do_not_disturb_until'])
        response = h.delete(self.client, '/notifications/dnd/clear/')
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()['do_not_disturb_until'])


class SessionAndDeviceTests(TestCase):
    def setUp(self):
        self.user = h.make_user('settings-session-user')
        self.client = h.login(h.api_client(), 'settings-session-user')
        # Force session record creation like a real login would.
        h.get(self.client, '/sessions/')

    def test_sessions_get_shape(self):
        body = h.get(self.client, '/sessions/').json()
        self.assertIn('sessions', body)
        self.assertIn('trusted_devices', body)
        self.assertIn('blocked_devices', body)
        self.assertTrue(body['sessions'])
        current = [s for s in body['sessions'] if s['is_current']]
        self.assertEqual(len(current), 1)
        # Never leak raw session keys or device hashes.
        self.assertNotIn('session_key', body['sessions'][0])
        self.assertNotIn('device_hash', body['sessions'][0])

    def test_revoke_current_session_rejected(self):
        body = h.get(self.client, '/sessions/').json()
        current = next(s for s in body['sessions'] if s['is_current'])
        response = h.post(self.client, f"/sessions/{current['id']}/revoke/", {})
        self.assertEqual(response.status_code, 400)

    def test_revoke_unknown_session_404(self):
        response = h.post(self.client, '/sessions/999999/revoke/', {})
        self.assertEqual(response.status_code, 404)


class BlockedAndHiddenTests(TestCase):
    def setUp(self):
        self.user = h.make_user('settings-block-user')
        self.other = h.make_user('settings-block-other')
        self.client = h.login(h.api_client(), 'settings-block-user')

    def test_block_unblock_roundtrip(self):
        response = h.post(self.client, f'/blocked-users/{self.other.pk}/block/', {})
        self.assertEqual(response.status_code, 200)
        body = h.get(self.client, '/blocked-users/').json()
        self.assertEqual(len(body['blocked_users']), 1)
        self.assertEqual(body['blocked_users'][0]['username'], 'settings-block-other')
        response = h.post(self.client, f'/blocked-users/{self.other.pk}/unblock/', {})
        self.assertEqual(response.status_code, 200)
        body = h.get(self.client, '/blocked-users/').json()
        self.assertEqual(body['blocked_users'], [])

    def test_cannot_block_self(self):
        response = h.post(self.client, f'/blocked-users/{self.user.pk}/block/', {})
        self.assertEqual(response.status_code, 400)

    def test_hidden_authors_roundtrip(self):
        from users.models import HiddenAuthor
        HiddenAuthor.objects.create(hider=self.user, hidden_author=self.other)
        body = h.get(self.client, '/hidden-authors/').json()
        self.assertEqual(len(body['hidden_authors']), 1)
        response = h.post(self.client, f'/hidden-authors/{self.other.pk}/show/', {})
        self.assertEqual(response.status_code, 200)
        body = h.get(self.client, '/hidden-authors/').json()
        self.assertEqual(body['hidden_authors'], [])


class PasswordChangeTests(TestCase):
    def setUp(self):
        self.user = h.make_user('settings-pw-user', password='OldPass123!')
        self.client = h.login(h.api_client(), 'settings-pw-user', 'OldPass123!')

    def test_password_change_success(self):
        response = h.post(self.client, '/password/', {
            'current_password': 'OldPass123!',
            'new_password': 'NewPass456!',
            'confirm_password': 'NewPass456!',
        })
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['state'], 'changed')
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password('NewPass456!'))

    def test_password_change_wrong_current(self):
        response = h.post(self.client, '/password/', {
            'current_password': 'wrong',
            'new_password': 'NewPass456!',
            'confirm_password': 'NewPass456!',
        })
        self.assertEqual(response.status_code, 400)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password('OldPass123!'))

    def test_password_change_mismatch(self):
        response = h.post(self.client, '/password/', {
            'current_password': 'OldPass123!',
            'new_password': 'NewPass456!',
            'confirm_password': 'Different789!',
        })
        self.assertEqual(response.status_code, 400)


class TwoFactorTests(TestCase):
    def setUp(self):
        self.user = h.make_user('settings-2fa-user')
        self.client = h.login(h.api_client(), 'settings-2fa-user')

    def test_2fa_status_disabled(self):
        body = h.get(self.client, '/2fa/').json()
        self.assertFalse(body['is_enabled'])
        self.assertEqual(body['active_codes_count'], 0)

    def test_2fa_setup_returns_qr_and_secret(self):
        body = h.post(self.client, '/2fa/setup/', {}).json()
        self.assertEqual(body['state'], 'setup')
        self.assertIn('<svg', body['qr_svg'])
        self.assertTrue(body['manual_secret'])
        self.assertIn('otpauth', body['provisioning_uri'])

    def test_2fa_enroll_verify_disable_roundtrip(self):
        setup = h.post(self.client, '/2fa/setup/', {}).json()
        secret = setup['manual_secret'].replace(' ', '')
        code = pyotp.TOTP(secret).now()
        response = h.post(self.client, '/2fa/verify/', {'code': code})
        # Same-timestep replay protection may reject an immediate reuse;
        # use the next timestep like the login challenge tests do.
        if response.status_code == 400:
            import time
            code = pyotp.TOTP(secret).at(for_time=(int(time.time()) // 30 + 1) * 30)
            response = h.post(self.client, '/2fa/verify/', {'code': code})
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertEqual(body['state'], 'recovery_codes_display')
        self.assertTrue(body['recovery_codes'])
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_two_factor_enabled)

        status = h.get(self.client, '/2fa/').json()
        self.assertTrue(status['is_enabled'])
        self.assertGreater(status['active_codes_count'], 0)

    def test_2fa_disable_requires_valid_code(self):
        # Enroll first.
        setup = h.post(self.client, '/2fa/setup/', {}).json()
        secret = setup['manual_secret'].replace(' ', '')
        import time
        code = pyotp.TOTP(secret).at(for_time=(int(time.time()) // 30 + 1) * 30)
        h.post(self.client, '/2fa/verify/', {'code': code})

        # Replay protection rejects any timestep <= the enrollment timestep,
        # and valid_window only reaches ~1 step ahead of *now*, so reset the
        # consumed marker the way a user waiting for the next code would see.
        from users.models import UserTwoFactor
        UserTwoFactor.objects.filter(user=self.user).update(last_used_timestep=None)

        bad = h.post(self.client, '/2fa/disable/', {'code': '000000'})
        self.assertEqual(bad.status_code, 400)

        code = pyotp.TOTP(secret).now()
        good = h.post(self.client, '/2fa/disable/', {'code': code})
        self.assertEqual(good.status_code, 200, good.content)
        self.user.refresh_from_db()
        self.assertFalse(self.user.is_two_factor_enabled)


class AccountDeleteTests(TestCase):
    def setUp(self):
        self.user = h.make_user('settings-delete-user', password='DeleteMe123!')
        self.client = h.login(h.api_client(), 'settings-delete-user', 'DeleteMe123!')

    def test_delete_requires_password_and_confirmation(self):
        response = h.post(self.client, '/account/delete/', {
            'content_action': 'anonymize', 'password': 'wrong', 'confirm_delete': 'yes'})
        self.assertEqual(response.status_code, 400)
        self.assertTrue(h.User.objects.filter(pk=self.user.pk).exists())

    def test_delete_anonymize_success(self):
        response = h.post(self.client, '/account/delete/', {
            'content_action': 'anonymize',
            'password': 'DeleteMe123!',
            'confirm_delete': 'yes',
        })
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['state'], 'deleted')


class FeedbackTests(TestCase):
    def setUp(self):
        self.user = h.make_user('settings-feedback-user')
        self.client = h.login(h.api_client(), 'settings-feedback-user')

    def test_feedback_categories(self):
        body = h.get(self.client, '/feedback/categories/').json()
        self.assertTrue(body['categories'])
        values = {c['value'] for c in body['categories']}
        self.assertIn('BUG', values)
        self.assertIn('OTHER', values)

    def test_feedback_submit_validation(self):
        response = h.post(self.client, '/feedback/', {'subject': '', 'message': ''})
        self.assertEqual(response.status_code, 400)
        self.assertIn('fields', response.json()['error'])

    def test_feedback_submit_success(self):
        response = h.post(self.client, '/feedback/', {
            'subject': 'Test feedback',
            'category': 'BUG',
            'message': 'Something is broken.',
            'current_url': '/users/settings/',
        })
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['state'], 'submitted')
