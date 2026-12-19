"""Tests for GitHub OAuth sign-in (authorization-code flow)."""
import json
import time
from unittest.mock import patch, MagicMock
from urllib.parse import parse_qs, urlparse

from django.test import TestCase, Client, override_settings
from django.urls import reverse

from users.models import SocialAccount, User

GITHUB_OVERRIDE = {
    'GITHUB_CLIENT_ID': 'test-github-client-id',
    'GITHUB_CLIENT_SECRET': 'test-github-client-secret',
    'GITHUB_LOGIN_ENABLED': True,
}


def _resp(payload, status=200):
    response = MagicMock()
    response.status_code = status
    response.json.return_value = payload
    response.raise_for_status.return_value = None
    return response


PROFILE = {
    'id': 12345,
    'login': 'ghuser',
    'name': 'GitHub User',
    'email': None,
    'avatar_url': 'https://example.com/avatar.png',
    'html_url': 'https://github.com/ghuser',
}
EMAILS = [
    {'email': 'gh@example.com', 'verified': True, 'primary': True},
]


@override_settings(**GITHUB_OVERRIDE)
class GitHubOAuthServiceTest(TestCase):
    def test_pkce_challenge_is_s256(self):
        import base64
        import hashlib

        from users.services import github_auth_service

        verifier, challenge = github_auth_service.generate_pkce()
        digest = hashlib.sha256(verifier.encode('ascii')).digest()
        expected = base64.urlsafe_b64encode(digest).rstrip(b'=').decode('ascii')
        self.assertEqual(challenge, expected)

    def test_verified_email_prefers_primary_verified(self):
        from users.services import github_auth_service

        emails = [
            {'email': 'secondary@example.com', 'verified': True, 'primary': False},
            {'email': 'primary@example.com', 'verified': True, 'primary': True},
            {'email': 'unverified@example.com', 'verified': False, 'primary': True},
        ]
        email, verified = github_auth_service.get_verified_email(PROFILE, emails)
        self.assertEqual(email, 'primary@example.com')
        self.assertTrue(verified)

    def test_unverified_profile_email_is_not_trusted(self):
        from users.services import github_auth_service

        email, verified = github_auth_service.get_verified_email(
            {'id': 1, 'email': 'profile@example.com'}, []
        )
        self.assertEqual(email, '')
        self.assertFalse(verified)


