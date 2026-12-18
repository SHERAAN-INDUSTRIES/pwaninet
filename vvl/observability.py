"""VVL observability helpers — Phase-1 skeleton.

Structured counters/gauges consumable by logs or a future metrics
pipeline. No new infrastructure: everything derives from Postgres +
Redis Streams state already maintained by the outbox.
"""

import logging

from django.db.models import Count

from .models import VvlDocumentVersion, VvlOutboxEvent, VvlSparkIngestionState

logger = logging.getLogger('vvl.observability')


def outbox_depth() -> dict:
    """Pending outbox rows per lane + oldest pending age (seconds)."""
    from django.utils import timezone
    qs = (VvlOutboxEvent.objects
          .filter(status=VvlOutboxEvent.Status.PENDING)
          .values('lane')
          .annotate(n=Count('id')))
    depth = {row['lane']: row['n'] for row in qs}
    oldest = (VvlOutboxEvent.objects
              .filter(status=VvlOutboxEvent.Status.PENDING)
              .order_by('created_at').first())
    age = None
    if oldest is not None:
        age = (timezone.now() - oldest.created_at).total_seconds()
    return {'pending_by_lane': depth, 'oldest_pending_age_seconds': age}


def ingestion_status() -> dict:
    """Ack-state distribution across announced versions."""
    rows = (VvlSparkIngestionState.objects
            .values('ack_status').annotate(n=Count('id')))
    return {r['ack_status']: r['n'] for r in rows}


def processing_backlog() -> dict:
    rows = (VvlDocumentVersion.objects
            .filter(status__in=[VvlDocumentVersion.Status.PENDING,
                                VvlDocumentVersion.Status.PROCESSING])
            .values('status').annotate(n=Count('id')))
    return {r['status']: r['n'] for r in rows}


def emit_snapshot():
    """Log a periodic snapshot — wire to a beat task in Phase-2."""
    snapshot = {
        'outbox': outbox_depth(),
        'ingestion': ingestion_status(),
        'processing': processing_backlog(),
    }
    logger.info('vvl metrics snapshot %s', snapshot)
    return snapshot
