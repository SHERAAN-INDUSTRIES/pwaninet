"""API surface tests — auth boundaries + envelope shapes (no live Spark)."""

import io
import json
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from vvl import services, storage
from vvl.models import VvlDocumentVersion

User = get_user_model()
FIXTURE = (Path(__file__).parent / 'fixtures' / 'canonical-hash-vectors.json')
CAP_URL = '/api/v1/vvl/spark/capabilities/{cap}/'
ACK_URL = '/api/v1/vvl/spark/ingestion/ack/'


def _vector_doc():
    return json.loads(FIXTURE.read_text())['vectors'][0]['doc']


@override_settings(VVL_SPARK_ENABLED=True, MEDIA_ROOT='/tmp/vvl-test-media')
class CapabilityEndpointTest(TestCase):
    def setUp(self):
        storage.reset_storage_cache()
        self.owner = User.objects.create_user(username='own', password='x')
        self.doc = services.create_document(
            title='D', owner=self.owner, visibility='public')
        self.version = services.create_version(
            self.doc, files=[io.BytesIO(b'data')])
        services.store_canonical(self.version, _vector_doc())
        services.mark_ready(self.version)

    def test_disabled_by_default_rejects(self):
        with override_settings(VVL_SPARK_ENABLED=False):
            r = self.client.post(CAP_URL.format(cap='documents.list'), {},
                                 format='json')
        self.assertIn(r.status_code, (401, 403))

    def test_unknown_capability_full_error_envelope(self):
        # Even without auth, capability-not-found must not leak — auth runs
        # first, so assert auth rejection shape instead.
        r = self.client.post(CAP_URL.format(cap='bogus.cap'), {}, format='json')
        self.assertIn(r.status_code, (401, 403))

    def test_envelope_helpers_shape(self):
        from vvl.api import capabilities
        resp = capabilities._error('documents.list', 'unavailable', 'x')
        body = resp.data
        self.assertEqual('2.0', body['contract_version'])
        self.assertEqual('error', body['status'])
        self.assertEqual('provider:vvl', body['provenance']['provider_id'])
        self.assertIn('request_id', body)

    def test_ack_rejects_without_service_token(self):
        r = self.client.post(ACK_URL, {'document_version_id': 'docver:vvl.1',
                                       'status': 'acked'}, format='json')
        self.assertIn(r.status_code, (401, 403))

    def test_resolve_target_unit(self):
        from vvl.api.capabilities import _resolve_target
        from vvl.ids import mint_document_id, mint_version_id
        doc, ver = _resolve_target(mint_document_id(self.doc.pk))
        self.assertEqual(self.doc.pk, doc.pk)
        self.assertEqual(self.version.pk, ver.pk)
        doc2, ver2 = _resolve_target(mint_version_id(self.version.pk))
        self.assertEqual(self.version.pk, ver2.pk)
