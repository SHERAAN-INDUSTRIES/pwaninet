"""WP-F2.1: retrieval allowlist resolution + capability tests.

Covers ``access.iter_retrievable_versions`` (the Django-authoritative
source for Spark's SQL docver filter) and the
``documents.authorized_versions`` capability endpoint, including the
15-scenario authorization matrix: public approved/unapproved, private
owner/grantee/stranger, expired+revoked grants, ownerless, quarantined,
non-ready versions and indexer-mode denial.
"""

import io
import json
from datetime import timedelta
from pathlib import Path

from django.contrib.auth import get_user_model
from django.contrib.sessions.backends.db import SessionStore
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from pwanimate.services import spark_delegation as delegation
from users.models import ServiceAccount
from vvl import access, services, storage
from vvl.ids import mint_document_id, mint_version_id
from vvl.models import (VvlAccessGrant, VvlDocument,
                        VvlDocumentVersion)

User = get_user_model()
FIXTURE = (Path(__file__).parent / 'fixtures' / 'canonical-hash-vectors.json')
CAP_URL = '/api/v1/vvl/spark/capabilities/{cap}/'


def _vector_doc():
    return json.loads(FIXTURE.read_text())['vectors'][0]['doc']


def _delegation_for(user, scopes=None):
    session = SessionStore()
    session['_auth_user_id'] = str(user.pk)
    session.create()
    return delegation.issue_delegation_token(
        user, session=session,
        scopes=scopes or ['documents:read'])['token']


def _ready_version(document, title='doc'):
    version = services.create_version(
        document, files=[io.BytesIO(b'data')])
    services.store_canonical(version, _vector_doc())
    services.mark_ready(version)
    return version