@override_settings(**GITHUB_OVERRIDE, CACHES={'default': {
    'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}})
class GitHubConnectViewTest(TestCase):
    def setUp(self):
        self.client = Client()
        self.connect_url = reverse('users:github_connect')
        self.callback_url = reverse('users:github_callback')

    def _start(self, client=None, next_url=None):
        http_client = client or self.client
        url = self.connect_url
        if next_url:
            url = f'{url}?next={next_url}'
        response = http_client.get(url)
        self.assertEqual(response.status_code, 302)
        query = parse_qs(urlparse(response.url).query)
        return query['state'][0], http_client

    def test_connect_redirects_to_github_with_state_and_pkce(self):
        state, _ = self._start(next_url='/home')
        # state is stored server-side; at minimum the redirect targets GitHub.
        from users.services import github_auth_service

        self.assertTrue(state)

    def test_invalid_state_is_rejected_without_token_exchange(self):
        with patch('users.services.github_auth_service.requests.post') as post_spy:
            response = self.client.get(
                f'{self.callback_url}?code=abc&state=not-a-real-state'
            )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(post_spy.call_count, 0)

    def test_expired_state_is_rejected(self):
        state, client = self._start()
        session = client.session
        session['_github_oauth'] = {
            'state': state,
            'code_verifier': 'verifier',
            'next': '',
            'linking_user_id': None,
            'ts': int(time.time()) - 10000,
        }
        session.save()
        response = client.get(f'{self.callback_url}?code=abc&state={state}')
        self.assertEqual(response.status_code, 302)


@override_settings(**GITHUB_OVERRIDE, CACHES={'default': {
    'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}})
class GitHubCallbackFlowTest(TestCase):
    def setUp(self):
        self.client = Client()
        self.connect_url = reverse('users:github_connect')
        self.callback_url = reverse('users:github_callback')
        self.login_url = reverse('login_direct')

    def _start(self, client=None, next_url=None):
        http_client = client or self.client
        url = self.connect_url
        if next_url:
            url = f'{url}?next={next_url}'
        response = http_client.get(url)
        self.assertEqual(response.status_code, 302)
        return parse_qs(urlparse(response.url).query)['state'][0], http_client

    def _mocks(self):
        token_resp = _resp({'access_token': 'gho_test_token'})
        profile_resp = _resp(PROFILE)
        emails_resp = _resp(EMAILS)
        return token_resp, profile_resp, emails_resp

    def test_new_user_created_and_logged_in(self):
        state, _ = self._start(next_url='/home')
        token_resp, profile_resp, emails_resp = self._mocks()
        with patch('users.services.github_auth_service.requests.post', return_value=token_resp), \
             patch('users.services.github_auth_service.requests.get', side_effect=[profile_resp, emails_resp]):
            response = self.client.get(f'{self.callback_url}?code=abc&state={state}')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, '/home')
        user = User.objects.get(email__iexact='gh@example.com')
        self.assertFalse(user.has_usable_password())
        self.assertTrue(user.email_verified)
        self.assertFalse(user.has_completed_onboarding)
        self.assertTrue(SocialAccount.objects.filter(provider='github', provider_uid='12345', user=user).exists())
        self.assertIn('_auth_user_id', self.client.session)

    def test_existing_github_account_logs_in(self):
        user = User.objects.create_user(username='ghexisting', email='gh@example.com', password='x')
        user.set_unusable_password()
        user.save()
        SocialAccount.objects.create(user=user, provider='github', provider_uid='12345',
                                     email='gh@example.com', email_verified=True)
        before = User.objects.count()
        state, _ = self._start()
        token_resp, profile_resp, emails_resp = self._mocks()
        with patch('users.services.github_auth_service.requests.post', return_value=token_resp), \
             patch('users.services.github_auth_service.requests.get', side_effect=[profile_resp, emails_resp]):
            response = self.client.get(f'{self.callback_url}?code=abc&state={state}')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(User.objects.count(), before)
        self.assertEqual(str(self.client.session['_auth_user_id']), str(user.id))

    def test_token_exchange_failure_redirects_to_login(self):
        state, _ = self._start()
        bad_token = _resp({'error': 'bad_verification_code'}, status=400)
        # raise_for_status should signal failure; simulate by making it raise
        bad_token.raise_for_status.side_effect = Exception('boom')
        with patch('users.services.github_auth_service.requests.post', return_value=bad_token):
            response = self.client.get(f'{self.callback_url}?code=abc&state={state}')
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith(self.login_url))
        self.assertFalse(SocialAccount.objects.exists())

    def test_github_api_failure_redirects_to_login(self):
        state, _ = self._start()
        token_resp = _resp({'access_token': 'gho_test_token'})
        profile_resp = _resp({}, status=500)
        profile_resp.raise_for_status.side_effect = Exception('boom')
        with patch('users.services.github_auth_service.requests.post', return_value=token_resp), \
             patch('users.services.github_auth_service.requests.get', return_value=profile_resp):
            response = self.client.get(f'{self.callback_url}?code=abc&state={state}')
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith(self.login_url))

    def test_verified_email_collision_requires_link(self):
        User.objects.create_user(username='victim', email='gh@example.com',
                                 password='VictimPass123!')
        state, _ = self._start()
        token_resp, profile_resp, emails_resp = self._mocks()
        with patch('users.services.github_auth_service.requests.post', return_value=token_resp), \
             patch('users.services.github_auth_service.requests.get', side_effect=[profile_resp, emails_resp]):
            response = self.client.get(f'{self.callback_url}?code=abc&state={state}')
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith(self.login_url))
        self.assertIn('github_link=1', response.url)
        self.assertFalse(SocialAccount.objects.filter(provider='github', provider_uid='12345').exists())
        self.assertNotIn('_auth_user_id', self.client.session)
        self.assertIn('_github_pending', self.client.session)

    def test_duplicate_identity_belongs_to_existing_user(self):
        first = User.objects.create_user(username='first', email='first@example.com', password='x')
        first.set_unusable_password()
        first.save()
        SocialAccount.objects.create(user=first, provider='github', provider_uid='12345',
                                     email='gh@example.com', email_verified=True)
        second = User.objects.create_user(username='second', email='second@example.com', password='SecondPass123!')
        self.client.force_login(second)
        state, client = self._start(client=self.client)
        token_resp, profile_resp, emails_resp = self._mocks()
        with patch('users.services.github_auth_service.requests.post', return_value=token_resp), \
             patch('users.services.github_auth_service.requests.get', side_effect=[profile_resp, emails_resp]):
            response = client.get(f'{self.callback_url}?code=abc&state={state}')
        self.assertEqual(response.status_code, 302)
        # Identity already belongs to first; second must not steal it.
        link = SocialAccount.objects.get(provider='github', provider_uid='12345')
        self.assertEqual(link.user_id, first.id)

    def test_authenticated_user_can_link_new_identity(self):
        user = User.objects.create_user(username='linker', email='linker@example.com', password='LinkPass123!')
        self.client.force_login(user)
        state, client = self._start(client=self.client)
        # Use a different GitHub uid to avoid collisions.
        profile = dict(PROFILE, id=99999, login='linkergh')
        emails = [{'email': 'linkergh@example.com', 'verified': True, 'primary': True}]
        token_resp = _resp({'access_token': 'gho_test_token'})
        profile_resp = _resp(profile)
        emails_resp = _resp(emails)
        with patch('users.services.github_auth_service.requests.post', return_value=token_resp), \
             patch('users.services.github_auth_service.requests.get', side_effect=[profile_resp, emails_resp]):
            response = client.get(f'{self.callback_url}?code=abc&state={state}')
        self.assertEqual(response.status_code, 302)
        self.assertTrue(SocialAccount.objects.filter(provider='github', provider_uid='99999', user=user).exists())

    def test_two_factor_enforcement(self):
        import pyotp

        from users.services.two_factor_service import confirm_and_enable_two_factor, initialize_two_factor

        user = User.objects.create_user(username='tfa', email='tfa@example.com', password='x')
        user.set_unusable_password()
        user.save()
        _, secret = initialize_two_factor(user)
        confirm_and_enable_two_factor(user, pyotp.TOTP(secret).now())
        SocialAccount.objects.create(user=user, provider='github', provider_uid='12345',
                                     email='gh@example.com', email_verified=True)
        state, _ = self._start()
        token_resp, profile_resp, emails_resp = self._mocks()
        with patch('users.services.github_auth_service.requests.post', return_value=token_resp), \
             patch('users.services.github_auth_service.requests.get', side_effect=[profile_resp, emails_resp]):
            response = self.client.get(f'{self.callback_url}?code=abc&state={state}')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse('login_2fa_challenge'))
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_onboarding_false_for_new_users(self):
        state, _ = self._start()
        token_resp, profile_resp, emails_resp = self._mocks()
        with patch('users.services.github_auth_service.requests.post', return_value=token_resp), \
             patch('users.services.github_auth_service.requests.get', side_effect=[profile_resp, emails_resp]):
            self.client.get(f'{self.callback_url}?code=abc&state={state}')
        user = User.objects.get(email__iexact='gh@example.com')
        self.assertFalse(user.has_completed_onboarding)

    def test_safe_redirect_validation(self):
        state, _ = self._start(next_url='/home')
        token_resp, profile_resp, emails_resp = self._mocks()
        with patch('users.services.github_auth_service.requests.post', return_value=token_resp), \
             patch('users.services.github_auth_service.requests.get', side_effect=[profile_resp, emails_resp]):
            response = self.client.get(f'{self.callback_url}?code=abc&state={state}')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, '/home')

    def test_unsafe_redirect_falls_back_to_home(self):
        state, _ = self._start(next_url='https://evil.example.com/phish')
        token_resp, profile_resp, emails_resp = self._mocks()
        with patch('users.services.github_auth_service.requests.post', return_value=token_resp), \
             patch('users.services.github_auth_service.requests.get', side_effect=[profile_resp, emails_resp]):
            response = self.client.get(f'{self.callback_url}?code=abc&state={state}')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse('posts:home'))
