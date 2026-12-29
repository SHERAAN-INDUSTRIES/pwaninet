"""VVL ↔ Spark lifecycle reconciliation audit + repair (WP-F2.8).

Cross-side drift detection between Django (source of truth for document
lifecycle, visibility, moderation and per-user authorization) and the
Spark ``vvl.*`` schema (ingestion ledger, index versions, docver
suppression watermarks).

Design rules:

- **Read-only audit by default.** ``audit_lifecycle`` only SELECTs on
  both sides; it never mutates Spark state.
- **Repairs go through the event plane, never direct Spark writes.**
  ``repair_findings`` re-emits Django outbox events
  (``document.version.ready`` / ``access_changed`` / ``deleted``) inside
  normal domain transactions. The Spark consumers remain the only
  writers to ``vvl.*`` — ordering, watermarking and idempotency are
  preserved, and every repair is itself an auditable outbox row.
- **Eligibility is rechecked at repair time.** A repair never
  reactivates an index; it re-publishes the *current* truth and lets the
  control lane / ingestion gate decide. Stale events cannot resurrect
  content because ``vvl.docver_control`` ordering is monotonic.
- **No destructive cleanup.** Superseded index rows, chunks and
  control watermarks are retained as evidence; nothing is deleted.

Drift classes detected:

- ``active_index_ineligible`` — Spark ``index_versions.status='active'``
  for a docver Django now considers ineligible (unpublished, deleted,
  quarantined/removed, public-without-approval, non-READY version).
- ``eligible_without_active_index`` — Django-eligible READY version with
  no active Spark index and no in-flight ingestion row.
- ``wrongly_suppressed`` — ``docver_control.suppressed`` while Django
  considers the docver eligible.
- ``stuck_ingestion`` — Spark ``ingestions`` row stuck in
  ``ingesting``/``failed`` beyond the stale threshold.
- ``unapplied_control`` — a PUBLISHED Django control event newer than
  the Spark ``docver_control`` watermark for that docver.
- ``duplicate_active_index`` — more than one active index per docver
  (should be impossible: ``vvl_one_active_index`` unique index).
- ``identity_mismatch`` — Spark rows referencing docver/doc IDs that do
  not resolve to Django versions/documents.
- ``djangoside_stuck_announce`` — ``VvlSparkIngestionState`` ANNOUNCED
  older than the unacked threshold (also covered by
  ``reconcile_ingestion``; reported here for a single audit surface).
"""

import logging

from django.db import transaction
from django.utils import timezone

from . import access, events
from .ids import parse_vvl_id
from .models import (VvlDocument, VvlDocumentVersion,
                     VvlOutboxEvent, VvlSparkIngestionState)

logger = logging.getLogger(__name__)

DEFAULT_STALE_INGEST_SECONDS = 3600
DEFAULT_UNACKED_SECONDS = 3600


def _spark_connect(dsn: str):
    import psycopg2
    conn = psycopg2.connect(dsn, connect_timeout=10)
    conn.set_session(readonly=True, autocommit=True)
    return conn


def _docver_pk(docver_id: str):
    parsed = parse_vvl_id(docver_id)
    if not parsed or parsed[0] != 'docver':
        return None
    try:
        return int(parsed[1].rsplit('.', 1)[-1])
    except (ValueError, AttributeError):
        return None


def _django_eligibility():
    """Map ``docver:vvl.<pk>`` → (eligible, version) for every version."""
    out = {}
    versions = (VvlDocumentVersion.objects
                .select_related('document')
                .order_by('pk'))
    for version in versions:
        out[f'docver:vvl.{version.pk}'] = (
            access.indexing_eligible(version), version)
    return out


def _spark_rows(conn, sql, params=()):
    cur = conn.cursor()
    cur.execute(sql, params)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, row)) for row in cur.fetchall()]


