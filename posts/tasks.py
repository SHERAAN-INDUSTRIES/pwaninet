"""
Celery tasks for background post processing.

This module contains async tasks for handling large media uploads
and post creation in the background with progress tracking.
"""
from celery import shared_task
from celery import current_task
import logging
from PIL import Image, ImageDraw, ImageFont
from io import BytesIO
from django.core.files.uploadedfile import InMemoryUploadedFile
from django.template.loader import render_to_string
import sys
import os

logger = logging.getLogger(__name__)


def _source_upload_dead(post_id):
    """True when an upload-born post was cancelled/deleted mid-flight.

    Legacy posts have no UploadRecord rows → never dead (must transcode).
    Upload-born posts with zero live records (cancelled or tombstoned)
    mean the user walked away: abort instead of burning CPU + R2 space.
    """
    try:
        from uploads.models import UploadRecord
        records = UploadRecord.objects.filter(post_id=post_id)
        if not records.exists():
            return False
        return not records.filter(
            deleted_at__isnull=True,
        ).exclude(status="cancelled").exists()
    except Exception:
        return False


def _abort_dead_post(post_id):
    """Best-effort cleanup for an aborted transcode (partial HLS)."""
    try:
        from uploads.views import _delete_post_hls
        _delete_post_hls(post_id)
    except Exception:
        pass


def _hls_playlist_refs(body: str, playlist_key: str):
    """Object keys referenced by an HLS playlist body.

    Handles master→variant URIs, media-segment URIs and URI="..."
    attributes (EXT-X-MAP, EXT-X-KEY). Returns bucket-relative keys.
    """
    import posixpath
    import re
    refs = set()
    base = posixpath.dirname(playlist_key)
    for raw in body.splitlines():
        line = raw.strip()
        if not line or line.startswith('#'):
            attr = re.search(r'URI="([^"]+)"', line)
            if attr:
                uri = attr.group(1)
            else:
                continue
        else:
            uri = line
        if not uri or uri.startswith(('http://', 'https://', '/')) or '..' in uri.split('/'):
            continue
        refs.add(posixpath.normpath(posixpath.join(base, uri)))
    return refs


def _verify_private_hls_tree(s3_client, bucket, version_prefix, require_source=False):
    """Prove the private version tree is complete before marking ready.

    Lists every object under ``version_prefix`` (e.g.
    ``media/posts/videos/<id>/versions/<ver>``), then walks the manifest
    chain — master.m3u8 → variant playlists → segments — and requires
    every referenced object to exist server-side. A partially mirrored
    tree returns False so no ``.edge-ready`` marker is written.
    """
    import posixpath

    prefix = version_prefix.rstrip('/') + '/'
    try:
        keys = set()
        paginator = s3_client.get_paginator('list_objects_v2')
        for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
            for obj in page.get('Contents', []):
                keys.add(obj['Key'])
        if not keys:
            return False

        master_key = f'{prefix}hls/master.m3u8'
        if master_key not in keys:
            return False
        master_body = s3_client.get_object(Bucket=bucket, Key=master_key)['Body'].read().decode('utf-8', 'replace')

        expected = {master_key}
        for variant_rel in _hls_playlist_refs(master_body, master_key):
            if not variant_rel.startswith(prefix) or not variant_rel.endswith('.m3u8'):
                return False
            if variant_rel not in keys:
                return False
            expected.add(variant_rel)
            variant_body = s3_client.get_object(Bucket=bucket, Key=variant_rel)['Body'].read().decode('utf-8', 'replace')
            for seg_key in _hls_playlist_refs(variant_body, variant_rel):
                if not seg_key.startswith(prefix):
                    return False
                if seg_key not in keys:
                    return False
                expected.add(seg_key)

        if require_source:
            # The versioned raw source must sit inside the same tree.
            sources = [k for k in keys if posixpath.basename(k).startswith('source')]
            if not sources:
                return False
            expected.update(sources)

        return expected.issubset(keys)
    except Exception as exc:
        logger.warning('[HLS] Private tree verification error for %s: %s', version_prefix, exc)
        return False


@shared_task(bind=True)
def create_post_with_media(self, user_id, content, unit_id=None, group_id=None, 
                          gradient_class='none', images_data=None, video_data=None, 
                          docs_data=None, audio_data=None):
    """
    Create a post in the background with progress tracking.
    
    Args:
        user_id: ID of the user creating the post
        content: Post content text
        unit_id: Optional unit ID
        group_id: Optional group ID
        gradient_class: Background style class
        images_data: List of image file data
        video_data: Video file data
        docs_data: Document file data
        audio_data: Audio file data
    
    Returns:
        dict: Post creation result with post ID
    """
    from django.contrib.auth import get_user_model
    from posts.models import Post, PostImage
    from courses.models import Unit
    from groups.models import Group
    from io import BytesIO
    from django.core.files.uploadedfile import InMemoryUploadedFile
    import sys
    
    User = get_user_model()
    
    total_steps = 5
    current_step = 0
    
    try:
        # Step 1: Get user and validate
        current_step += 1
        self.update_state(state='PROGRESS', meta={'current': current_step, 'total': total_steps, 'status': 'Validating user...'})
        user = User.objects.get(id=user_id)
        
        # Step 2: Create post
        current_step += 1
        self.update_state(state='PROGRESS', meta={'current': current_step, 'total': total_steps, 'status': 'Creating post...'})
        
        post_data = {
            'author': user,
            'content': content,
            'gradient_class': gradient_class,
        }
        
        if unit_id:
            post_data['unit'] = Unit.objects.get(id=unit_id)
        if group_id:
            post_data['group'] = Group.objects.get(id=group_id)
            
        post = Post.objects.create(**post_data)
        
        # Step 3: Process images
        if images_data:
            current_step += 1
            self.update_state(state='PROGRESS', meta={'current': current_step, 'total': total_steps, 'status': f'Processing {len(images_data)} images...'})
            
            for idx, image_data in enumerate(images_data):
                # Convert base64 or file data to InMemoryUploadedFile
                # This is a simplified version - you'll need to adapt based on your data format
                from PIL import Image
                img = Image.open(BytesIO(image_data))
                if img.mode != 'RGB':
                    img = img.convert('RGB')
                if img.height > 1080 or img.width > 1080:
                    img.thumbnail((1080, 1080))
                output = BytesIO()
                img.save(output, format='JPEG', quality=75)
                output.seek(0)
                file_name = f"post_{post.id}_image_{idx}.jpg"
                image_file = InMemoryUploadedFile(
                    output, 'ImageField', file_name,
                    'image/jpeg', sys.getsizeof(output), None
                )
                PostImage.objects.create(post=post, image=image_file, order=idx)
        
        # Step 4: Process video
        if video_data:
            current_step += 1
            self.update_state(state='PROGRESS', meta={'current': current_step, 'total': total_steps, 'status': 'Processing video...'})
            # Process video file - adapt based on your data format
            post.video = video_data
            post.video_width = None
            post.video_height = None
            post.video_duration = None
            post.save()
            logging.getLogger('posts.video_processing').info(
                'VIDEO_UPLOAD_STORED post_id=%s dimensions_reset=true source=create_post_with_media',
                post.id,
            )
            from posts.services.feed_service import invalidate_reels_carousel_cache
            invalidate_reels_carousel_cache()
            task = process_large_video.delay(post.id)
            logging.getLogger('posts.video_processing').info(
                'VIDEO_TASK_ENQUEUED post_id=%s task_id=%s source=create_post_with_media',
                post.id, task.id,
            )
        
        # Step 5: Process docs/audio
        if docs_data:
            self.update_state(state='PROGRESS', meta={'current': total_steps, 'total': total_steps, 'status': 'Processing document...'})
            post.docs = docs_data
            post.save()
        
        if audio_data:
            self.update_state(state='PROGRESS', meta={'current': total_steps, 'total': total_steps, 'status': 'Processing audio...'})
            post.audio = audio_data
            post.save()
        
        # Final step
        self.update_state(state='SUCCESS', meta={'current': total_steps, 'total': total_steps, 'status': 'Post created successfully!'})
        
        return {
            'post_id': post.id,
            'status': 'success',
            'message': 'Post created successfully'
        }
        
    except Exception as e:
        logger.error(f"Error creating post in background: {e}")
        self.update_state(state='FAILURE', meta={'current': current_step, 'total': total_steps, 'status': f'Error: {str(e)}'})
        raise


