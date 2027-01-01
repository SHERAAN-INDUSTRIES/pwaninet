"""SARA-C01 contract regression tests — F-01, F-03, F-08, F-09.

Exercises the REAL authenticated paths that the Phase-1 suite missed:
service token + Spark delegation (delegated user), service token +
X-VVL-Indexer (service-scoped indexer), contract-shaped resolve targets,
and the ingestion ack contract.
"""

import io
import json
from pathlib import Path

from django.contrib.auth import get_user_model
from django.contrib.sessions.backends.db import SessionStore
from django.test import TestCase, override_settings
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from pwanimate.services import spark_delegation as delegation
from users.models import ServiceAccount
from vvl import services, storage
from vvl.models import (VvlDocument, VvlDocumentVersion,
                        VvlSparkIngestionState)
from vvl.ids import mint_document_id, mint_version_id

User = get_user_model()
FIXTURE = (Path(__file__).parent / 'fixtures' / 'canonical-hash-vectors.json')
CAP_URL = '/api/v1/vvl/spark/capabilities/{cap}/'
ACK_URL = '/api/v1/vvl/spark/ingestion/ack/'


def _vector_doc():
    return json.loads(FIXTURE.read_text())['vectors'][0]['doc']


def _delegation_for(user, scopes=None):
    """Mint a real delegation token anchored to a live session."""
    session = SessionStore()
    session['_auth_user_id'] = str(user.pk)
    session.create()
    return delegation.issue_delegation_token(
        user, session=session, scopes=scopes)['token']


@override_settings(
    VVL_SPARK_ENABLED=True,
    VVL_SPARK_SERVICE_ACCOUNTS='spark-cli',
    MEDIA_ROOT='/tmp/vvl-test-media')
class SparkAuthBase(TestCase):
    """Shared fixtures: service account, users, ready public document."""

    def setUp(self):
        storage.reset_storage_cache()
        self.owner = User.objects.create_user(username='own', password='x')
        self.user = User.objects.create_user(username='student', password='x')
        self.outsider = User.objects.create_user(username='outsider', password='x')
        svc_user = User.objects.create_user(username='spark_svc', password=None)
        svc_user.set_unusable_password()
        svc_user.save()
        ServiceAccount.objects.create(
            user=svc_user, name='spark-cli', is_active=True)
        self.svc_token = Token.objects.create(user=svc_user)
        self.plain_token = Token.objects.create(user=self.user)

        self.doc = services.create_document(
            title='Chemistry', owner=self.owner, visibility='public')
        self.version = services.create_version(
            self.doc, files=[io.BytesIO(b'data')])
        services.store_canonical(self.version, _vector_doc())
        services.mark_ready(self.version)
        if self.doc.visibility == 'public':
            self.doc.moderation_state = VvlDocument.ModerationState.APPROVED
            self.doc.save(update_fields=['moderation_state'])

    # -- clients ---------------------------------------------------------

    def _delegated(self, user=None, app='spark', token=None):
        c = APIClient()
        c.credentials(
            HTTP_AUTHORIZATION=f'Token {(token or self.svc_token).key}',
            HTTP_X_SPARK_APP=app,
            HTTP_X_SPARK_DELEGATION=_delegation_for(user or self.user))
        return c

    def _indexer(self, token=None, indexer='service'):
        c = APIClient()
        c.credentials(
            HTTP_AUTHORIZATION=f'Token {(token or self.svc_token).key}',
            HTTP_X_SPARK_APP='spark',
            HTTP_X_VVL_INDEXER=indexer)
        return c

    def _post_cap(self, client, cap, payload):
        return client.post(CAP_URL.format(cap=cap), payload, format='json')