def audit_lifecycle(*, spark_dsn=None, spark_conn=None,
                    stale_ingest_seconds=DEFAULT_STALE_INGEST_SECONDS,
                    unacked_seconds=DEFAULT_UNACKED_SECONDS) -> dict:
    """Read-only cross-side audit. Returns a findings report dict.

    ``spark_dsn`` is a libpq DSN for the Spark database (the same
    ``vvl.*`` schema the consumer writes). ``spark_conn`` may be passed
    instead for tests. Raises ``SparkUnavailable`` when no connection can
    be established — the audit fails loudly rather than reporting a
    false-clean result.
    """
    own_conn = spark_conn is None
    if own_conn:
        if not spark_dsn:
            raise SparkUnavailable('no Spark DSN provided')
        spark_conn = _spark_connect(spark_dsn)
    try:
        return _audit(spark_conn, stale_ingest_seconds, unacked_seconds)
    finally:
        if own_conn:
            spark_conn.close()


def _audit(conn, stale_ingest_seconds, unacked_seconds) -> dict:
    findings = []

    def add(kind, docver, detail):
        findings.append({'kind': kind, 'document_version_id': docver,
                         'detail': detail})

    eligibility = _django_eligibility()

    # ---- Spark-side state -------------------------------------------------
    active_indexes = _spark_rows(conn, """
        SELECT document_version_id, index_version_id, document_id,
               canonical_document_hash, activated_at
          FROM vvl.index_versions WHERE status = 'active'
        ORDER BY document_version_id""")
    suppressed = _spark_rows(conn, """
        SELECT document_version_id, last_event_id, last_occurred_at,
               suppress_reason
          FROM vvl.docver_control WHERE suppressed""")
    ingestions = _spark_rows(conn, """
        SELECT document_version_id, status, attempts, last_error,
               updated_at
          FROM vvl.ingestions
         WHERE status IN ('ingesting','failed')""")
    dup_active = _spark_rows(conn, """
        SELECT document_version_id, count(*) AS n
          FROM vvl.index_versions WHERE status = 'active'
         GROUP BY document_version_id HAVING count(*) > 1""")
    chunk_identity = _spark_rows(conn, """
        SELECT count(*) AS n FROM vvl.chunks c
          JOIN vvl.index_versions v
            ON v.index_version_id = c.index_version_id
         WHERE c.document_id <> v.document_id
            OR c.document_version_id <> v.document_version_id""")

    now = timezone.now()
    stale_cutoff = now.timestamp() - stale_ingest_seconds

    # ---- active index vs Django eligibility -------------------------------
    active_by_docver = {}
    for row in active_indexes:
        docver = row['document_version_id']
        active_by_docver.setdefault(docver, []).append(row)
        entry = eligibility.get(docver)
        if entry is None:
            add('identity_mismatch', docver,
                {'issue': 'active index references unknown Django version',
                 'index_version_id': row['index_version_id']})
        elif not entry[0]:
            add('active_index_ineligible', docver, {
                'index_version_id': row['index_version_id'],
                'reason': _ineligibility_reason(entry[1])})

    for row in dup_active:
        add('duplicate_active_index', row['document_version_id'],
            {'active_count': row['n']})

    if chunk_identity and chunk_identity[0]['n']:
        add('identity_mismatch', '*',
            {'issue': 'chunks disagree with index_versions identity',
             'rows': chunk_identity[0]['n']})

    # ---- suppression vs Django eligibility --------------------------------
    for row in suppressed:
        docver = row['document_version_id']
        entry = eligibility.get(docver)
        if entry is not None and entry[0]:
            add('wrongly_suppressed', docver, {
                'suppress_reason': row['suppress_reason'],
                'last_event_id': row['last_event_id']})
        elif entry is None:
            add('identity_mismatch', docver,
                {'issue': 'suppression row references unknown version'})

    # ---- in-flight / stuck ingestion --------------------------------------
    for row in ingestions:
        docver = row['document_version_id']
        entry = eligibility.get(docver)
        if entry is None:
            # Ledger row for a version Django does not know — residue,
            # not live drift (no index can be built from it).
            add('identity_mismatch', docver,
                {'issue': 'ingestion ledger references unknown version',
                 'status': row['status']})
            continue
        if not entry[0]:
            # Ineligible docvers are never re-announced; a failed or
            # stuck ledger row is the expected terminal state, not drift.
            continue
        updated = row['updated_at']
        ts = updated.timestamp() if hasattr(updated, 'timestamp') else None
        if row['status'] == 'ingesting' and ts is not None \
                and ts < stale_cutoff:
            add('stuck_ingestion', docver, {
                'status': row['status'], 'attempts': row['attempts'],
                'last_error': row['last_error'][:200]})
        elif row['status'] == 'failed':
            add('stuck_ingestion', docver, {
                'status': 'failed', 'attempts': row['attempts'],
                'last_error': row['last_error'][:200]})

    # ---- eligible versions missing an active index -------------------------
    for docver, (eligible, version) in eligibility.items():
        if not eligible:
            continue
        if docver in active_by_docver:
            continue
        # In-flight on the Spark side? building/ingesting rows suppress the
        # finding — indexing is genuinely in progress.
        inflight = any(r['document_version_id'] == docver
                       for r in ingestions)
        if inflight:
            continue
        state = (VvlSparkIngestionState.objects
                 .filter(version=version).order_by('-updated_at').first())
        add('eligible_without_active_index', docver, {
            'ack_status': state.ack_status if state else 'never_announced',
            'index_version_id': state.index_version_id if state else '',
            'version_number': version.version_number,
            'document_id': f'doc:vvl.{version.document_id}'})

    # ---- unapplied control events ------------------------------------------
    # A PUBLISHED control outbox row newer than the Spark watermark means
    # the control lane has not applied the latest truth yet (or the event
    # was lost). Compared per docver.
    watermark = {r['document_version_id']: r['last_occurred_at']
                 for r in _spark_rows(conn, """
        SELECT document_version_id, last_occurred_at
          FROM vvl.docver_control""")}
    pending_control = (VvlOutboxEvent.objects
                       .filter(lane=VvlOutboxEvent.Lane.CONTROL,
                               status=VvlOutboxEvent.Status.PUBLISHED)
                       .order_by('occurred_at'))
    for row in pending_control:
        wm = watermark.get(row.aggregate_version_id)
        if wm is None or row.occurred_at > wm:
            add('unapplied_control', row.aggregate_version_id, {
                'event_id': row.event_id, 'event_type': row.event_type,
                'occurred_at': row.occurred_at.isoformat(),
                'watermark': wm.isoformat() if wm else None})

    # ---- Django-side stuck announces ---------------------------------------
    unacked_cutoff = now.timestamp() - unacked_seconds
    stuck = (VvlSparkIngestionState.objects
             .filter(ack_status=VvlSparkIngestionState.AckStatus.ANNOUNCED,
                     announced_at__isnull=False)
             .select_related('version'))
    for state in stuck:
        if state.announced_at.timestamp() >= unacked_cutoff:
            continue
        docver = f'docver:vvl.{state.version_id}'
        entry = eligibility.get(docver)
        if entry is not None and not entry[0]:
            # Ineligible versions are deliberately never re-announced —
            # a stale ANNOUNCED row is correct, not drift.
            continue
        add('djangoside_stuck_announce', docver, {
            'announced_at': state.announced_at.isoformat(),
            'attempt_count': state.attempt_count})

    by_kind = {}
    for f in findings:
        by_kind[f['kind']] = by_kind.get(f['kind'], 0) + 1
    return {
        'generated_at': now.isoformat(),
        'django_versions': len(eligibility),
        'spark_active_indexes': len(active_indexes),
        'spark_suppressed': len(suppressed),
        'spark_ingestions_in_flight': len(ingestions),
        'findings': findings,
        'summary': by_kind,
        'clean': not findings,
    }


