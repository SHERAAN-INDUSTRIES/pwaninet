"""WP-F2.6/F2.7 — authenticated sharing + publication lifecycle.

Grant management (owner/ADMIN-grantee ceiling, per-permission rows,
version scope, revocation) and the submit → approve → publish →
unpublish state machine with ``VvlModerationRecord`` audit and
``access_changed`` outbox emission.
"""

import io

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from vvl import access, ids, services, storage
from vvl.models import (VvlAccessGrant, VvlDocument, VvlDocumentVersion,
                        VvlModerationRecord, VvlOutboxEvent)

User = get_user_model()

DOCS = '/api/vvl/documents/'
TXT = b'sharing and moderation test content\n' * 50


def _client(user=None):
    c = APIClient()
    if user is not None:
        c.force_authenticate(user=user)
    return c


def _doc_url(doc):
    return f'{DOCS}doc:vvl.{doc.pk}/'


def _file_url(doc, version, attachment=False):
    url = (f'{DOCS}doc:vvl.{doc.pk}/versions/'
           f'docver:vvl.{version.pk}/files/0/')
    return url + ('?disposition=attachment' if attachment else '')


def _ready_doc(owner, title='Shared Book', visibility='private',
               moderation=None):
    """Document with a READY current version (pipeline bypassed — these
    tests exercise authorization/lifecycle, not extraction)."""
    doc = services.create_document(
        title=title, owner=owner, visibility=visibility)
    f = io.BytesIO(TXT)
    f.name = 'book.txt'
    version = services.create_version(doc, files=[f], created_by=owner)
    version.status = VvlDocumentVersion.Status.READY
    version.published_at = version.created_at
    version.save(update_fields=['status', 'published_at'])
    doc.current_version = version
    doc.status = VvlDocument.LifecycleStatus.READY
    if moderation is not None:
        doc.moderation_state = moderation
    doc.save()
    return doc, version


def _retrievable(user):
    return {ids.mint_version_id(v.pk)
            for _, v in access.iter_retrievable_versions(user)}