class CapabilityAuthTest(SparkAuthBase):
    """F-01: permission layer must see the URL capability."""

    def test_delegated_list_ok(self):
        r = self._post_cap(self._delegated(), 'documents.list', {})
        self.assertEqual(200, r.status_code, r.content)
        self.assertEqual('ok', r.json()['status'])

    def test_delegated_resolve_ok(self):
        r = self._post_cap(self._delegated(), 'documents.resolve', {
            'contract_version': '2.0',
            'target': {'by': 'document_id',
                       'document_id': mint_document_id(self.doc.pk)}})
        self.assertEqual(200, r.status_code, r.content)
        self.assertEqual(mint_document_id(self.doc.pk),
                         r.json()['payload']['document']['document_id'])

    def test_indexer_list_ok(self):
        r = self._post_cap(self._indexer(), 'documents.list', {})
        self.assertEqual(200, r.status_code, r.content)

    def test_indexer_resolve_ok(self):
        r = self._post_cap(self._indexer(), 'documents.resolve', {
            'target': {'by': 'document_id',
                       'document_id': mint_document_id(self.doc.pk)}})
        self.assertEqual(200, r.status_code, r.content)

    def test_indexer_rejected_for_non_indexer_capability(self):
        # documents.retrieve is not in INDEXER_CAPABILITIES… it IS in the
        # set; use a capability outside it: none exist in SCOPE — verify
        # the mechanism with an unsupported capability name instead.
        r = self._post_cap(self._indexer(), 'documents.bogus', {})
        self.assertIn(r.status_code, (400, 403))

    def test_invalid_service_token_rejected(self):
        c = APIClient()
        c.credentials(HTTP_AUTHORIZATION='Token deadbeef',
                      HTTP_X_SPARK_APP='spark',
                      HTTP_X_VVL_INDEXER='service')
        r = self._post_cap(c, 'documents.list', {})
        self.assertIn(r.status_code, (401, 403))

    def test_missing_delegation_rejected(self):
        c = APIClient()
        c.credentials(HTTP_AUTHORIZATION=f'Token {self.svc_token.key}',
                      HTTP_X_SPARK_APP='spark')
        r = self._post_cap(c, 'documents.list', {})
        self.assertIn(r.status_code, (401, 403))

    def test_wrong_app_rejected(self):
        r = self._post_cap(self._delegated(app='other'), 'documents.list', {})
        self.assertIn(r.status_code, (401, 403))

    def test_disabled_flag_rejects(self):
        with override_settings(VVL_SPARK_ENABLED=False):
            r = self._post_cap(self._delegated(), 'documents.list', {})
        self.assertIn(r.status_code, (401, 403))

    def test_delegation_scope_enforced(self):
        # Token with only academic:read lacks documents:read.
        tok = _delegation_for(self.user, scopes=['academic:read'])
        c = APIClient()
        c.credentials(
            HTTP_AUTHORIZATION=f'Token {self.svc_token.key}',
            HTTP_X_SPARK_APP='spark',
            HTTP_X_SPARK_DELEGATION=tok)
        r = self._post_cap(c, 'documents.list', {})
        self.assertIn(r.status_code, (401, 403))


