"""Real ranked feed/media regressions; run only with the disposable WP2.3 runner."""
import asyncio
import io
from unittest.mock import patch
from django.core.files.base import ContentFile
from django.test import TestCase, override_settings
from posts.models import Post, PostImage
from users.models import Block, Follow
from tests.wp2_3.helpers import api_client, make_user, login, enable_2fa

ROOT = '/api/v1/social/'

class HomeFeedTests(TestCase):
    def setUp(self):
        self.viewer = make_user('home-viewer', has_completed_onboarding=True)
        self.author = make_user('home-author', has_completed_onboarding=True)
        self.client = api_client()
        self.client.force_login(self.viewer, backend='django.contrib.auth.backends.ModelBackend')
        self.public = Post.objects.create(author=self.author, content='Visible public post', visibility='PUBLIC')
        self.private = Post.objects.create(author=self.author, content='Private secret', visibility='PRIVATE')
        self.followers = Post.objects.create(author=self.author, content='Followers secret', visibility='FOLLOWERS')

    def test_anonymous_and_pending_two_factor_cannot_read_feed(self):
        client = api_client()
        self.assertEqual(client.get(ROOT+'feed/').status_code,401)
        enable_2fa(self.viewer)
        self.assertEqual(login(client, self.viewer.username).json()['state'],'challenge_pending')
        self.assertEqual(client.get(ROOT+'feed/').status_code,401)

    def test_feed_uses_ranked_service_and_does_not_leak_other_account_posts(self):
        response=self.client.get(ROOT+'feed/')
        self.assertEqual(response.status_code,200)
        body=response.json()
        self.assertEqual(body['account_id'],str(self.viewer.pk))
        ids={p['id'] for p in body['results']}
        self.assertIn(str(self.public.share_id),ids)
        self.assertNotIn(str(self.private.share_id),ids)
        self.assertNotIn(str(self.followers.share_id),ids)
        self.assertIn('no-store',response['Cache-Control'])
        Follow.objects.create(follower=self.viewer,followed=self.author)
        self.assertIn(str(self.followers.share_id),{p['id'] for p in self.client.get(ROOT+'feed/').json()['results']})
        Block.objects.create(blocker=self.author,blocked=self.viewer)
        self.assertEqual(self.client.get(ROOT+'feed/').json()['results'],[])

    def test_pagination_is_bounded_and_cursor_is_validated(self):
        for index in range(15):Post.objects.create(author=self.viewer,content=f'Own {index}',visibility='PRIVATE')
        body=self.client.get(ROOT+'feed/').json()
        self.assertEqual(len(body['results']),10)
        next_page=self.client.get(ROOT+'feed/',{'cursor':body['next_cursor']}).json()
        self.assertFalse({p['id'] for p in body['results']} & {p['id'] for p in next_page['results']})
        self.assertEqual(self.client.get(ROOT+'feed/',{'cursor':'bad'}).status_code,400)
        self.assertEqual(self.client.get(ROOT+'feed/',{'cursor':'1|nan|1|1'}).status_code,400)

    def test_hidden_original_cannot_leak_through_repost(self):
        wrapper=Post.objects.create(author=self.viewer,content='Wrapper',visibility='PUBLIC',repost_of=self.private)
        row=next(p for p in self.client.get(ROOT+'feed/').json()['results'] if p['id']==str(wrapper.share_id))
        self.assertEqual(row,{'id':str(wrapper.share_id),'unavailable':True})
        self.assertEqual(self.client.get(ROOT+f'posts/{wrapper.share_id}/media/image/1/').status_code,404)

    def test_repost_banner_exposes_iso_created_at(self):
        from datetime import datetime
        wrapper=Post.objects.create(author=self.viewer,content='Wrap',visibility='PUBLIC',repost_of=self.public)
        row=next(p for p in self.client.get(ROOT+'feed/').json()['results'] if p['id']==str(wrapper.share_id))
        banner=row['repost']
        self.assertIsNotNone(banner)
        self.assertIsNotNone(banner['created_at'])
        datetime.fromisoformat(banner['created_at'])
        self.assertTrue(banner['created_label'])

    def test_feed_exposes_post_id_and_authorized_hls_transport(self):
        from django.core.files.storage import default_storage
        master=f'posts/videos/{self.public.id}/hls/master.m3u8'
        default_storage.save(master,ContentFile(b'#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\n360p/index.m3u8\n'))
        default_storage.save(f'posts/videos/{self.public.id}/hls/360p/index.m3u8',ContentFile(b'#EXTM3U\nseg00000.ts\n'))
        default_storage.save(f'posts/videos/{self.public.id}/hls/360p/seg00000.ts',ContentFile(b'0123456789'))
        self.public.video.save('fixture.mp4',ContentFile(b'not-a-real-video'),save=False)
        self.public.video_status=Post.VIDEO_STATUS_READY
        self.public.video_width=160
        self.public.video_height=90
        self.public.video_duration=1
        self.public.hls_playlist=master
        self.public.save()
        row=next(p for p in self.client.get(ROOT+'feed/').json()['results'] if p['id']==str(self.public.share_id))
        self.assertEqual(row['post_id'],self.public.id)
        self.assertEqual(row['video']['hls'],ROOT+f'posts/{self.public.share_id}/hls/master.m3u8')
        response=self.client.get(row['video']['hls'])
        self.assertEqual(response.status_code,200)
        self.assertEqual(response['Content-Type'],'application/vnd.apple.mpegurl')
        self.assertIn('no-store',response['Cache-Control'])
        segment=self.client.get(ROOT+f'posts/{self.public.share_id}/hls/360p/seg00000.ts',HTTP_RANGE='bytes=0-3')
        self.assertEqual(segment.status_code,206)
        self.assertEqual(segment['Content-Type'],'video/mp2t')
        self.assertEqual(segment['Content-Range'],'bytes 0-3/10')
        self.assertEqual(self.client.get(ROOT+f'posts/{self.public.share_id}/hls/evil.m3u8').status_code,404)
        self.assertEqual(api_client().get(row['video']['hls']).status_code,401)
        self.public.visibility='PRIVATE';self.public.save(update_fields=['visibility'])
        self.assertEqual(self.client.get(row['video']['hls']).status_code,404)

    def test_media_rechecks_privacy_and_relations_and_handles_ranges(self):
        from PIL import Image
        buffer=io.BytesIO();Image.new('RGB',(20,20),'blue').save(buffer,format='PNG')
        image=PostImage.objects.create(post=self.public,image=ContentFile(buffer.getvalue(),name='fixture.png'))
        url=ROOT+f'posts/{self.public.share_id}/media/image/{image.pk}/'
        response=self.client.get(url,HTTP_RANGE='bytes=0-7')
        self.assertEqual(response.status_code,206)
        async def read():return b''.join([part async for part in response.streaming_content])
        self.assertEqual(len(asyncio.run(read())),8)
        # VPERF-D4: post media is stored privately but must revalidate —
        # ETag-driven 304s replace byte re-transfers while authorization is
        # re-checked on every use.
        self.assertIn('no-cache',response['Cache-Control'])
        self.assertIn('private',response['Cache-Control'])
        etag=response['ETag']
        self.assertTrue(etag)
        revalidate=self.client.get(url,HTTP_IF_NONE_MATCH=etag)
        self.assertEqual(revalidate.status_code,304)
        self.assertEqual(revalidate['ETag'],etag)
        self.assertEqual(revalidate.content,b'')
        # A stale/foreign validator must not produce a 304.
        self.assertEqual(self.client.get(url,HTTP_IF_NONE_MATCH='"bogus"').status_code,200)
        self.assertEqual(self.client.get(url,HTTP_RANGE='bytes=999999-').status_code,416)
        self.public.visibility='PRIVATE';self.public.save(update_fields=['visibility'])
        self.assertEqual(self.client.get(url).status_code,404)
        self.assertEqual(api_client().get(url).status_code,401)
        wrong=ROOT+f'posts/{self.private.share_id}/media/image/{image.pk}/'
        self.assertEqual(self.client.get(wrong).status_code,404)

    def test_feed_media_urls_are_versioned_and_variants_serve_derivatives(self):
        import io
        from PIL import Image
        from django.core.files.base import ContentFile
        buffer=io.BytesIO();Image.new('RGB',(20,20),'red').save(buffer,format='PNG')
        image=PostImage.objects.create(post=self.public,image=ContentFile(buffer.getvalue(),name='fixture.png'))
        row=next(p for p in self.client.get(ROOT+'feed/').json()['results'] if p['id']==str(self.public.share_id))
        payload=next(i for i in row['images'] if i['id']==str(image.pk))
        # VPERF-D2: stable ?v= token derived from the served field's storage name.
        self.assertIn('?v=',payload['url'])
        self.assertTrue(payload['srcset'])
        self.assertIn('variant=400',payload['srcset'])
        self.assertIn('variant=800',payload['srcset'])
        self.assertIn('variant=full',payload['full_url'])
        # Each srcset candidate resolves through the authorized endpoint.
        first=payload['srcset'].split(',')[0].strip().split(' ')[0]
        self.assertEqual(self.client.get(first).status_code,200)
        self.assertEqual(self.client.get(payload['full_url']).status_code,200)
        # The version token changes when the stored object name changes.
        old_full = payload['full_url'].split('v=')[-1]
        PostImage.objects.filter(pk=image.pk).update(
            image='posts/images/replacement.webp')
        row=next(p for p in self.client.get(ROOT+'feed/').json()['results'] if p['id']==str(self.public.share_id))
        payload=next(i for i in row['images'] if i['id']==str(image.pk))
        self.assertNotEqual(payload['full_url'].split('v=')[-1],old_full)

    def test_feed_query_budget_does_not_scale_with_images_and_reposts(self):
        """VPERF-E2 regression: feed serialization is batched.

        A page containing several posts with multiple images plus a repost
        wrapper must stay within a fixed query budget — previously each post
        cost ~10 queries and each image cost 3 more.
        """
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        import io
        from PIL import Image
        from django.core.files.base import ContentFile
        from posts.models import PostImageLike
        buffer = io.BytesIO()
        Image.new('RGB', (10, 10), 'green').save(buffer, format='PNG')
        png = buffer.getvalue()
        originals = []
        first_image = None
        for i in range(6):
            post = Post.objects.create(
                author=self.author, content=f'Budget {i}', visibility='PUBLIC')
            for j in range(3):
                img = PostImage.objects.create(
                    post=post, image=ContentFile(png, name=f'b{i}_{j}.png'))
                if first_image is None:
                    first_image = img
            originals.append(post)
        PostImageLike.objects.create(user=self.viewer, post_image=first_image)
        wrapper = Post.objects.create(
            author=self.viewer, content='Wrap', visibility='PUBLIC',
            repost_of=originals[0])
        Follow.objects.create(follower=self.viewer, followed=self.author)
        with CaptureQueriesContext(connection) as ctx:
            response = self.client.get(ROOT + 'feed/')
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertLessEqual(len(ctx), 45)
        wrap = next(
            p for p in body['results'] if p['id'] == str(wrapper.share_id))
        self.assertFalse(wrap['unavailable'])
        self.assertEqual(len(wrap['images']), 3)
        liked_image = next(
            i for i in wrap['images'] if i['id'] == str(first_image.pk))
        self.assertEqual(liked_image['likes'], 1)
        self.assertTrue(liked_image['viewer_has_liked'])

    def test_feed_embeds_latest_top_level_comment_previews(self):
        from datetime import timedelta
        from django.utils import timezone
        from posts.models import Comment
        commenter = make_user('home-commenter', has_completed_onboarding=True)
        first = Comment.objects.create(
            post=self.public, author=self.author, content='First comment')
        second = Comment.objects.create(
            post=self.public, author=commenter, content='Second comment')
        third = Comment.objects.create(
            post=self.public, author=commenter, content='Third comment')
        reply = Comment.objects.create(
            post=self.public, author=self.author, content='A reply',
            parent_comment=first)
        base = timezone.now()
        for offset, comment in enumerate((first, second, third, reply)):
            Comment.objects.filter(pk=comment.pk).update(
                created_at=base + timedelta(minutes=offset))
        row = next(p for p in self.client.get(ROOT+'feed/').json()['results']
                   if p['id'] == str(self.public.share_id))
        preview = row['comment_preview']
        # Latest two top-level comments, oldest of the pair first; replies excluded.
        self.assertEqual([c['content'] for c in preview],
                         ['Second comment', 'Third comment'])
        self.assertEqual(preview[0]['author']['username'], commenter.username)
        self.assertTrue(preview[0]['author']['avatar'])
        self.assertTrue(preview[0]['created_at'])
        # A post without comments serializes an empty preview list.
        quiet = Post.objects.create(
            author=self.author, content='No comments here', visibility='PUBLIC')
        other = next(p for p in self.client.get(ROOT+'feed/').json()['results']
                     if p['id'] == str(quiet.share_id))
        self.assertEqual(other['comment_preview'], [])

    def test_feed_author_exposes_viewer_follow_state(self):
        row = next(p for p in self.client.get(ROOT+'feed/').json()['results']
                   if p['id'] == str(self.public.share_id))
        self.assertFalse(row['author']['is_following'])
        Follow.objects.create(follower=self.viewer, followed=self.author)
        row = next(p for p in self.client.get(ROOT+'feed/').json()['results']
                   if p['id'] == str(self.public.share_id))
        self.assertTrue(row['author']['is_following'])
        # Own posts never report a follow relationship.
        own = Post.objects.create(
            author=self.viewer, content='Mine', visibility='PUBLIC')
        own_row = next(p for p in self.client.get(ROOT+'feed/').json()['results']
                       if p['id'] == str(own.share_id))
        self.assertFalse(own_row['author']['is_following'])

    def test_group_and_deleted_posts_do_not_leak(self):
        from groups.models import Group
        group=Group.objects.create(name='Restricted',created_by=self.author,post_visibility='members')
        post=Post.objects.create(author=self.author,group=group,content='Group private',visibility='AUTHENTICATED')
        self.assertNotIn(str(post.share_id),{p['id'] for p in self.client.get(ROOT+'feed/').json()['results']})
        self.public.delete()
        self.assertNotIn('Visible public post',self.client.get(ROOT+'feed/').content.decode())


