"""VMS-04C/04D — playback authorization endpoint tests."""
import base64
import hashlib
import hmac
import json
import time
from unittest import mock

from django.test import Client, TestCase, override_settings
from django.urls import reverse

from posts.models import Post
from users.models import User

SECRET_B64 = base64.urlsafe_b64encode(b't' * 32).rstrip(b'=').decode()
# locmem cache so the rate limiter is actually exercised (local/test
# settings use DummyCache).
LOCmem = {'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}}
GRANT_SETTINGS = {
    'MEDIA_GRANT_KEYS': json.dumps({'k1': SECRET_B64}),
    'MEDIA_GRANT_KEY_ID': 'k1',
    'MEDIA_GRANT_TTL_S': 300,
    'MEDIA_EDGE_BASE': 'https://media-dev.example.com',
    'PRIVATE_MEDIA_LOCATION': 'dev-uploads/media',
    'PRIVATE_MEDIA_BUCKET': 'test-private-bucket',
    'CACHES': LOCmem,
}
def make_post(author, **kw):
    with_video = kw.pop('with_video', True)
    defaults = {
        'author': author,
        'content': 'playback test',
        'visibility': 'PUBLIC',
        'hls_playlist': 'posts/videos/999/hls/master.m3u8',
        'video_status': Post.VIDEO_STATUS_READY,
    }
    defaults.update(kw)
    post = Post.objects.create(**defaults)
    if with_video:
        post.video.name = 'posts/videos/test_clip.mp4'
        post.save(update_fields=['video'])
    return post


@override_settings(**GRANT_SETTINGS)
class PlaybackEndpointTests(TestCase):
    def setUp(self):
        # Edge-readiness HEAD check is covered separately; endpoint tests
        # assume the private tree exists.
        self._ready = mock.patch(
            'posts.api_playback.edge_readiness', return_value='ready')
        self._ready.start()
        self.addCleanup(self._ready.stop)
        # playback_urls() resolves readiness through media_grants too.
        self._ready2 = mock.patch(
            'posts.media_grants.edge_readiness', return_value='ready')
        self._ready2.start()
        self.addCleanup(self._ready2.stop)
        # Rate limiter is per-IP — reset the window per test.
        from django.core.cache import cache
        cache.clear()
        self.addCleanup(cache.clear)
        self.author = User.objects.create_user(
            username='pb_author', email='a@x.com', password='pw')
        self.viewer = User.objects.create_user(
            username='pb_viewer', email='v@x.com', password='pw')
        self.post = make_post(self.author)
        self.url = reverse(
            'posts:react_playback', args=[self.post.share_id])

    def test_anonymous_denied(self):
        r = Client().post(self.url)
        self.assertEqual(r.status_code, 401)

    def test_get_not_allowed(self):
        c = Client()
        c.force_login(self.viewer)
        self.assertEqual(c.get(self.url).status_code, 405)

    def test_view_not_csrf_exempt(self):
        # The dev-only CSRFExemptMiddleware (removed under hosted_dev)
        # is a settings concern, not a view decoration — assert the view
        # itself carries no csrf_exempt marker. Live CSRF enforcement is
        # verified against hosted_dev in HOSTED_VERIFICATION.
        from posts.api_playback import playback
        self.assertFalse(getattr(playback, 'csrf_exempt', False))

    def test_invisible_post_uniform_404(self):
        hidden = make_post(
            self.author, visibility='PRIVATE',
            hls_playlist='posts/videos/998/hls/master.m3u8')
        c = Client()
        c.force_login(self.viewer)
        r = c.post(reverse('posts:react_playback', args=[hidden.share_id]))
        self.assertEqual(r.status_code, 404)
        self.assertNotIn('http', r.content.decode())

    def test_descriptor_shape_and_verifiable_grant(self):
        c = Client()
        c.force_login(self.viewer)
        r = c.post(self.url)
        self.assertEqual(r.status_code, 200)
        # cache_headers middleware strengthens this to
        # 'no-cache, no-store, must-revalidate' for /api/ POSTs — the
        # invariant is that no shared cache may store the descriptor.
        self.assertIn('no-store', r['Cache-Control'])
        data = r.json()
        self.assertEqual(data['version'], 1)
        self.assertEqual(data['share_id'], str(self.post.share_id))
        self.assertEqual(data['scope'], 'media')
        self.assertTrue(data['hls_url'].startswith(
            'https://media-dev.example.com/p/v1.'))
        self.assertTrue(data['mp4_url'].startswith(
            'https://media-dev.example.com/p/v1.'))
        self.assertLessEqual(data['expires_at'] - int(time.time()), 300)

        # Verify the HLS grant signature + claims ourselves.
        token = data['hls_url'].split('/p/')[1].split('/')[0]
        _, body, sig = token.split('.')
        secret = base64.urlsafe_b64decode(SECRET_B64 + '==')
        expected = hmac.new(
            secret, body.encode(), hashlib.sha256).digest()
        self.assertEqual(
            hmac.compare_digest(
                base64.urlsafe_b64decode(sig + '=='), expected), True)
        claims = json.loads(base64.urlsafe_b64decode(body + '=='))
        self.assertEqual(claims['sid'], str(self.post.share_id))
        self.assertEqual(claims['scope'], 'hls')
        self.assertEqual(
            claims['root'],
            'dev-uploads/media/posts/videos/999/hls/')
        self.assertLessEqual(claims['exp'] - claims['iat'], 300)

        # MP4 grant is exact-object: `only` pins the single file.
        mtoken = data['mp4_url'].split('/p/')[1].split('/')[0]
        _, mbody, _ = mtoken.split('.')
        mclaims = json.loads(base64.urlsafe_b64decode(mbody + '=='))
        self.assertEqual(mclaims['scope'], 'mp4')
        self.assertEqual(mclaims['only'], 'posts/videos/test_clip.mp4')

    def test_no_media_404(self):
        bare = make_post(self.author, hls_playlist='', with_video=False)
        bare.video.name = ''
        bare.save(update_fields=['video'])
        c = Client()
        c.force_login(self.viewer)
        r = c.post(reverse('posts:react_playback', args=[bare.share_id]))
        self.assertEqual(r.status_code, 404)

    def test_grants_unconfigured_503(self):
        with override_settings(MEDIA_GRANT_KEYS='', MEDIA_EDGE_BASE=''):
            c = Client()
            c.force_login(self.viewer)
            r = c.post(self.url)
            self.assertEqual(r.status_code, 503)

    def test_versioned_playlist_root_is_version_scoped(self):
        versioned = make_post(
            self.author,
            hls_playlist='posts/videos/999/versions/v1700000000-ab12cd34/hls/master.m3u8')
        c = Client()
        c.force_login(self.viewer)
        r = c.post(reverse('posts:react_playback', args=[versioned.share_id]))
        self.assertEqual(r.status_code, 200)
        token = r.json()['hls_url'].split('/p/')[1].split('/')[0]
        _, body, _ = token.split('.')
        claims = json.loads(base64.urlsafe_b64decode(body + '=='))
        self.assertEqual(
            claims['root'],
            'dev-uploads/media/posts/videos/999/versions/v1700000000-ab12cd34/hls/')

    def test_rate_limited(self):
        c = Client()
        c.force_login(self.viewer)
        codes = [
            c.post(self.url).status_code for _ in range(31)
        ]
        self.assertIn(429, codes)

    def test_versioned_mp4_grant_uses_marker_source(self):
        # VMS-04E-FINAL: versioned trees pin the immutable source object
        # recorded in the .edge-ready marker, not the flat video name.
        versioned = make_post(
            self.author,
            hls_playlist='posts/videos/999/versions/v1700000000-ab12cd34/hls/master.m3u8')
        with mock.patch(
            'posts.media_grants.edge_marker',
            return_value={'source': 'posts/videos/999/versions/v1700000000-ab12cd34/source.mp4'},
        ):
            c = Client()
            c.force_login(self.viewer)
            r = c.post(reverse('posts:react_playback', args=[versioned.share_id]))
        self.assertEqual(r.status_code, 200)
        mtoken = r.json()['mp4_url'].split('/p/')[1].split('/')[0]
        _, mbody, _ = mtoken.split('.')
        mclaims = json.loads(base64.urlsafe_b64decode(mbody + '=='))
        self.assertEqual(
            mclaims['only'],
            'posts/videos/999/versions/v1700000000-ab12cd34/source.mp4')

    def test_versioned_mp4_falls_back_without_marker_source(self):
        # Markers written before the `source` claim keep the legacy flat
        # object — backward compatibility for already-processed posts.
        versioned = make_post(
            self.author,
            hls_playlist='posts/videos/999/versions/v1700000000-ab12cd34/hls/master.m3u8')
        with mock.patch(
            'posts.media_grants.edge_marker', return_value={'version': 'v1'},
        ):
            c = Client()
            c.force_login(self.viewer)
            r = c.post(reverse('posts:react_playback', args=[versioned.share_id]))
        self.assertEqual(r.status_code, 200)
        mtoken = r.json()['mp4_url'].split('/p/')[1].split('/')[0]
        _, mbody, _ = mtoken.split('.')
        mclaims = json.loads(base64.urlsafe_b64decode(mbody + '=='))
        self.assertEqual(mclaims['only'], 'posts/videos/test_clip.mp4')


@override_settings(**GRANT_SETTINGS)
class EdgeReadinessTests(TestCase):
    """VMS-04D — no edge descriptor until the private tree exists."""

    def setUp(self):
        self.author = User.objects.create_user(username='er_a', password='pw')
        self.viewer = User.objects.create_user(username='er_v', password='pw')
        self.post = make_post(self.author)
        self.url = reverse('posts:react_playback', args=[self.post.share_id])
        self.c = Client()
        self.c.force_login(self.viewer)
        from posts import media_grants
        media_grants._READY_CACHE.clear()
        self.addCleanup(media_grants._READY_CACHE.clear)
        from django.core.cache import cache
        cache.clear()
        self.addCleanup(cache.clear)

    def _head(self, side_effect):
        client = mock.MagicMock()
        client.head_object.side_effect = side_effect
        return mock.patch('boto3.client', return_value=client)

    def test_missing_master_object_fails_closed(self):
        from botocore.exceptions import ClientError
        err = ClientError({'Error': {'Code': '404'}}, 'HeadObject')
        with self._head(err):
            r = self.c.post(self.url)
        self.assertEqual(r.status_code, 503)
        self.assertEqual(r.json()['error']['code'], 'edge_unavailable')

    def test_present_master_object_issues_descriptor(self):
        with self._head(None):
            r = self.c.post(self.url)
        self.assertEqual(r.status_code, 200)
        self.assertIn('/p/v1.', r.json()['hls_url'])

    def test_storage_error_fails_closed(self):
        with self._head(RuntimeError('boom')):
            r = self.c.post(self.url)
        self.assertEqual(r.status_code, 503)
        self.assertEqual(r.json()['error']['code'], 'edge_infrastructure')

    def test_readiness_cached_briefly(self):
        from posts import media_grants
        media_grants._READY_CACHE.clear()
        with self._head(None) as boto:
            self.c.post(self.url)
            self.c.post(self.url)
        # Second request served from the 60s readiness cache — one HEAD.
        self.assertEqual(boto.return_value.head_object.call_count, 1)

    def test_versioned_playlist_requires_marker(self):
        # VMS-04E-FINAL: a versioned tree without .edge-ready is
        # incomplete processing — the master.m3u8 HEAD fallback is
        # reserved for explicitly legacy (non-versioned) playlists.
        from botocore.exceptions import ClientError
        versioned = make_post(
            self.author,
            hls_playlist='posts/videos/999/versions/v1700000000-ab12cd34/hls/master.m3u8')
        url = reverse('posts:react_playback', args=[versioned.share_id])

        def head(Bucket=None, Key=None, **kw):
            if Key.endswith('/.edge-ready'):
                raise ClientError({'Error': {'Code': '404'}}, 'HeadObject')
            return {}  # master.m3u8 exists — must NOT be trusted

        with self._head(head):
            r = self.c.post(url)
        self.assertEqual(r.status_code, 503)
        self.assertEqual(r.json()['error']['code'], 'edge_unavailable')

    def test_versioned_playlist_marker_present_ready(self):
        versioned = make_post(
            self.author,
            hls_playlist='posts/videos/999/versions/v1700000000-ab12cd34/hls/master.m3u8')
        url = reverse('posts:react_playback', args=[versioned.share_id])
        with self._head(None):
            r = self.c.post(url)
        self.assertEqual(r.status_code, 200)


@override_settings(MEDIA_GRANT_KEYS='', MEDIA_EDGE_BASE='')
class PlaybackUnconfiguredTests(TestCase):
    def test_503_when_unconfigured(self):
        from django.core.cache import cache
        cache.clear()
        author = User.objects.create_user(username='u2', password='pw')
        viewer = User.objects.create_user(username='u3', password='pw')
        post = make_post(author)
        c = Client()
        c.force_login(viewer)
        r = c.post(reverse('posts:react_playback', args=[post.share_id]))
        self.assertEqual(r.status_code, 503)