@shared_task(bind=True, max_retries=3, default_retry_delay=30)
def process_large_video(self, post_id):
    """
    Transcode an uploaded video into multi-bitrate HLS streams.

    Produces up to three renditions (360p / 480p / 720p) depending on
    the source resolution, writes a master playlist, and updates the
    Post model throughout.

    Progress is broadcast over Django Channels to the ``feed_{user_id}``
    group so the persistent upload banner can show live percentages.

    Args:
        post_id: Primary key of the Post whose ``video`` field should be
                 transcoded.
    """
    import subprocess
    import tempfile
    import shutil
    import json as _json
    from django.conf import settings
    from channels.layers import get_channel_layer
    from asgiref.sync import async_to_sync
    from posts.models import Post
    video_logger = logging.getLogger('posts.video_processing')

    FFMPEG  = '/usr/bin/ffmpeg'
    from posts.utils.media_tools import resolve_ffprobe
    FFPROBE = resolve_ffprobe()

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _emit(user_id, payload):
        """Send a video.progress message to the user's feed channel group."""
        try:
            channel_layer = get_channel_layer()
            async_to_sync(channel_layer.group_send)(
                f'feed_{user_id}',
                {'type': 'video_progress', **payload},
            )
        except Exception as exc:
            logger.warning('Could not emit video progress for user %s: %s', user_id, exc)

    def _probe(video_path):
        """Return (duration_seconds, width, height) via ffprobe, accounting for rotation metadata."""
        cmd = [
            FFPROBE, '-v', 'quiet', '-print_format', 'json',
            '-show_streams', video_path,
        ]
        result = subprocess.run(cmd, capture_output=True, check=True)
        info = _json.loads(result.stdout)
        video_stream = next(
            (s for s in info.get('streams', []) if s.get('codec_type') == 'video'),
            {}
        )
        duration = float(video_stream.get('duration', 0) or info.get('format', {}).get('duration', 0))
        width  = int(video_stream.get('width',  0))
        height = int(video_stream.get('height', 0))

        # Check rotation tags and side data
        rotate = 0
        tags = video_stream.get('tags', {}) or {}
        if 'rotate' in tags:
            try:
                rotate = int(tags['rotate'])
            except (ValueError, TypeError):
                pass

        if not rotate:
            side_data_list = video_stream.get('side_data_list', []) or []
            for sd in side_data_list:
                if 'rotation' in sd:
                    try:
                        rotate = int(sd['rotation'])
                        break
                    except (ValueError, TypeError):
                        pass

        rotate = abs(rotate) % 360
        if rotate in (90, 270):
            width, height = height, width

        return duration, width, height

    def _rendition_ready(out_dir, playlist_abs, min_segments):
        """True when a previous attempt finished this rendition cleanly."""
        try:
            if min_segments <= 0 or not os.path.exists(playlist_abs):
                return False
            with open(playlist_abs, 'r', errors='ignore') as handle:
                if '#EXT-X-ENDLIST' not in handle.read():
                    return False
            segments = [
                name for name in os.listdir(out_dir)
                if name.startswith('seg') and name.endswith('.ts')
            ]
            return len(segments) >= min_segments
        except Exception:
            return False

    # ------------------------------------------------------------------
    # Rendition ladder: (label, target_height, video_kbps, audio_kbps)
    # Renditions taller than the source are skipped automatically.
    # Includes 240p for ultra-low bandwidth / poor connectivity environments.
    # ------------------------------------------------------------------
    RENDITIONS = [
        ('240p',  240,   350,  64),
        ('360p',  360,   700,  96),
        ('480p',  480,  1200, 128),
        ('720p',  720,  2400, 160),
    ]

    post = None
    tmp_dir = None
    try:
        post = Post.objects.get(id=post_id)
        user_id = post.author_id

        if _source_upload_dead(post_id):
            logger.info('[HLS] Post %s cancelled/deleted, aborting transcode', post_id)
            _abort_dead_post(post_id)
            return

        video_logger.info(
            'VIDEO_TASK_STARTED post_id=%s task_id=%s has_video=%s',
            post_id, self.request.id, bool(post.video),
        )

        if not post.video:
            logger.info('[HLS] Post %s has no video, skipping', post_id)
            return

        share_id_str = str(post.share_id) if hasattr(post, 'share_id') and post.share_id else str(post_id)

        # Mark as transcoding
        Post.objects.filter(id=post_id).update(video_status=Post.VIDEO_STATUS_TRANSCODING)
        _emit(user_id, {
            'post_id':  post_id,
            'share_id': share_id_str,
            'status':   'transcoding',
            'progress': 5,
            'message':  'Starting video transcoding…',
        })

        # ------------------------------------------------------------------
        # Resolve source path (local filesystem or cloud storage download)
        # ------------------------------------------------------------------
        try:
            # Local filesystem — fastest path
            source_path = post.video.path
        except (NotImplementedError, ValueError):
            # Cloud storage: download to a temp file
            tmp_dir = tempfile.mkdtemp(prefix='pwani_hls_')
            ext = os.path.splitext(post.video.name)[1] or '.mp4'
            source_path = os.path.join(tmp_dir, f'source{ext}')
            with post.video.open('rb') as src, open(source_path, 'wb') as dst:
                shutil.copyfileobj(src, dst)

        # Probe source
        duration, src_width, src_height = _probe(source_path)
        video_logger.info(
            'VIDEO_WORKER_PROBE_EXTRACTED post_id=%s task_id=%s duration=%.1fs width=%d height=%d is_reel=%s',
            post_id, self.request.id, duration, src_width, src_height,
            bool(src_width and src_height and src_height > src_width),
        )

        # Update duration and dimensions on post
        update_fields = {}
        if duration:
            update_fields['video_duration'] = int(duration)
        if src_width and src_height:
            update_fields['video_width'] = src_width
            update_fields['video_height'] = src_height
        if update_fields:
            Post.objects.filter(id=post_id).update(**update_fields)
            if 'video_width' in update_fields and 'video_height' in update_fields:
                from posts.services.feed_service import invalidate_reels_carousel_cache
                invalidate_reels_carousel_cache()
            video_logger.info(
                'VIDEO_WORKER_METADATA_SAVED post_id=%s task_id=%s fields=%s is_reel=%s',
                post_id, self.request.id, update_fields,
                bool(update_fields.get('video_height', 0) > update_fields.get('video_width', 0))
                if update_fields.get('video_width') and update_fields.get('video_height') else 'unchanged',
            )
        else:
            video_logger.warning('VIDEO_WORKER_METADATA_MISSING post_id=%s task_id=%s ffprobe returned no dimensions or duration', post_id, self.request.id)

        # ------------------------------------------------------------------
        # Prepare output directory
        # ------------------------------------------------------------------
        # Immutable media version path (VMS-04D): each transcode run writes
        # to a unique version directory so grants issued for a previous
        # version can never resolve replacement media. Old grant roots end
        # at `.../hls/` while new trees live under `.../versions/<ver>/hls/`.
        import time as _time
        import uuid as _uuid
        media_version_dir = f"v{int(_time.time())}-{_uuid.uuid4().hex[:8]}"
        hls_rel_dir = os.path.join(
            'posts', 'videos', str(post_id), 'versions', media_version_dir, 'hls'
        )
        hls_abs_dir = os.path.join(settings.MEDIA_ROOT, hls_rel_dir)
        os.makedirs(hls_abs_dir, exist_ok=True)

        # ------------------------------------------------------------------
        # Transcode renditions (scale along minor axis: width for portrait 9:16, height for landscape)
        # ------------------------------------------------------------------
        is_portrait = bool(src_height and src_width and src_height > src_width)
        minor_dim = min(src_width, src_height) if (src_width and src_height) else src_height

        produced = []   # list of (label, target_w, target_h, bandwidth_bps, playlist_rel_path)
        eligible  = [(lbl, res, vk, ak) for lbl, res, vk, ak in RENDITIONS if minor_dim == 0 or res <= minor_dim]
        if not eligible:
            eligible = [RENDITIONS[0]]  # always produce at least 240p

        # 2s HLS segments; keep one segment of tolerance for rounding.
        min_segments = max(1, int(duration / 2) - 1) if duration else 0
        total_steps = len(eligible)
        for step, (label, target_res, video_kbps, audio_kbps) in enumerate(eligible, start=1):
            start_pct = int((step - 1) / total_steps * 80) + 10
            _emit(user_id, {
                'post_id':  post_id,
                'share_id': share_id_str,
                'status':   'transcoding',
                'progress': start_pct,
                'message':  f'Encoding {label} stream…',
            })

            out_dir      = os.path.join(hls_abs_dir, label)
            os.makedirs(out_dir, exist_ok=True)
            playlist_abs = os.path.join(out_dir, 'index.m3u8')
            segment_tmpl = os.path.join(out_dir, 'seg%05d.ts')

            # Scale along minor axis: portrait 9:16 uses width=target_res (e.g. 720x1280),
            # landscape 16:9 uses height=target_res (e.g. 1280x720), forcing even dimensions.
            if is_portrait:
                vf_scale = f'scale={target_res}:-2'
                target_w = target_res if target_res % 2 == 0 else target_res + 1
                target_h = int(round(src_height * (target_w / src_width))) if src_width else int(round(target_w * 16 / 9))
                if target_h % 2 != 0:
                    target_h += 1
            else:
                vf_scale = f'scale=-2:{target_res}'
                target_h = target_res if target_res % 2 == 0 else target_res + 1
                target_w = int(round(src_width * (target_h / src_height))) if (src_height and src_width) else int(round(target_h * 16 / 9))
                if target_w % 2 != 0:
                    target_w += 1

            playlist_rel = os.path.join(hls_rel_dir, label, 'index.m3u8')
            if _rendition_ready(out_dir, playlist_abs, min_segments):
                produced.append((label, target_w, target_h, (video_kbps + audio_kbps) * 1000, playlist_rel))
                logger.info('[HLS] Post %s: %s (%dx%d) already complete, skipping', post_id, label, target_w, target_h)
                if _source_upload_dead(post_id):
                    logger.info('[HLS] Post %s cancelled mid-transcode, aborting', post_id)
                    _abort_dead_post(post_id)
                    return
                done_pct = int(step / total_steps * 80) + 10
                _emit(user_id, {
                    'post_id':  post_id,
                    'share_id': share_id_str,
                    'status':   'transcoding',
                    'progress': done_pct,
                    'message':  f'{label} stream ready',
                })
                continue

            cmd = [
                FFMPEG, '-y',
                '-i', source_path,
                '-vf', vf_scale,
                '-c:v', 'libx264',
                '-preset', 'fast',
                '-crf', '23',
                '-maxrate', f'{video_kbps}k',
                '-bufsize', f'{video_kbps * 2}k',
                # GOP & Keyframe alignment: force IDR keyframe every 2s, disable scene cuts
                # Ensures identical segment cuts & seamless ABR switching across all variants
                '-force_key_frames', 'expr:gte(t,n_forced*2)',
                '-sc_threshold', '0',
                # Audio settings
                '-c:a', 'aac',
                '-b:a', f'{audio_kbps}k',
                '-ar', '48000',
                '-ac', '2',
                '-af', 'aresample=async=1:first_pts=0',
                '-profile:a', 'aac_low',
                # HLS muxer options (2s segments match 2s IDR keyframes for fast 2s ABR quality ramp-up)
                '-f', 'hls',
                '-hls_time', '2',
                '-hls_list_size', '0',
                '-hls_segment_filename', segment_tmpl,
                '-hls_flags', 'independent_segments',
                playlist_abs,
            ]

            logger.info('[HLS] Running: %s', ' '.join(cmd))
            proc = subprocess.run(cmd, capture_output=True)

            if proc.returncode != 0:
                stderr_text = proc.stderr.decode('utf-8', errors='replace')
                logger.error('[HLS] FFmpeg failed for %s/%s: %s', post_id, label, stderr_text)
                raise RuntimeError(f'FFmpeg failed for {label}: {stderr_text[-500:]}')

            produced.append((label, target_w, target_h, (video_kbps + audio_kbps) * 1000, playlist_rel))
            logger.info('[HLS] Post %s: %s (%dx%d) done', post_id, label, target_w, target_h)

            if _source_upload_dead(post_id):
                logger.info('[HLS] Post %s cancelled mid-transcode, aborting', post_id)
                _abort_dead_post(post_id)
                return

            done_pct = int(step / total_steps * 80) + 10
            _emit(user_id, {
                'post_id':  post_id,
                'share_id': share_id_str,
                'status':   'transcoding',
                'progress': done_pct,
                'message':  f'{label} stream ready',
            })

        # ------------------------------------------------------------------
        # Write master playlist
        # ------------------------------------------------------------------
        master_abs = os.path.join(hls_abs_dir, 'master.m3u8')
        master_rel = os.path.join(hls_rel_dir, 'master.m3u8')

        with open(master_abs, 'w') as f:
            f.write('#EXTM3U\n')
            f.write('#EXT-X-VERSION:3\n')
            for label, target_w, target_h, bandwidth, playlist_rel in produced:
                avg_bandwidth = int(bandwidth * 0.9)
                playlist_name = os.path.join(label, 'index.m3u8')
                f.write(
                    f'#EXT-X-STREAM-INF:BANDWIDTH={bandwidth},AVERAGE-BANDWIDTH={avg_bandwidth},'
                    f'RESOLUTION={target_w}x{target_h},CODECS="avc1.4d401f,mp4a.40.2",NAME="{label}"\n'
                )
                f.write(f'{playlist_name}\n')

        # ------------------------------------------------------------------
        # Pre-extract audio track for transcription while source is local
        # ------------------------------------------------------------------
        extracted_audio_path = None
        try:
            from posts.utils.transcription import extract_audio_from_video
            temp_audio_dir = tempfile.gettempdir()
            extracted_audio_path = os.path.join(temp_audio_dir, f'pwani_audio_{post_id}_{int(duration or 0)}.wav')
            if extract_audio_from_video(source_path, extracted_audio_path):
                logger.info('[HLS] Pre-extracted audio for transcription: %s', extracted_audio_path)
            else:
                extracted_audio_path = None
        except Exception as audio_err:
            logger.warning('[HLS] Could not pre-extract audio for transcription: %s', audio_err)
            extracted_audio_path = None

        # ------------------------------------------------------------------
        # Upload HLS files to object storage if cloud storage is active
        # ------------------------------------------------------------------
        if getattr(settings, 'USE_S3', False):
            _emit(user_id, {
                'post_id':  post_id,
                'share_id': share_id_str,
                'status':   'transcoding',
                'progress': 95,
                'message':  'Uploading video streams to CDN…',
            })
            try:
                import boto3
                r2_cfg = getattr(settings, 'R2_BOTO3_CONFIG', {})
                s3_client = boto3.client('s3', **r2_cfg)
                bucket_name = settings.AWS_STORAGE_BUCKET_NAME
                private_bucket = getattr(settings, 'PRIVATE_MEDIA_BUCKET', '') or ''

                # VMS-04E-FINAL — private-first for restricted posts. Media
                # for posts that anonymous viewers cannot see is written
                # ONLY to the private bucket; no public copy is ever
                # created. Public-visibility posts keep the public copy
                # during the migration window (legacy Django consumers)
                # plus the private mirror the edge Worker reads.
                from posts.media_grants import (
                    media_visibility_class,
                    private_key_prefix,
                )
                restricted = media_visibility_class(post) == 'private'
                private_prefix = private_key_prefix()
                private_only = restricted and bool(private_bucket)
                if restricted and not private_bucket:
                    # Fail closed: restricted media must never land on
                    # the public bucket just because the private bucket
                    # is unconfigured.
                    raise RuntimeError(
                        f'PRIVATE_MEDIA_BUCKET not configured; cannot '
                        f'safely process restricted post {post_id}'
                    )

                hls_files = []
                for root, _, files in os.walk(hls_abs_dir):
                    for fname in files:
                        file_path = os.path.join(root, fname)
                        rel_to_media = os.path.relpath(file_path, settings.MEDIA_ROOT)
                        rel_posix = rel_to_media.replace(os.sep, '/')
                        hls_files.append((file_path, rel_posix, fname))

                # Upload targets: (bucket, cache_style, key_prefix).
                # The private bucket always receives the immutable
                # versioned tree under private_key_prefix(); the public
                # bucket only for public-visibility posts under the
                # legacy `media/` prefix.
                targets = []
                if not private_only:
                    targets.append((bucket_name, 'public', 'media'))
                if private_bucket:
                    targets.append((private_bucket, 'private', private_prefix))

                private_uploaded_keys = []
                for file_path, rel_posix, fname in hls_files:
                    content_type = 'application/vnd.apple.mpegurl' if fname.endswith('.m3u8') else 'video/mp2t'
                    for target_bucket, style, key_prefix in targets:
                        s3_key = f"{key_prefix}/{rel_posix}"
                        if style == 'public':
                            extra_args = {
                                'ContentType': content_type,
                                'CacheControl': 'max-age=3600' if fname.endswith('.m3u8') else 'max-age=31536000, public',
                            }
                        else:
                            extra_args = {
                                'ContentType': content_type,
                                'CacheControl': 'private, max-age=31536000',
                            }
                        s3_client.upload_file(file_path, target_bucket, s3_key, ExtraArgs=extra_args)
                        if style == 'private':
                            private_uploaded_keys.append(s3_key)
                if private_uploaded_keys:
                    logger.info(
                        '[HLS] Uploaded %d HLS objects (%s) for post %s',
                        len(hls_files),
                        'private-only' if private_only else 'public+private',
                        post_id,
                    )
                elif targets:
                    logger.info('[HLS] Uploaded all HLS files to R2 bucket %s for post %s', bucket_name, post_id)

                # Raw source video. Public posts keep the legacy flat
                # public copy; the private bucket always gets an
                # IMMUTABLE versioned object inside the version dir so
                # grants pin exact bytes (VMS-04E req: immutable MP4
                # identity, not only HLS paths).
                private_source_rel = None
                try:
                    if post.video and hasattr(post.video, 'name') and post.video.name:
                        raw_rel = post.video.name.replace(os.sep, '/')
                        raw_ext = os.path.splitext(raw_rel)[1].lower()
                        raw_mime = 'video/mp4' if raw_ext == '.mp4' else 'video/quicktime' if raw_ext == '.mov' else 'video/webm'
                        if not private_only:
                            raw_s3_key = f"media/{raw_rel}"
                            s3_client.upload_file(
                                source_path,
                                bucket_name,
                                raw_s3_key,
                                ExtraArgs={'ContentType': raw_mime, 'CacheControl': 'max-age=31536000, public'}
                            )
                            logger.info('[HLS] Uploaded raw source video %s to R2 for post %s', raw_s3_key, post_id)
                        if private_bucket:
                            private_source_rel = (
                                f"posts/videos/{post_id}/versions/{media_version_dir}"
                                f"/source{raw_ext or '.mp4'}"
                            )
                            s3_client.upload_file(
                                source_path,
                                private_bucket,
                                f"{private_prefix}/{private_source_rel}",
                                ExtraArgs={'ContentType': raw_mime, 'CacheControl': 'private, max-age=31536000'},
                            )
                            private_uploaded_keys.append(f"{private_prefix}/{private_source_rel}")
                except Exception as raw_err:
                    logger.warning('[HLS] Could not upload raw source video to R2 (non-fatal): %s', raw_err)

                # VMS-04E — authoritative edge-readiness marker. Written
                # LAST, only after the private tree is VERIFIED: every
                # manifest-referenced object must exist in the bucket
                # before the marker claims completeness.
                if private_bucket:
                    try:
                        verified = _verify_private_hls_tree(
                            s3_client, private_bucket,
                            f"{private_prefix}/posts/videos/{post_id}/versions/{media_version_dir}",
                            require_source=bool(private_source_rel),
                        )
                        if not verified:
                            raise RuntimeError(
                                f'private HLS tree verification failed for post {post_id}'
                            )
                        marker_key = (
                            f"{private_prefix}/"
                            f"{master_rel.replace(os.sep, '/')}"
                        )
                        # marker sits beside master.m3u8 inside the version dir
                        marker_key = marker_key.rsplit('/', 1)[0] + '/.edge-ready'
                        s3_client.put_object(
                            Bucket=private_bucket,
                            Key=marker_key,
                            Body=_json.dumps({
                                'version': media_version_dir,
                                'objects': len(private_uploaded_keys),
                                'playlist': master_rel.replace(os.sep, '/'),
                                'source': private_source_rel,
                            }).encode(),
                            ContentType='application/json',
                            CacheControl='private, no-store',
                        )
                        logger.info(
                            '[HLS] Edge-readiness marker written for post %s: %s',
                            post_id, marker_key,
                        )
                    except Exception as marker_err:
                        logger.error(
                            '[HLS] Edge-readiness marker failed for post %s '
                            '(edge playback will fall back to proxy): %s',
                            post_id, marker_err,
                        )
                        if private_only:
                            # A restricted post with no verified private
                            # tree must NOT report READY — the proxy has
                            # no public copy to serve either.
                            raise

            except Exception as r2_err:
                logger.error('[HLS] Failed to upload HLS files to R2 for post %s: %s', post_id, r2_err)
                raise

        # ------------------------------------------------------------------
        # Persist & emit done
        # ------------------------------------------------------------------
        Post.objects.filter(id=post_id).update(
            video_status=Post.VIDEO_STATUS_READY,
            hls_playlist=master_rel,
        )
        final_hls_url = f"{settings.MEDIA_URL.rstrip('/')}/{master_rel.lstrip('/')}"
        _emit(user_id, {
            'post_id':    post_id,
            'share_id':   share_id_str,
            'status':     'ready',
            'progress':   100,
            'message':    'Video is ready in HD!',
            'hls_url':    final_hls_url,
        })
        logger.info('[HLS] Post %s: all renditions complete → %s', post_id, master_rel)

        # Dispatch speech-to-text audio transcription in background (isolated on search_queue)
        try:
            extract_video_transcript.delay(post_id, audio_path=extracted_audio_path)
            logger.info('[HLS] Dispatched extract_video_transcript for post %s', post_id)
        except Exception as transcript_err:
            logger.warning('[HLS] Could not dispatch extract_video_transcript for post %s: %s', post_id, transcript_err)

    except Post.DoesNotExist:
        logger.error('[HLS] Post %s not found', post_id)
        video_logger.error('VIDEO_TASK_POST_NOT_FOUND post_id=%s task_id=%s', post_id, self.request.id)
        _abort_dead_post(post_id)

    except Exception as exc:
        logger.error('[HLS] Transcoding failed for post %s: %s', post_id, exc, exc_info=True)
        video_logger.exception('VIDEO_TASK_FAILED post_id=%s task_id=%s', post_id, self.request.id)
        if post:
            Post.objects.filter(id=post_id).update(video_status=Post.VIDEO_STATUS_FAILED)
            try:
                _emit(post.author_id, {
                    'post_id':  post_id,
                    'share_id': share_id_str,
                    'status':   'failed',
                    'progress': 0,
                    'message':  'Video processing failed.',
                })
            except Exception:
                pass
        raise self.retry(exc=exc)

    finally:
        if tmp_dir and os.path.isdir(tmp_dir):
            shutil.rmtree(tmp_dir, ignore_errors=True)


