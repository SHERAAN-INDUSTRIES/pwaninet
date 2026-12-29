"""VVL event envelopes + transactional outbox (vvl-events/1.0).

Events are written to ``VvlOutboxEvent`` inside the same DB transaction as
the domain change, then drained to Redis Streams by ``outbox.drain_outbox``.
Two lanes per D-EVT-1 / ADR-014:

- ``vvl:events:content`` — ready / reprocessed / metadata_changed / failed
- ``vvl:events:control`` — access_changed / unpublished / deleted / restored

This module is VVL-internal transport — NOT a SARA contract.
"""

from django.utils import timezone

from .ids import mint_event_id, mint_document_id, mint_version_id
from .models import VvlOutboxEvent, VvlDocumentVersion

STREAM_CONTENT = 'vvl:events:content'
STREAM_CONTROL = 'vvl:events:control'
DLQ_STREAM = 'vvl:events:dlq'
SCHEMA_VERSION = 'vvl-events/1.0'

# event_type -> lane (contract §5.4 / §7)
EVENT_LANES = {
    'document.version.ready': 'content',
    'document.version.reprocessed': 'content',
    'document.version.metadata_changed': 'content',
    'document.version.failed': 'content',
    'document.version.access_changed': 'control',
    'document.version.unpublished': 'control',
    'document.version.deleted': 'control',
    'document.restored': 'control',
}

CONTENT_EVENTS = frozenset(
    e for e, lane in EVENT_LANES.items() if lane == 'content')
CONTROL_EVENTS = frozenset(
    e for e, lane in EVENT_LANES.items() if lane == 'control')


def lane_for(event_type: str) -> str:
    try:
        return EVENT_LANES[event_type]
    except KeyError:
        raise ValueError(f'unknown VVL event type: {event_type}')


def build_envelope(event_type: str, version: VvlDocumentVersion,
                   payload: dict) -> dict:
    """Assemble a schema-conformant vvl-events/1.0 envelope."""
    return {
        'event_id': mint_event_id(),
        'event_type': event_type,
        'schema_version': SCHEMA_VERSION,
        'occurred_at': timezone.now().isoformat().replace('+00:00', 'Z'),
        'aggregate': {
            'document_id': mint_document_id(version.document_id),
            'document_version_id': mint_version_id(version.pk),
        },
        'payload': payload,
    }


def emit(event_type: str, version: VvlDocumentVersion, payload: dict) -> VvlOutboxEvent:
    """Write an outbox row. MUST be called inside the domain transaction.

    Does not publish — the drain task does. Returns the row.
    """
    lane = lane_for(event_type)
    envelope = build_envelope(event_type, version, payload)
    return VvlOutboxEvent.objects.create(
        event_id=envelope['event_id'],
        event_type=event_type,
        schema_version=SCHEMA_VERSION,
        aggregate_document_id=envelope['aggregate']['document_id'],
        aggregate_version_id=envelope['aggregate']['document_version_id'],
        payload=payload,
        lane=lane,
        occurred_at=timezone.now(),
    )


def ready_payload(version: VvlDocumentVersion) -> dict:
    return {
        'version_number': version.version_number,
        'source_files_hash': version.source_files_hash,
        'canonical_document_hash': version.canonical_document_hash,
        'processing_version': version.processing_version,
        'canonical_schema_version': version.schema_version,
        'document_status': version.status,
        'metadata_revision': version.metadata_revision,
        'eligibility': 'spark' if version.spark_eligible else 'excluded',
        # WP-F2.3: ingestion visibility gate inputs — the Spark consumer
        # re-checks these against the same rule Django applies in
        # ``access.indexing_eligible`` before fetching/chunking.
        'visibility': version.document.visibility,
        'moderation_state': version.document.moderation_state,
        'document_lifecycle': version.document.status,
    }


def access_changed_payload(version: VvlDocumentVersion) -> dict:
    doc = version.document
    return {
        'visibility': doc.visibility,
        'moderation_state': doc.moderation_state,
        'metadata_revision': version.metadata_revision,
        'canonical_document_hash': version.canonical_document_hash,
    }


def deleted_payload(version: VvlDocumentVersion) -> dict:
    """Self-contained tombstone payload — IDs/hashes only (contract §5.4)."""
    return {
        'document_status': 'deleted',
        'canonical_document_hash': version.canonical_document_hash,
        'deleted_at': timezone.now().isoformat().replace('+00:00', 'Z'),
    }
