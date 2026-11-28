"""Contract tests for the React profile API (posts/api_profile.py)."""
from django.contrib.auth import get_user_model
from django.test import TestCase

from courses.models import Course, Year
from posts.models import Post, Repost
from users.models import Block, Follow, Pinch, PrivacyLevel

User = get_user_model()


def _make_user(username, **kwargs):
    course = Course.objects.create(name=f'Course {username}')
    year = Year.objects.create(course=course, level=1)
    return User.objects.create_user(
        username=username,
        email=f'{username}@example.com',
        course=course,
        year=year,
        password='testpass123',
        **kwargs,
    )


class ProfileApiTest(TestCase):
    def setUp(self):
        self.viewer = _make_user('viewer')
        self.other = _make_user('other')
        self.client.force_login(self.viewer)

    def _get(self, path):
        return self.client.get(path)

    def _post(self, path):
        return self.client.post(path)

    def test_profile_requires_authentication(self):
        self.client.logout()
        response = self._get(f'/api/v1/social/users/{self.other.username}/profile/')
        self.assertEqual(response.status_code, 401)
        self.assertEqual(
            response.json()['error']['code'], 'authentication_required'
        )

    def test_own_profile_payload(self):
        self.other.bio = 'Raw bio text'
        self.other.save(update_fields=['bio'])
        response = self._get(f'/api/v1/social/users/{self.viewer.username}/profile/')
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload['access'], 'full')
        profile = payload['profile']
        self.assertTrue(profile['is_own'])
        self.assertEqual(profile['username'], self.viewer.username)
        self.assertIn('bio_raw', profile)
        self.assertIn('repost_count', profile)
        self.assertIn('pinches_sent', profile)
        self.assertIn('profile_completion', profile)

    def test_other_profile_payload(self):
        response = self._get(f'/api/v1/social/users/{self.other.username}/profile/')
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload['access'], 'full')
        profile = payload['profile']
        self.assertFalse(profile['is_own'])
        self.assertIsNone(profile['bio_raw'])
        self.assertIsNone(profile['profile_completion'])
        self.assertIsNotNone(profile['pinch'])

    def test_private_profile_limited_view(self):
        self.other.profile_privacy = PrivacyLevel.PRIVATE
        self.other.save(update_fields=['profile_privacy'])
        response = self._get(f'/api/v1/social/users/{self.other.username}/profile/')
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload['access'], 'limited')
        profile = payload['profile']
        self.assertIsNone(profile.get('about'))
        self.assertEqual(profile.get('repost_count'), 0)

    def test_private_profile_owner_sees_full(self):
        self.client.force_login(self.other)
        response = self._get(f'/api/v1/social/users/{self.other.username}/profile/')
        payload = response.json()
        self.assertEqual(payload['access'], 'full')
        self.assertTrue(payload['profile']['is_own'])

    def test_followers_only_profile_requires_follow(self):
        self.other.profile_privacy = PrivacyLevel.FOLLOWERS
        self.other.save(update_fields=['profile_privacy'])
        response = self._get(f'/api/v1/social/users/{self.other.username}/profile/')
        self.assertEqual(response.json()['access'], 'private')
        Follow.objects.create(follower=self.viewer, followed=self.other)
        response = self._get(f'/api/v1/social/users/{self.other.username}/profile/')
        self.assertEqual(response.json()['access'], 'full')

    def test_profile_posts_tab(self):
        Post.objects.create(author=self.other, content='Hello world')
        response = self._get(
            f'/api/v1/social/users/{self.other.username}/posts/?tab=posts'
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload['tab'], 'posts')
        self.assertEqual(len(payload['results']), 1)
        self.assertIn('content', payload['results'][0])

    def test_profile_posts_invalid_tab(self):
        response = self._get(
            f'/api/v1/social/users/{self.other.username}/posts/?tab=bogus'
        )
        self.assertEqual(response.status_code, 400)

    def test_shared_tab_owner_only(self):
        response = self._get(
            f'/api/v1/social/users/{self.other.username}/posts/?tab=shared'
        )
        self.assertEqual(response.status_code, 403)
        response = self._get(
            f'/api/v1/social/users/{self.viewer.username}/posts/?tab=shared'
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['tab'], 'shared')

    def test_reposts_tab(self):
        post = Post.objects.create(author=self.viewer, content='Original')
        Repost.objects.create(reposter=self.other, original_post=post)
        response = self._get(
            f'/api/v1/social/users/{self.other.username}/posts/?tab=reposts'
        )
        payload = response.json()
        self.assertEqual(payload['tab'], 'reposts')
        self.assertEqual(payload['repost_count'], 1)
        self.assertEqual(len(payload['results']), 1)

    def test_connections_lists(self):
        Follow.objects.create(follower=self.viewer, followed=self.other)
        for list_type in ('followers', 'following'):
            response = self._get(
                f'/api/v1/social/users/{self.other.username}/connections/{list_type}/'
            )
            self.assertEqual(response.status_code, 200, list_type)
            payload = response.json()
            self.assertEqual(payload['list_type'], list_type)
            self.assertIn('results', payload)
        response = self._get(
            f'/api/v1/social/users/{self.other.username}/connections/bogus/'
        )
        self.assertEqual(response.status_code, 404)

    def test_connections_private_profile_denied(self):
        self.other.profile_privacy = PrivacyLevel.PRIVATE
        self.other.save(update_fields=['profile_privacy'])
        response = self._get(
            f'/api/v1/social/users/{self.other.username}/connections/followers/'
        )
        self.assertEqual(response.status_code, 404)

    def test_follow_toggle(self):
        response = self._post(f'/api/v1/social/users/{self.other.username}/follow/')
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload['is_following'])
        self.assertTrue(
            Follow.objects.filter(follower=self.viewer, followed=self.other).exists()
        )
        response = self._post(f'/api/v1/social/users/{self.other.username}/follow/')
        self.assertFalse(response.json()['is_following'])
        self.assertFalse(
            Follow.objects.filter(follower=self.viewer, followed=self.other).exists()
        )

    def test_follow_self_rejected(self):
        response = self._post(f'/api/v1/social/users/{self.viewer.username}/follow/')
        self.assertEqual(response.status_code, 400)

    def test_follow_blocked_rejected(self):
        Block.objects.create(blocker=self.viewer, blocked=self.other)
        response = self._post(f'/api/v1/social/users/{self.other.username}/follow/')
        self.assertEqual(response.status_code, 403)

    def test_pinch(self):
        response = self._post(f'/api/v1/social/users/{self.other.username}/pinch/')
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload['pinches_sent'], 1)
        # Second pinch same day rejected.
        response = self._post(f'/api/v1/social/users/{self.other.username}/pinch/')
        self.assertEqual(response.status_code, 400)
        self.assertTrue(
            Pinch.objects.filter(
                pinch_user=self.viewer, pinched_user=self.other
            ).exists()
        )

    def test_block(self):
        Follow.objects.create(follower=self.viewer, followed=self.other)
        response = self._post(f'/api/v1/social/users/{self.other.id}/block/')
        self.assertEqual(response.status_code, 204)
        self.assertTrue(
            Block.objects.filter(blocker=self.viewer, blocked=self.other).exists()
        )
        self.assertFalse(
            Follow.objects.filter(follower=self.viewer, followed=self.other).exists()
        )

    def test_block_self_rejected(self):
        response = self._post(f'/api/v1/social/users/{self.viewer.id}/block/')
        self.assertEqual(response.status_code, 400)

    def test_shared_viewed_owner_only(self):
        response = self._post(
            f'/api/v1/social/users/{self.other.username}/shared-viewed/'
        )
        self.assertEqual(response.status_code, 403)
        response = self._post(
            f'/api/v1/social/users/{self.viewer.username}/shared-viewed/'
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['unseen_shared_count'], 0)

    def test_unknown_user_404(self):
        response = self._get('/api/v1/social/users/nobody-here/profile/')
        self.assertEqual(response.status_code, 404)