@shared_task(bind=True, queue='search_queue', max_retries=2, default_retry_delay=60)
def extract_video_transcript(self, post_id: int, audio_path: str = None):
    """Extract audio track and transcribe speech from post video.
    
    Runs asynchronously on media_queue after video transcoding is complete.
    Saves extracted transcript to post.video_transcript and updates post search vector.
    """
    import os
    import tempfile
    import shutil
    from posts.models import Post
    from posts.utils.transcription import extract_audio_from_video, transcribe_audio_file
    from search.indexing import update_post_search_vector

    post = None
    tmp_dir = None
    resolved_audio_path = audio_path if (audio_path and os.path.exists(audio_path)) else None
    try:
        post = Post.objects.get(id=post_id)
        if not post.video:
            logger.info("Post %s has no video, skipping transcript extraction", post_id)
            return

        logger.info("Starting audio transcription for post %s", post_id)

        # If audio track wasn't pre-extracted, resolve source and extract now
        if not resolved_audio_path:
            source_path = None
            try:
                source_path = post.video.path
                if not os.path.exists(source_path):
                    source_path = None
            except (NotImplementedError, ValueError, AttributeError):
                pass

            if not source_path:
                tmp_dir = tempfile.mkdtemp(prefix=f'pwani_transcribe_{post_id}_')
                ext = os.path.splitext(post.video.name)[1] or '.mp4'
                source_path = os.path.join(tmp_dir, f'video{ext}')
                with post.video.open('rb') as src, open(source_path, 'wb') as dst:
                    shutil.copyfileobj(src, dst)

            if not tmp_dir:
                tmp_dir = tempfile.mkdtemp(prefix=f'pwani_transcribe_{post_id}_')
            resolved_audio_path = os.path.join(tmp_dir, 'audio.wav')

            # Extract 16kHz mono audio
            success = extract_audio_from_video(source_path, resolved_audio_path)
            if not success:
                logger.warning("Failed to extract audio track for post %s", post_id)
                return

        # Transcribe audio file
        transcript = transcribe_audio_file(resolved_audio_path)
        if transcript:
            Post.objects.filter(id=post_id).update(video_transcript=transcript)
            update_post_search_vector(post_id)
            logger.info("Successfully updated video transcript and search vector for post %s (%d chars)", post_id, len(transcript))
        else:
            logger.info("No speech transcribed for post %s", post_id)

    except Post.DoesNotExist:
        logger.warning("Post %s not found for video transcription", post_id)
    except Exception as exc:
        logger.error("Error transcribing video for post %s: %s", post_id, exc, exc_info=True)
        raise self.retry(exc=exc)
    finally:
        if tmp_dir and os.path.isdir(tmp_dir):
            shutil.rmtree(tmp_dir, ignore_errors=True)
        if resolved_audio_path and os.path.exists(resolved_audio_path):
            try:
                os.remove(resolved_audio_path)
            except Exception:
                pass


