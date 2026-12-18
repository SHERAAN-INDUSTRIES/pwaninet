import io
import json
from pathlib import Path

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from vvl import events, services, storage
from vvl.models import (VvlAliasMapping, VvlCanonicalDocument,
                        VvlDocument, VvlDocumentVersion, VvlOutboxEvent,
                        VvlOriginalFile, VvlSparkIngestionState)

User = get_user_model()
FIXTURE = (Path(__file__).parent / 'fixtures' / 'canonical-hash-vectors.json')


def _vector_doc():
    return json.loads(FIXTURE.read_text())['vectors'][0]['doc']


@override_settings(MEDIA_ROOT='/tmp/vvl-test-media')
class DocumentLifecycleTest(TestCase):
    def setUp(self):
        storage.reset_storage_cache()
        self.user = User.objects.create_user(
            username='vvl-owner', email='o@example.com', password='x')
        self.doc = services.create_document(
            title='Test Doc', owner=self.user, visibility='private')

    def test_create_version_stores_files_and_hashes(self):
        f = io.BytesIO(b'%PDF-1.4 fake content')
        f.name = 'test.pdf'
        version = services.create_version(self.doc, files=[f], created_by=self.user)
        self.assertEqual(1, version.version_number)
        self.assertTrue(version.source_files_hash.startswith('sha256:'))
        self.assertEqual(1, version.original_files.count())
        of = version.original_files.get()
        self.assertTrue(of.storage_key.startswith(
            f'vvl/{self.doc.pk}/{version.pk}/original/'))
        self.assertTrue(storage.get_storage().exists(of.storage_key))
        self.assertEqual(
            VvlDocument.LifecycleStatus.PROCESSING, self.doc.status)

    def test_store_canonical_validates_and_hashes(self):
        version = services.create_version(
            self.doc, files=[io.BytesIO(b'data')])
        canonical_doc = _vector_doc()
        # align IDs/hashes to this version for realism (schema allows any vvl ids)
        row = services.store_canonical(version, canonical_doc)
        self.assertTrue(row.canonical_document_hash.startswith('sha256:'))
        self.assertEqual(row.canonical_document_hash,
                         version.canonical_document_hash)

    def test_store_canonical_rejects_invalid(self):
        version = services.create_version(
            self.doc, files=[io.BytesIO(b'data')])
        bad = _vector_doc()
        bad['elements'][0]['provenance']['source_kind'] = 'bogus'
        with self.assertRaises(ValueError):
            services.store_canonical(version, bad)

    def test_store_canonical_enforces_normative_rules(self):
        version = services.create_version(
            self.doc, files=[io.BytesIO(b'data')])
        bad = _vector_doc()
        # duplicate reading_order -> normative violation
        bad['elements'][1]['reading_order'] = bad['elements'][0]['reading_order']
        with self.assertRaises(ValueError) as ctx:
            services.store_canonical(version, bad)
        self.assertIn('normative', str(ctx.exception))

    def test_store_canonical_success_persists_normative_valid(self):
        version = services.create_version(
            self.doc, files=[io.BytesIO(b'data')])
        row = services.store_canonical(version, _vector_doc())
        self.assertTrue(row.canonical_document_hash.startswith('sha256:'))

    def test_mark_ready_emits_content_lane_event(self):
        version = services.create_version(
            self.doc, files=[io.BytesIO(b'data')])
        services.store_canonical(version, _vector_doc())
        services.mark_ready(version)
        version.refresh_from_db()
        self.assertEqual(VvlDocumentVersion.Status.READY, version.status)
        self.assertEqual(self.doc.current_version_id, version.pk)

        outbox = VvlOutboxEvent.objects.get()
        self.assertEqual('document.version.ready', outbox.event_type)
        self.assertEqual(VvlOutboxEvent.Lane.CONTENT, outbox.lane)
        self.assertEqual('vvl-events/1.0', outbox.schema_version)
        self.assertTrue(outbox.event_id.startswith('evt:vvl.'))
        self.assertEqual(version.canonical_document_hash,
                         outbox.payload['canonical_document_hash'])
        self.assertEqual('spark', outbox.payload['eligibility'])

    def test_access_changed_goes_to_control_lane(self):
        version = services.create_version(
            self.doc, files=[io.BytesIO(b'data')])
        services.store_canonical(version, _vector_doc())
        services.mark_ready(version)
        services.emit_access_changed(version)
        ctrl = VvlOutboxEvent.objects.get(event_type='document.version.access_changed')
        self.assertEqual(VvlOutboxEvent.Lane.CONTROL, ctrl.lane)
        self.assertEqual(self.doc.visibility, ctrl.payload['visibility'])

    def test_deleted_event_is_tombstone_shaped(self):
        version = services.create_version(
            self.doc, files=[io.BytesIO(b'data')])
        services.store_canonical(version, _vector_doc())
        services.mark_ready(version)
        services.emit_deleted(version)
        ev = VvlOutboxEvent.objects.get(event_type='document.version.deleted')
        self.assertEqual(VvlOutboxEvent.Lane.CONTROL, ev.lane)
        self.assertEqual('deleted', ev.payload['document_status'])
        self.assertNotIn('elements', ev.payload)  # IDs/hashes only

    def test_metadata_changed_increments_revision(self):
        version = services.create_version(
            self.doc, files=[io.BytesIO(b'data')])
        services.store_canonical(version, _vector_doc())
        services.mark_ready(version)
        services.emit_metadata_changed(version)
        version.refresh_from_db()
        self.assertEqual(1, version.metadata_revision)

    def test_alias_lifecycle(self):
        version = services.create_version(
            self.doc, files=[io.BytesIO(b'data')])
        from vvl import aliases
        aliases.register_alias(
            VvlAliasMapping.AliasKind.LEGACY_DOCUMENT_ID,
            'doc:vasto.42', self.doc, version, audit_note='test')
        resolved = aliases.resolve('doc:vasto.42')
        self.assertEqual(self.doc.pk, resolved[0].pk)
        self.assertEqual(version.pk, resolved[1].pk)
        # collision fatal
        from vvl.aliases import AliasCollision
        with self.assertRaises(AliasCollision):
            aliases.register_alias(
                VvlAliasMapping.AliasKind.LEGACY_DOCUMENT_ID,
                'doc:vasto.42', self.doc, version)

    def test_version_numbering(self):
        v1 = services.create_version(self.doc, files=[io.BytesIO(b'a')])
        v2 = services.create_version(self.doc, files=[io.BytesIO(b'b')])
        self.assertEqual(1, v1.version_number)
        self.assertEqual(2, v2.version_number)

    def test_ingestion_state_idempotent_shape(self):
        version = services.create_version(
            self.doc, files=[io.BytesIO(b'data')])
        s1, c1 = VvlSparkIngestionState.objects.get_or_create(
            version=version, index_version_id='idxver:spark.1')
        s2, c2 = VvlSparkIngestionState.objects.get_or_create(
            version=version, index_version_id='idxver:spark.1')
        self.assertTrue(c1)
        self.assertFalse(c2)
        self.assertEqual(s1.pk, s2.pk)

