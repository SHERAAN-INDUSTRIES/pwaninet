"""Per-post comment reads use the same visibility boundary as post details."""
from django.test import TestCase
from django.urls import resolve, reverse

from posts.models import Comment, Post
from users.models import Block, Follow
from tests.wp2_3.helpers import api_client, auth_csrf, make_user


class PostCommentsTests(TestCase):
    def setUp(self):
        self.viewer = make_user('comment-viewer', has_completed_onboarding=True)
        self.author = make_user('comment-author', has_completed_onboarding=True)
        self.client = api_client()
        self.client.force_login(self.viewer, backend='django.contrib.auth.backends.ModelBackend')
        self.post = Post.objects.create(author=self.author, content='Public fixture', visibility='PUBLIC')
        self.comment = Comment.objects.create(post=self.post, author=self.author, content='Visible comment')
        self.url = reverse('posts:post_comments_api', kwargs={'share_id': self.post.share_id})

    def test_route_resolves_and_only_returns_the_selected_posts_comments(self):
        self.assertEqual(resolve(self.url).func.actions['get'], 'comments')
        self.assertTrue(set(resolve(self.url).func.actions) <= {'get', 'head'})
        other = Post.objects.create(author=self.author, content='Other fixture', visibility='PUBLIC')
        Comment.objects.create(post=other, author=self.author, content='Other post comment')
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual([entry['id'] for entry in response.json()], [self.comment.pk])
        self.assertEqual(response.json()[0]['content'], 'Visible comment')
        self.assertEqual(response.json()[0]['author']['id'], self.author.pk)

    def test_anonymous_cannot_read_and_get_route_does_not_accept_writes(self):
        self.assertIn(api_client().get(self.url).status_code, [401, 403])
        self.assertEqual(self.client.post(self.url, {}, HTTP_X_CSRFTOKEN=auth_csrf(self.client)).status_code, 405)

    def test_private_posts_are_hidden_from_other_accounts(self):
        self.post.visibility = 'PRIVATE'
        self.post.save(update_fields=['visibility'])
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.client.force_login(self.author, backend='django.contrib.auth.backends.ModelBackend')
        self.assertEqual(self.client.get(self.url).status_code, 200)

    def test_followers_and_blocks_are_checked_on_every_read(self):
        self.post.visibility = 'FOLLOWERS'
        self.post.save(update_fields=['visibility'])
        self.assertEqual(self.client.get(self.url).status_code, 404)
        Follow.objects.create(follower=self.viewer, followed=self.author)
        self.assertEqual(self.client.get(self.url).status_code, 200)
        Block.objects.create(blocker=self.author, blocked=self.viewer)
        self.assertEqual(self.client.get(self.url).status_code, 404)

    def test_group_membership_is_required_and_deleted_posts_return_not_found(self):
        from groups.models import Group
        group = Group.objects.create(name='Private comment fixture', created_by=self.author, post_visibility='members')
        self.post.group = group
        self.post.save(update_fields=['group'])
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.post.delete()
        self.assertEqual(self.client.get(self.url).status_code, 404)

    def test_created_comment_can_be_read_back_with_server_identity(self):
        import json
        response = self.client.post('/api/comments/',
            data=json.dumps({'post': self.post.pk, 'content': 'Saved through the API'}),
            content_type='application/json', HTTP_X_CSRFTOKEN=auth_csrf(self.client))
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()['content'], 'Saved through the API')
        entries = self.client.get(self.url).json()
        saved = next(entry for entry in entries if entry['content'] == 'Saved through the API')
        self.assertIsInstance(saved['id'], int)
        self.assertEqual(saved['author']['id'], self.viewer.pk)
