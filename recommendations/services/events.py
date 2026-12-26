"""VREA-01 WP-A event ingestion, playback validation and server emission.

Canonical references: DATA-MODEL §2.1, §2.1a, §2.1b, §7; API-CONTRACTS §2, §4.

Design invariants:
- Consent precedes collection (fail-closed, persisted row only).
- Postgres is the authority: a single parameterised multi-row
  ``INSERT ... ON CONFLICT (event_id) DO NOTHING RETURNING event_id`` inside
  ``transaction.atomic()`` gives exact accepted/deduped counts.
- Redis updates happen only after commit and are best-effort.
- Suspicious playbacks are persisted with ``metadata.suspicious`` for audit
  and excluded later at aggregation; they are never silently deleted.
"""

import json
import logging
import math
import re
import time
import uuid
from datetime import timedelta

from django.db import DatabaseError, connection, transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from ..models import PostEngagementEvent
from . import consent as consent_service

logger = logging.getLogger(__name__)

# ── Canonical taxonomy (DATA-MODEL §2.1a) ────────────────────────────────────
CLIENT_EVENT_TYPES = frozenset(PostEngagementEvent.CLIENT_EVENT_TYPES)
SERVER_EVENT_TYPES = frozenset(PostEngagementEvent.SERVER_EVENT_TYPES)
ALL_EVENT_TYPES = CLIENT_EVENT_TYPES | SERVER_EVENT_TYPES

RATIO_EVENT_TYPES = frozenset({
    'watch_start', 'watch_25', 'watch_50', 'watch_95',
    'watch_complete', 'skip_fast',
})
DWELL_EVENT_TYPES = frozenset({'impression', 'dwell'})
PLAYBACK_EVENT_TYPES = frozenset({
    'watch_start', 'watch_25', 'watch_50', 'watch_95',
    'watch_complete', 'replay', 'skip_fast',
})
PLAYBACK_ID_REQUIRED_TYPES = PLAYBACK_EVENT_TYPES

SURFACES = frozenset({'feed', 'reels', 'carousel', 'profile'})
_SHELF_RE = re.compile(r'^[a-z0-9_-]{1,32}$')

MAX_BATCH_SIZE = 50
MAX_BODY_BYTES = 64 * 1024
MAX_DWELL_MS = 3_600_000
MAX_RETENTION_AGE = timedelta(hours=24)
MAX_FUTURE_SKEW = timedelta(minutes=5)

BATCH_RATE_LIMIT = 60       # batches/minute/user
EVENT_RATE_LIMIT = 600      # events/minute/user
RATE_WINDOW_SECONDS = 60

# Milestone positions for monotonicity checks (DATA-MODEL §2.1b rule 1).
_MILESTONE_POSITION = {
    'watch_start': 0,
    'watch_25': 25,
    'watch_50': 50,
    'watch_95': 95,
    'watch_complete': 100,
}
_MILESTONE_MIN_RATIO = {
    'watch_25': 0.25,
    'watch_50': 0.50,
    'watch_95': 0.95,
    'watch_complete': 0.995,
}
_REEL_DURATION_BOUNDS = (3, 180)
_FEED_DURATION_BOUNDS = (3, 600)


