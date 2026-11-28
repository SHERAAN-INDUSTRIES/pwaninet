"""WP2.1 sensitive-logging regression tests.

Representative private values submitted to post endpoints must never appear
in captured application logs. Run only via the disposable WP2.1 runner:
    .venv/bin/python -m tests.wp2_1.run tests.wp2_1.test_sensitive_logging
"""
import logging
import uuid
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import Client, TestCase

from posts.models import Post

User = get_user_model()

SENTINEL = 'S3NT1NEL-private-body-7f3a9c'


class ShareLoggingTests(TestCase):
    def setUp(self):
        self.author = User.objects.create_user(username='log-author', password='pw')
        self.client = Client()
        self.client.force_login(self.author)
        self.post = Post.objects.create(
            author=self.author, visibility='PUBLIC', content='hello')

    def test_share_view_does_not_log_message_body_or_usernames(self):
        with self.assertLogs('posts.views', level='INFO') as captured:
            response = self.client.post(
                f'/post/{self.post.share_id}/share/',
                {
                    'share_type': 'user',
                    'shared_to_usernames': 'someone',
                    'message': SENTINEL,
                },
            )
        self.assertIn(response.status_code, (200, 302, 400, 404))
        output = '\n'.join(captured.output)
        self.assertNotIn(SENTINEL, output)
        self.assertNotIn('someone', output)

    def test_share_view_logs_only_safe_metadata(self):
        with self.assertLogs('posts.views', level='INFO') as captured:
            self.client.post(
                f'/post/{self.post.share_id}/share/',
                {'share_type': 'user', 'shared_to_usernames': 'ghost', 'message': SENTINEL},
            )
        output = '\n'.join(captured.output)
        # Operational metadata is retained.
        self.assertIn('Share request', output)
        self.assertIn('share_type', output)


class PostCreateLoggingTests(TestCase):
    """PostViewSet.create must not dump request bodies or response payloads."""

    def setUp(self):
        self.author = User.objects.create_user(username='log-author2', password='pw')
        self.client = Client()
        self.client.force_login(self.author)

    def test_create_does_not_log_request_data_or_response_payload(self):
        # Exercise the view through DRF's APIClient-style session auth.
        from rest_framework.test import APIClient
        api = APIClient()
        api.force_authenticate(user=self.author)
        # The isolated runner blocks Celery dispatch; thumbnail generation is
        # unrelated to the logging contract under test.
        with mock.patch('posts.serializers.generate_post_thumbnail'), \
                mock.patch('posts.serializers.generate_video_poster'), \
                mock.patch('posts.serializers.process_large_video'), \
                self.assertLogs('posts.views', level='INFO') as captured:
            response = api.post('/api/posts/', {
                'content': SENTINEL,
                'visibility': 'PUBLIC',
            }, format='json')
        output = '\n'.join(captured.output)
        self.assertNotIn(SENTINEL, output)
        self.assertNotIn('Response data', output)
