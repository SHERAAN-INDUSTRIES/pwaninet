"""Header contracts on isolated PostgreSQL, including real session CSRF."""
import asyncio
import io
import json
from django.core.files.base import ContentFile
from django.test import TestCase, override_settings
from tests.wp2_3.helpers import api_client, make_user, auth_csrf, login, enable_2fa

@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class HeaderApiTests(TestCase):
    def setUp(self):
        self.user=make_user('header-student')
        self.client=api_client()
        self.client.force_login(self.user,backend='django.contrib.auth.backends.ModelBackend')

    def patch(self, action, payload, csrf=True):
        headers={'HTTP_X_CSRFTOKEN':auth_csrf(self.client)} if csrf else {}
        return self.client.patch('/users/api/users/'+action+'/',data=json.dumps(payload),content_type='application/json',**headers)

    def test_preferences_require_csrf_and_persist_only_for_current_user(self):
        other=make_user('header-other')
        before=other.theme_preference
        self.assertEqual(self.patch('update_theme',{'theme_preference':'dark'},False).status_code,403)
        self.assertEqual(self.patch('update_theme',{'theme_preference':'dark'}).json(),{'theme_preference':'dark'})
        self.assertEqual(self.patch('update_audio_preference',{'audio_preference':'unmuted'}).json(),{'audio_preference':'unmuted'})
        self.user.refresh_from_db();other.refresh_from_db()
        self.assertEqual(self.user.theme_preference,'dark')
        self.assertEqual(self.user.audio_preference,'unmuted')
        self.assertEqual(other.theme_preference,before)
        body=self.client.get('/api/v1/bootstrap/').json()
        self.assertEqual(body['preferences']['theme_preference'],'dark')
        self.assertEqual(body['preferences']['audio_preference'],'unmuted')

    def test_invalid_preferences_and_pending_two_factor_fail_closed(self):
        self.assertEqual(self.patch('update_theme',{'theme_preference':'invalid'}).status_code,400)
        self.assertEqual(self.patch('update_audio_preference',{'audio_preference':'invalid'}).status_code,400)
        enable_2fa(self.user)
        self.client=api_client()
        self.assertEqual(login(self.client,self.user.username).json()['state'],'challenge_pending')
        self.assertEqual(self.patch('update_theme',{'theme_preference':'dark'}).status_code,403)
        self.assertEqual(self.client.get('/api/v1/bootstrap/avatar/').status_code,401)

    def test_current_account_avatar_is_protected_without_storage_urls(self):
        from PIL import Image
        data=io.BytesIO();Image.new('RGB',(32,32),'blue').save(data,format='PNG')
        self.user.profile_pic.save('header.png',ContentFile(data.getvalue()),save=True)
        body=self.client.get('/api/v1/bootstrap/').json()
        avatar=body['account']['avatar']
        # VPERF-01: custom avatars resolve to the authorized, content-versioned
        # transport (never a raw storage/CDN URL); the bootstrap stream remains
        # for the bundled default only.
        self.assertIn(f'/api/v1/social/users/{self.user.pk}/avatar/',avatar)
        self.assertIn('?v=',avatar)
        self.assertNotIn('header.png',avatar)
        self.assertNotIn('media/',avatar.split('?')[0])
        response=self.client.get(avatar)
        self.assertEqual(response.status_code,200)
        self.assertIn('private',response['Cache-Control'])
        async def consume():return b''.join([chunk async for chunk in response.streaming_content])
        self.assertEqual(asyncio.run(consume()),data.getvalue())
        self.assertEqual(api_client().get(avatar).status_code,401)
        self.assertEqual(api_client().get('/api/v1/bootstrap/avatar/').status_code,401)