@shared_task
def generate_post_thumbnail_playwright(post_id):
    """
    Generate thumbnail for posts with gradients using Playwright for exact CSS rendering.
    
    This approach uses a headless browser to render the actual HTML/CSS exactly as it appears
    in the feed, capturing gradients, SVG overlays, and text styling with pixel-perfect accuracy.
    
    Args:
        post_id: ID of the post to generate thumbnail for
    """
    from posts.models import Post
    import threading
    
    try:
        post = Post.objects.get(id=post_id)
        
        # Skip if post already has a thumbnail or has images/video
        if post.thumbnail or post.images.exists() or post.video:
            logger.info(f"Post {post_id} already has media or thumbnail, skipping thumbnail generation")
            return
        
        # Render the thumbnail template with post data
        html_content = render_to_string('posts/partials/post_thumbnail.html', {'post': post})
        
        # Use Playwright to capture screenshot in a separate thread to avoid async context issues
        try:
            from playwright.sync_api import sync_playwright
            
            screenshot_result = [None]
            error_result = [None]
            
            def run_playwright():
                try:
                    with sync_playwright() as p:
                        # Try to use system Chrome first, fallback to bundled Chromium
                        try:
                            browser = p.chromium.launch(
                                channel='chrome',  # Use system Chrome
                                args=['--no-sandbox', '--disable-setuid-sandbox'],
                                headless=True
                            )
                        except:
                            # Fallback to bundled Chromium if system Chrome not found
                            browser = p.chromium.launch(
                                args=['--no-sandbox', '--disable-setuid-sandbox'],
                                headless=True
                            )
                        
                        page = browser.new_page(viewport={'width': 800, 'height': 600})
                        
                        # Set the HTML content
                        page.set_content(html_content, wait_until='networkidle')
                        
                        # Take screenshot
                        screenshot_bytes = page.screenshot(
                            type='png',
                            full_page=False,
                            animations='disabled'
                        )
                        
                        browser.close()
                        screenshot_result[0] = screenshot_bytes
                except Exception as e:
                    error_result[0] = e
            
            # Run Playwright in a separate thread
            thread = threading.Thread(target=run_playwright)
            thread.start()
            thread.join(timeout=30)  # 30 second timeout
            
            if thread.is_alive():
                logger.error(f"Playwright thumbnail generation timed out for post {post_id}")
                generate_post_thumbnail_pil(post_id)
                return
            
            if error_result[0]:
                raise error_result[0]
            
            if not screenshot_result[0]:
                logger.error(f"Playwright thumbnail generation failed for post {post_id}: No screenshot generated")
                generate_post_thumbnail_pil(post_id)
                return
            
            # Save screenshot as thumbnail
            output = BytesIO(screenshot_result[0])
            output.seek(0)
            
            file_name = f"post_{post.id}_thumbnail.png"
            post.thumbnail = InMemoryUploadedFile(
                output, 'ImageField', file_name,
                'image/png', sys.getsizeof(output), None
            )
            post.save(update_fields=['thumbnail'])
            
            logger.info(f"Generated Playwright thumbnail for post {post_id}")
                
        except ImportError:
            logger.warning("Playwright not installed, falling back to PIL-based thumbnail generation")
            generate_post_thumbnail_pil(post_id)
        except Exception as e:
            logger.error(f"Playwright thumbnail generation failed for post {post_id}: {e}, falling back to PIL")
            generate_post_thumbnail_pil(post_id)
        
    except Post.DoesNotExist:
        logger.error(f"Post {post_id} not found for thumbnail generation")
    except Exception as e:
        logger.error(f"Error generating thumbnail for post {post_id}: {e}")


