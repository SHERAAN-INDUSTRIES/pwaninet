from celery import shared_task
import os
import shutil
import tempfile
import subprocess
import logging

logger = logging.getLogger(__name__)


@shared_task(bind=True, time_limit=120, soft_time_limit=90, max_retries=1)
def generate_attachment_thumbnail_task(self, attachment_id):
    """VCHAT-05B: generate the lightweight thumbnail/poster for one attachment.

    Idempotent — skips when a thumbnail already exists. Images use Pillow;
    videos use a single ffmpeg frame plus ffprobe metadata backfill.
    """
    from messaging.models import MessageAttachment
    from messaging.services.thumbnails import (
        generate_image_thumbnail, generate_video_thumbnail,
    )
    try:
        attachment = MessageAttachment.objects.get(id=attachment_id)
    except MessageAttachment.DoesNotExist:
        logger.warning('[THUMB_TASK] MessageAttachment %s not found', attachment_id)
        return
    if attachment.thumbnail:
        return
    if attachment.file_type == 'image':
        generate_image_thumbnail(attachment)
    elif attachment.file_type == 'video':
        generate_video_thumbnail(attachment)


def _resolve_ffmpeg():
    return shutil.which('ffmpeg') or '/usr/bin/ffmpeg'


def _probe_duration(path):
    ffprobe = shutil.which('ffprobe')
    if not ffprobe:
        return None
    try:
        res = subprocess.run(
            [ffprobe, '-v', 'error', '-show_entries', 'format=duration',
             '-of', 'default=noprint_wrappers=1:nokey=1', path],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
        if res.returncode == 0:
            return float(res.stdout.decode().strip())
    except Exception:
        pass
    return None


def _probe_streams(path):
    """ffprobe stream summary used to skip unnecessary transcoding.

    Returns {'video': codec|None, 'audio': codec|None} or None when the
    probe fails — callers treat None as "unknown, transcode to be safe".
    """
    ffprobe = shutil.which('ffprobe')
    if not ffprobe:
        return None
    try:
        res = subprocess.run(
            [ffprobe, '-v', 'error', '-show_entries',
             'stream=codec_type,codec_name', '-of', 'json', path],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
        if res.returncode != 0:
            return None
        import json
        data = json.loads(res.stdout.decode('utf-8', errors='ignore') or '{}')
        video = audio = None
        for s in data.get('streams') or []:
            if s.get('codec_type') == 'video' and video is None:
                video = s.get('codec_name')
            elif s.get('codec_type') == 'audio' and audio is None:
                audio = s.get('codec_name')
        return {'video': video, 'audio': audio}
    except Exception:
        return None


# Codecs browsers play natively inside an MP4 container. Anything else —
# vp9/av1 video, opus/vorbis audio, or a missing video stream — still goes
# through the libx264/AAC transcode path.
_BROWSER_SAFE_VIDEO = {'h264'}
_BROWSER_SAFE_AUDIO = {'aac', 'mp3', None}


def _needs_transcode(streams, trim_start, trim_end, is_muted, rotation,
                     is_trimmed):
    """True when the source cannot be delivered with a stream copy."""
    if streams is None:
        return True
    if is_trimmed or is_muted or rotation:
        return True
    start = max(0.0, float(trim_start)) if trim_start else 0.0
    end = float(trim_end) if trim_end else 0.0
    if start > 0.05 or end > start:
        return True
    if streams['video'] not in _BROWSER_SAFE_VIDEO:
        return True
    return streams['audio'] not in _BROWSER_SAFE_AUDIO


def _broadcast_video_event(conversation_id, event_type, message_id,
                           attachment_id, **extra):
    """Best-effort realtime push so open clients update without refresh."""
    try:
        from channels.layers import get_channel_layer
        from asgiref.sync import async_to_sync
        layer = get_channel_layer()
        if layer and conversation_id:
            async_to_sync(layer.group_send)(f"chat_{conversation_id}", {
                'type': event_type,
                'message_id': message_id,
                'attachment_id': attachment_id,
                **extra,
            })
    except Exception as e:
        logger.warning(f"[VIDEO_TASK] {event_type} broadcast failed: {e}")


def _video_processing_params(trim_start, trim_end, is_muted, rotation,
                             is_trimmed):
    return {
        'trim_start': float(trim_start or 0.0),
        'trim_end': float(trim_end or 0.0),
        'is_muted': bool(is_muted),
        'rotation': int(rotation or 0),
        'is_trimmed': bool(is_trimmed),
    }


def _copy_to_storage(src_path, attachment, out_name):
    """Stream a processed temp file into storage without buffering it."""
    from django.core.files import File
    from django.core.files.storage import default_storage
    with open(src_path, 'rb') as f:
        attachment.file.save(out_name, File(f), save=False)


@shared_task(bind=True, time_limit=600, soft_time_limit=540, max_retries=2,
             autoretry_for=(Exception,), retry_backoff=30)
def process_video_attachment_task(self, attachment_id, trim_start=0.0, trim_end=None,
                                  is_muted=False, rotation=0, is_trimmed=False):
    from messaging.models import MessageAttachment
    try:
        attachment = MessageAttachment.objects.select_related('message').get(id=attachment_id)
    except MessageAttachment.DoesNotExist:
        logger.error(f"[VIDEO_TASK] MessageAttachment {attachment_id} not found.")
        return

    # Idempotent: a duplicate/redundant delivery must never re-process or
    # overwrite an already-ready attachment.
    if attachment.processing_status == 'ready' and attachment.file:
        logger.info(f"[VIDEO_TASK] Attachment {attachment_id} already ready; skipping.")
        return

    if not attachment.file:
        attachment.processing_status = 'failed'
        attachment.processing_error = 'NO_FILE'
        attachment.save(update_fields=['processing_status', 'processing_error'])
        return

    attachment.processing_status = 'processing'
    attachment.celery_task_id = getattr(self.request, 'id', None)
    attachment.processing_params = _video_processing_params(
        trim_start, trim_end, is_muted, rotation, is_trimmed)
    attachment.save(update_fields=['processing_status', 'celery_task_id',
                                   'processing_params'])

    msg = getattr(attachment, 'message', None)
    _broadcast_video_event(
        getattr(msg, 'conversation_id', None), 'video_processing_event',
        getattr(msg, 'id', None), attachment.id)

    in_temp_path = out_temp_path = None
    try:
        ext = os.path.splitext(attachment.file.name)[1].lower() or '.mp4'
        with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as in_temp:
            in_temp_path = in_temp.name
            for chunk in attachment.file.chunks():
                in_temp.write(chunk)

        with tempfile.NamedTemporaryFile(suffix='.mp4', delete=False) as out_temp:
            out_temp_path = out_temp.name

        ffmpeg = _resolve_ffmpeg()
        streams = _probe_streams(in_temp_path)
        remux_only = not _needs_transcode(
            streams, trim_start, trim_end, is_muted, rotation, is_trimmed)

        if remux_only:
            # VCHAT-06 WP11 — already browser-compatible media is never
            # re-encoded: stream-copy into a faststart MP4 container. This
            # preserves quality and turns minutes of libx264 work into a
            # container rewrite measured in seconds.
            cmd = [ffmpeg, '-y', '-i', in_temp_path,
                   '-map', '0:v:0?', '-map', '0:a?', '-c', 'copy',
                   '-movflags', '+faststart', out_temp_path]
        else:
            cmd = [ffmpeg, '-y', '-i', in_temp_path, '-map', '0:v:0?', '-map', '0:a?']

            start_val = max(0.0, float(trim_start)) if trim_start else 0.0
            if start_val > 0.05:
                cmd.extend(['-ss', f'{start_val:.3f}'])

            end_val = float(trim_end) if trim_end else 0.0
            duration = (end_val - start_val) if end_val > start_val else None
            if duration:
                cmd.extend(['-t', f'{duration:.3f}'])

            vf_filters = []
            if rotation:
                rot = int(rotation) % 360
                if rot == 90:
                    vf_filters.append('transpose=1')
                elif rot == 180:
                    vf_filters.append('transpose=2,transpose=2')
                elif rot == 270:
                    vf_filters.append('transpose=2')
            if vf_filters:
                cmd.extend(['-vf', ','.join(vf_filters)])

            cmd.extend(['-c:v', 'libx264', '-preset', 'veryfast', '-crf', '23'])
            if is_muted:
                cmd.append('-an')
            else:
                cmd.extend(['-c:a', 'aac', '-b:a', '128k'])
            cmd.extend(['-movflags', '+faststart', out_temp_path])

        logger.info(f"[VIDEO_TASK] Running FFmpeg ({'remux' if remux_only else 'transcode'}): {' '.join(cmd)}")
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=480)

        if res.returncode != 0:
            err = res.stderr.decode('utf-8', errors='ignore')[-800:]
            logger.error(f"[VIDEO_TASK] FFmpeg failed ({res.returncode}): {err}")
            attachment.processing_status = 'failed'
            attachment.processing_error = f'FFMPEG_{res.returncode}'
            attachment.save(update_fields=['processing_status', 'processing_error'])
            _broadcast_video_event(
                getattr(msg, 'conversation_id', None),
                'video_processing_failed_event',
                getattr(msg, 'id', None), attachment.id)
            return

        probed = _probe_duration(out_temp_path)
        processed_size = os.path.getsize(out_temp_path)

        old_name = attachment.file.name
        out_name = os.path.splitext(os.path.basename(old_name))[0] + '.mp4'
        _copy_to_storage(out_temp_path, attachment, out_name)
        attachment.size = processed_size
        start_val = max(0.0, float(trim_start)) if trim_start else 0.0
        end_val = float(trim_end) if trim_end else 0.0
        trimmed_duration = (end_val - start_val) if end_val > start_val else None
        attachment.duration = trimmed_duration or probed or attachment.duration
        attachment.processing_status = 'ready'
        attachment.processing_error = None
        attachment.save(update_fields=['file', 'size', 'duration', 'processing_status',
                                        'processing_error'])
        # Keep legacy single-attachment URL in sync
        if msg and msg.attachment and msg.attachments.count() <= 1:
            msg.attachment = attachment.file.name
            msg.save(update_fields=['attachment'])
        # Best-effort cleanup of orphaned original on renamed key
        try:
            from django.core.files.storage import default_storage
            if old_name and old_name != attachment.file.name and default_storage.exists(old_name):
                default_storage.delete(old_name)
        except Exception:
            pass

        # Push realtime update so sender/receiver swap stale URL
        _broadcast_video_event(
            getattr(msg, 'conversation_id', None), 'video_ready_event',
            getattr(msg, 'id', None), attachment.id,
            file_url=attachment.file.url, duration=attachment.duration)

    except FileNotFoundError as e:
        logger.error(
            "[VIDEO_TASK] Source file missing for attachment %s: %s",
            attachment_id,
            e,
        )
        try:
            attachment.processing_status = 'failed'
            attachment.processing_error = 'SOURCE_FILE_MISSING'
            attachment.save(update_fields=['processing_status', 'processing_error'])
        except Exception:
            logger.exception(
                "[VIDEO_TASK] Could not persist missing-source status for %s",
                attachment_id,
            )
        _broadcast_video_event(
            getattr(msg, 'conversation_id', None),
            'video_processing_failed_event',
            getattr(msg, 'id', None), attachment.id)
        return
    except Exception as e:
        logger.error(f"[VIDEO_TASK] Exception during video processing: {e}", exc_info=True)
        try:
            attachment.processing_status = 'failed'
            attachment.processing_error = str(e)[:500]
            attachment.save(update_fields=['processing_status', 'processing_error'])
        except Exception:
            pass
        _broadcast_video_event(
            getattr(msg, 'conversation_id', None),
            'video_processing_failed_event',
            getattr(msg, 'id', None), attachment.id)
        raise
    finally:
        for p in (in_temp_path, out_temp_path):
            if p and os.path.exists(p):
                try:
                    os.remove(p)
                except Exception:
                    pass


@shared_task(bind=True, time_limit=120, soft_time_limit=90, max_retries=0)
def reconcile_presence_offline(self):
    """VCHAT-05B: emit offline transitions for expired presence heartbeats.

    Runs on Celery beat (~60s). Covers unclean disconnects (crash, sleep,
    network drop) where no consumer disconnect handler ever ran. Deduped via
    the ``presence:offline_notified`` marker cleared on the next heartbeat.
    """
    from asgiref.sync import async_to_sync
    from django.contrib.auth import get_user_model
    from messaging.presence import PresenceService
    from messaging.presence_events import emit_offline_transition

    User = get_user_model()
    emitted = 0
    try:
        candidate_ids = list(PresenceService.iter_heartbeat_user_ids())
    except Exception as e:
        logger.error('[PRESENCE] reconciler scan failed: %s', e)
        return 0

    for uid in candidate_ids:
        try:
            if PresenceService.is_user_online(uid):
                continue
            if PresenceService.is_offline_notified(uid):
                continue
            PresenceService.mark_offline_notified(uid)
            # persist_last_seen_to_db is async (database_sync_to_async) —
            # calling it bare returns an unawaited coroutine.
            async_to_sync(PresenceService.persist_last_seen_to_db)(uid)
            PresenceService.cleanup_stale_presence(uid)
            user = User.objects.filter(id=uid).only('id', 'username').first()
            last_seen = PresenceService.get_last_seen(uid)
            async_to_sync(emit_offline_transition)(
                uid, getattr(user, 'username', '') or '', last_seen
            )
            emitted += 1
        except Exception as e:
            logger.warning('[PRESENCE] reconciler failed for user %s: %s', uid, e)
    if emitted:
        logger.info('[PRESENCE] reconciler emitted %s offline transitions', emitted)
    return emitted


def _active_video_attachment_ids(inspector):
    """Attachment ids with a live process_video_attachment_task delivery."""
    ids = set()
    for method_name in ('active', 'reserved'):
        try:
            tasks = getattr(inspector, method_name)() or {}
        except Exception:
            continue
        if not isinstance(tasks, dict):
            continue
        for task_list in tasks.values():
            for task in task_list or []:
                if not isinstance(task, dict):
                    continue
                if task.get('name') != 'messaging.tasks.process_video_attachment_task':
                    continue
                kwargs = task.get('kwargs') or {}
                args = task.get('args') or []
                raw = kwargs.get('attachment_id')
                if raw is None and args:
                    raw = args[0]
                try:
                    ids.add(int(raw))
                except (TypeError, ValueError):
                    continue
    return ids


@shared_task(bind=True, time_limit=120, soft_time_limit=90, max_retries=0)
def reconcile_video_attachments(self):
    """VCHAT-06 WP13 — recover stranded chat-video processing jobs.

    A video attachment stays 'pending' when the Celery task was never
    delivered (worker down, publish failure) and stays 'processing' when a
    worker died mid-task. Beat runs this every few minutes; each run is
    bounded and idempotent:

    - skips attachments whose task is active/reserved on a live worker;
    - skips 'ready' rows (the task itself also early-returns);
    - marks rows whose source file no longer exists as failed instead of
      requeueing forever;
    - requeues with the persisted ``processing_params`` so trim/mute/
      rotation intent survives; falls back to defaults for legacy rows.
    """
    from datetime import timedelta
    from django.db.models import Q
    from django.utils import timezone
    from messaging.models import MessageAttachment

    now = timezone.now()
    pending_cutoff = now - timedelta(
        minutes=int(os.environ.get('VIDEO_RECONCILE_PENDING_MINUTES', '15')))
    # The task hard limit is 10 minutes; beyond that 'processing' is dead.
    processing_cutoff = now - timedelta(
        minutes=int(os.environ.get('VIDEO_RECONCILE_PROCESSING_MINUTES', '20')))
    limit = int(os.environ.get('VIDEO_RECONCILE_BATCH', '20'))

    qs = (MessageAttachment.objects
          .filter(file_type='video')
          .filter(
              Q(processing_status='pending', created_at__lt=pending_cutoff)
              | Q(processing_status='processing', created_at__lt=processing_cutoff))
          .select_related('message')
          .order_by('created_at')[:limit])
    candidates = list(qs)
    if not candidates:
        return {'requeued': 0, 'failed': 0}

    # Do not double-enqueue work a live worker is already executing.
    active_ids = set()
    try:
        from pwaninet.celery import app as celery_app
        inspector = celery_app.control.inspect(timeout=2)
        if inspector is not None:
            active_ids = _active_video_attachment_ids(inspector)
    except Exception:
        logger.warning('[VIDEO_RECONCILE] celery inspect failed; using DB state only')

    from django.core.files.storage import default_storage
    requeued = failed = skipped = 0
    for att in candidates:
        if att.id in active_ids:
            skipped += 1
            continue
        try:
            if not att.file or not default_storage.exists(att.file.name):
                att.processing_status = 'failed'
                att.processing_error = 'SOURCE_FILE_MISSING'
                att.save(update_fields=['processing_status', 'processing_error'])
                _broadcast_video_event(
                    getattr(getattr(att, 'message', None), 'conversation_id', None),
                    'video_processing_failed_event',
                    getattr(getattr(att, 'message', None), 'id', None), att.id)
                failed += 1
                continue
            params = att.processing_params or {}
            res = process_video_attachment_task.apply_async(
                kwargs=dict(
                    attachment_id=att.id,
                    trim_start=params.get('trim_start', 0.0),
                    trim_end=params.get('trim_end', None),
                    is_muted=params.get('is_muted', False),
                    rotation=params.get('rotation', 0),
                    is_trimmed=params.get('is_trimmed', False),
                ),
                queue='media_queue',
            )
            att.celery_task_id = getattr(res, 'id', None)
            att.processing_status = 'pending'
            att.save(update_fields=['celery_task_id', 'processing_status'])
            requeued += 1
        except Exception:
            logger.exception('[VIDEO_RECONCILE] failed to requeue attachment %s', att.id)
    logger.info('[VIDEO_RECONCILE] requeued=%s failed=%s skipped=%s',
                requeued, failed, skipped)
    return {'requeued': requeued, 'failed': failed, 'skipped': skipped}
