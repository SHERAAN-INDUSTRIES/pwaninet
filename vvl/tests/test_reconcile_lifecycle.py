"""WP-F2.8 lifecycle reconciliation audit tests.

The Spark side is faked with an in-memory cursor — the audit's contract
is the set of drift classes it reports, not PG behaviour (covered by
the Spark-side pg tests).
"""

import io
import json
from datetime import timedelta
from pathlib import Path

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from vvl import reconcile_lifecycle as rl
from vvl import services, storage
from vvl.models import VvlOutboxEvent

User = get_user_model()
FIXTURE = (Path(__file__).parent / 'fixtures' / 'canonical-hash-vectors.json')


def _vector_doc():
    return json.loads(FIXTURE.read_text())['vectors'][0]['doc']


class _FakeCursor:
    """Column names are assigned per-query-shape after execute()."""

    _NAMES = [
        ('active_indexes', 'SELECT document_version_id, index_version_id,',
         ['document_version_id', 'index_version_id', 'document_id',
          'canonical_document_hash', 'activated_at']),
        ('suppressed', 'FROM vvl.docver_control WHERE suppressed',
         ['document_version_id', 'last_event_id', 'last_occurred_at',
          'suppress_reason']),
        ('ingestions', 'FROM vvl.ingestions',
         ['document_version_id', 'status', 'attempts', 'last_error',
          'updated_at']),
        ('dup_active', 'HAVING count(*) > 1',
         ['document_version_id', 'n']),
        ('chunk_identity', 'chunks disagree', ['n']),
        ('watermark', 'SELECT document_version_id, last_occurred_at\n'
         '          FROM vvl.docver_control',
         ['document_version_id', 'last_occurred_at']),
    ]

    def __init__(self, conn):
        self.conn = conn
        self._rows = []
        self.description = []

    def execute(self, sql, params=()):
        self._rows = self.conn._respond(sql)
        names = ['c0']
        for key, frag, cols in self._NAMES:
            if frag in sql:
                names = cols
                break
        width = max(len(r) for r in self._rows) if self._rows else len(names)
        self.description = [(names[i] if i < len(names) else f'c{i}',)
                            for i in range(width)]

    def fetchall(self):
        return self._rows


class _FakeConn:
    """Canned Spark-side rows keyed by SQL fragment."""

    def __init__(self, responses):
        self.responses = responses
        self.closed = False

    def cursor(self):
        return _FakeCursor(self)

    def _respond(self, sql):
        for frag, rows in self.responses.items():
            if frag in sql:
                return [tuple(r.values()) if isinstance(r, dict) else r
                        for r in rows]
        return []

    def set_session(self, **kw):
        pass

    def close(self):
        self.closed = True


def _conn(**over):
    base = {
        'SELECT document_version_id, index_version_id,': [],
        'FROM vvl.docver_control WHERE suppressed': [],
        'FROM vvl.ingestions': [],
        'HAVING count(*) > 1': [],
        'chunks disagree': [],
        'SELECT document_version_id, last_occurred_at': [],
    }
    base.update(over)
    return _FakeConn(base)