@shared_task
def generate_post_thumbnail_pil(post_id):
    """
    Generate thumbnail for posts with gradients using PIL (fallback method).
    
    This is the legacy PIL-based approach that approximates gradients but doesn't
    capture SVG overlays or exact CSS rendering. Used as fallback when Playwright fails.
    
    Args:
        post_id: ID of the post to generate thumbnail for
    """
    from posts.models import Post
    
    try:
        post = Post.objects.get(id=post_id)
        
        # Skip if post already has a thumbnail or has images/video
        if post.thumbnail or post.images.exists() or post.video:
            logger.info(f"Post {post_id} already has media or thumbnail, skipping thumbnail generation")
            return
        
        # Create thumbnail based on gradient class
        img_width, img_height = 800, 600
        img = Image.new('RGB', (img_width, img_height), color=(255, 255, 255))
        draw = ImageDraw.Draw(img)
        
        # Apply gradient background
        if post.gradient_class != 'none':
            gradient_colors = get_gradient_colors(post.gradient_class, post)
            if gradient_colors:
                draw_gradient(img, gradient_colors[0], gradient_colors[1])
        
        # Add text content
        if post.content:
            try:
                # Try to use a default font
                font_size = 32
                try:
                    # Try to load a system font
                    font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", font_size)
                except:
                    # Fallback to default font
                    font = ImageFont.load_default()
                
                # Wrap text to fit width
                text = post.content[:200]  # Limit text length
                lines = wrap_text(text, font, img_width - 40)
                
                # Draw text
                y_offset = 50
                text_color = get_text_color(post)
                for line in lines[:5]:  # Max 5 lines
                    draw.text((20, y_offset), line, font=font, fill=text_color)
                    y_offset += font_size + 10
            except Exception as e:
                logger.warning(f"Could not render text on thumbnail: {e}")
        
        # Save thumbnail
        output = BytesIO()
        img.save(output, format='WEBP', quality=80, method=6)
        output.seek(0)
        
        file_name = f"post_{post.id}_thumbnail.webp"
        post.thumbnail = InMemoryUploadedFile(
            output, 'ImageField', file_name,
            'image/webp', sys.getsizeof(output), None
        )
        post.save(update_fields=['thumbnail'])
        
        logger.info(f"Generated PIL thumbnail for post {post_id}")
        
    except Post.DoesNotExist:
        logger.error(f"Post {post_id} not found for thumbnail generation")
    except Exception as e:
        logger.error(f"Error generating thumbnail for post {post_id}: {e}")


