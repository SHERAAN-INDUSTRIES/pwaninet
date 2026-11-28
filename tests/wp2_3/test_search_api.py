"""React search API contract tests: /api/v1/search/* and repost feed metadata."""
import json

from django.test import TestCase

from posts.models import Post
from posts.api_home import serialize_post
from tests.wp2_3.helpers import api_client, auth_csrf, make_user

API = '/api/v1/search/'


def _login(client, user):
    client.force_login(user, backend='django.contrib.auth.backends.ModelBackend')


class SearchApiTests(TestCase):
    def setUp(self):
        self.viewer = make_user('search-viewer', has_completed_onboarding=True)
        self.author = make_user('search-author', has_completed_onboarding=True)
        self.client = api_client()
        _login(self.client, self.viewer)
        self.post = Post.objects.create(
            author=self.author,
            content='Photosynthesis lecture notes for biology unit',
            visibility='PUBLIC',
        )
        self.post.update_search_vector()
        self.private = Post.objects.create(
            author=self.author,
            content='Photosynthesis private revision',
            visibility='PRIVATE',
        )
        self.private.update_search_vector()

    def test_results_returns_structured_json(self):
        response = self.client.get(API, {'q': 'photosynthesis', 'tab': 'all'})
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body['version'], 1)
        self.assertEqual(body['query'], 'photosynthesis')
        self.assertEqual(body['active_tab'], 'all')
        for key in ('counts', 'results', 'pagination', 'did_you_mean',
                    'recent_searches', 'following_ids', 'liked_post_ids'):
            self.assertIn(key, body)
        self.assertEqual(set(body['results'].keys()),
                         {'people', 'documents', 'posts', 'groups'})
        post_ids = {p['id'] for p in body['results']['posts']}
        self.assertIn(str(self.post.share_id), post_ids)
        # Serialized posts use the React feed contract.
        post = next(p for p in body['results']['posts']
                    if p['id'] == str(self.post.share_id))
        for key in ('author', 'content', 'created_at', 'likes', 'comments',
                    'reposts', 'is_liked', 'images', 'repost'):
            self.assertIn(key, post)
        self.assertIsNone(post['repost'])
        # Private posts never leak into results.
        self.assertNotIn(str(self.private.share_id), post_ids)

    def test_results_respects_tab_and_pagination_params(self):
        response = self.client.get(API, {'q': 'photosynthesis', 'tab': 'posts', 'page': 2})
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body['active_tab'], 'posts')
        self.assertEqual(body['pagination']['page'], 2)

    def test_suggest_returns_grouped_json(self):
        response = self.client.get(API + 'suggest/', {'q': 'photosynthesis'})
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body['version'], 1)
        self.assertEqual(set(body['results'].keys()),
                         {'people', 'documents', 'posts', 'groups'})
        self.assertGreaterEqual(body['counts']['all'], 1)

    def test_suggest_short_query_returns_empty(self):
        response = self.client.get(API + 'suggest/', {'q': 'p'})
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body['counts']['all'], 0)
        self.assertEqual(body['results']['posts'], [])

    def test_search_records_recent_searches_and_clear_recent(self):
        self.client.get(API, {'q': 'photosynthesis'})
        response = self.client.get(API, {'q': ''})
        self.assertIn('photosynthesis', response.json()['recent_searches'])
        clear = self.client.post(
            API + 'clear-recent/',
            data='{}',
            content_type='application/json',
            HTTP_X_CSRFTOKEN=auth_csrf(self.client),
        )
        self.assertEqual(clear.status_code, 200)
        self.assertEqual(clear.json()['recent_searches'], [])

    def test_anonymous_search_is_scoped_to_public_content(self):
        anon = api_client()
        response = anon.get(API, {'q': 'photosynthesis'})
        self.assertEqual(response.status_code, 200)
        post_ids = {p['id'] for p in response.json()['results']['posts']}
        self.assertIn(str(self.post.share_id), post_ids)
        self.assertNotIn(str(self.private.share_id), post_ids)


class RepostFeedMetadataTests(TestCase):
    def setUp(self):
        self.viewer = make_user('repost-viewer', has_completed_onboarding=True)
        self.reposter = make_user('repost-user', has_completed_onboarding=True)
        self.author = make_user('repost-author', has_completed_onboarding=True)
        self.original = Post.objects.create(
            author=self.author, content='Original announcement', visibility='PUBLIC')
        self.wrapper = Post.objects.create(
            author=self.reposter, repost_of=self.original,
            content='Worth a look', visibility='PUBLIC')

    def test_ordinary_post_has_no_repost_banner(self):
        data = serialize_post(self.viewer, self.original)
        self.assertIsNone(data['repost'])

    def test_repost_wrapper_exposes_banner_metadata(self):
        data = serialize_post(self.viewer, self.wrapper)
        banner = data['repost']
        self.assertIsNotNone(banner)
        self.assertFalse(banner['is_self'])
        self.assertEqual(banner['primary']['username'], self.reposter.username)
        self.assertEqual(banner['primary_name'],
                         self.reposter.get_full_name() or self.reposter.username)
        self.assertEqual(banner['others_count'], 0)
        self.assertTrue(banner['created_label'].endswith('ago')
                        or banner['created_label'] == 'just now')

    def test_repost_banner_is_self_for_the_reposting_viewer(self):
        data = serialize_post(self.reposter, self.wrapper)
        self.assertTrue(data['repost']['is_self'])

    def test_unrelated_viewer_without_reposts_sees_no_banner(self):
        # A third post with no repost activity must not render a banner.
        other = make_user('repost-bystander', has_completed_onboarding=True)
        lonely = Post.objects.create(
            author=self.author, content='Quiet post', visibility='PUBLIC')
        data = serialize_post(other, lonely)
        self.assertIsNone(data['repost'])