class RetrievableVersionsTest(TestCase):
    """access.iter_retrievable_versions — resolver unit coverage."""

    def setUp(self):
        self.owner = User.objects.create_user(username='own', password='x')
        self.grantee = User.objects.create_user(username='gr', password='x')
        self.stranger = User.objects.create_user(username='st', password='x')
        self.anon = type('A', (), {'is_authenticated': False,
                                   'pk': None})()

    def _doc(self, visibility='private', owner=None,
             moderation='unreviewed', title='D'):
        doc = services.create_document(
            title=title, owner=owner, visibility=visibility)
        version = _ready_version(doc)
        # WP-F2.7: moderation is applied post-version — a new version on
        # an approved document resets review, so fixtures must approve
        # after the version exists (the real submit→approve order).
        doc.moderation_state = moderation
        doc.save(update_fields=['moderation_state'])
        return doc, version

    def _docvers(self, user):
        return {mint_version_id(v.pk)
                for _, v in access.iter_retrievable_versions(user)}

    # -- public ---------------------------------------------------------

    def test_public_approved_retrievable_by_everyone(self):
        doc, ver = self._doc(visibility='public',
                             moderation='approved', title='Pub')
        want = mint_version_id(ver.pk)
        self.assertEqual(self._docvers(self.anon), {want})
        self.assertEqual(self._docvers(self.stranger), {want})

    def test_public_unapproved_rejected_for_everyone(self):
        """Retrieval gate: public+unreviewed is readable via resolve but
        must NOT enter Spark retrieval until publication approval."""
        _, ver = self._doc(visibility='public', moderation='unreviewed',
                           title='PubUnrev')
        self.assertEqual(self._docvers(self.anon), set())
        self.assertEqual(self._docvers(self.owner), set())
        self.assertNotIn(mint_version_id(ver.pk), self._docvers(self.owner))

    def test_public_quarantined_rejected(self):
        self._doc(visibility='public', moderation='quarantined',
                  title='PubQ')
        self.assertEqual(self._docvers(self.anon), set())

    # -- private --------------------------------------------------------

    def test_private_owner_only_by_default(self):
        _, ver = self._doc(visibility='private', owner=self.owner,
                           title='Priv')
        want = mint_version_id(ver.pk)
        self.assertEqual(self._docvers(self.owner), {want})
        self.assertEqual(self._docvers(self.grantee), set())
        self.assertEqual(self._docvers(self.stranger), set())
        self.assertEqual(self._docvers(self.anon), set())

    def test_private_grantee_with_active_read_grant(self):
        doc, ver = self._doc(visibility='private', owner=self.owner,
                             title='Shared')
        VvlAccessGrant.objects.create(
            document=doc, subject_kind='user',
            subject_id=self.grantee.pk, permission='read')
        want = mint_version_id(ver.pk)
        self.assertIn(want, self._docvers(self.grantee))
        self.assertIn(want, self._docvers(self.owner))
        self.assertNotIn(want, self._docvers(self.stranger))

    def test_expired_grant_rejected(self):
        doc, ver = self._doc(visibility='private', owner=self.owner,
                             title='Expired')
        VvlAccessGrant.objects.create(
            document=doc, subject_kind='user',
            subject_id=self.grantee.pk, permission='read',
            expires_at=timezone.now() - timedelta(minutes=1))
        self.assertNotIn(mint_version_id(ver.pk),
                         self._docvers(self.grantee))

    def test_revoked_grant_rejected_immediately(self):
        """Deleting the grant row must deny on the very next resolution —
        no dependence on index cleanup (WP-F2.2 is async)."""
        doc, ver = self._doc(visibility='private', owner=self.owner,
                             title='Revoked')
        grant = VvlAccessGrant.objects.create(
            document=doc, subject_kind='user',
            subject_id=self.grantee.pk, permission='read')
        self.assertIn(mint_version_id(ver.pk), self._docvers(self.grantee))
        grant.delete()
        self.assertNotIn(mint_version_id(ver.pk),
                         self._docvers(self.grantee))

    def test_ownerless_private_rejected_for_everyone(self):
        _, ver = self._doc(visibility='private', owner=None,
                           title='Orphan')
        self.assertEqual(self._docvers(self.anon), set())
        self.assertEqual(self._docvers(self.owner), set())
        self.assertNotIn(mint_version_id(ver.pk), self._docvers(self.owner))

    def test_quarantined_ownerless_denied_all(self):
        self._doc(visibility='private', owner=None,
                  moderation='quarantined', title='Q')
        self.assertEqual(self._docvers(self.anon), set())
        self.assertEqual(self._docvers(self.stranger), set())

    # -- lifecycle ------------------------------------------------------

    def test_non_ready_versions_excluded(self):
        doc = services.create_document(
            title='Multi', owner=self.owner, visibility='private')
        ready = _ready_version(doc)
        # A second version left in PENDING — never retrievable.
        pending = services.create_version(
            doc, files=[io.BytesIO(b'data2')])
        # can_read would allow the owner on any non-deleted version;
        # the resolver must still exclude it (READY-only gate).
        self.assertEqual(self._docvers(self.owner),
                         {mint_version_id(ready.pk)})
        self.assertNotEqual(pending.status,
                            VvlDocumentVersion.Status.READY)

    def test_unpublished_version_excluded(self):
        doc, ver = self._doc(visibility='private', owner=self.owner,
                             title='Unpub')
        ver.status = VvlDocumentVersion.Status.UNPUBLISHED
        ver.save(update_fields=['status'])
        self.assertEqual(self._docvers(self.owner), set())

    def test_deleted_document_excluded(self):
        doc, _ = self._doc(visibility='public', moderation='approved',
                           title='Gone')
        doc.status = VvlDocument.LifecycleStatus.DELETED
        doc.save(update_fields=['status'])
        self.assertEqual(self._docvers(self.anon), set())

    def test_unlisted_owner_and_grantee_only(self):
        """Unlisted denies anonymous/stranger retrieval (no share_ref
        channel exists in retrieval), while owner and grant-holders keep
        access — identical to can_read."""
        doc, ver = self._doc(visibility='unlisted', owner=self.owner,
                             moderation='approved', title='Unl')
        want = mint_version_id(ver.pk)
        self.assertEqual(self._docvers(self.owner), {want})
        self.assertEqual(self._docvers(self.anon), set())
        self.assertEqual(self._docvers(self.stranger), set())
        VvlAccessGrant.objects.create(
            document=doc, subject_kind='user',
            subject_id=self.grantee.pk, permission='read')
        self.assertIn(want, self._docvers(self.grantee))

    def test_mixed_corpus_returns_only_eligible(self):
        """One user sees exactly their readable set across doc types."""
        _, pub = self._doc(visibility='public', moderation='approved',
                           title='Pub')
        _, priv = self._doc(visibility='private', owner=self.owner,
                            title='Priv')
        _, orphan = self._doc(visibility='private', owner=None,
                              title='Orph')
        _, unrev = self._doc(visibility='public', moderation='unreviewed',
                             title='Unrev')
        want = {mint_version_id(pub.pk), mint_version_id(priv.pk)}
        self.assertEqual(self._docvers(self.owner), want)
        self.assertNotIn(mint_version_id(orphan.pk), want)
        self.assertNotIn(mint_version_id(unrev.pk), want)