class ResolveContractTest(SparkAuthBase):
    """F-03: contract-shaped target.by resolution."""

    def _resolve(self, target, version=None, user=None):
        payload = {'contract_version': '2.0', 'target': target}
        if version is not None:
            payload['version'] = version
        return self._post_cap(self._delegated(user), 'documents.resolve',
                              payload)

    def test_by_document_id(self):
        r = self._resolve({'by': 'document_id',
                           'document_id': mint_document_id(self.doc.pk)})
        self.assertEqual(200, r.status_code, r.content)
        doc = r.json()['payload']['document']
        self.assertEqual('provider:vvl', doc['provider_id'])
        self.assertEqual(mint_version_id(self.version.pk),
                         doc['document_version_id'])
        self.assertEqual(3 - 2, doc['version_number'])  # ==1

    def test_by_share_ref(self):
        r = self._resolve({'by': 'share_ref',
                           'share_ref': str(self.doc.share_ref)})
        self.assertEqual(200, r.status_code, r.content)
        self.assertEqual(mint_document_id(self.doc.pk),
                         r.json()['payload']['document']['document_id'])

    def test_by_share_ref_invalid(self):
        r = self._resolve({'by': 'share_ref',
                           'share_ref': '00000000-0000-0000-0000-000000000000'})
        self.assertEqual(404, r.status_code)
        self.assertEqual('not_found', r.json()['error']['code'])

    def test_by_title_unique(self):
        r = self._resolve({'by': 'title', 'title': 'Chemistry'})
        self.assertEqual(200, r.status_code, r.content)

    def test_by_title_ambiguous(self):
        services.create_document(title='Chemistry 2', owner=self.owner,
                                 visibility='public')
        r = self._resolve({'by': 'title', 'title': 'Chemistry'})
        self.assertEqual(409, r.status_code)
        self.assertEqual('ambiguous', r.json()['error']['code'])

    def test_by_locator_with_document_id(self):
        r = self._resolve({'by': 'locator',
                           'document_id': mint_document_id(self.doc.pk),
                           'page': 3})
        self.assertEqual(200, r.status_code, r.content)

    def test_by_locator_with_share_ref_unlisted(self):
        self.doc.visibility = 'unlisted'
        self.doc.save()
        r = self._resolve({'by': 'locator',
                           'share_ref': str(self.doc.share_ref)})
        self.assertEqual(200, r.status_code, r.content)

    def test_missing_target_rejected(self):
        r = self._post_cap(self._delegated(), 'documents.resolve', {})
        self.assertEqual(400, r.status_code)

    def test_malformed_target_rejected(self):
        r = self._resolve({'by': 'bogus'})
        self.assertEqual(400, r.status_code)
        r = self._resolve('not-a-dict')
        self.assertEqual(400, r.status_code)

    def test_version_pin_latest_and_version(self):
        v2 = services.create_version(self.doc, files=[io.BytesIO(b'data2')])
        services.store_canonical(v2, _vector_doc())
        services.mark_ready(v2)
        # latest → v2
        r = self._resolve({'by': 'document_id',
                           'document_id': mint_document_id(self.doc.pk)})
        self.assertEqual(mint_version_id(v2.pk),
                         r.json()['payload']['document']['document_version_id'])
        # pin version → v1 explicitly
        r = self._resolve(
            {'by': 'document_id',
             'document_id': mint_document_id(self.doc.pk)},
            version={'pin': 'version',
                     'document_version_id': mint_version_id(self.version.pk)})
        self.assertEqual(mint_version_id(self.version.pk),
                         r.json()['payload']['document']['document_version_id'])
        # unknown version pin → not_found
        r = self._resolve(
            {'by': 'document_id',
             'document_id': mint_document_id(self.doc.pk)},
            version={'pin': 'version',
                     'document_version_id': 'docver:vvl.999999'})
        self.assertEqual(404, r.status_code)

    def test_unlisted_denied_without_share_ref(self):
        """F-09 via contract path: document_id target can't read unlisted."""
        self.doc.visibility = 'unlisted'
        self.doc.save()
        r = self._resolve({'by': 'document_id',
                           'document_id': mint_document_id(self.doc.pk)})
        self.assertEqual(404, r.status_code)
        # but the owner can
        r = self._resolve({'by': 'document_id',
                           'document_id': mint_document_id(self.doc.pk)},
                          user=self.owner)
        self.assertEqual(200, r.status_code, r.content)

    def test_unlisted_via_share_ref_for_outsider(self):
        self.doc.visibility = 'unlisted'
        self.doc.save()
        r = self._resolve({'by': 'share_ref',
                           'share_ref': str(self.doc.share_ref)},
                          user=self.outsider)
        self.assertEqual(200, r.status_code, r.content)

    def test_unauthorized_document_sanitized(self):
        self.doc.visibility = 'private'
        self.doc.save()
        r = self._resolve({'by': 'document_id',
                           'document_id': mint_document_id(self.doc.pk)})
        self.assertEqual(404, r.status_code)
        self.assertEqual('not_found', r.json()['error']['code'])

    def test_alias_resolution(self):
        from vvl import aliases
        from vvl.models import VvlAliasMapping
        aliases.register_alias(
            VvlAliasMapping.AliasKind.LEGACY_DOCUMENT_ID,
            'doc:vasto.77', self.doc, self.version, audit_note='t')
        r = self._resolve({'by': 'document_id',
                           'document_id': 'doc:vasto.77'})
        self.assertEqual(200, r.status_code, r.content)
        self.assertEqual(mint_document_id(self.doc.pk),
                         r.json()['payload']['document']['document_id'])

    def test_unknown_document(self):
        r = self._resolve({'by': 'document_id',
                           'document_id': 'doc:vvl.999999'})
        self.assertEqual(404, r.status_code)