class IngestError(Exception):
    """Request-level rejection mapped to API-CONTRACTS §7 error codes."""

    def __init__(self, code, message, status=400, retry_after=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.retry_after = retry_after


def telemetry_allowed_cached(user):
    """Consent check with a 1h Redis cache and fail-closed DB fallback."""
    cache_key = f'recs:consent:{user.pk}'
    try:
        from pwaninet.redis_client import get_redis_client
        client = get_redis_client()
        cached = client.get(cache_key)
        if cached in ('1', 1, b'1'):
            return True
        if cached in ('0', 0, b'0'):
            return False
    except Exception:
        pass
    allowed = consent_service.telemetry_allowed(user)
    try:
        from pwaninet.redis_client import get_redis_client
        client = get_redis_client()
        client.set(cache_key, '1' if allowed else '0', ex=consent_service.CONSENT_CACHE_TTL)
    except Exception:
        pass
    return allowed


def _redis_client_or_503():
    try:
        from pwaninet.redis_client import get_redis_client
        return get_redis_client()
    except Exception as exc:
        logger.warning('recommendations: redis unavailable at ingest: %s', exc)
        raise IngestError(
            'ingest_unavailable',
            'Event ingestion is temporarily unavailable. Retry later.',
            status=503,
        )


def _check_rate_limits(user, event_count):
    """Fixed-window limits via Redis; fail-closed 503 when Redis is unavailable."""
    client = _redis_client_or_503()
    minute = int(time.time() // RATE_WINDOW_SECONDS)
    batch_key = f'recs:rate:events_batch:{user.pk}:{minute}'
    events_key = f'recs:rate:events_events:{user.pk}:{minute}'
    try:
        batch_count = client.incr(batch_key)
        if batch_count == 1:
            client.expire(batch_key, RATE_WINDOW_SECONDS * 2)
        event_total = client.incrby(events_key, event_count)
        if event_total == event_count:
            client.expire(events_key, RATE_WINDOW_SECONDS * 2)
    except Exception as exc:
        logger.warning('recommendations: redis unavailable at rate limit: %s', exc)
        raise IngestError(
            'ingest_unavailable',
            'Event ingestion is temporarily unavailable. Retry later.',
            status=503,
        )
    if batch_count > BATCH_RATE_LIMIT or event_total > EVENT_RATE_LIMIT:
        raise IngestError(
            'rate_limited',
            'Too many telemetry events. Retry after the current window.',
            status=429,
            retry_after=RATE_WINDOW_SECONDS,
        )


def _parse_iso(value):
    if not isinstance(value, str) or not value.strip():
        return None
    parsed = parse_datetime(value.strip())
    if parsed is None:
        return None
    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed, timezone.utc)
    return parsed


def _safe_number(raw):
    """Return float or None; reject bool/NaN/inf/non-numeric."""
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    number = float(raw)
    if not math.isfinite(number) or number < 0:
        return None
    return number


def validate_envelope(data):
    """Validate the batch envelope. Returns (version, session_id, events)."""
    if not isinstance(data, dict):
        raise IngestError('validation_failed', 'Request body must be a JSON object.', 400)
    version = data.get('version')
    if version != 1:
        raise IngestError('unsupported_version', 'Only version 1 is supported.', 400)
    events = data.get('events')
    if not isinstance(events, list) or not events:
        raise IngestError('validation_failed', 'events must be a non-empty array.', 400)
    if len(events) > MAX_BATCH_SIZE:
        raise IngestError('batch_too_large', 'At most 50 events per batch.', 400)
    session_id = data.get('session_id')
    if session_id is not None:
        if not isinstance(session_id, str) or len(session_id) != 36:
            raise IngestError('validation_failed', 'session_id must be a 36-char UUID.', 400)
        try:
            uuid.UUID(session_id)
        except (ValueError, AttributeError, TypeError):
            raise IngestError('validation_failed', 'session_id must be a UUID.', 400)
    return version, session_id, events


def _validate_event(raw, now):
    """Per-event schema validation. Returns a prepared record or None (drop)."""
    if not isinstance(raw, dict):
        return None
    raw_event_id = raw.get('event_id')
    if not isinstance(raw_event_id, str):
        return None
    try:
        event_id = uuid.UUID(raw_event_id)
    except (ValueError, AttributeError, TypeError):
        return None

    event_type = raw.get('type')
    if not isinstance(event_type, str) or event_type not in ALL_EVENT_TYPES:
        return None  # unknown event_type → dropped, batch continues

    raw_post = raw.get('post')
    if not isinstance(raw_post, str):
        return None
    try:
        share_id = str(uuid.UUID(raw_post))
    except (ValueError, AttributeError, TypeError):
        return None

    occurred_at = _parse_iso(raw.get('occurred_at'))
    if occurred_at is None:
        return None
    earliest = now - MAX_RETENTION_AGE
    if occurred_at < earliest:
        return None  # older than 24h → dropped
    latest = now + MAX_FUTURE_SKEW
    if occurred_at > latest:
        occurred_at = latest  # clamped

    playback_id = raw.get('playback_id')
    if playback_id is not None:
        if not isinstance(playback_id, str):
            return None
        playback_id = playback_id.strip()
        if not playback_id:
            playback_id = None
        elif len(playback_id) > 64:
            return None
    if event_type in PLAYBACK_ID_REQUIRED_TYPES and not playback_id:
        return None

    value = None
    if raw.get('value') is not None:
        value = _safe_number(raw.get('value'))
        if value is None:
            return None
        if event_type in RATIO_EVENT_TYPES:
            value = min(1.0, max(0.0, value))
        elif event_type in DWELL_EVENT_TYPES:
            if value > MAX_DWELL_MS:
                return None  # out of range for non-ratio types → dropped

    surface = raw.get('surface')
    if surface is not None and (not isinstance(surface, str) or surface not in SURFACES):
        return None

    position = raw.get('position')
    if position is not None and (isinstance(position, bool) or not isinstance(position, int)):
        position = None
    shelf = raw.get('shelf')
    if shelf is not None and (not isinstance(shelf, str) or not _SHELF_RE.match(shelf)):
        shelf = None
    schema_v = raw.get('schema_v')
    if schema_v is not None and (isinstance(schema_v, bool) or not isinstance(schema_v, int)):
        schema_v = None

    metadata = {}
    if surface is not None:
        metadata['surface'] = surface
    if position is not None:
        metadata['position'] = position
    if shelf is not None:
        metadata['shelf'] = shelf
    if schema_v is not None:
        metadata['schema_v'] = schema_v
    if event_type in SERVER_EVENT_TYPES:
        # Client-submitted copies of authoritative types are stored but never
        # counted in aggregates (DATA-MODEL §2.1a, API-CONTRACTS §2.2).
        metadata['derived_candidate'] = True

    return {
        'event_id': event_id,
        'event_type': event_type,
        'share_id': share_id,
        'playback_id': playback_id,
        'value': value,
        'occurred_at': occurred_at,
        'metadata': metadata,
        'surface': surface,
    }


def _resolve_posts(user, records):
    """Resolve share_ids through visible_posts_for (one query)."""
    if not records:
        return []
    from users.services.privacy import visible_posts_for

    share_ids = {record['share_id'] for record in records}
    posts = (
        visible_posts_for(user)
        .filter(share_id__in=share_ids)
        .values('id', 'share_id', 'author_id', 'video_duration', 'video_height', 'video_width')
    )
    resolved = {}
    for row in posts:
        resolved[str(row['share_id'])] = row
    kept = []
    for record in records:
        post = resolved.get(record['share_id'])
        if post is None:
            continue  # invisible/unknown → dropped
        record['post'] = post
        record['post_id'] = post['id']
        kept.append(record)
    return kept


def _drop_cross_post_playbacks(records):
    """Playback_id reuse across posts drops all associated events (API §2.7)."""
    by_playback = {}
    for record in records:
        playback_id = record.get('playback_id')
        if playback_id:
            by_playback.setdefault(playback_id, set()).add(record['post_id'])
    conflicting = {pid for pid, post_ids in by_playback.items() if len(post_ids) > 1}
    playback_ids = [pid for pid in by_playback if pid not in conflicting]
    existing_post_by_playback = {}
    if playback_ids:
        rows = (
            PostEngagementEvent.objects.filter(playback_id__in=playback_ids)
            .values('playback_id', 'post_id')
        )
        for row in rows:
            existing_post_by_playback.setdefault(row['playback_id'], set()).add(row['post_id'])
    for playback_id, post_ids in existing_post_by_playback.items():
        if len(post_ids) > 1:
            conflicting.add(playback_id)
            continue
        for record in records:
            if record.get('playback_id') == playback_id and record['post_id'] not in post_ids:
                conflicting.add(playback_id)
    return [
        record for record in records
        if not (record.get('playback_id') and record['playback_id'] in conflicting)
    ]


def _flag_suspicious(record, reason):
    if 'suspicious' not in record['metadata']:
        record['metadata']['suspicious'] = reason


def _playback_validation(records):
    """Apply DATA-MODEL §2.1b rules 1–3; flag persisted rows, never drop."""
    playback_ids = {record['playback_id'] for record in records if record.get('playback_id')}
    if not playback_ids:
        return records
    existing = list(
        PostEngagementEvent.objects.filter(playback_id__in=playback_ids)
        .values('playback_id', 'post_id', 'event_type', 'occurred_at', 'value')
    )
    existing_by_pb = {}
    for row in existing:
        existing_by_pb.setdefault(row['playback_id'], []).append({
            'event_type': row['event_type'],
            'occurred_at': row['occurred_at'],
            'value': row['value'],
            'new': False,
        })
    new_by_pb = {}
    for record in records:
        pid = record.get('playback_id')
        if pid:
            new_by_pb.setdefault(pid, []).append(record)

    for pid, new_records in new_by_pb.items():
        prior = existing_by_pb.get(pid, [])
        for record in new_records:
            event_type = record['event_type']
            value = record['value']
            post = record['post']
            duration = post.get('video_duration')
            bounds = (
                _REEL_DURATION_BOUNDS
                if record.get('surface') == 'reels'
                else _FEED_DURATION_BOUNDS
            )

            # Rule 2 — value & duration plausibility.
            if value is not None and event_type in RATIO_EVENT_TYPES:
                if value < 0 or value > 1:
                    _flag_suspicious(record, 'value')
            if duration is not None:
                try:
                    duration_value = float(duration)
                except (TypeError, ValueError):
                    duration_value = None
                if duration_value is not None and duration_value > 0:
                    if duration_value < bounds[0] or duration_value > bounds[1]:
                        _flag_suspicious(record, 'duration')
                    if value is not None and event_type in RATIO_EVENT_TYPES:
                        if value * duration_value > duration_value * 1.5:
                            _flag_suspicious(record, 'value')

            # Rule 1 — milestone thresholds/monotonicity.
            min_ratio = _MILESTONE_MIN_RATIO.get(event_type)
            if min_ratio is not None and value is not None and value < min_ratio:
                _flag_suspicious(record, 'sequence')

            if event_type in _MILESTONE_POSITION:
                position = _MILESTONE_POSITION[event_type]
                start_times = [
                    ev['occurred_at'] for ev in prior
                    if ev['event_type'] == 'watch_start'
                ]
                start_times.extend(
                    r['occurred_at'] for r in new_records
                    if r['event_type'] == 'watch_start'
                )
                if (
                    event_type != 'watch_start'
                    and start_times
                    and record['occurred_at'] < min(start_times)
                ):
                    _flag_suspicious(record, 'sequence')
                prior_max = 0
                for ev in prior:
                    if (ev['event_type'] in _MILESTONE_POSITION
                            and ev['occurred_at'] < record['occurred_at']):
                        prior_max = max(
                            prior_max, _MILESTONE_POSITION[ev['event_type']],
                        )
                for other in new_records:
                    if other is record or other['event_type'] not in _MILESTONE_POSITION:
                        continue
                    if other['occurred_at'] < record['occurred_at']:
                        prior_max = max(
                            prior_max, _MILESTONE_POSITION[other['event_type']],
                        )
                if position < prior_max:
                    _flag_suspicious(record, 'sequence')

        # Rule 3 — replay cap (max 2 counted per playback_id).
        prior_replays = sum(1 for ev in prior if ev['event_type'] == 'replay')
        replay_records = sorted(
            (r for r in new_records if r['event_type'] == 'replay'),
            key=lambda r: r['occurred_at'],
        )
        for offset, record in enumerate(replay_records, start=1):
            if prior_replays + offset > 2:
                _flag_suspicious(record, 'replay_cap')
            if record['value'] is not None and record['value'] > 2:
                _flag_suspicious(record, 'replay_cap')
    return records


def _insert_events(records, user, session_id, now):
    """Single parameterised multi-row INSERT ... ON CONFLICT ... RETURNING."""
    if not records:
        return 0
    model = PostEngagementEvent
    table = connection.ops.quote_name(model._meta.db_table)
    columns = [
        'event_id', 'user_id', 'post_id', 'event_type', 'source',
        'session_id', 'playback_id', 'value', 'metadata', 'occurred_at',
        'created_at',
    ]
    quoted_columns = ', '.join(connection.ops.quote_name(name) for name in columns)
    placeholders = '(' + ', '.join(['%s'] * len(columns)) + ')'
    values_sql = ', '.join([placeholders] * len(records))
    fields = {name: model._meta.get_field(name) for name in columns}

    params = []
    for record in records:
        metadata = dict(record['metadata'])
        if record['post']['author_id'] == user.pk:
            metadata['self'] = True
        record['metadata'] = metadata
        raw_values = {
            'event_id': record['event_id'],
            'user_id': user.pk,
            'post_id': record['post_id'],
            'event_type': record['event_type'],
            'source': PostEngagementEvent.SOURCE_CLIENT,
            'session_id': session_id,
            'playback_id': record['playback_id'],
            'value': record['value'],
            'metadata': metadata,
            'occurred_at': record['occurred_at'],
            'created_at': now,
        }
        for name in columns:
            field = fields[name]
            value = raw_values[name]
            try:
                prepared = field.get_db_prep_value(value, connection, prepared=False)
            except Exception:
                prepared = value
            params.append(prepared)

    sql = (
        f'INSERT INTO {table} ({quoted_columns}) VALUES {values_sql} '
        'ON CONFLICT (event_id) DO NOTHING RETURNING event_id'
    )
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(sql, params)
            returned = cursor.fetchall()
    return len(returned or [])


def _post_commit_redis(user, records, session_id):
    """Best-effort derived Redis updates after the Postgres commit."""
    degraded = False
    try:
        from pwaninet.redis_client import get_redis_client
        client = get_redis_client()
    except Exception:
        return True
    for record in records:
        try:
            counter_key = f'recs:post:{record["post_id"]}:counters'
            client.hincrby(counter_key, record['event_type'], 1)
            client.expire(counter_key, 48 * 60 * 60)
            if session_id:
                session_key = f'recs:session:{user.pk}:{session_id}'
                client.hincrby(session_key, f'event:{record["event_type"]}', 1)
                client.hincrby(session_key, 'events', 1)
                client.expire(session_key, 2 * 60 * 60)
        except Exception:
            degraded = True
    try:
        client.set(f'recs:consent:{user.pk}', '1', ex=consent_service.CONSENT_CACHE_TTL)
    except Exception:
        degraded = True
    return degraded


def ingest_events(user, data):
    """Run the canonical ingest pipeline (API-CONTRACTS §2.4)."""
    _version, session_id, raw_events = validate_envelope(data)

    if not telemetry_allowed_cached(user):
        raise IngestError(
            'telemetry_not_consented',
            'Recommendation telemetry is not enabled for this account.',
            status=403,
        )

    _check_rate_limits(user, len(raw_events))

    now = timezone.now()
    schema_valid = []
    for raw in raw_events:
        record = _validate_event(raw, now)
        if record is not None:
            schema_valid.append(record)
    schema_dropped = len(raw_events) - len(schema_valid)

    resolved = _resolve_posts(user, schema_valid)
    unresolved_dropped = len(schema_valid) - len(resolved)

    cross_checked = _drop_cross_post_playbacks(resolved)
    cross_post_dropped = len(resolved) - len(cross_checked)

    prepared = _playback_validation(cross_checked)

    suspicious_count = sum(
        1 for record in prepared if record['metadata'].get('suspicious')
    )
    try:
        accepted = _insert_events(prepared, user, session_id, now)
    except DatabaseError:
        logger.exception('recommendations: event insert failed for user %s', user.pk)
        raise IngestError(
            'ingest_unavailable',
            'Event ingestion is temporarily unavailable. Retry later.',
            status=503,
        )
    except Exception:
        logger.exception('recommendations: unexpected event insert failure for user %s', user.pk)
        raise IngestError(
            'ingest_unavailable',
            'Event ingestion is temporarily unavailable. Retry later.',
            status=503,
        )
    deduped = len(prepared) - accepted
    dropped = schema_dropped + unresolved_dropped + cross_post_dropped
    # total = accepted + deduped + dropped, suspicious overlaps persisted rows.
    redis_degraded = _post_commit_redis(user, prepared, session_id)
    return {
        'version': 1,
        'accepted': accepted,
        'deduped': deduped,
        'dropped': dropped,
        'suspicious': suspicious_count,
        'redis_degraded': redis_degraded,
    }


def _safe_metadata(metadata):
    allowed = {}
    if not isinstance(metadata, dict):
        return allowed
    for key in ('surface', 'position', 'shelf', 'schema_v'):
        value = metadata.get(key)
        if key == 'position' and (isinstance(value, bool) or not isinstance(value, int)):
            continue
        if key == 'surface' and value not in SURFACES:
            continue
        if key == 'shelf' and (not isinstance(value, str) or not _SHELF_RE.match(value)):
            continue
        if key == 'schema_v' and (isinstance(value, bool) or not isinstance(value, int)):
            continue
        if value is not None:
            allowed[key] = value
    return allowed


def record_server_event(user, post, event_type, metadata=None, value=None,
                        occurred_at=None):
    """Emit a server-authoritative (A1) event best-effort after a mutation.

    Never raises: analytics failure must not fail the social mutation. Consent
    is required — no row is written for an unconsented/withdrawn account.
    """
    if event_type not in SERVER_EVENT_TYPES:
        return None
    if user is None or not getattr(user, 'pk', None) or post is None:
        return None
    try:
        if not consent_service.telemetry_allowed(user):
            return None
        if value is not None:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                value = None
            elif not math.isfinite(float(value)) or value < 0:
                value = None
            else:
                value = float(value)
        meta = _safe_metadata(metadata)
        if getattr(post, 'author_id', None) == user.pk:
            meta['self'] = True
        now = timezone.now()
        if occurred_at is None:
            occurred_at = now
        with transaction.atomic():
            return PostEngagementEvent.objects.create(
                event_id=uuid.uuid4(),
                user=user,
                post=post,
                event_type=event_type,
                source=PostEngagementEvent.SOURCE_SERVER,
                session_id=None,
                playback_id=None,
                value=value,
                metadata=meta,
                occurred_at=occurred_at,
            )
    except Exception:
        logger.exception(
            'recommendations: server event emission failed type=%s user=%s post=%s',
            event_type,
            getattr(user, 'pk', None),
            getattr(post, 'pk', None),
        )
        return None


def record_follow_from_post(user, share_id=None, post=None):
    """Emit follow_from_post when post context is attributable."""
    try:
        if post is None:
            if not share_id or not isinstance(share_id, str):
                return None
            from posts.models import Post
            from users.services.privacy import visible_posts_for
            post = (
                visible_posts_for(user)
                .filter(share_id=share_id)
                .first()
            )
        if post is None:
            return None
        return record_server_event(user, post, 'follow_from_post')
    except Exception:
        logger.exception('recommendations: follow_from_post emission failed')
        return None


def parse_and_ingest(user, raw_body, content_type='', form_payload=None):
    """Decode JSON or beacon form payload then run ingest_events."""
    if form_payload is not None:
        try:
            data = json.loads(form_payload)
        except (ValueError, TypeError):
            raise IngestError('validation_failed', 'Invalid JSON payload.', 400)
        return ingest_events(user, data)
    if isinstance(raw_body, bytes):
        raw_text = raw_body.decode('utf-8', errors='strict')
    else:
        raw_text = raw_body or ''
    try:
        data = json.loads(raw_text or '{}')
    except (ValueError, TypeError):
        raise IngestError('validation_failed', 'Invalid JSON payload.', 400)
    return ingest_events(user, data)