class HomeFeedAudioTests(TestCase):
    """VREG-02 WP10 — additive audio_metadata + authorized audio transport."""

    def setUp(self):
        self.viewer = make_user('audio-viewer', has_completed_onboarding=True)
        self.author = make_user('audio-author', has_completed_onboarding=True)
        self.client = api_client()
        self.client.force_login(self.viewer, backend='django.contrib.auth.backends.ModelBackend')
        self.post = Post.objects.create(
            author=self.author, content='Song post', visibility='PUBLIC')
        self.post.audio.save('song.mp3', ContentFile(b'ID3-fake-mp3-bytes'), save=True)
        self.post.audio_title = 'Midnight Drive'
        self.post.save(update_fields=['audio_title'])

    def _row(self):
        return next(p for p in self.client.get(ROOT+'feed/').json()['results']
                    if p['id'] == str(self.post.share_id))

    def test_feed_exposes_audio_metadata_with_authorized_url(self):
        row = self._row()
        self.assertTrue(row['audio'])
        meta = row['audio_metadata']
        self.assertIsNotNone(meta)
        self.assertEqual(meta['title'], 'Midnight Drive')
        self.assertIsNone(meta['duration'])
        url = ROOT + f"posts/{self.post.share_id}/media/audio/0/"
        self.assertTrue(meta['url'].startswith(url))
        self.assertIn('v=', meta['url'])

    def test_post_without_audio_has_null_metadata(self):
        plain = Post.objects.create(
            author=self.author, content='No music', visibility='PUBLIC')
        row = next(p for p in self.client.get(ROOT+'feed/').json()['results']
                   if p['id'] == str(plain.share_id))
        self.assertFalse(row['audio'])
        self.assertIsNone(row['audio_metadata'])

    def test_audio_media_serves_bytes_and_rechecks_privacy(self):
        url = ROOT + f'posts/{self.post.share_id}/media/audio/0/'
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        content_type = response['Content-Type']
        self.assertTrue(content_type.startswith('audio/'), content_type)
        self.assertIn('no-cache', response['Cache-Control'])
        etag = response.get('ETag')
        if etag:
            self.assertEqual(
                self.client.get(url, HTTP_IF_NONE_MATCH=etag).status_code, 304)
        # Wrong post/kind pairing cannot borrow another post's audio slot.
        wrong = ROOT + f'posts/{self.post.share_id}/media/audio/1/'
        self.assertEqual(self.client.get(wrong).status_code, 404)
        # Authorization is re-checked per request.
        self.assertEqual(api_client().get(url).status_code, 401)
        self.post.visibility = 'PRIVATE'
        self.post.save(update_fields=['visibility'])
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_audio_transport_rejects_non_audio_content(self):
        self.post.audio.name = 'posts/audio/not-audio.txt'
        self.post.save(update_fields=['audio'])
        from django.core.files.storage import default_storage
        default_storage.save('posts/audio/not-audio.txt', ContentFile(b'plain'))
        url = ROOT + f'posts/{self.post.share_id}/media/audio/0/'
        self.assertEqual(self.client.get(url).status_code, 404)
