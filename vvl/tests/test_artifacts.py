"""Canonical artifact retrieval endpoint tests (WP-A).

Exercises the real authenticated paths: service token + indexer
identity, service token + delegated user, and every failure boundary —
unknown/malformed IDs, unready versions, missing canonical rows,
integrity drift, disabled flag, and artifact-type validation.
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
from vvl import hashing, services, storage
from vvl.ids import mint_version_id
from vvl.models import (VvlCanonicalDocument, VvlDocument,
                        VvlDocumentVersion)

User = get_user_model()
FIXTURE = (Path(__file__).parent / 'fixtures' / 'canonical-hash-vectors.json')


def _vector_doc():
    return json.loads(FIXTURE.read_text())['vectors'][0]['doc']


def _canonical_for(title):
    """Fixture canonical doc retitled + rehashed (distinct content hash)."""
    import copy
    doc = copy.deepcopy(_vector_doc())
    doc['document']['title'] = title
    doc['document']['canonical_document_hash'] = (
        hashing.canonical_document_hash(doc))
    return doc


def _delegation_for(user, scopes=None):
    session = SessionStore()
    session['_auth_user_id'] = str(user.pk)
    session.create()
    return delegation.issue_delegation_token(
        user, session=session, scopes=scopes)['token']


def _artifact_url(docver_id, **params):
    url = f'/api/v1/vvl/spark/documents/{docver_id}/canonical/'
    if params:
        from urllib.parse import urlencode
        url += '?' + urlencode(params)
    return url


@override_settings(
    VVL_SPARK_ENABLED=True,
    VVL_SPARK_SERVICE_ACCOUNTS='spark-cli',
    MEDIA_ROOT='/tmp/vvl-test-media')
class CanonicalArtifactBase(TestCase):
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
        self.docver_id = mint_version_id(self.version.pk)

    def _indexer(self, token=None, indexer='service', app='spark'):
        c = APIClient()
        c.credentials(
            HTTP_AUTHORIZATION=f'Token {(token or self.svc_token).key}',
            HTTP_X_SPARK_APP=app,
            HTTP_X_VVL_INDEXER=indexer)
        return c

    def _delegated(self, user=None, app='spark', token=None):
        c = APIClient()
        c.credentials(
            HTTP_AUTHORIZATION=f'Token {(token or self.svc_token).key}',
            HTTP_X_SPARK_APP=app,
            HTTP_X_SPARK_DELEGATION=_delegation_for(user or self.user))
        return c


class AuthorizedRetrievalTest(CanonicalArtifactBase):
    def test_indexer_gets_canonical(self):
        r = self._indexer().get(_artifact_url(self.docver_id))
        self.assertEqual(200, r.status_code, r.content)
        body = json.loads(r.content)
        self.assertEqual('vvl-canonical/1.0', body['schema'])
        # Fixture canonical carries its own baked docver id; the served
        # row is identified by the request URL + hash headers instead.
        self.assertTrue(
            body['document']['document_version_id'].startswith('docver:vvl.'))
        self.assertEqual(
            self.version.canonical_document_hash,
            body['document']['canonical_document_hash'])
        self.assertEqual(
            self.version.canonical_document_hash,
            r['X-VVL-Canonical-Hash'])
        self.assertEqual('vvl-canonical/1.0', r['X-VVL-Schema-Version'])
        self.assertIn('elements', body)
        self.assertIn('sections', body)
        self.assertIn('pages', body)

    def test_delegated_user_gets_canonical_for_public_doc(self):
        r = self._delegated().get(_artifact_url(self.docver_id))
        self.assertEqual(200, r.status_code, r.content)

    def test_response_is_cache_private_no_store(self):
        r = self._indexer().get(_artifact_url(self.docver_id))
        self.assertIn('no-store', r['Cache-Control'])

    def test_no_storage_paths_leak(self):
        r = self._indexer().get(_artifact_url(self.docver_id))
        text = r.content.decode()
        self.assertNotIn('vvl-private', text)
        self.assertNotIn('storage_key', text.split('"assets"')[0]
                         if '"assets"' in text else text)
        self.assertNotIn('/tmp/', text)


class AuthenticationTest(CanonicalArtifactBase):
    def test_disabled_flag_rejects(self):
        with override_settings(VVL_SPARK_ENABLED=False):
            r = self._indexer().get(_artifact_url(self.docver_id))
        self.assertIn(r.status_code, (401, 403))

    def test_no_credentials_rejected(self):
        r = APIClient().get(_artifact_url(self.docver_id))
        self.assertIn(r.status_code, (401, 403))

    def test_plain_user_token_rejected(self):
        r = self._indexer(token=self.plain_token).get(
            _artifact_url(self.docver_id))
        self.assertEqual(403, r.status_code)

    def test_wrong_service_account_rejected(self):
        other = User.objects.create_user(username='other_svc', password=None)
        other.set_unusable_password()
        other.save()
        ServiceAccount.objects.create(
            user=other, name='not-spark', is_active=True)
        tok = Token.objects.create(user=other)
        r = self._indexer(token=tok).get(_artifact_url(self.docver_id))
        self.assertEqual(403, r.status_code)

    def test_wrong_app_header_rejected(self):
        r = self._indexer(app='evil-app').get(_artifact_url(self.docver_id))
        self.assertEqual(403, r.status_code)

    def test_missing_indexer_and_delegation_rejected(self):
        c = APIClient()
        c.credentials(
            HTTP_AUTHORIZATION=f'Token {self.svc_token.key}',
            HTTP_X_SPARK_APP='spark')
        r = c.get(_artifact_url(self.docver_id))
        self.assertIn(r.status_code, (401, 403))

    def test_delegation_scope_enforced(self):
        c = APIClient()
        c.credentials(
            HTTP_AUTHORIZATION=f'Token {self.svc_token.key}',
            HTTP_X_SPARK_APP='spark',
            HTTP_X_SPARK_DELEGATION=_delegation_for(
                self.user, scopes=['academic:read']))
        r = c.get(_artifact_url(self.docver_id))
        self.assertIn(r.status_code, (401, 403))


class IdentifierAndAccessTest(CanonicalArtifactBase):
    def test_unknown_version_404(self):
        r = self._indexer().get(_artifact_url('docver:vvl.999999'))
        self.assertEqual(404, r.status_code)
        self.assertEqual('not_found', r.json()['error']['code'])

    def test_wrong_id_kind_rejected(self):
        # doc: (document, not version) is not a valid artifact target.
        r = self._indexer().get(_artifact_url('doc:vvl.%d' % self.doc.pk))
        self.assertEqual(404, r.status_code)

    def test_malformed_ids_rejected(self):
        for bad in ('bogus', 'docver:vvl.', 'docver:vvl.abc',
                    'docver:vvl.1;DROP', 'vvl.2', 'docver:other.2'):
            r = self._indexer().get(_artifact_url(bad))
            self.assertEqual(404, r.status_code, bad)

    def test_non_numeric_pk_rejected(self):
        r = self._indexer().get(_artifact_url('docver:vvl.notanint'))
        self.assertEqual(404, r.status_code)

    def test_private_doc_delegated_outsider_gets_404(self):
        priv = services.create_document(
            title='Private', owner=self.owner, visibility='private')
        pv = services.create_version(priv, files=[io.BytesIO(b'x')])
        services.store_canonical(pv, _vector_doc())
        services.mark_ready(pv)
        r = self._delegated(user=self.outsider).get(
            _artifact_url(mint_version_id(pv.pk)))
        self.assertEqual(404, r.status_code)
        self.assertEqual('not_found', r.json()['error']['code'])

    def test_private_doc_owner_delegated_gets_200(self):
        priv = services.create_document(
            title='Private', owner=self.owner, visibility='private')
        pv = services.create_version(priv, files=[io.BytesIO(b'x')])
        services.store_canonical(pv, _vector_doc())
        services.mark_ready(pv)
        r = self._delegated(user=self.owner).get(
            _artifact_url(mint_version_id(pv.pk)))
        self.assertEqual(200, r.status_code, r.content)

    def test_cross_document_isolation(self):
        """Each docver id returns only its own canonical content."""
        other = services.create_document(
            title='Other', owner=self.owner, visibility='public')
        ov = services.create_version(other, files=[io.BytesIO(b'y')])
        services.store_canonical(ov, _canonical_for('Other'))
        services.mark_ready(ov)
        r1 = self._indexer().get(_artifact_url(self.docver_id))
        r2 = self._indexer().get(_artifact_url(mint_version_id(ov.pk)))
        self.assertEqual(
            r1.json()['document']['canonical_document_hash'],
            r1['X-VVL-Canonical-Hash'])
        self.assertNotEqual(
            r1['X-VVL-Canonical-Hash'], r2['X-VVL-Canonical-Hash'])
        self.assertEqual(
            _canonical_for('Other')['document']['canonical_document_hash'],
            r2['X-VVL-Canonical-Hash'])


class VersionStateTest(CanonicalArtifactBase):
    def test_pending_version_indexer_forbidden(self):
        pend = services.create_document(
            title='Pend', owner=self.owner, visibility='public')
        pv = services.create_version(pend, files=[io.BytesIO(b'z')])
        r = self._indexer().get(_artifact_url(mint_version_id(pv.pk)))
        self.assertEqual(403, r.status_code)
        self.assertEqual('forbidden', r.json()['error']['code'])

    def test_ready_without_canonical_returns_404(self):
        bare = services.create_document(
            title='Bare', owner=self.owner, visibility='public')
        bv = services.create_version(bare, files=[io.BytesIO(b'w')])
        services.mark_ready(bv)  # ready but no canonical row
        r = self._indexer().get(_artifact_url(mint_version_id(bv.pk)))
        self.assertEqual(404, r.status_code)
        self.assertEqual('canonical_unavailable', r.json()['error']['code'])

    def test_ineligible_version_indexer_forbidden(self):
        inel = services.create_document(
            title='Inel', owner=self.owner, visibility='public')
        iv = services.create_version(inel, files=[io.BytesIO(b'v')])
        services.store_canonical(iv, _vector_doc())
        services.mark_ready(iv)
        iv.spark_eligible = False
        iv.save(update_fields=['spark_eligible'])
        r = self._indexer().get(_artifact_url(mint_version_id(iv.pk)))
        self.assertEqual(403, r.status_code)


class ArtifactValidationTest(CanonicalArtifactBase):
    def test_invalid_artifact_type_rejected(self):
        for bad in ('structure', 'ir', 'original', 'metadata', '../x', '*'):
            r = self._indexer().get(
                _artifact_url(self.docver_id, artifact=bad))
            self.assertEqual(400, r.status_code, bad)
            self.assertEqual('invalid_request', r.json()['error']['code'])

    def test_explicit_canonical_artifact_param_ok(self):
        r = self._indexer().get(
            _artifact_url(self.docver_id, artifact='canonical'))
        self.assertEqual(200, r.status_code)


class IntegrityTest(CanonicalArtifactBase):
    def test_tampered_canonical_fails_closed(self):
        row = VvlCanonicalDocument.objects.get(version=self.version)
        doc = dict(row.canonical_json)
        doc['elements'] = doc.get('elements', []) + [
            {'element_id': 'el:injected', 'text': 'tampered'}]
        row.canonical_json = doc
        row.save(update_fields=['canonical_json'])
        r = self._indexer().get(_artifact_url(self.docver_id))
        self.assertEqual(500, r.status_code)
        self.assertEqual('integrity_error', r.json()['error']['code'])

    def test_hash_header_matches_recomputed(self):
        r = self._indexer().get(_artifact_url(self.docver_id))
        body = json.loads(r.content)
        self.assertEqual(
            hashing.canonical_document_hash(body),
            r['X-VVL-Canonical-Hash'])