class OutboxDrainTest(TestCase):
    """drain_outbox with a fake Redis client — no live Redis needed."""

    def setUp(self):
        self.user = User.objects.create_user(username='drain', password='x')
        self.doc = services.create_document(title='D', owner=self.user)
        self.version = services.create_version(
            self.doc, files=[io.BytesIO(b'data')])
        services.store_canonical(self.version, _vector_doc())
        services.mark_ready(self.version)
        services.emit_access_changed(self.version)

    def test_drain_publishes_control_before_content(self):
        from unittest.mock import patch, MagicMock
        from vvl import outbox
        fake = MagicMock()
        order = []
        def xadd(stream, fields, **kw):
            order.append(stream)
            return '1-0'
        fake.xadd.side_effect = xadd
        with patch('vvl.outbox._redis', return_value=fake):
            result = outbox.drain_outbox()
        self.assertEqual({'published': 2, 'failed': 0, 'dlq': 0}, result)
        self.assertEqual(
            [outbox.STREAM_CONTROL, outbox.STREAM_CONTENT], order)
        # rows marked published
        self.assertEqual(0, VvlOutboxEvent.objects.filter(
            status=VvlOutboxEvent.Status.PENDING).count())
        # wire payload validates against events schema
        import json as _json
        from vvl.canonical import events_schema
        import jsonschema
        sent = [_json.loads(c.args[1]['event'])
                for c in fake.xadd.call_args_list]
        for env in sent:
            jsonschema.validate(env, events_schema())
