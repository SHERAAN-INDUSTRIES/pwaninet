"""VVL ↔ Spark ingestion reconciliation (contract §5.4 / validation/05 §5).

Beat job (~10 min) that compares durable DB state against what Spark has
acknowledged and re-announces drift. This is the recovery path for events
lost between outbox ``PUBLISHED`` marking and stream trimming, Redis
outages, and worker failures — the outbox row alone cannot prove delivery
once ``MAXLEN`` trimming may have evicted the stream entry.

Design rules:
- Durable state is the source of truth: ``VvlDocumentVersion`` (READY +
  ``spark_eligible``) vs ``VvlSparkIngestionState`` (announced/acked).
- Re-announcement emits a NEW ``document.version.ready`` outbox event.
  Downstream idempotency is preserved: Spark dedupes on ``event_id`` and
  on ``(document_version_id, canonical_document_hash)`` — re-announcing
  the same hash is safe, announcing a changed hash is exactly the
  ``reprocessed`` semantics Spark expects.
- Bounded work per run (``limit``) so the job stays inside the Celery
  time limit; oldest drift is handled first.
"""

import logging

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from . import events
from .models import (VvlDocument, VvlDocumentVersion, VvlSparkIngestionState)

logger = logging.getLogger(__name__)

DEFAULT_UNACKED_SECONDS = 3600
DEFAULT_LIMIT = 500


def _unacked_threshold() -> int:
    return int(getattr(settings, 'VVL_RECONCILE_UNACKED_SECONDS',
                       DEFAULT_UNACKED_SECONDS))


def reconcile_ingestion(*, limit: int = DEFAULT_LIMIT) -> dict:
    """Re-announce ingestion drift. Returns a stats dict.

    For every indexing-eligible version (``access.indexing_eligible``:
    READY + ``spark_eligible`` + not deleted + not quarantined/removed +
    public⇒approved — WP-F2.3) of a non-deleted document:

    - no ``ANNOUNCED`` ingestion state → the announce step was lost
      (crash between commit and drain is covered by the outbox, but a
      missing state row means the announce never committed) → create the
      state and emit ``document.version.ready``.
    - state ``ANNOUNCED`` older than the unacked threshold → Spark never
      acked (event trimmed/lost/failed) → re-emit ``ready`` and refresh
      ``announced_at`` so the next run waits a full threshold again.
    - ``announced_hash`` differs from the version's current
      ``canonical_document_hash`` → canonical content changed after
      announce → re-emit so Spark rebuilds under the new hash.
    """
    stats = {'scanned': 0, 'announced': 0, 'reannounced': 0,
             'hash_reannounced': 0}
    cutoff = timezone.now().timestamp() - _unacked_threshold()

    versions = list(
        VvlDocumentVersion.objects
        .filter(status=VvlDocumentVersion.Status.READY,
                spark_eligible=True)
        .exclude(document__status=VvlDocument.LifecycleStatus.DELETED)
        # WP-F2.3: mirror access.indexing_eligible in the queryset so
        # ineligible versions are never announced (a public document
        # must be approved; quarantined/removed never index).
        .exclude(document__moderation_state__in=(
            VvlDocument.ModerationState.QUARANTINED,
            VvlDocument.ModerationState.REMOVED))
        .exclude(Q(document__visibility='public')
                 & ~Q(document__moderation_state=(
                     VvlDocument.ModerationState.APPROVED)))
        .select_related('document')
        .order_by('pk')[:limit])

    for version in versions:
        stats['scanned'] += 1
        with transaction.atomic():
            state = (VvlSparkIngestionState.objects
                     .select_for_update()
                     .filter(version=version, index_version_id='')
                     .first())
            now = timezone.now()
            hash_drift = (state is not None
                          and state.announced_hash
                          and version.canonical_document_hash
                          and state.announced_hash
                          != version.canonical_document_hash)
            stale = (state is not None
                     and state.ack_status
                     == VvlSparkIngestionState.AckStatus.ANNOUNCED
                     and state.announced_at is not None
                     and state.announced_at.timestamp() < cutoff)

            if state is None:
                VvlSparkIngestionState.objects.create(
                    version=version, index_version_id='',
                    ack_status=VvlSparkIngestionState.AckStatus.ANNOUNCED,
                    announced_hash=version.canonical_document_hash,
                    announced_at=now)
                events.emit('document.version.ready', version,
                            events.ready_payload(version))
                stats['announced'] += 1
            elif hash_drift:
                state.ack_status = VvlSparkIngestionState.AckStatus.ANNOUNCED
                state.acked_at = None
                state.announced_hash = version.canonical_document_hash
                state.announced_at = now
                state.save(update_fields=['ack_status', 'acked_at',
                                          'announced_hash', 'announced_at',
                                          'updated_at'])
                events.emit('document.version.ready', version,
                            events.ready_payload(version))
                stats['hash_reannounced'] += 1
            elif stale:
                state.announced_at = now
                state.save(update_fields=['announced_at', 'updated_at'])
                events.emit('document.version.ready', version,
                            events.ready_payload(version))
                stats['reannounced'] += 1

    if any(stats[k] for k in ('announced', 'reannounced',
                              'hash_reannounced')):
        logger.info('vvl ingestion reconcile %s', stats)
    return stats
