"""Real local Django-to-React postcard journeys using disposable fixture accounts."""
import io
from pathlib import Path
import subprocess
import tempfile

from django.core.files.base import ContentFile
from posts.models import Comment, Post
from tests.wp2_3 import test_home_browser


class PostcardBrowserTests(test_home_browser.HomeBrowserTests):
    browser_script = 'verify-postcard-browser.mjs'
    evidence_directory = 'docs/react-migration/integration/postcard-parity/evidence'

    def prepare_additional_fixtures(self, user, author, post):
        from PIL import Image
        from posts.models import PostImage
        post.images.all().delete()
        buffer = io.BytesIO()
        Image.new('RGB', (180, 320), '#2e5baf').save(buffer, format='PNG')
        PostImage.objects.create(post=post, image=ContentFile(buffer.getvalue(), name='portrait-fixture.png'))
        Comment.objects.create(post=post, author=author, content='Existing Django comment')
        with tempfile.TemporaryDirectory(prefix='postcard-portrait-') as scratch:
            movie = Path(scratch) / 'portrait.webm'
            subprocess.run(['ffmpeg', '-loglevel', 'error', '-f', 'lavfi', '-i',
                'color=c=blue:s=180x320:d=2', '-c:v', 'libvpx-vp9', '-an', '-y', str(movie)], check=True)
            reel = Post(author=author, content='PUBLIC_FIXTURE_PORTRAIT_REEL', visibility='PUBLIC',
                video_status=Post.VIDEO_STATUS_READY, video_width=180, video_height=320, video_duration=2)
            reel.video.save('portrait.webm', ContentFile(movie.read_bytes()), save=True)
        # Use Django's model logic for reel classification rather than adding a client-only flag.
        self.assertTrue(reel.is_reel)