@shared_task
def generate_post_thumbnail(post_id):
    """
    Generate thumbnail for posts with gradients, text, or other non-media content.
    
    This is the main entry point that uses Playwright for exact CSS rendering
    with PIL as fallback.
    
    Args:
        post_id: ID of the post to generate thumbnail for
    """
    generate_post_thumbnail_playwright(post_id)


@shared_task
def generate_video_poster(post_id):
    """
    Generate video poster image from video file to prevent black screen.
    
    Args:
        post_id: ID of the post with video
    """
    from posts.models import Post
    
    try:
        post = Post.objects.get(id=post_id)

        if _source_upload_dead(post_id):
            logger.info(f"Poster: post {post_id} cancelled/deleted, skipping")
            return
        
        if not post.video or post.video_poster:
            logger.info(f"Post {post_id} has no video or already has poster, skipping")
            return
        
        import subprocess
        import tempfile
        import shutil
        from django.conf import settings

        tmp_video_path = None
        try:
            video_path = post.video.path
        except (NotImplementedError, ValueError, AttributeError):
            # Cloud storage: download to temporary file
            ext = os.path.splitext(post.video.name)[1] or '.mp4'
            tmp_fd, tmp_video_path = tempfile.mkstemp(prefix=f'poster_{post.id}_', suffix=ext)
            os.close(tmp_fd)
            with post.video.open('rb') as src, open(tmp_video_path, 'wb') as dst:
                shutil.copyfileobj(src, dst)
            video_path = tmp_video_path

        # VMS-04E-FINAL — immutable poster identity: the filename carries
        # a hash of the source video identity so a re-upload can never
        # overwrite a poster that grants/caches may still reference.
        import hashlib
        try:
            _video_size = post.video.size
        except Exception:
            _video_size = 0
        _ver_tag = hashlib.sha256(
            f'{post.video.name}|{_video_size}'.encode()
        ).hexdigest()[:8]
        poster_filename = f"post_{post.id}_{_ver_tag}_poster.jpg"
        poster_path = os.path.join(settings.MEDIA_ROOT, 'posts/videos/posters', poster_filename)

        # Ensure directory exists
        os.makedirs(os.path.dirname(poster_path), exist_ok=True)

        # Use ffmpeg to extract first frame as poster
        try:
            cmd = [
                'ffmpeg',
                '-i', video_path,
                '-vframes', '1',
                '-vf', 'scale=800:-1',
                '-y',
                poster_path
            ]
            subprocess.run(cmd, check=True, capture_output=True)

            # Update post with poster. Restricted posts write ONLY to the
            # private bucket — no public copy is created at any point.
            from posts.services.media_storage import (
                post_is_private,
                private_write_storage,
            )
            _poster_storage = private_write_storage(post)
            if (
                _poster_storage is None
                and post_is_private(post)
                and getattr(settings, 'USE_S3', False)
            ):
                # Fail closed: a restricted poster must not land on the
                # public bucket when the private bucket is unconfigured.
                logger.error(
                    '[Poster] PRIVATE_MEDIA_BUCKET not configured; '
                    'skipping poster for restricted post %s', post_id,
                )
                return
            with open(poster_path, 'rb') as f:
                if _poster_storage is not None:
                    post.video_poster.storage = _poster_storage
                post.video_poster.save(poster_filename, f, save=True)

            # VMS-04D — mirror the poster into the private bucket so derived
            # assets never exist ONLY on the public mixed-visibility bucket.
            # Skipped when the save above already landed in the private
            # bucket (restricted posts are private-first).
            private_bucket = getattr(settings, 'PRIVATE_MEDIA_BUCKET', '') or ''
            if _poster_storage is None and private_bucket and getattr(settings, 'USE_S3', False):
                try:
                    import boto3
                    s3_client = boto3.client('s3', **getattr(settings, 'R2_BOTO3_CONFIG', {}))
                    poster_name = (post.video_poster.name or '').replace('\\', '/')
                    if poster_name:
                        from posts.media_grants import private_key_prefix
                        s3_client.upload_file(
                            poster_path, private_bucket,
                            f"{private_key_prefix()}/{poster_name}",
                            ExtraArgs={'ContentType': 'image/jpeg', 'CacheControl': 'private, max-age=31536000'},
                        )
                except Exception as priv_poster_err:
                    logger.error(
                        '[Poster] Private-bucket mirror failed for post %s: %s',
                        post_id, priv_poster_err,
                    )

            logger.info(f"Generated video poster for post {post_id}")

        except subprocess.CalledProcessError as e:
            logger.error(f"FFmpeg error for post {post_id}: {e.stderr.decode() if e.stderr else str(e)}")
        except FileNotFoundError:
            logger.warning("FFmpeg not found, skipping video poster generation")
        finally:
            if tmp_video_path and os.path.exists(tmp_video_path):
                try:
                    os.remove(tmp_video_path)
                except Exception:
                    pass

    except Post.DoesNotExist:
        logger.error(f"Post {post_id} not found for video poster generation")
    except Exception as e:
        logger.error(f"Error generating video poster for post {post_id}: {e}")


