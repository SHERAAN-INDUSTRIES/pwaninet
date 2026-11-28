"""VMS-04E-FINAL regression — process_audio on restricted posts.

Post 303 incident: a restricted (non-PUBLIC) post's audio lives only in
the private bucket, but ``process_audio`` read/write through the field's
default (public) storage → HeadObject 404 and Celery retries. These tests
run the real ffmpeg trim against filesystem stand-ins for both buckets.
"""
import os
import shutil
import subprocess
import tempfile

from django.core.files.base import ContentFile
from django.core.files.storage import storages
from django.test import TestCase, override_settings

from posts.models import Post
from posts.tasks import process_audio
from users.models import User


def _make_tone(path, seconds=3):
    subprocess.run(
        ['ffmpeg', '-y', '-v', 'error', '-f', 'lavfi',
         '-i', f'sine=frequency=440:duration={seconds}',
         '-c:a', 'aac', path],
        check=True,
    )


class ProcessAudioPrivateStorageTests(TestCase):
    """Restricted post + audio that exists ONLY in private storage."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._tmp = tempfile.mkdtemp(prefix='pwani_audio_test_')
        cls.public_dir = os.path.join(cls._tmp, 'public')
        cls.private_dir = os.path.join(cls._tmp, 'private')
        os.makedirs(cls.public_dir)
        os.makedirs(cls.private_dir)
        cls.tone_path = os.path.join(cls._tmp, 'tone.m4a')
        _make_tone(cls.tone_path)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls._tmp, ignore_errors=True)
        super().tearDownClass()

    def setUp(self):
        self._override = override_settings(
            PRIVATE_MEDIA_BUCKET='test-private-bucket',
            STORAGES={
                'default': {
                    'BACKEND': 'django.core.files.storage.FileSystemStorage',
                    'OPTIONS': {'location': self.public_dir},
                },
                'private_media': {
                    'BACKEND': 'django.core.files.storage.FileSystemStorage',
                    'OPTIONS': {'location': self.private_dir},
                },
            },
        )
        self._override.enable()
        self.addCleanup(self._override.disable)
        self.author = User.objects.create_user(
            username='audio_author', email='au@x.com', password='pw')

    def _restricted_post_with_private_audio(self):
        post = Post.objects.create(
            author=self.author, content='audio post',
            visibility='AUTHENTICATED',
        )
        post.audio.name = 'posts/audio/src.m4a'
        post.audio_start = 0.5
        post.audio_end = 1.5
        post.audio_title = 'song'
        post.save()
        # Bytes exist ONLY in the private bucket — the public/default
        # storage has nothing at this name (post-303 condition).
        private = storages['private_media']
        with open(self.tone_path, 'rb') as fh:
            private.save(post.audio.name, ContentFile(fh.read()))
        self.assertFalse(storages['default'].exists(post.audio.name))
        return post

    def test_trim_reads_private_and_writes_private(self):
        post = self._restricted_post_with_private_audio()
        result = process_audio.apply(args=[post.id]).get()
        self.assertEqual(result, 'trimmed')

        post.refresh_from_db()
        self.assertTrue(post.audio.name.startswith('posts/audio/audio_'))
        # Trimmed output landed in the private bucket, not public.
        self.assertTrue(storages['private_media'].exists(post.audio.name))
        self.assertFalse(storages['default'].exists(post.audio.name))
        # Untrimmed original removed from private storage.
        self.assertFalse(storages['private_media'].exists('posts/audio/src.m4a'))
        # Window cleared so a re-run cannot double-trim.
        self.assertIsNone(post.audio_start)
        self.assertIsNone(post.audio_end)

    def test_public_post_still_trims_via_default_storage(self):
        post = Post.objects.create(
            author=self.author, content='public audio',
            visibility='PUBLIC',
        )
        post.audio.name = 'posts/audio/pub.m4a'
        post.audio_start = 0.5
        post.audio_end = 1.5
        post.save()
        storages['default'].save(
            post.audio.name,
            ContentFile(open(self.tone_path, 'rb').read()),
        )
        result = process_audio.apply(args=[post.id]).get()
        self.assertEqual(result, 'trimmed')
        post.refresh_from_db()
        self.assertTrue(storages['default'].exists(post.audio.name))
        self.assertFalse(storages['private_media'].exists(post.audio.name))

    def test_no_window_is_noop(self):
        post = self._restricted_post_with_private_audio()
        Post.objects.filter(id=post.id).update(audio_start=None, audio_end=None)
        post.refresh_from_db()
        result = process_audio.apply(args=[post.id]).get()
        self.assertEqual(result, 'noop')
