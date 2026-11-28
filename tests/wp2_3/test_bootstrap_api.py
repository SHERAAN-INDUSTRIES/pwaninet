"""WP2.3 bootstrap API contract tests — schema, auth states, fields, perf."""
import json
from unittest import mock

from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.db import connection
from django.utils import timezone

from tests.wp2_3.helpers import (
    api_client, auth_csrf, get_bootstrap, get_unread, login, make_user,
    enable_2fa, totp_next, BOOTSTRAP, AUTH,
)

EXPECTED_SECTIONS = {
    'home', 'groups', 'messaging', 'documents', 'academic', 'spark',
    'notifications', 'profile', 'settings', 'downloads', 'uploads',
    'workspace_sync', 'admin_panel', 'django_admin',
}

EXPECTED_RELEASE_KEYS = {
    'app_version', 'app_build', 'latest_app_version', 'latest_app_build',
    'latest_apk_version', 'is_native_app', 'client_installed_version',
    'is_native_update_available', 'app_environment', 'app_release_date',
    'app_git_commit', 'app_git_branch', 'app_release_channel',
    'app_mandatory_update', 'static_fingerprint',
}


class BootstrapAuthTests(TestCase):
    def setUp(self):
        self.user = make_user('boot-user', password='TestPass123!')

    def test_anonymous_gets_401_json(self):
        client = api_client()
        response = get_bootstrap(client)
        self.assertEqual(response.status_code, 401)
        body = response.json()
        self.assertEqual(body['error']['code'], 'authentication_required')
        self.assertEqual(response['Cache-Control'], 'private, no-store')
        self.assertEqual(response['Vary'], 'Cookie')

    def test_anonymous_unread_gets_401(self):
        client = api_client()
        response = get_unread(client)
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()['error']['code'], 'authentication_required')

    def test_pending_2fa_gets_no_bootstrap_data(self):
        secret, _codes = enable_2fa(self.user)
        client = api_client()
        response = login(client, 'boot-user')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['state'], 'challenge_pending')

        bootstrap = get_bootstrap(client)
        self.assertEqual(bootstrap.status_code, 401)
        self.assertEqual(bootstrap.json()['error']['code'], 'challenge_pending')
        # No account/application data may leak in the denial.
        self.assertNotIn('account', bootstrap.json())
        self.assertNotIn('unread', bootstrap.json())

        unread = get_unread(client)
        self.assertEqual(unread.status_code, 401)
        self.assertEqual(unread.json()['error']['code'], 'challenge_pending')

    def test_disabled_account_cannot_login_or_bootstrap(self):
        self.user.is_active = False
        self.user.save(update_fields=['is_active'])
        client = api_client()
        response = login(client, 'boot-user')
        self.assertNotEqual(response.status_code, 200)
        self.assertEqual(get_bootstrap(client).status_code, 401)

    def test_session_expiry_returns_401(self):
        client = api_client()
        client.force_login(self.user)
        self.assertEqual(get_bootstrap(client).status_code, 200)
        client.logout()
        response = get_bootstrap(client)
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()['error']['code'], 'authentication_required')

    def test_post_method_rejected(self):
        client = api_client()
        client.force_login(self.user)
        response = client.post(
            f'{BOOTSTRAP}/', data='{}', content_type='application/json',
            HTTP_X_CSRFTOKEN=auth_csrf(client))
        self.assertEqual(response.status_code, 405)


class BootstrapSchemaTests(TestCase):
    def setUp(self):
        self.user = make_user('schema-user', password='TestPass123!',
                              global_role='NORMAL')
        self.client = api_client()
        self.client.force_login(self.user)

    def test_top_level_schema(self):
        response = get_bootstrap(self.client)
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body['version'], 1)
        self.assertIn('generated_at', body)
        timezone.datetime.fromisoformat(body['generated_at'])
        for key in ('account', 'capabilities', 'unread', 'preferences',
                    'release', 'invites'):
            self.assertIn(key, body)

    def test_account_section(self):
        account = get_bootstrap(self.client).json()['account']
        self.assertEqual(account['id'], str(self.user.pk))
        self.assertEqual(account['username'], 'schema-user')
        self.assertEqual(account['global_role'], 'NORMAL')
        self.assertFalse(account['is_staff'])
        self.assertFalse(account['has_completed_onboarding'])
        self.assertIn('email_verified', account)
        # Never expose session internals or secrets.
        for forbidden in ('session_key', 'password', 'totp', 'secret'):
            self.assertNotIn(forbidden, json.dumps(account).lower())

    def test_capabilities_sections(self):
        caps = get_bootstrap(self.client).json()['capabilities']
        self.assertEqual(set(caps['sections'].keys()), EXPECTED_SECTIONS)
        for name in EXPECTED_SECTIONS - {'admin_panel', 'django_admin'}:
            self.assertTrue(caps['sections'][name], name)
        self.assertFalse(caps['sections']['admin_panel'])
        self.assertFalse(caps['sections']['django_admin'])
        self.assertIn('voice_calling', caps['features'])
        self.assertIn('resumable_uploads', caps['features'])
        self.assertIsInstance(caps['features']['voice_calling'], bool)
        self.assertIsInstance(caps['features']['resumable_uploads'], bool)

    def test_staff_capabilities(self):
        staff = make_user('staff-user', password='TestPass123!', is_staff=True)
        client = api_client()
        client.force_login(staff)
        caps = get_bootstrap(client).json()['capabilities']
        self.assertTrue(caps['sections']['admin_panel'])
        self.assertTrue(caps['sections']['django_admin'])
        self.assertTrue(get_bootstrap(client).json()['account']['is_staff'])

    def test_unread_section_types(self):
        unread = get_bootstrap(self.client).json()['unread']
        for key in ('notifications', 'messages', 'group_activity',
                    'workspace_sync'):
            self.assertIn(key, unread)
        self.assertIsInstance(unread['notifications'], int)
        self.assertIsInstance(unread['messages'], int)
        self.assertIsInstance(unread['group_activity'], bool)
        self.assertIsInstance(unread['workspace_sync'], bool)

    def test_preferences_section(self):
        prefs = get_bootstrap(self.client).json()['preferences']
        for field in ('theme_preference', 'chat_theme_preference',
                      'font_size_preference', 'font_family_preference',
                      'font_style_preference', 'language_preference',
                      'audio_preference'):
            self.assertIn(field, prefs)
            self.assertIsInstance(prefs[field], str)

    def test_release_section_safe_scalars(self):
        release = get_bootstrap(self.client).json()['release']
        self.assertEqual(set(release.keys()), EXPECTED_RELEASE_KEYS)
        # Raw release objects and session secrets must never appear.
        blob = json.dumps(get_bootstrap(self.client).json()).lower()
        for forbidden in ('current_release', 'latest_release',
                          'session_key', 'sessionid', 'livekit',
                          'api_secret', 'api_key'):
            self.assertNotIn(forbidden, blob)

    def test_invites_section(self):
        invites = get_bootstrap(self.client).json()['invites']
        self.assertIn('app_url', invites)
        self.assertIn('platform_url', invites)

    def test_unread_endpoint_schema(self):
        response = get_unread(self.client)
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body['version'], 1)
        self.assertEqual(set(body.keys()),
                         {'version', 'generated_at', 'unread'})
        self.assertIn('notifications', body['unread'])

    def test_no_store_headers_on_success(self):
        response = get_bootstrap(self.client)
        self.assertEqual(response['Cache-Control'], 'private, no-store')
        self.assertEqual(response['Vary'], 'Cookie')