@override_settings(MEDIA_ROOT='/tmp/vvl-test-media')
class LifecycleAuditTests(TestCase):
    def setUp(self):
        storage.reset_storage_cache()
        self.user = User.objects.create_user(
            username='audit_user', password='x')

    def _mkversion(self, moderation='unreviewed', visibility='private'):
        doc = services.create_document(
            title='Audit Doc', owner=self.user, visibility=visibility)
        version = services.create_version(
            doc, files=[io.BytesIO(b'audit bytes')])
        services.store_canonical(version, _vector_doc())
        services.mark_ready(version)
        # Moderation is applied after the version exists — creating a
        # version on an APPROVED document resets it to review (WP-F2.7).
        doc.moderation_state = moderation
        doc.save(update_fields=['moderation_state'])
        return version

    def _active_row(self, version):
        return {
            'document_version_id': f'docver:vvl.{version.pk}',
            'index_version_id': 'idxver:vvl.test',
            'document_id': f'doc:vvl.{version.document_id}',
            'canonical_document_hash': 'h',
            'activated_at': None,
        }

    def test_clean_when_spark_matches(self):
        v = self._mkversion(moderation='approved', visibility='public')
        conn = _conn(**{
            'SELECT document_version_id, index_version_id,':
                [self._active_row(v)]})
        report = rl.audit_lifecycle(spark_conn=conn)
        self.assertTrue(report['clean'], report['findings'])

    def test_active_index_for_ineligible_flagged(self):
        v = self._mkversion(moderation='quarantined')
        conn = _conn(**{
            'SELECT document_version_id, index_version_id,':
                [self._active_row(v)]})
        report = rl.audit_lifecycle(spark_conn=conn)
        kinds = [f['kind'] for f in report['findings']]
        self.assertIn('active_index_ineligible', kinds)

    def test_eligible_without_active_index_flagged(self):
        self._mkversion()
        report = rl.audit_lifecycle(spark_conn=_conn())
        hits = [f for f in report['findings']
                if f['kind'] == 'eligible_without_active_index']
        self.assertTrue(hits)
        self.assertTrue(all(
            h['detail']['ack_status'] in ('never_announced', 'announced',
                                          'acked', 'failed', 'partial',
                                          'gone')
            for h in hits))

    def test_wrongly_suppressed_flagged(self):
        v = self._mkversion()
        docver = f'docver:vvl.{v.pk}'
        conn = _conn(**{
            'SELECT document_version_id, index_version_id,':
                [self._active_row(v)],
            'FROM vvl.docver_control WHERE suppressed': [{
                'document_version_id': docver, 'last_event_id': 'evt:x',
                'last_occurred_at': timezone.now(),
                'suppress_reason': 'unpublished'}],
            'SELECT document_version_id, last_occurred_at': [{
                'document_version_id': docver,
                'last_occurred_at': timezone.now()}],
        })
        report = rl.audit_lifecycle(spark_conn=conn)
        self.assertIn('wrongly_suppressed',
                      [f['kind'] for f in report['findings']])

    def test_stuck_announce_only_for_eligible(self):
        eligible = self._mkversion()
        quarantined = self._mkversion(moderation='quarantined')
        from vvl.models import VvlSparkIngestionState
        old = timezone.now() - timedelta(hours=2)
        for v in (eligible, quarantined):
            VvlSparkIngestionState.objects.filter(version=v).update(
                announced_at=old)
        report = rl.audit_lifecycle(spark_conn=_conn())
        stuck = [f['document_version_id'] for f in report['findings']
                 if f['kind'] == 'djangoside_stuck_announce']
        self.assertIn(f'docver:vvl.{eligible.pk}', stuck)
        self.assertNotIn(f'docver:vvl.{quarantined.pk}', stuck)

    def test_repair_ineligible_emits_access_changed_only(self):
        v = self._mkversion(moderation='quarantined')
        conn = _conn(**{
            'SELECT document_version_id, index_version_id,':
                [self._active_row(v)]})
        report = rl.audit_lifecycle(spark_conn=conn)
        before = VvlOutboxEvent.objects.count()
        repaired = rl.repair_findings(report['findings'])
        self.assertEqual(repaired.get('access_changed'), 1)
        self.assertNotIn('ready', repaired)
        self.assertEqual(VvlOutboxEvent.objects.count(), before + 1)
        row = VvlOutboxEvent.objects.latest('id')
        self.assertEqual(row.event_type,
                         'document.version.access_changed')
        self.assertEqual(row.lane, VvlOutboxEvent.Lane.CONTROL)

    def test_repair_eligible_emits_ready_and_access_changed(self):
        v = self._mkversion()
        docver = f'docver:vvl.{v.pk}'
        conn = _conn(**{
            'FROM vvl.docver_control WHERE suppressed': [{
                'document_version_id': docver, 'last_event_id': 'evt:x',
                'last_occurred_at': timezone.now(),
                'suppress_reason': 'unpublished'}],
            'SELECT document_version_id, index_version_id,':
                [self._active_row(v)],
            'SELECT document_version_id, last_occurred_at': [{
                'document_version_id': docver,
                'last_occurred_at': timezone.now()}],
        })
        report = rl.audit_lifecycle(spark_conn=conn)
        repaired = rl.repair_findings(report['findings'])
        self.assertIn('ready', repaired)
        self.assertIn('access_changed', repaired)
        types = set(VvlOutboxEvent.objects.values_list(
            'event_type', flat=True))
        self.assertIn('document.version.ready', types)
        self.assertIn('document.version.access_changed', types)

    def test_no_spark_dsn_raises(self):
        with self.assertRaises(rl.SparkUnavailable):
            rl.audit_lifecycle()