class AckContractTest(SparkAuthBase):
    """F-08: ingestion ack contract conformance."""

    def _ack(self, **over):
        body = {
            'document_version_id': mint_version_id(self.version.pk),
            'canonical_document_hash': self.version.canonical_document_hash,
            'index_version_id': 'idxver:spark.77',
            'status': 'complete',
            'indexed_elements': 10, 'chunks': 3, 'embedded_chunks': 3,
            'failed_embeddings': 0,
            'indexed_at': '2026-12-17T10:04:31Z',
        }
        body.update(over)
        return APIClient().post(
            ACK_URL, body, format='json',
            HTTP_AUTHORIZATION=f'Token {self.svc_token.key}')

    def test_mark_ready_created_announced_state(self):
        state = VvlSparkIngestionState.objects.get(
            version=self.version, index_version_id='')
        self.assertEqual(VvlSparkIngestionState.AckStatus.ANNOUNCED,
                         state.ack_status)
        self.assertEqual(self.version.canonical_document_hash,
                         state.announced_hash)

    def test_complete_ack_accepted(self):
        r = self._ack()
        self.assertEqual(200, r.status_code, r.content)
        body = r.json()
        self.assertTrue(body['recorded'])
        self.assertTrue(body['ack_id'].startswith('ack:vvl.'))
        self.assertEqual('acked', body['state'])
        st = VvlSparkIngestionState.objects.get(
            version=self.version, index_version_id='idxver:spark.77')
        self.assertEqual(VvlSparkIngestionState.AckStatus.ACKED,
                         st.ack_status)
        self.assertEqual(10, st.indexed_diagnostics['indexed_elements'])
        self.assertEqual(3, st.indexed_diagnostics['chunks'])
        # The announce ledger row (index_version_id='') must settle too —
        # reconcile_ingestion treats a forever-ANNOUNCED row as unacked
        # drift and would re-announce the version on every pass.
        announce = VvlSparkIngestionState.objects.get(
            version=self.version, index_version_id='')
        self.assertEqual(VvlSparkIngestionState.AckStatus.ACKED,
                         announce.ack_status)
        self.assertIsNotNone(announce.acked_at)

    def test_invalid_status_rejected(self):
        r = self._ack(status='bogus')
        self.assertEqual(400, r.status_code)
        r = self._ack(status='acked')  # non-contract value
        self.assertEqual(400, r.status_code)

    def test_missing_hash_rejected(self):
        r = self._ack(canonical_document_hash='')
        self.assertEqual(400, r.status_code)
        body = {'document_version_id': mint_version_id(self.version.pk),
                'index_version_id': 'idxver:spark.77', 'status': 'complete'}
        r = APIClient().post(ACK_URL, body, format='json',
                             HTTP_AUTHORIZATION=f'Token {self.svc_token.key}')
        self.assertEqual(400, r.status_code)

    def test_hash_mismatch_rejected(self):
        r = self._ack(canonical_document_hash='sha256:' + '0' * 64)
        self.assertEqual(409, r.status_code)
        self.assertEqual('hash_mismatch', r.json()['error']['code'])

    def test_duplicate_ack_idempotent(self):
        r1 = self._ack()
        r2 = self._ack()
        self.assertEqual(r1.json()['ack_id'], r2.json()['ack_id'])
        self.assertEqual(1, VvlSparkIngestionState.objects.filter(
            version=self.version, index_version_id='idxver:spark.77').count())

    def test_unknown_version_404(self):
        r = self._ack(document_version_id='docver:vvl.999999')
        self.assertEqual(404, r.status_code)

    def test_partial_and_failed_statuses(self):
        r = self._ack(status='partial', index_version_id='idxver:spark.78')
        self.assertEqual(200, r.status_code)
        self.assertEqual('partial', r.json()['state'])
        # Non-complete acks must NOT settle the announce ledger — the
        # ingestion is still in flight or failed and reconcile should
        # keep the version eligible for re-announcement.
        announce = VvlSparkIngestionState.objects.get(
            version=self.version, index_version_id='')
        self.assertEqual(VvlSparkIngestionState.AckStatus.ANNOUNCED,
                         announce.ack_status)
        self.assertIsNone(announce.acked_at)
        r = self._ack(status='failed', index_version_id='idxver:spark.79',
                      error={'class': 'EmbedError', 'message': 'boom',
                             'retryable': True})
        self.assertEqual(200, r.status_code)
        self.assertEqual('failed', r.json()['state'])

    def test_ack_does_not_mutate_canonical_content(self):
        before = VvlDocumentVersion.objects.get(pk=self.version.pk)
        h = before.canonical_document_hash
        self._ack(status='failed', index_version_id='idxver:spark.80')
        after = VvlDocumentVersion.objects.get(pk=self.version.pk)
        self.assertEqual(h, after.canonical_document_hash)
        self.assertEqual(VvlDocumentVersion.Status.READY, after.status)
