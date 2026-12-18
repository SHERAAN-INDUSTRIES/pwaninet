"""Transactional outbox → Redis Streams publisher (contract §5.4).

Delivery semantics (per validation/05):
- ``MAXLEN ~100000`` approximate trimming per stream.
- Consumer groups are Spark-side (``vvl-spark-content``, ``vvl-spark-control``);
  VVL only publishes.
- Events are self-contained JSON envelopes; ``event_id`` is the
  idempotency key Spark dedupes on.
- Ordering: per-aggregate by outbox row id (monotonic insert order).
"""

import json
import logging

from django.conf import settings

from .events import STREAM_CONTENT, STREAM_CONTROL, DLQ_STREAM
from .models import VvlOutboxEvent

logger = logging.getLogger(__name__)

MAXLEN = int(getattr(settings, 'VVL_STREAM_MAXLEN', 100_000))
BATCH_SIZE = int(getattr(settings, 'VVL_OUTBOX_BATCH_SIZE', 200))
MAX_ATTEMPTS = int(getattr(settings, 'VVL_OUTBOX_MAX_ATTEMPTS', 10))
# Control lane gets priority but a bounded share of each batch, so a flood
# (or poison-retry loop) of control rows cannot starve the content lane,
# and vice versa (F-04 / ADR-014 / D-EVT-1).
CONTROL_SHARE = float(getattr(settings, 'VVL_OUTBOX_CONTROL_SHARE', 0.75))

_STREAM_FOR_LANE = {
    VvlOutboxEvent.Lane.CONTENT: STREAM_CONTENT,
    VvlOutboxEvent.Lane.CONTROL: STREAM_CONTROL,
}


def _redis():
    from pwaninet.redis_client import get_redis_client
    return get_redis_client()


def _envelope_for_row(row: VvlOutboxEvent) -> dict:
    """Rebuild the wire envelope from the stored row (payload + envelope
    fields were persisted at emit time)."""
    return {
        'event_id': row.event_id,
        'event_type': row.event_type,
        'schema_version': row.schema_version,
        'occurred_at': row.occurred_at.isoformat().replace('+00:00', 'Z'),
        'aggregate': {
            'document_id': row.aggregate_document_id,
            'document_version_id': row.aggregate_version_id,
        },
        'payload': row.payload,
    }


def drain_outbox(limit: int = BATCH_SIZE) -> dict:
    """Publish pending outbox rows to their lane streams.

    Returns {'published': n, 'failed': n, 'dlq': n}.
    """
    from django.utils import timezone

    client = _redis()
    published = failed = dlq = 0

    pending = VvlOutboxEvent.objects.filter(
        status=VvlOutboxEvent.Status.PENDING)

    # Fetch each lane separately: a single ordered window sorted by lane
    # let a deep content backlog crowd control rows out of the fetch
    # entirely (F-04). Control rows are processed first; when content is
    # also pending the control share is capped so neither lane can starve
    # the other indefinitely.
    control_rows = list(
        pending.filter(lane=VvlOutboxEvent.Lane.CONTROL)
        .order_by('id')[:limit])
    content_rows = list(
        pending.filter(lane=VvlOutboxEvent.Lane.CONTENT)
        .order_by('id')[:limit])

    if content_rows:
        control_cap = max(1, int(limit * CONTROL_SHARE))
        control_take = control_rows[:control_cap]
        rows = control_take + content_rows[:limit - len(control_take)]
    else:
        rows = control_rows[:limit]

    for row in rows:
        stream = _STREAM_FOR_LANE[row.lane]
        envelope = _envelope_for_row(row)
        try:
            client.xadd(
                stream,
                {'event': json.dumps(envelope, separators=(',', ':'))},
                maxlen=MAXLEN, approximate=True)
            row.status = VvlOutboxEvent.Status.PUBLISHED
            row.published_at = timezone.now()
            row.save(update_fields=['status', 'published_at'])
            published += 1
        except Exception as exc:  # noqa: BLE001 — record and continue batch
            row.attempts += 1
            row.last_error = str(exc)[:2000]
            if row.attempts >= MAX_ATTEMPTS:
                row.status = VvlOutboxEvent.Status.FAILED
                try:
                    client.xadd(
                        DLQ_STREAM,
                        {'event': json.dumps(envelope, separators=(',', ':')),
                         'error': str(exc)[:500],
                         'attempts': str(row.attempts)},
                        maxlen=MAXLEN, approximate=True)
                    dlq += 1
                except Exception:  # noqa: BLE001
                    logger.exception('vvl outbox DLQ publish failed event_id=%s',
                                     row.event_id)
            row.save(update_fields=['attempts', 'last_error', 'status'])
            failed += 1
            logger.warning('vvl outbox publish failed event_id=%s: %s',
                           row.event_id, exc)

    return {'published': published, 'failed': failed, 'dlq': dlq}
