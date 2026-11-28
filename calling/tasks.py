"""Periodic call reconciliation and media-cleanup retries.

Scheduled through the existing Celery beat configuration; no dedicated
workers or brokers are introduced. Every LiveKit call is bounded by
CALLING_LIVEKIT_TIMEOUT_SECONDS and never runs inside a database
transaction.
"""
import logging
from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from . import media, services
from .models import Call

logger = logging.getLogger(__name__)


def _setting(name, default):
    return getattr(settings, name, default)


def run_media_cleanup(call_id):
    """Delete the call's LiveKit room. Returns True when media is confirmed
    cleaned up (or was never configured); False schedules a later retry via
    Call.media_cleanup_pending."""
    call = Call.objects.filter(pk=call_id).first()
    if call is None:
        return True
    if not all((settings.LIVEKIT_URL, settings.LIVEKIT_API_KEY,
                settings.LIVEKIT_API_SECRET)):
        # Nothing to clean when LiveKit was never configured.
        Call.objects.filter(pk=call_id).update(media_cleanup_pending=False)
        return True
    ok = media.delete_room(call.room_name)
    Call.objects.filter(pk=call_id).update(
        media_cleanup_pending=not ok,
        media_cleanup_attempts=F('media_cleanup_attempts') + 1,
    )
    return ok


@shared_task(bind=True, max_retries=0)
def cleanup_call_media(self, call_id):
    """Immediate post-commit cleanup dispatched by services.finish().

    Retries are owned by the periodic reconcile task through the
    media_cleanup_pending flag, so this task never raises.
    """
    try:
        return run_media_cleanup(call_id)
    except Exception:
        logger.exception('Call media cleanup task failed for call %s', call_id)
        Call.objects.filter(pk=call_id).update(media_cleanup_pending=True)
        return False


@shared_task(bind=True, max_retries=0)
def reconcile_calls(self):
    """Beat entry point: expire stale invitations, reap abandoned active
    calls, and retry failed LiveKit room cleanups."""
    # 1. Unanswered invitations past their deadline.
    expired = 0
    for pk in Call.objects.filter(
            status='inviting', expires_at__lte=timezone.now(),
    ).values_list('pk', flat=True):
        with transaction.atomic():
            services.expire(Call.objects.select_for_update().get(pk=pk))
            expired += 1

    # 2. Active calls whose participants stopped signaling. Heartbeat
    #    freshness is checked in Python so the LiveKit presence lookup only
    #    runs for genuine candidates.
    cutoff = timezone.now() - timedelta(seconds=services.abandon_seconds())
    reaped = 0
    candidates = (
        Call.objects.filter(status=Call.Status.ACTIVE)
        .prefetch_related('participants')
        .order_by('created_at')[:500]
    )
    for call in candidates:
        if any(p.last_seen_at and p.last_seen_at >= cutoff
               for p in call.participants.all()):
            continue
        if services.reconcile_active_call(call.pk) == 'ended':
            reaped += 1

    # 3. Bounded retry of failed media cleanups.
    cleaned = 0
    max_attempts = _setting('CALLING_CLEANUP_MAX_ATTEMPTS', 10)
    pending = Call.objects.filter(
        media_cleanup_pending=True,
        media_cleanup_attempts__lt=max_attempts,
    ).order_by('ended_at')[:50]
    for call in pending:
        if run_media_cleanup(call.pk):
            cleaned += 1
    exhausted = Call.objects.filter(
        media_cleanup_pending=True,
        media_cleanup_attempts__gte=max_attempts,
    ).count()
    if exhausted:
        logger.error('%s call(s) exhausted media cleanup retries', exhausted)

    return {'expired': expired, 'reaped': reaped, 'cleaned': cleaned}