class BootstrapAccountIsolationTests(TestCase):
    def test_bootstrap_never_contains_other_account_data(self):
        from notifications.models import NotificationObject
        user_a = make_user('iso-a', password='TestPass123!')
        user_b = make_user('iso-b', password='TestPass123!')
        NotificationObject.objects.create(
            recipient=user_b, notification_type='SYSTEM',
            category='SYSTEM', title='B-only notification')

        client_a = api_client()
        client_a.force_login(user_a)
        body = get_bootstrap(client_a).json()

        self.assertEqual(body['account']['id'], str(user_a.pk))
        self.assertEqual(body['account']['username'], 'iso-a')
        # B's notification must not leak into A's unread count.
        self.assertEqual(body['unread']['notifications'], 0)
        blob = json.dumps(body)
        self.assertNotIn('iso-b', blob)
        self.assertNotIn('B-only notification', blob)

    def test_account_switch_reflects_new_identity(self):
        device = 'b' * 64
        user_a = make_user('sw-a', password='PassA123!')
        user_b = make_user('sw-b', password='PassB123!')
        client_a = api_client()
        resp = login(client_a, 'sw-a', 'PassA123!', device_id=device)
        self.assertEqual(resp.status_code, 200, resp.content)
        client_b = api_client()
        resp = login(client_b, 'sw-b', 'PassB123!', device_id=device)
        self.assertEqual(resp.status_code, 200, resp.content)

        self.assertEqual(
            get_bootstrap(client_a).json()['account']['username'], 'sw-a')

        # A switches to B on the shared device.
        switch = client_a.post(
            f'{AUTH}/accounts/switch/',
            data=json.dumps({'account_id': user_b.id}),
            content_type='application/json',
            HTTP_X_CSRFTOKEN=auth_csrf(client_a),
            HTTP_X_DEVICE_ID=device,
        )
        self.assertEqual(switch.status_code, 200, switch.content)

        body = get_bootstrap(client_a).json()
        self.assertEqual(body['account']['id'], str(user_b.pk))
        self.assertEqual(body['account']['username'], 'sw-b')

    def test_logout_then_bootstrap_401(self):
        user = make_user('logout-user', password='TestPass123!')
        client = api_client()
        client.force_login(user)
        client.post(f'{AUTH}/logout/', HTTP_X_CSRFTOKEN=auth_csrf(client))
        self.assertEqual(get_bootstrap(client).status_code, 401)


class BootstrapResilienceTests(TestCase):
    def setUp(self):
        self.user = make_user('resil-user', password='TestPass123!')
        self.client = api_client()
        self.client.force_login(self.user)

    def test_release_metadata_failure_degrades(self):
        with mock.patch(
                'pwaninet.context_processors.release_metadata',
                side_effect=RuntimeError('release service down')):
            response = get_bootstrap(self.client)
        self.assertEqual(response.status_code, 200)
        release = response.json()['release']
        self.assertTrue(release.get('app_version'))

    def test_unread_service_failure_returns_nulls(self):
        with mock.patch(
                'notifications.services.notification_service.'
                'get_cached_unread_count',
                side_effect=RuntimeError('cache down')):
            response = get_bootstrap(self.client)
        self.assertEqual(response.status_code, 200)
        unread = response.json()['unread']
        # Optional subsystem failure must not 500 or leak; nulls documented.
        self.assertIsNone(unread['notifications'])

    def test_query_count_bounded(self):
        # Warm the per-user caches, then measure a steady-state request.
        get_bootstrap(self.client)
        get_unread(self.client)
        with CaptureQueriesContext(connection) as ctx:
            response = get_bootstrap(self.client)
        self.assertEqual(response.status_code, 200)
        # Baseline measured in WP2.3 performance report; bound is generous
        # to tolerate release-service variance but catches N+1 regressions.
        self.assertLessEqual(len(ctx.captured_queries), 15,
                             f'too many queries: {len(ctx.captured_queries)}')