def get_gradient_colors(gradient_class, post):
    """Get gradient colors based on gradient class"""
    # Default colors for predefined gradients
    gradient_map = {
        'grad-ocean': ['#1e3c72', '#2a5298'],
        'grad-forest': ['#134e5e', '#71b280'],
        'grad-magma': ['#833ab4', '#fd1d1d'],
        'grad-midnight': ['#0f0c29', '#302b63'],
        'grad-desert': ['#f2994a', '#f2c94c'],
        'grad-stealth': ['#232526', '#414345'],
    }
    
    if gradient_class in gradient_map:
        return gradient_map[gradient_class]
    elif gradient_class == 'bg-username-pattern' and post.custom_gradient_color1 and post.custom_gradient_color2:
        return [post.custom_gradient_color1, post.custom_gradient_color2]
    else:
        return ['#1e3c72', '#2a5298']  # Default ocean


def draw_gradient(img, color1, color2):
    """Draw gradient on image"""
    width, height = img.size
    draw = ImageDraw.Draw(img)
    
    # Parse hex colors
    c1 = tuple(int(color1.lstrip('#')[i:i+2], 16) for i in (0, 2, 4))
    c2 = tuple(int(color2.lstrip('#')[i:i+2], 16) for i in (0, 2, 4))
    
    # Simple vertical gradient
    for y in range(height):
        ratio = y / height
        r = int(c1[0] * (1 - ratio) + c2[0] * ratio)
        g = int(c1[1] * (1 - ratio) + c2[1] * ratio)
        b = int(c1[2] * (1 - ratio) + c2[2] * ratio)
        draw.line([(0, y), (width, y)], fill=(r, g, b))