def _ineligibility_reason(version) -> str:
    doc = version.document
    if doc.status == VvlDocument.LifecycleStatus.DELETED:
        return 'document_deleted'
    if version.status == VvlDocumentVersion.Status.DELETED:
        return 'version_deleted'
    if version.status != VvlDocumentVersion.Status.READY:
        return f'version_{version.status}'
    if not version.spark_eligible:
        return 'spark_ineligible'
    if doc.moderation_state in (
            VvlDocument.ModerationState.QUARANTINED,
            VvlDocument.ModerationState.REMOVED):
        return f'moderation_{doc.moderation_state}'
    if (doc.visibility == 'public'
            and doc.moderation_state
            != VvlDocument.ModerationState.APPROVED):
        return 'public_unapproved'
    return 'unknown'


class SparkUnavailable(RuntimeError):
    pass


def repair_findings(findings, *, limit=200) -> dict:
    """Re-emit Django truth for repairable drift classes.

    Repairs are event re-publications only — never direct Spark writes:

    - ``active_index_ineligible`` / ``wrongly_suppressed`` /
      ``unapplied_control`` / ``eligible_without_active_index`` →
      ``document.version.access_changed`` with the *current* payload
      (control lane recomputes suppression; eligible docs also get a
      fresh ``ready`` announce so a superseded index can be revived).
    - ``stuck_ingestion`` → fresh ``ready`` announce (new event_id; the
      consumer reprocesses idempotently).
    - ``djangoside_stuck_announce`` → fresh ``ready`` announce (same as
      ``reconcile_ingestion``).
    - ``duplicate_active_index`` / ``identity_mismatch`` → report only;
      no safe automatic repair.

    Returns per-class repair counts. Idempotent: re-running emits
    additional events but each is a truthful restatement, and the
    consumers' watermark/dedupe make repeats harmless.
    """
    repaired = {}
    docvers = {}
    for f in findings:
        kind = f['kind']
        docver = f.get('document_version_id') or ''
        if kind in ('duplicate_active_index', 'identity_mismatch'):
            continue
        pk = _docver_pk(docver)
        if pk is None:
            continue
        version = (VvlDocumentVersion.objects
                   .select_related('document').filter(pk=pk).first())
        if version is None:
            continue
        docvers.setdefault(docver, version)

    with transaction.atomic():
        for docver, version in list(docvers.items())[:limit]:
            kinds = {f['kind'] for f in findings
                     if f.get('document_version_id') == docver}
            # Control-plane restatement first: suppression/watermark
            # converge to current eligibility.
            if kinds & {'active_index_ineligible', 'wrongly_suppressed',
                        'unapplied_control'}:
                events.emit('document.version.access_changed', version,
                            events.access_changed_payload(version))
                repaired['access_changed'] = \
                    repaired.get('access_changed', 0) + 1
            # Content-plane re-announce for anything that should be
            # (re)built: eligible-but-unindexed, wrongly suppressed,
            # stuck or stale announces.
            if (kinds & {'eligible_without_active_index',
                         'wrongly_suppressed', 'stuck_ingestion',
                         'djangoside_stuck_announce'}
                    and access.indexing_eligible(version)):
                events.emit('document.version.ready', version,
                            events.ready_payload(version))
                # Reopen the announce ledger so the re-announced event is
                # tracked like any other announce (and the next audit does
                # not immediately re-flag the same drift).
                announce, _ = VvlSparkIngestionState.objects.get_or_create(
                    version=version, index_version_id='',
                    defaults={
                        'ack_status': VvlSparkIngestionState.AckStatus.ANNOUNCED,
                        'announced_hash': version.canonical_document_hash,
                        'announced_at': timezone.now(),
                    })
                announce.ack_status = \
                    VvlSparkIngestionState.AckStatus.ANNOUNCED
                announce.announced_hash = version.canonical_document_hash
                announce.announced_at = timezone.now()
                announce.save(update_fields=[
                    'ack_status', 'announced_hash', 'announced_at',
                    'updated_at'])
                repaired['ready'] = repaired.get('ready', 0) + 1
            if 'active_index_ineligible' in kinds:
                repaired['ineligible_signalled'] = \
                    repaired.get('ineligible_signalled', 0) + 1

    logger.info('vvl lifecycle repair %s', repaired)
    return repaired