@override_settings(MEDIA_ROOT='/tmp/vvl-share-test-media')
class GrantManagementTest(TestCase):
    """WP-F2.6 — grant create/list/revoke + permission ceiling."""

    def setUp(self):
        storage.reset_storage_cache()
        self.owner = User.objects.create_user(username='sh-owner')
        self.recipient = User.objects.create_user(username='sh-reader')
        self.other = User.objects.create_user(username='sh-other')
        self.doc, self.version = _ready_doc(self.owner)
        self.grants_url = f'{_doc_url(self.doc)}grants/'
        self.read_url = _file_url(self.doc, self.version)
        self.dl_url = _file_url(self.doc, self.version, attachment=True)

    # -- create ---------------------------------------------------------

    def test_owner_grants_read_recipient_reads_but_cannot_download(self):
        r = _client(self.owner).post(self.grants_url, {
            'username': 'sh-reader', 'permissions': ['read']},
            format='json')
        self.assertEqual(201, r.status_code, r.content)
        grant_id = r.json()['grants'][0]['grant_id']

        r = _client(self.recipient).get(self.read_url)
        self.assertEqual(200, r.status_code)
        r = _client(self.recipient).get(self.dl_url)
        self.assertEqual(404, r.status_code)
        # Spark retrieval allowlist includes the READ grant.
        self.assertIn(ids.mint_version_id(self.version.pk),
                      _retrievable(self.recipient))
        self.grant_id = grant_id

    def test_download_only_grant_downloads_but_cannot_read_or_retrieve(self):
        r = _client(self.owner).post(self.grants_url, {
            'username': 'sh-reader', 'permissions': ['download']},
            format='json')
        self.assertEqual(201, r.status_code, r.content)
        self.assertEqual(200, _client(self.recipient).get(self.dl_url)
                         .status_code)
        self.assertEqual(404, _client(self.recipient).get(self.read_url)
                         .status_code)
        self.assertNotIn(ids.mint_version_id(self.version.pk),
                         _retrievable(self.recipient))

    def test_read_and_download_grant_permits_both(self):
        r = _client(self.owner).post(self.grants_url, {
            'username': 'sh-reader',
            'permissions': ['read', 'download']}, format='json')
        self.assertEqual(201, r.status_code, r.content)
        self.assertEqual(2, len(r.json()['grants']))
        self.assertEqual(200, _client(self.recipient).get(self.read_url)
                         .status_code)
        self.assertEqual(200, _client(self.recipient).get(self.dl_url)
                         .status_code)

    def test_unauthenticated_and_unknown_user_denied(self):
        self.assertIn(_client().post(self.grants_url, {
            'username': 'sh-reader', 'permissions': ['read']},
            format='json').status_code, (401, 403))
        r = _client(self.owner).post(self.grants_url, {
            'username': 'no-such-user', 'permissions': ['read']},
            format='json')
        self.assertEqual(404, r.status_code)

    def test_invalid_permission_rejected(self):
        r = _client(self.owner).post(self.grants_url, {
            'username': 'sh-reader', 'permissions': ['owner']},
            format='json')
        self.assertEqual(400, r.status_code)

    def test_non_owner_cannot_manage_grants(self):
        for method in ('get', 'post'):
            r = getattr(_client(self.other), method)(
                self.grants_url,
                {'username': 'sh-reader', 'permissions': ['read']}
                if method == 'post' else None,
                format='json' if method == 'post' else None)
            self.assertEqual(403, r.status_code, method)

    def test_admin_grantee_manages_but_cannot_grant_admin(self):
        _client(self.owner).post(self.grants_url, {
            'username': 'sh-other', 'permissions': ['admin']},
            format='json')
        # ADMIN grantee can list + grant read…
        r = _client(self.other).post(self.grants_url, {
            'username': 'sh-reader', 'permissions': ['read']},
            format='json')
        self.assertEqual(201, r.status_code, r.content)
        # …but cannot mint another admin (delegation ceiling).
        r = _client(self.other).post(self.grants_url, {
            'username': 'sh-reader', 'permissions': ['admin']},
            format='json')
        self.assertEqual(403, r.status_code)
        self.assertEqual('permission_denied', r.json()['error']['code'])

    def test_version_scope_must_belong_to_document(self):
        other_doc, other_ver = _ready_doc(
            self.owner, title='Other')
        r = _client(self.owner).post(self.grants_url, {
            'username': 'sh-reader', 'permissions': ['read'],
            'version_id': f'docver:vvl.{other_ver.pk}'}, format='json')
        self.assertEqual(400, r.status_code)
        # Valid version scope works.
        r = _client(self.owner).post(self.grants_url, {
            'username': 'sh-reader', 'permissions': ['read'],
            'version_id': f'docver:vvl.{self.version.pk}'}, format='json')
        self.assertEqual(201, r.status_code, r.content)
        self.assertEqual(f'docver:vvl.{self.version.pk}',
                         r.json()['grants'][0]['version_id'])

    def test_duplicate_active_grant_deduplicated(self):
        body = {'username': 'sh-reader', 'permissions': ['read']}
        _client(self.owner).post(self.grants_url, body, format='json')
        r = _client(self.owner).post(self.grants_url, body, format='json')
        self.assertEqual(201, r.status_code)
        self.assertEqual(1, r.json()['deduplicated'])
        self.assertEqual(1, VvlAccessGrant.objects.filter(
            document=self.doc, permission='read').count())

    # -- revoke -----------------------------------------------------------

    def test_revoke_denies_next_request_and_allowlist(self):
        r = _client(self.owner).post(self.grants_url, {
            'username': 'sh-reader', 'permissions': ['read', 'download']},
            format='json')
        ver_id = ids.mint_version_id(self.version.pk)
        self.assertIn(ver_id, _retrievable(self.recipient))

        # Revoke only the READ row — download grant remains.
        read_grant = self.doc.access_grants.get(permission='read')
        r = _client(self.owner).post(
            f'{self.grants_url}{read_grant.pk}/revoke/', {}, format='json')
        self.assertEqual(200, r.status_code)
        # Download grant does not imply read → read axis denied.
        self.assertEqual(404, _client(self.recipient).get(self.read_url)
                         .status_code)
        self.assertEqual(200, _client(self.recipient).get(self.dl_url)
                         .status_code)
        self.assertNotIn(ver_id, _retrievable(self.recipient))

        # Revoke the remaining row too → all access gone.
        remaining = self.doc.access_grants.get(permission='download')
        _client(self.owner).post(
            f'{self.grants_url}{remaining.pk}/revoke/', {}, format='json')
        self.assertEqual(404, _client(self.recipient).get(self.dl_url)
                         .status_code)

    def test_revoke_non_manager_and_cross_doc_denied(self):
        r = _client(self.owner).post(self.grants_url, {
            'username': 'sh-reader', 'permissions': ['read']}, format='json')
        gid = r.json()['grants'][0]['grant_id']
        self.assertEqual(403, _client(self.other).post(
            f'{self.grants_url}{gid}/revoke/', {}, format='json')
            .status_code)
        # Grant id from another document cannot be revoked via this URL.
        other_doc, _ = _ready_doc(self.owner, title='Other2')
        foreign = VvlAccessGrant.objects.create(
            document=other_doc,
            subject_kind=VvlAccessGrant.SubjectKind.USER,
            subject_id=self.recipient.pk, permission='read',
            granted_by=self.owner)
        r = _client(self.owner).post(
            f'{self.grants_url}{foreign.pk}/revoke/', {}, format='json')
        self.assertEqual(404, r.status_code)
        self.assertTrue(VvlAccessGrant.objects.filter(pk=foreign.pk)
                        .exists())

    def test_grant_changes_are_audited(self):
        r = _client(self.owner).post(self.grants_url, {
            'username': 'sh-reader', 'permissions': ['read']}, format='json')
        gid = r.json()['grants'][0]['grant_id']
        _client(self.owner).post(f'{self.grants_url}{gid}/revoke/',
                                 {}, format='json')
        actions = list(self.doc.moderation_records
                       .values_list('action', flat=True))
        self.assertIn('grant_created', actions)
        self.assertIn('grant_revoked', actions)


