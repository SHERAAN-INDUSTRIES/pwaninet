"""Opt-in real browser journeys, protected by the disposable runner's DB guards."""
import io
import json
import mimetypes
import os
from pathlib import Path
import socket
import shutil
import subprocess
import tempfile
import time
import unittest
from django.conf import settings
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.http import HttpResponse
from django.test import override_settings
from django.urls import path, clear_url_caches
from tests.wp2_3.helpers import make_user, enable_2fa
from posts.models import Post, PostImage

FRONT = Path(__file__).resolve().parents[3] / 'vasto-frontend'

@unittest.skipUnless(os.environ.get('VASTO_HOME_BROWSER') == '1', 'Opt-in disposable browser suite')
@override_settings(ALLOWED_HOSTS=['127.0.0.1','localhost','app-dev.pwaninet.app','testserver'], MEDIA_URL='/__test_media/', STATICFILES_DIRS=[settings.BASE_DIR / 'static'], PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class HomeBrowserTests(StaticLiveServerTestCase):
    host='127.0.0.1'
    browser_script = 'verify-home-browser.mjs'
    evidence_directory = 'docs/react-migration/integration/auth-home/evidence'

    def prepare_additional_fixtures(self, user, author, post):
        pass

    def test_real_login_home_media_pagination_refresh_shell_and_logout(self):
        from PIL import Image
        from pwaninet.urls import urlpatterns
        import pyotp
        password='DisposableHomePass84!'
        user=make_user('browser-student', password=password, first_name='Browser', last_name='Student',has_completed_onboarding=True)
        author=make_user('browser-author',first_name='Browser',last_name='Author',has_completed_onboarding=True)
        second=make_user('browser-2fa',password=password,first_name='Browser 2FA',last_name='Student',has_completed_onboarding=True)
        secret,_=enable_2fa(second)
        empty=make_user('browser-empty',password=password,first_name='Browser',last_name='Empty',has_completed_onboarding=True)
        from users.models import Block
        Block.objects.create(blocker=empty,blocked=author)
        for index in range(22):Post.objects.create(author=author,content=f'PUBLIC_FIXTURE_POST_{index}',visibility='PUBLIC')
        post=Post.objects.create(author=author,content='PUBLIC_FIXTURE_IMAGE_POST',visibility='PUBLIC')
        Post.objects.create(author=author,content='FORBIDDEN_PRIVATE_POST',visibility='PRIVATE')
        Post.objects.create(author=author,content='FORBIDDEN_FOLLOWERS_POST',visibility='FOLLOWERS')
        buffer=io.BytesIO();Image.new('RGB',(80,80),'#2e5baf').save(buffer,format='PNG')
        author.profile_pic.save('avatar.png', ContentFile(buffer.getvalue()), save=True)
        user.profile_pic.save('self-avatar.png', ContentFile(buffer.getvalue()), save=True)
        PostImage.objects.create(post=post,image=ContentFile(buffer.getvalue(),name='fixture.png'))
        with tempfile.TemporaryDirectory(prefix='home-video-') as movie_dir:
            video_file=Path(movie_dir)/'fixture.webm'
            subprocess.run(['ffmpeg','-loglevel','error','-f','lavfi','-i','color=c=blue:s=160x90:d=1','-c:v','libvpx-vp9','-an','-y',str(video_file)],check=True)
            clip=Post(author=author,content='PUBLIC_FIXTURE_VIDEO_POST',visibility='PUBLIC',video_status=Post.VIDEO_STATUS_READY,video_width=160,video_height=90,video_duration=1)
            clip.video.save('fixture.webm',ContentFile(video_file.read_bytes()),save=True)
        self.prepare_additional_fixtures(user, author, post)
        def fixture_media(request,name):
            try:
                with default_storage.open(name,'rb') as reader:return HttpResponse(reader.read(),content_type=mimetypes.guess_type(name)[0] or 'application/octet-stream')
            except OSError:return HttpResponse(status=404)
        media_route=path('__test_media/<path:name>',fixture_media)
        urlpatterns.insert(0,media_route);clear_url_caches()
        evidence=FRONT/self.evidence_directory
        evidence.mkdir(parents=True,exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='vasto-home-proxy-') as scratch:
            run=Path(scratch)
            # Freeze the compiled release for this browser, independent of later builds.
            shutil.copytree(FRONT/'.cache/hosted-dist', run/'release')
            with socket.socket() as probe:
                probe.bind(('127.0.0.1',0));port=probe.getsockname()[1]
            frontend=f'http://127.0.0.1:{port}'
            template=(FRONT/'ops/hosted-dev/nginx.conf.template').read_text()
            config=template.replace('@RUN@',str(run)).replace('@MIME@',str(FRONT/'.cache/hosted-dev/mime.types')).replace('@RELEASE@',str(run/'release'))
            config=config.replace('127.0.0.1:8088',f'127.0.0.1:{port}').replace('http://127.0.0.1:8010',self.live_server_url).replace('server_name app-dev.pwaninet.app;','server_name app-dev.pwaninet.app 127.0.0.1;')
            for name in ['client_temp','proxy_temp','fastcgi_temp','uwsgi_temp','scgi_temp']:(run/name).mkdir()
            file=run/'nginx.conf';file.write_text(config)
            binary=FRONT/'.cache/nginx/usr/sbin/nginx'
            subprocess.run([str(binary),'-t','-c',str(file),'-p',scratch+'/'],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
            with (run/'proxy.log').open('w') as output:
                proxy=subprocess.Popen([str(binary),'-c',str(file),'-p',scratch+'/','-g','daemon off;'],stdout=output,stderr=output)
            try:
                time.sleep(.3)
                with override_settings(CSRF_TRUSTED_ORIGINS=[frontend,self.live_server_url]):
                    # No owner settings, .env, data, credentials, Redis or object store are used.
                    result=subprocess.run(['node',str(FRONT/'scripts'/self.browser_script)],cwd=FRONT,input=json.dumps({'frontend':frontend,'django':self.live_server_url,'username':user.username,'password':password,'twoFactorUser':second.username,'emptyUser':empty.username,'code':pyotp.TOTP(secret).at((int(time.time())//30+1)*30),'evidence':str(evidence)}),text=True,capture_output=True,timeout=240)
                self.assertEqual(result.returncode,0, result.stdout+'\n'+result.stderr)
            finally:
                proxy.terminate();proxy.wait(timeout=10)
                urlpatterns.remove(media_route);clear_url_caches()
