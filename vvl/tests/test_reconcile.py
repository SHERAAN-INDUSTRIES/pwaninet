import io
import json
from pathlib import Path

from django.test import TestCase, override_settings
from django.utils import timezone
from datetime import timedelta

from vvl import services, storage
from vvl.models import (VvlDocument, VvlDocumentVersion,
                        VvlOutboxEvent, VvlSparkIngestionState)
from vvl.ids import mint_version_id

FIXTURE = (Path(__file__).parent / 'fixtures' / 'canonical-hash-vectors.json')


def _vector_doc():
    return json.loads(FIXTURE.read_text())['vectors'][0]['doc']


@override_settings(MEDIA_ROOT='/tmp/vvl-test-media')
class ReconcileIngestionTest(TestCase):
    def setUp(self):
        storage.reset_storage_cache()
        from django.contrib.auth import get_user_model
        User = get_user_model()
        self.user = User.objects.create_user(username='recon-owner', password='x')
        self.doc = services.create_document(
            title='Recon Doc', owner=self.user, visibility='public')
        self.version = services.create_version(
            self.doc, files=[io.BytesIO(b'data')])
        # WP-F2.7: approve after the version exists — creating a version
        # on an approved document resets it to review.
        # Public documents must be moderation-approved before they are
        # indexing-eligible — mirror that here.
        self.doc.moderation_state = VvlDocument.ModerationState.APPROVED
        self.doc.save(update_fields=['moderation_state'])
        services.store_canonical(self.version, _vector_doc())
        services.mark_ready(self.version)

    def test_missing_state_gets_announced_and_emits_ready(self):
        # remove the announced state created by mark_ready
        VvlSparkIngestionState.objects.filter(version=self.version).delete()
        from vvl.reconcile import reconcile_ingestion
        stats = reconcile_ingestion()
        self.assertEqual(1, stats['announced'])
        state = VvlSparkIngestionState.objects.get(
            version=self.version, index_version_id='')
        self.assertEqual(VvlSparkIngestionState.AckStatus.ANNOUNCED,
                         state.ack_status)
        # mark_ready already emitted one ready event; reconcile emits another
        self.assertEqual(2, VvlOutboxEvent.objects.filter(
            event_type='document.version.ready').count())

    def test_stale_announced_is_reannounced(self):
        state = VvlSparkIngestionState.objects.get(
            version=self.version, index_version_id='')
        state.announced_at = timezone.now() - timedelta(hours=2)
        state.save(update_fields=['announced_at'])
        # count existing ready events
        before = VvlOutboxEvent.objects.filter(
            event_type='document.version.ready').count()
        from vvl.reconcile import reconcile_ingestion
        stats = reconcile_ingestion()
        self.assertEqual(1, stats['reannounced'])
        after = VvlOutboxEvent.objects.filter(
            event_type='document.version.ready').count()
        self.assertEqual(before + 1, after)

    def test_hash_drift_reannounces(self):
        state = VvlSparkIngestionState.objects.get(
            version=self.version, index_version_id='')
        state.announced_hash = 'sha256:' + '0' * 64
        state.save(update_fields=['announced_hash'])
        from vvl.reconcile import reconcile_ingestion
        stats = reconcile_ingestion()
        self.assertEqual(1, stats['hash_reannounced'])

    def test_hash_drift_on_acked_reopens_announce(self):
        # A settled (ACKED) announce ledger row whose announced hash no
        # longer matches must be re-announced AND reopened to ANNOUNCED,
        # otherwise the next ack can never settle it again.
        state = VvlSparkIngestionState.objects.get(
            version=self.version, index_version_id='')
        state.ack_status = VvlSparkIngestionState.AckStatus.ACKED
        state.acked_at = timezone.now()
        state.announced_hash = 'sha256:' + '0' * 64
        state.save(update_fields=['ack_status', 'acked_at',
                                  'announced_hash'])
        from vvl.reconcile import reconcile_ingestion
        stats = reconcile_ingestion()
        self.assertEqual(1, stats['hash_reannounced'])
        state.refresh_from_db()
        self.assertEqual(VvlSparkIngestionState.AckStatus.ANNOUNCED,
                         state.ack_status)
        self.assertIsNone(state.acked_at)
        self.assertEqual(self.version.canonical_document_hash,
                         state.announced_hash)

    def test_acked_state_not_reannounced(self):
        state = VvlSparkIngestionState.objects.get(
            version=self.version, index_version_id='')
        state.ack_status = VvlSparkIngestionState.AckStatus.ACKED
        state.save(update_fields=['ack_status'])
        from vvl.reconcile import reconcile_ingestion
        stats = reconcile_ingestion()
        self.assertEqual(0, stats['reannounced'])
        self.assertEqual(0, stats['announced'])
        self.assertEqual(0, stats['hash_reannounced'])

    def test_deleted_document_excluded(self):
        self.doc.status = VvlDocument.LifecycleStatus.DELETED
        self.doc.save()
        # mark version ready already; reconcile should skip deleted docs
        from vvl.reconcile import reconcile_ingestion
        stats = reconcile_ingestion()
        self.assertEqual(0, stats['scanned'])