@override_settings(MEDIA_ROOT='/tmp/vvl-mod-test-media')
class PublicationLifecycleTest(TestCase):
    """WP-F2.7 — submit → approve → publish → unpublish."""

    def setUp(self):
        storage.reset_storage_cache()
        self.owner = User.objects.create_user(username='mod-owner')
        self.b = User.objects.create_user(username='mod-b')
        self.mod = User.objects.create_user(username='mod-staff',
                                            is_staff=True)
        self.doc, self.version = _ready_doc(self.owner)
        self.ver_id = ids.mint_version_id(self.version.pk)
        self.read_url = _file_url(self.doc, self.version)

    def _submit(self):
        return _client(self.owner).post(f'{_doc_url(self.doc)}submit/',
                                        {}, format='json')

    def _act(self, user, action, **kw):
        return _client(user).post(
            f'{_doc_url(self.doc)}moderation/{action}/', kw, format='json')

    # -- submission -------------------------------------------------------

    def test_submit_sets_pending_keeps_private(self):
        r = self._submit()
        self.assertEqual(200, r.status_code, r.content)
        doc = VvlDocument.objects.get(pk=self.doc.pk)
        self.assertEqual('pending_review', doc.moderation_state)
        self.assertEqual('private', doc.visibility)
        # Owner still reads; other user denied; not retrievable.
        self.assertEqual(200, _client(self.owner).get(self.read_url)
                         .status_code)
        self.assertEqual(404, _client(self.b).get(self.read_url)
                         .status_code)
        self.assertNotIn(self.ver_id, _retrievable(self.b))
        # Audit + control event emitted.
        self.assertTrue(self.doc.moderation_records.filter(
            action='submitted').exists())
        self.assertTrue(VvlOutboxEvent.objects.filter(
            event_type='document.version.access_changed').exists())

    def test_submit_requires_ready_version_and_owner(self):
        # Non-owner gets uniform 404.
        r = _client(self.b).post(f'{_doc_url(self.doc)}submit/', {},
                                 format='json')
        self.assertEqual(404, r.status_code)
        # Unprocessed document cannot be submitted.
        doc2 = services.create_document(title='Raw', owner=self.owner)
        f = io.BytesIO(TXT); f.name = 'x.txt'
        services.create_version(doc2, files=[f], created_by=self.owner)
        r = _client(self.owner).post(
            f'{_doc_url(doc2)}submit/', {}, format='json')
        self.assertEqual(409, r.status_code)

    # -- moderation authorization -----------------------------------------

    def test_non_staff_cannot_approve_reject_or_publish(self):
        self._submit()
        for action in ('approve', 'reject', 'publish'):
            self.assertEqual(404, self._act(self.b, action).status_code,
                             action)
            self.assertEqual(404, self._act(self.owner, action).status_code,
                             f'owner-{action}')
        # Queue is staff-only.
        self.assertEqual(403, _client(self.b).get(
            '/api/vvl/moderation/queue/').status_code)
        self.assertEqual(200, _client(self.mod).get(
            '/api/vvl/moderation/queue/').status_code)

    # -- approve / publish -------------------------------------------------

    def test_full_publication_flow(self):
        self._submit()
        r = self._act(self.mod, 'approve')
        self.assertEqual(200, r.status_code, r.content)
        doc = VvlDocument.objects.get(pk=self.doc.pk)
        self.assertEqual('approved', doc.moderation_state)
        self.assertEqual('private', doc.visibility)  # approval ≠ publish
        self.assertEqual(404, _client(self.b).get(self.read_url)
                         .status_code)

        r = self._act(self.mod, 'publish')
        self.assertEqual(200, r.status_code, r.content)
        doc.refresh_from_db()
        self.assertEqual('public', doc.visibility)
        # Public + approved → readable, downloadable, retrievable.
        self.assertEqual(200, _client(self.b).get(self.read_url)
                         .status_code)
        self.assertEqual(200, _client(self.b).get(
            _file_url(self.doc, self.version, attachment=True))
            .status_code)
        self.assertIn(self.ver_id, _retrievable(self.b))

    def test_publish_requires_approved_and_current_version(self):
        # Cannot publish straight from pending.
        self._submit()
        self.assertEqual(409, self._act(self.mod, 'publish').status_code)
        self._act(self.mod, 'approve')
        # A newer version invalidates the approval → publish blocked.
        f = io.BytesIO(b'v2 content\n'); f.name = 'v2.txt'
        v2 = services.create_version(self.doc, files=[f],
                                     created_by=self.owner)
        v2.status = VvlDocumentVersion.Status.READY
        v2.save(update_fields=['status'])
        self.doc.current_version = v2
        self.doc.save(update_fields=['current_version'])
        r = self._act(self.mod, 'publish')
        self.assertEqual(409, r.status_code)
        self.assertEqual('stale_approval', r.json()['error']['code'])

    def test_reject_keeps_owner_access_and_allows_resubmit(self):
        self._submit()
        r = self._act(self.mod, 'reject', reason='not appropriate')
        self.assertEqual(200, r.status_code, r.content)
        doc = VvlDocument.objects.get(pk=self.doc.pk)
        self.assertEqual('rejected', doc.moderation_state)
        self.assertEqual('private', doc.visibility)
        self.assertEqual(200, _client(self.owner).get(self.read_url)
                         .status_code)
        self.assertEqual(404, _client(self.b).get(self.read_url)
                         .status_code)
        # Resubmission allowed from rejected.
        self.assertEqual(200, self._submit().status_code)

    # -- unpublish ----------------------------------------------------------

    def _published(self):
        self._submit()
        self._act(self.mod, 'approve')
        self._act(self.mod, 'publish')

    def test_unpublish_denies_public_immediately(self):
        self._published()
        self.assertEqual(200, _client(self.b).get(self.read_url)
                         .status_code)
        r = self._act(self.mod, 'unpublish')
        self.assertEqual(200, r.status_code, r.content)
        doc = VxlDoc = VvlDocument.objects.get(pk=self.doc.pk)
        self.assertEqual('private', doc.visibility)
        self.assertEqual('approved', doc.moderation_state)
        # Immediate denial — no propagation delay.
        self.assertEqual(404, _client(self.b).get(self.read_url)
                         .status_code)
        self.assertEqual(404, _client(self.b).get(
            _file_url(self.doc, self.version, attachment=True))
            .status_code)
        self.assertNotIn(self.ver_id, _retrievable(self.b))
        # Owner retains access; grant-based access unaffected.
        self.assertEqual(200, _client(self.owner).get(self.read_url)
                         .status_code)

    def test_owner_can_unpublish_but_not_publish(self):
        self._published()
        self.assertEqual(200, self._act(self.owner, 'unpublish')
                         .status_code)
        # Republish still requires moderator approval path.
        self.assertEqual(404, self._act(self.owner, 'publish')
                         .status_code)
        self.assertEqual(200, self._act(self.mod, 'publish')
                         .status_code)

    def test_republish_after_unpublish_uses_retained_approval(self):
        self._published()
        self._act(self.mod, 'unpublish')
        # Approval for the same version is still valid → publish again.
        self.assertEqual(200, self._act(self.mod, 'publish')
                         .status_code)
        self.assertEqual(200, _client(self.b).get(self.read_url)
                         .status_code)

    # -- new version safety --------------------------------------------------

    def test_new_version_of_approved_doc_resets_review(self):
        doc2, v1 = _ready_doc(self.owner, title='Public Book',
                              visibility='public',
                              moderation=VvlDocument.ModerationState
                              .APPROVED)
        f = io.BytesIO(b'edited content\n'); f.name = 'v2.txt'
        v2 = services.create_version(doc2, files=[f],
                                     created_by=self.owner)
        doc2.refresh_from_db()
        self.assertEqual('unreviewed', doc2.moderation_state)
        self.assertEqual('private', doc2.visibility)
        # Control events emitted for the READY v1 (suppression upstream).
        self.assertTrue(VvlOutboxEvent.objects.filter(
            event_type='document.version.access_changed').exists())
        self.assertTrue(doc2.moderation_records.filter(
            action='auto_unreviewed').exists())

    # -- history ---------------------------------------------------------------

    def test_moderation_history_records_actor_and_action(self):
        self._published()
        self._act(self.mod, 'unpublish', reason='taken down')
        r = _client(self.owner).get(
            f'{_doc_url(self.doc)}moderation/history/')
        self.assertEqual(200, r.status_code)
        actions = [rec['action'] for rec in r.json()['records']]
        for expected in ('submitted', 'approved', 'published',
                         'unpublished'):
            self.assertIn(expected, actions)
        actors = {rec['action']: rec['actor']
                  for rec in r.json()['records']}
        self.assertEqual('mod-staff', actors['approved'])
        self.assertEqual('mod-owner', actors['submitted'])
        # Non-owner non-staff cannot read history.
        self.assertEqual(404, _client(self.b).get(
            f'{_doc_url(self.doc)}moderation/history/').status_code)