def wrap_text(text, font, max_width):
    """Wrap text to fit within max_width"""
    words = text.split()
    lines = []
    current_line = []
    
    for word in words:
        test_line = ' '.join(current_line + [word])
        bbox = font.getbbox(test_line)
        width = bbox[2] - bbox[0]
        
        if width <= max_width:
            current_line.append(word)
        else:
            if current_line:
                lines.append(' '.join(current_line))
            current_line = [word]
    
    if current_line:
        lines.append(' '.join(current_line))
    
    return lines


def get_text_color(post):
    """Get text color based on gradient or custom setting"""
    if post.custom_gradient_text_color:
        return tuple(int(post.custom_gradient_text_color.lstrip('#')[i:i+2], 16) for i in (0, 2, 4))
    
    # Default white text for dark gradients
    return (255, 255, 255)


@shared_task
def generate_post_link_preview_task(post_id):
    """Generate link preview for a post asynchronously."""
    from posts.models import Post
    from messaging.services.link_preview_service import LinkPreviewService
    from users.services.feed_service import invalidate_home_feed_context

    try:
        post = Post.objects.get(id=post_id)
        preview = LinkPreviewService.generate_preview_for_post(post)
        if preview and post.author_id:
            invalidate_home_feed_context(post.author_id)
        return bool(preview)
    except Post.DoesNotExist:
        logger.warning(f"Post {post_id} not found for link preview generation")
        return False
    except Exception as e:
        logger.error(f"Error in generate_post_link_preview_task for post {post_id}: {e}")
        return False


@shared_task(bind=True, max_retries=2, default_retry_delay=30)
def process_audio(self, post_id):
    """VPS-02/B4: apply the selected audio segment server-side.

    When ``post.audio_start``/``audio_end`` are set, the stored file is
    re-encoded to that window as AAC/M4A (small, universally playable,
    stays under the 20 MB post audio cap). ``audio_title`` is metadata
    only and needs no processing. Best-effort: any failure keeps the
    originally uploaded file so the post is never left without audio.
    """
    import subprocess
    import tempfile
    import shutil
    from django.core.files.base import ContentFile
    from posts.models import Post

    try:
        post = Post.objects.get(id=post_id)
    except Post.DoesNotExist:
        return "gone"
    if not post.audio:
        return "no-audio"

    start = post.audio_start
    end = post.audio_end
    has_window = start is not None or end is not None
    if not has_window:
        return "noop"

    tmp_dir = None
    try:
        # VMS-04E-FINAL: restricted posts keep audio in the private bucket.
        # Read through the visibility-aware chain (private first, legacy
        # fallback) — the field's own storage only sees the public bucket.
        from posts.services.media_storage import (
            private_write_storage, read_storage_for, save_post_file,
        )
        audio_field = Post._meta.get_field('audio')
        read_storage = read_storage_for(post, audio_field)
        write_storage = private_write_storage(post)

        src_path = None
        try:
            # Only trust the local-path fast path when the field's own
            # storage actually holds the object — restricted posts keep
            # audio in the private bucket, invisible to default storage.
            if post.audio.storage.exists(post.audio.name):
                src_path = post.audio.path
        except (NotImplementedError, ValueError, AttributeError):
            src_path = None
        if src_path is None:
            tmp_dir = tempfile.mkdtemp(prefix='pwani_audio_')
            src_path = os.path.join(tmp_dir, 'source' + (os.path.splitext(post.audio.name)[1] or '.bin'))
            with read_storage.open(post.audio.name, 'rb') as src, open(src_path, 'wb') as dst:
                shutil.copyfileobj(src, dst, length=1024 * 1024)

        out_path = os.path.join(
            tmp_dir or tempfile.mkdtemp(prefix='pwani_audio_out_'),
            f'audio_{post.id}.m4a',
        )
        if tmp_dir is None:
            tmp_dir = os.path.dirname(out_path)

        cmd = ['ffmpeg', '-y', '-v', 'error']
        if start:
            cmd += ['-ss', str(float(start))]
        if end is not None:
            cmd += ['-to', str(float(end))]
        cmd += ['-i', src_path, '-vn', '-c:a', 'aac', '-b:a', '128k', out_path]
        result = subprocess.run(cmd, capture_output=True, timeout=300)
        if result.returncode != 0 or not os.path.exists(out_path) or os.path.getsize(out_path) == 0:
            logger.warning(
                'process_audio: ffmpeg failed for post %s: %s',
                post_id, (result.stderr or b'')[-400:],
            )
            return "ffmpeg-failed"

        with open(out_path, 'rb') as fh:
            # Drop the untrimmed original so storage doesn't keep both.
            # It may live in the private bucket (restricted posts) or the
            # legacy/public location — delete from both, ignoring misses.
            original_name = post.audio.name
            for storage in {id(s): s for s in (
                post.audio.storage, write_storage,
            ) if s is not None}.values():
                try:
                    storage.delete(original_name)
                except Exception:
                    pass
            save_post_file(
                post, 'audio', f'audio_{post.id}.m4a',
                ContentFile(fh.read()), storage=write_storage,
            )
        # The segment is now baked into the file; clear the window so a
        # retry or re-run can never trim the trimmed audio a second time.
        Post.objects.filter(id=post_id).update(audio_start=None, audio_end=None)
        logger.info('process_audio: trimmed audio for post %s (%ss-%ss)', post_id, start, end)
        return "trimmed"
    except subprocess.TimeoutExpired:
        logger.warning('process_audio: timed out for post %s', post_id)
        return "timeout"
    except Exception:
        logger.exception('process_audio failed for post %s', post_id)
        raise self.retry(exc=Exception('audio processing failed'))
    finally:
        if tmp_dir:
            shutil.rmtree(tmp_dir, ignore_errors=True)
