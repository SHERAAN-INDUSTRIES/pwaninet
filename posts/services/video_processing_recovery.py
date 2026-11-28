"""Self-healing recovery for post video processing.

Video posts are transcoded by ``posts.tasks.process_large_video`` on Celery's
``media_queue``. If the worker is down, or a task is lost after being acked,
``Post.video_status`` can remain ``pending``/``transcoding`` forever. This
module lets the Django process notice that unfinished work, bring the Celery
worker back when possible, and requeue stale posts once a worker is available.
"""

import logging
import os
import shlex
import subprocess
import sys
import threading
import time
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.db import connections
from django.db.models import Count, Q
from django.utils import timezone

logger = logging.getLogger('posts.video_processing')

SKIP_PREFIXES = (
    '/static/',
    '/staticfiles/',
    '/media/',
    '/private_media/',
    '/admin/',
)


def watchdog_enabled():
    if not getattr(settings, 'VIDEO_PROCESSING_WATCHDOG_ENABLED', True):
        return False
    if getattr(settings, 'TESTING', False) or 'test' in sys.argv:
        return False
    return True


def _watchdog_lock_path():
    media_root = getattr(settings, 'MEDIA_ROOT', None)
    base = Path(media_root) if media_root else Path(settings.BASE_DIR) / '.cache'
    try:
        base.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return base / '.video_processing_watchdog.lock'


def _acquire_watchdog_lock(interval_seconds):
    path = _watchdog_lock_path()
    for _ in range(2):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            with os.fdopen(fd, 'w') as handle:
                handle.write(str(os.getpid()))
            return path
        except FileExistsError:
            try:
                age = time.time() - path.stat().st_mtime
            except OSError:
                age = interval_seconds + 1
            if age < interval_seconds:
                return None
            try:
                path.unlink()
            except OSError:
                return None
    return None


def _release_watchdog_lock(path):
    # Keep the marker file: its mtime is the last-run timestamp that
    # throttles scans to once per interval across processes.
    try:
        os.utime(path, None)
    except OSError:
        pass


def unfinished_video_posts():
    from posts.models import Post

    return Post.objects.filter(video__isnull=False).exclude(video='').filter(
        video_status__in=(Post.VIDEO_STATUS_PENDING, Post.VIDEO_STATUS_TRANSCODING)
    )


def _unfinished_report():
    from posts.models import Post

    qs = unfinished_video_posts()
    by_status = {
        Post.VIDEO_STATUS_PENDING: 0,
        Post.VIDEO_STATUS_TRANSCODING: 0,
    }
    for row in qs.values('video_status').annotate(n=Count('id')):
        by_status[row['video_status']] = row['n']
    sample_ids = list(qs.order_by('updated_at').values_list('id', flat=True)[:20])
    return {'count': qs.count(), 'by_status': by_status, 'sample_ids': sample_ids}


def _celery_inspect(timeout):
    try:
        from pwaninet.celery import app as celery_app

        return celery_app.control.inspect(timeout=timeout)
    except Exception:
        logger.exception('video watchdog: celery inspect failed')
        return None


def _active_video_post_ids(inspector):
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
                if task.get('name') != 'posts.tasks.process_large_video':
                    continue
                args = task.get('args') or []
                try:
                    ids.add(int(args[0]))
                except (TypeError, ValueError, IndexError):
                    continue
    return ids


def celery_state(timeout=None):
    """Return JSON-safe Celery worker/media_queue state for the watchdog."""
    if timeout is None:
        timeout = float(getattr(settings, 'VIDEO_PROCESSING_CELERY_INSPECT_TIMEOUT', 1.0))
    inspector = _celery_inspect(timeout)
    if inspector is None:
        return {
            'available': False,
            'workers': [],
            'media_workers': [],
            'active_video_post_ids': [],
            'reason': 'inspect_unavailable',
        }

    try:
        ping = inspector.ping() or {}
    except Exception:
        ping = {}
    try:
        queues = inspector.active_queues() or {}
    except Exception:
        queues = {}

    workers = sorted(ping.keys()) if isinstance(ping, dict) else []
    media_workers = []
    if isinstance(queues, dict):
        for hostname, queue_list in queues.items():
            names = {
                queue.get('name')
                for queue in (queue_list or [])
                if isinstance(queue, dict)
            }
            if 'media_queue' in names:
                media_workers.append(hostname)

    available = bool(media_workers) or (bool(workers) and not queues)
    reason = None
    if not available:
        reason = 'no_media_queue_worker' if workers else 'no_workers_responded'
    return {
        'available': available,
        'workers': workers,
        'media_workers': sorted(media_workers),
        'active_video_post_ids': sorted(_active_video_post_ids(inspector)),
        'reason': reason,
    }


