"""WP-F2.3: ``access.indexing_eligible`` — the Django-side ingestion
visibility gate.

Single predicate deciding whether a READY version may enter the Spark
index at all (never per-user readability — that stays with
``iter_retrievable_versions`` / ``VvlAccessPolicy``). Covered here:

- READY + spark_eligible baseline;
- non-READY / non-eligible versions rejected;
- deleted document or version rejected;
- quarantined / removed moderation rejected for ANY visibility;
- public + non-approved moderation rejected (approved-publication gate);
- private/unlisted/restricted index regardless of review state;
- ``events.ready_payload`` carries the gate inputs and validates
  against ``vvl-events/1.0``;
- ``reconcile_ingestion`` skips ineligible versions.
"""

import io
import json
from pathlib import Path

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from vvl import access, events, services, storage
from vvl.canonical import events_schema
from vvl.models import VvlDocument, VvlDocumentVersion, VvlOutboxEvent

User = get_user_model()
FIXTURE = (Path(__file__).parent / 'fixtures' / 'canonical-hash-vectors.json')


def _vector_doc():
    return json.loads(FIXTURE.read_text())['vectors'][0]['doc']


@override_settings(MEDIA_ROOT='/tmp/vvl-test-media-elig')
class IndexingEligibleTest(TestCase):
    def setUp(self):
        storage.reset_storage_cache()
        self.owner = User.objects.create_user(username='elig-owner',
                                              password='x')

    def _version(self, visibility='private', owner=None,
                 moderation='unreviewed', mark_ready=True,
                 spark_eligible=True):
        doc = services.create_document(
            title='Elig', owner=owner, visibility=visibility)
        version = services.create_version(
            doc, files=[io.BytesIO(b'data')])
        # WP-F2.7: approve after the version exists — creating a version
        # on an approved document resets it to review.
        doc.moderation_state = moderation
        doc.save(update_fields=['moderation_state'])
        version.spark_eligible = spark_eligible
        version.save(update_fields=['spark_eligible'])
        services.store_canonical(version, _vector_doc())
        if mark_ready:
            services.mark_ready(version)
        return doc, version

    # -- baseline -------------------------------------------------------

    def test_private_unreviewed_ready_is_eligible(self):
        _, ver = self._version()
        self.assertTrue(access.indexing_eligible(ver))

    def test_public_approved_is_eligible(self):
        _, ver = self._version(visibility='public',
                               moderation='approved')
        self.assertTrue(access.indexing_eligible(ver))

    def test_public_unreviewed_rejected(self):
        _, ver = self._version(visibility='public',
                               moderation='unreviewed')
        self.assertFalse(access.indexing_eligible(ver))

    def test_unlisted_unreviewed_is_eligible(self):
        # Only `public` carries the approved-publication gate; other
        # visibilities index and rely on the retrieval allowlist.
        _, ver = self._version(visibility='unlisted',
                               moderation='unreviewed')
        self.assertTrue(access.indexing_eligible(ver))

    # -- moderation -----------------------------------------------------

    def test_quarantined_rejected_for_private(self):
        _, ver = self._version(moderation='quarantined')
        self.assertFalse(access.indexing_eligible(ver))

    def test_quarantined_rejected_for_public_approved_attempt(self):
        _, ver = self._version(visibility='public',
                               moderation='quarantined')
        self.assertFalse(access.indexing_eligible(ver))

    def test_removed_rejected(self):
        _, ver = self._version(moderation='removed')
        self.assertFalse(access.indexing_eligible(ver))

    # -- lifecycle / version state --------------------------------------

    def test_deleted_document_rejected(self):
        doc, ver = self._version()
        doc.status = VvlDocument.LifecycleStatus.DELETED
        doc.save(update_fields=['status'])
        self.assertFalse(access.indexing_eligible(ver))

    def test_deleted_version_rejected(self):
        _, ver = self._version()
        ver.status = VvlDocumentVersion.Status.DELETED
        ver.save(update_fields=['status'])
        self.assertFalse(access.indexing_eligible(ver))

    def test_unpublished_version_rejected(self):
        _, ver = self._version()
        ver.status = VvlDocumentVersion.Status.UNPUBLISHED
        ver.save(update_fields=['status'])
        self.assertFalse(access.indexing_eligible(ver))

    def test_non_ready_version_rejected(self):
        _, ver = self._version(mark_ready=False)
        self.assertFalse(access.indexing_eligible(ver))

    def test_spark_ineligible_version_rejected(self):
        _, ver = self._version(spark_eligible=False)
        self.assertFalse(access.indexing_eligible(ver))

    # -- payload contract ------------------------------------------------

    def test_ready_payload_carries_gate_inputs_and_validates(self):
        import jsonschema
        doc, ver = self._version(visibility='public',
                                 moderation='approved')
        payload = events.ready_payload(ver)
        for field in ('visibility', 'moderation_state',
                      'document_lifecycle'):
            self.assertIn(field, payload)
        self.assertEqual(payload['visibility'], 'public')
        self.assertEqual(payload['moderation_state'], 'approved')
        self.assertEqual(payload['document_lifecycle'], 'ready')
        # Full envelope must validate against vvl-events/1.0.
        env = events.build_envelope('document.version.ready', ver, payload)
        jsonschema.validate(env, events_schema())

    # -- reconcile mirrors the predicate ---------------------------------

    def test_reconcile_skips_public_unapproved(self):
        from vvl.reconcile import reconcile_ingestion
        from vvl.models import (VvlSparkIngestionState, VvlOutboxEvent)
        doc, ver = self._version(visibility='public',
                                 moderation='unreviewed')
        VvlSparkIngestionState.objects.filter(version=ver).delete()
        before = VvlOutboxEvent.objects.filter(
            event_type='document.version.ready').count()
        stats = reconcile_ingestion()
        self.assertEqual(0, stats['announced'])
        self.assertEqual(before, VvlOutboxEvent.objects.filter(
            event_type='document.version.ready').count())
        self.assertFalse(VvlSparkIngestionState.objects.filter(
            version=ver).exists())