@override_settings(
    VVL_SPARK_ENABLED=True,
    VVL_SPARK_SERVICE_ACCOUNTS='spark-cli',
    MEDIA_ROOT='/tmp/vvl-test-media')
class AuthorizedVersionsCapabilityTest(TestCase):
    """documents.authorized_versions endpoint contract."""

    def setUp(self):
        storage.reset_storage_cache()
        self.owner = User.objects.create_user(username='own', password='x')
        self.user = User.objects.create_user(username='student', password='x')
        self.stranger = User.objects.create_user(username='outsider',
                                                 password='x')
        svc_user = User.objects.create_user(username='spark_svc',
                                            password=None)
        svc_user.set_unusable_password()
        svc_user.save()
        ServiceAccount.objects.create(
            user=svc_user, name='spark-cli', is_active=True)
        self.svc_token = Token.objects.create(user=svc_user)

        self.pub = services.create_document(
            title='PubBook', owner=self.owner, visibility='public')
        self.pub_ver = _ready_version(self.pub)
        self.pub.moderation_state = 'approved'
        self.pub.save(update_fields=['moderation_state'])

        self.priv = services.create_document(
            title='PrivBook', owner=self.owner, visibility='private')
        self.priv_ver = _ready_version(self.priv)

    def _delegated(self, user, scopes=None):
        c = APIClient()
        c.credentials(
            HTTP_AUTHORIZATION=f'Token {self.svc_token.key}',
            HTTP_X_SPARK_APP='spark',
            HTTP_X_SPARK_DELEGATION=_delegation_for(user, scopes))
        return c

    def _indexer(self):
        c = APIClient()
        c.credentials(
            HTTP_AUTHORIZATION=f'Token {self.svc_token.key}',
            HTTP_X_SPARK_APP='spark',
            HTTP_X_VVL_INDEXER='service')
        return c

    def _post(self, client):
        return client.post(
            CAP_URL.format(cap='documents.authorized_versions'),
            {'contract_version': '2.0'}, format='json')

    def _docvers(self, resp):
        return {v['document_version_id']
                for v in resp.json()['payload']['document_versions']}

    def test_stranger_gets_only_public_approved(self):
        r = self._post(self._delegated(self.stranger))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self._docvers(r),
                         {mint_version_id(self.pub_ver.pk)})

    def test_owner_gets_public_plus_own_private(self):
        r = self._post(self._delegated(self.owner))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self._docvers(r),
                         {mint_version_id(self.pub_ver.pk),
                          mint_version_id(self.priv_ver.pk)})

    def test_payload_shape(self):
        r = self._post(self._delegated(self.stranger))
        entries = r.json()['payload']['document_versions']
        self.assertEqual(len(entries), 1)
        e = entries[0]
        self.assertEqual(e['document_id'],
                         mint_document_id(self.pub.pk))
        self.assertEqual(e['document_version_id'],
                         mint_version_id(self.pub_ver.pk))
        self.assertEqual(e['version_number'], self.pub_ver.version_number)
        self.assertEqual(e['title'], 'PubBook')

    def test_indexer_mode_denied(self):
        r = self._post(self._indexer())
        self.assertEqual(r.status_code, 403)

    def test_missing_delegation_rejected(self):
        c = APIClient()
        c.credentials(
            HTTP_AUTHORIZATION=f'Token {self.svc_token.key}',
            HTTP_X_SPARK_APP='spark')
        r = self._post(c)
        self.assertIn(r.status_code, (401, 403))

    def test_revocation_between_calls_is_immediate(self):
        """Grant issued then deleted: second call must not return the
        docver — the endpoint recomputes policy per request."""
        VvlAccessGrant.objects.create(
            document=self.priv, subject_kind='user',
            subject_id=self.user.pk, permission='read')
        r1 = self._post(self._delegated(self.user))
        self.assertIn(mint_version_id(self.priv_ver.pk),
                      self._docvers(r1))
        VvlAccessGrant.objects.filter(document=self.priv).delete()
        r2 = self._post(self._delegated(self.user))
        self.assertNotIn(mint_version_id(self.priv_ver.pk),
                         self._docvers(r2))