def _start_command():
    configured = getattr(settings, 'VIDEO_PROCESSING_START_COMMAND', None)
    if configured:
        if isinstance(configured, str):
            return shlex.split(configured)
        return [str(part) for part in configured]

    if not getattr(settings, 'VIDEO_PROCESSING_SERVICE_AUTOSTART', True):
        return None

    script = Path(settings.BASE_DIR) / 'scripts' / 'dev-services.py'
    if not script.exists():
        return None
    settings_module = os.environ.get('DJANGO_SETTINGS_MODULE', 'pwaninet.settings.local')
    return [
        sys.executable,
        str(script),
        'start',
        '--root',
        str(settings.BASE_DIR),
        '--app',
        'pwaninet',
        '--settings',
        settings_module,
        '--no-beat',
    ]


def _spawn_start_command(command):
    log_dir = Path(settings.BASE_DIR) / '.dev-services'
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / 'video-watchdog.log'
        with open(log_path, 'ab', buffering=0) as log_file:
            subprocess.Popen(
                command,
                cwd=str(settings.BASE_DIR),
                stdout=log_file,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        return {'attempted': True, 'command': command, 'log': str(log_path)}
    except Exception as exc:
        logger.exception('video watchdog: failed to start celery services')
        return {'attempted': False, 'command': command, 'error': str(exc)}


def maybe_start_celery_services(dry_run=False):
    command = _start_command()
    if not command:
        return {'attempted': False, 'reason': 'no_start_command'}
    if dry_run:
        return {'attempted': False, 'dry_run': True, 'command': command}
    return _spawn_start_command(command)


def stale_video_posts(state=None, now=None, limit=None):
    from posts.models import Post

    state = state or celery_state()
    if not state.get('available'):
        return [], state

    now = now or timezone.now()
    pending_cutoff = now - timedelta(
        minutes=int(getattr(settings, 'VIDEO_PROCESSING_PENDING_STALE_MINUTES', 15))
    )
    transcoding_cutoff = now - timedelta(
        minutes=int(getattr(settings, 'VIDEO_PROCESSING_TRANSCODING_STALE_MINUTES', 45))
    )
    qs = unfinished_video_posts().filter(
        Q(video_status=Post.VIDEO_STATUS_PENDING, updated_at__lt=pending_cutoff)
        | Q(
            video_status=Post.VIDEO_STATUS_TRANSCODING,
            updated_at__lt=transcoding_cutoff,
        )
    ).order_by('updated_at')

    active_ids = set(state.get('active_video_post_ids') or [])
    if active_ids:
        qs = qs.exclude(id__in=active_ids)
    if limit is None:
        limit = int(getattr(settings, 'VIDEO_PROCESSING_REQUEUE_LIMIT', 5))
    return list(qs.only('id', 'video_status', 'updated_at')[:limit]), state


def requeue_stale_video_posts(dry_run=False, state=None, limit=None):
    posts, state = stale_video_posts(state=state, limit=limit)
    if not state.get('available'):
        return {
            'attempted': 0,
            'ids': [],
            'reason': 'media_queue_unavailable',
            'state': state,
        }

    ids = [post.id for post in posts]
    if dry_run:
        return {'attempted': 0, 'would_requeue': ids, 'reason': None, 'state': state}

    from posts.tasks import process_large_video

    dispatched = []
    errors = 0
    for post in posts:
        try:
            process_large_video.delay(post.id)
            dispatched.append(post.id)
        except Exception:
            errors += 1
            logger.exception('video watchdog: failed to requeue post %s', post.id)
    return {
        'attempted': len(dispatched),
        'ids': dispatched,
        'errors': errors,
        'reason': None,
        'state': state,
    }


def recover_video_processing(dry_run=False, start_services=True, requeue=True):
    """Scan for unfinished video work and recover worker/requeue state."""
    report = {
        'unfinished': _unfinished_report(),
        'media_queue': None,
        'action': 'none',
        'start': None,
        'requeue': None,
    }
    if report['unfinished']['count'] == 0:
        return report

    state = celery_state()
    report['media_queue'] = state
    if not state.get('available'):
        report['action'] = 'worker_unavailable'
        if start_services:
            report['start'] = maybe_start_celery_services(dry_run=dry_run)
            report['action'] = (
                'services_start_attempted'
                if report['start'].get('attempted')
                else 'services_start_unavailable'
            )
        return report

    if requeue:
        report['requeue'] = requeue_stale_video_posts(dry_run=dry_run, state=state)
        if dry_run:
            report['action'] = 'dry_run'
        elif report['requeue'].get('attempted'):
            report['action'] = 'requeued'
        else:
            report['action'] = 'worker_available_no_stale_posts'
    else:
        report['action'] = 'worker_available'
    return report


def maybe_recover_video_processing():
    """Throttled entry point for Django request paths."""
    if not watchdog_enabled():
        return
    interval = int(getattr(settings, 'VIDEO_PROCESSING_WATCHDOG_INTERVAL_SECONDS', 60))
    lock_path = _acquire_watchdog_lock(interval)
    if lock_path is None:
        return

    def _run():
        try:
            recover_video_processing()
        except Exception:
            logger.exception('video watchdog: recovery scan failed')
        finally:
            try:
                connections.close_all()
            except Exception:
                pass
            _release_watchdog_lock(lock_path)

    threading.Thread(
        target=_run,
        name='video-processing-watchdog',
        daemon=True,
    ).start()