QUEUE_URL = '/api/vvl/moderation/queue/'


class ModerationQueueFilterTest(TestCase):
    """GET /api/vvl/moderation/queue/ — staff-only state/search filters."""

    def setUp(self):
        storage.reset_storage_cache()
        self.owner = User.objects.create_user(username='q-owner')
        self.mod = User.objects.create_user(username='q-mod',
                                            is_staff=True)
        self.other = User.objects.create_user(username='q-other')
        # pending review, private
        self.pending, _ = _ready_doc(
            self.owner, title='Pending Calc',
            moderation=VvlDocument.ModerationState.PENDING_REVIEW)
        # approved but unpublished
        self.approved, _ = _ready_doc(
            self.owner, title='Approved Unpublished',
            moderation=VvlDocument.ModerationState.APPROVED)
        # published
        self.published, _ = _ready_doc(
            self.owner, title='Published Biology', visibility='public',
            moderation=VvlDocument.ModerationState.APPROVED)
        # rejected
        self.rejected, _ = _ready_doc(
            self.owner, title='Rejected Physics',
            moderation=VvlDocument.ModerationState.REJECTED)

    def _titles(self, resp):
        return {d['title'] for d in resp.json()['documents']}

    def test_non_staff_denied(self):
        for user in (self.owner, self.other, None):
            r = _client(user).get(QUEUE_URL)
            self.assertEqual(403, r.status_code)

    def test_default_view_unchanged(self):
        r = _client(self.mod).get(QUEUE_URL)
        self.assertEqual(200, r.status_code)
        titles = self._titles(r)
        self.assertIn('Pending Calc', titles)
        self.assertIn('Approved Unpublished', titles)
        self.assertNotIn('Published Biology', titles)
        self.assertNotIn('Rejected Physics', titles)

    def test_state_filters(self):
        cases = {
            'pending_review': {'Pending Calc'},
            'approved': {'Approved Unpublished'},
            'rejected': {'Rejected Physics'},
            'published': {'Published Biology'},
            'all': {'Pending Calc', 'Approved Unpublished',
                    'Published Biology', 'Rejected Physics'},
        }
        for state, expected in cases.items():
            r = _client(self.mod).get(QUEUE_URL, {'state': state})
            self.assertEqual(200, r.status_code, state)
            self.assertEqual(expected, self._titles(r), state)

    def test_invalid_state_400(self):
        r = _client(self.mod).get(QUEUE_URL, {'state': 'bogus'})
        self.assertEqual(400, r.status_code)

    def test_search_filters_title(self):
        r = _client(self.mod).get(
            QUEUE_URL, {'state': 'all', 'q': 'biology'})
        self.assertEqual({'Published Biology'}, self._titles(r))
        r2 = _client(self.mod).get(QUEUE_URL, {'q': 'calc'})
        self.assertEqual({'Pending Calc'}, self._titles(r2))
