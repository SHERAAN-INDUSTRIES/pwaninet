"""WP2.1 CSRF and document-authorization regression tests.

Run only through the disposable WP2.1 PostgreSQL runner:
    .venv/bin/python -m tests.wp2_1.run tests.wp2_1.test_csrf_and_document_access
"""
import uuid
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import Client, TestCase

from documents.engagement.models import DocumentBookmark, DocumentRating, DocumentShare
from documents.models import Category, Document

User = get_user_model()


def csrf_client():
    return Client(enforce_csrf_checks=True)


def csrf_token(client):
    """Obtain a valid CSRF token pair (cookie + header value).

    Idempotent: reuses an existing cookie because authenticated users are
    redirected away from the login page (redirects set no CSRF cookie).
    """
    existing = client.cookies.get('csrftoken')
    if existing:
        return existing.value
    client.get('/accounts/login/')
    return client.cookies['csrftoken'].value


class EngagementCsrfTests(TestCase):
    """Cookie-authenticated engagement mutations must require CSRF."""

    def setUp(self):
        self.owner = User.objects.create_user(username='eng-owner', password='pw')
        self.other = User.objects.create_user(username='eng-other', password='pw')
        category = Category.objects.create(code='eng-notes', name='Eng Notes')
        self.public_doc = Document.objects.create(
            title='Public Doc', uploaded_by=self.owner, category=category,
            visibility='public', status='ready')
        self.private_doc = Document.objects.create(
            title='Private Doc', uploaded_by=self.owner, category=category,
            visibility='private', status='ready')
        self.client = csrf_client()
        self.token = csrf_token(self.client)
        self.client.force_login(self.other)
        self.headers = {'HTTP_X_CSRFTOKEN': self.token}
        # Engagement views dispatch analytics tasks; the isolated runner
        # blocks Celery. The task is unrelated to the security contract.
        patcher = mock.patch('documents.tasks.processing.update_document_analytics')
        patcher.start()
        self.addCleanup(patcher.stop)

    def url(self, name, doc):
        return f'/documents/document/{doc.share_id}/{name}/'

    def test_bookmark_valid_csrf_succeeds(self):
        response = self.client.post(self.url('bookmark', self.public_doc), **self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(DocumentBookmark.objects.filter(document=self.public_doc, user=self.other).exists())

    def test_bookmark_missing_csrf_rejected_no_side_effects(self):
        response = self.client.post(self.url('bookmark', self.public_doc))
        self.assertEqual(response.status_code, 403)
        self.assertFalse(DocumentBookmark.objects.filter(document=self.public_doc, user=self.other).exists())

    def test_bookmark_invalid_csrf_rejected(self):
        response = self.client.post(self.url('bookmark', self.public_doc), HTTP_X_CSRFTOKEN='bogus-token')
        self.assertEqual(response.status_code, 403)
        self.assertFalse(DocumentBookmark.objects.filter(document=self.public_doc).exists())

    def test_rate_missing_csrf_rejected(self):
        response = self.client.post(self.url('rate', self.public_doc), {'rating': '1'})
        self.assertEqual(response.status_code, 403)
        self.assertFalse(DocumentRating.objects.filter(document=self.public_doc).exists())

    def test_share_missing_csrf_rejected(self):
        response = self.client.post(self.url('share', self.public_doc), {'share_type': 'copy_link'})
        self.assertEqual(response.status_code, 403)
        self.assertFalse(DocumentShare.objects.filter(document=self.public_doc).exists())

    def test_anonymous_cannot_mutate(self):
        anon = csrf_client()
        token = csrf_token(anon)
        for name, data in (('bookmark', {}), ('rate', {'rating': '1'}), ('share', {'share_type': 'copy_link'})):
            response = anon.post(self.url(name, self.public_doc), data, HTTP_X_CSRFTOKEN=token)
            self.assertIn(response.status_code, (302, 403), f'{name} anonymous status {response.status_code}')
        self.assertFalse(DocumentBookmark.objects.filter(document=self.public_doc).exists())
        self.assertFalse(DocumentRating.objects.filter(document=self.public_doc).exists())
        self.assertFalse(DocumentShare.objects.filter(document=self.public_doc).exists())


class DocumentEngagementAuthorizationTests(TestCase):
    """Engagement endpoints must enforce the same DocumentAccessPolicy as detail."""

    def setUp(self):
        self.owner = User.objects.create_user(username='authz-owner', password='pw')
        self.other = User.objects.create_user(username='authz-other', password='pw')
        self.stranger = User.objects.create_user(username='authz-stranger', password='pw')
        self.staff = User.objects.create_user(username='authz-staff', password='pw', is_staff=True)
        category = Category.objects.create(code='authz-notes', name='Authz Notes')
        self.public_doc = Document.objects.create(
            title='Public Doc', uploaded_by=self.owner, category=category,
            visibility='public', status='ready')
        self.private_doc = Document.objects.create(
            title='Private Doc', uploaded_by=self.owner, category=category,
            visibility='private', status='ready')
        self.client = csrf_client()
        self.token = csrf_token(self.client)
        self.client.force_login(self.other)
        self.headers = {'HTTP_X_CSRFTOKEN': self.token}
        patcher = mock.patch('documents.tasks.processing.update_document_analytics')
        patcher.start()
        self.addCleanup(patcher.stop)

    def url(self, name, doc):
        return f'/documents/document/{doc.share_id}/{name}/'

    def assert_engagement_denied(self, doc):
        for name, data in (('bookmark', {}), ('rate', {'rating': '1'}), ('share', {'share_type': 'copy_link'})):
            response = self.client.post(self.url(name, doc), data, **self.headers)
            self.assertEqual(response.status_code, 404, f'{name} on {doc.share_id} -> {response.status_code}')
        self.assertFalse(DocumentBookmark.objects.filter(document=doc, user=self.other).exists())
        self.assertFalse(DocumentRating.objects.filter(document=doc, user=self.other).exists())
        self.assertFalse(DocumentShare.objects.filter(document=doc, user=self.other).exists())
        stats = self.client.get(self.url('stats', doc), **self.headers)
        self.assertEqual(stats.status_code, 404)

    def test_unrelated_user_cannot_engage_private_document(self):
        self.assert_engagement_denied(self.private_doc)

    def test_staff_cannot_engage_private_document(self):
        self.client.force_login(self.staff)
        token = csrf_token(self.client)
        headers = {'HTTP_X_CSRFTOKEN': token}
        response = self.client.post(self.url('bookmark', self.private_doc), {}, **headers)
        self.assertEqual(response.status_code, 404)
        self.assertFalse(DocumentBookmark.objects.filter(document=self.private_doc, user=self.staff).exists())

    def test_owner_can_engage_own_private_document(self):
        self.client.force_login(self.owner)
        token = csrf_token(self.client)
        headers = {'HTTP_X_CSRFTOKEN': token}
        response = self.client.post(self.url('bookmark', self.private_doc), {}, **headers)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(DocumentBookmark.objects.filter(document=self.private_doc, user=self.owner).exists())

    def test_unrelated_user_can_engage_public_document(self):
        response = self.client.post(self.url('bookmark', self.public_doc), {}, **self.headers)
        self.assertEqual(response.status_code, 200)
        response = self.client.post(self.url('rate', self.public_doc), {'rating': '1'}, **self.headers)
        self.assertEqual(response.status_code, 200)
        response = self.client.post(self.url('share', self.public_doc), {'share_type': 'copy_link'}, **self.headers)
        self.assertIn(response.status_code, (200, 201))
        stats = self.client.get(self.url('stats', self.public_doc), **self.headers)
        self.assertEqual(stats.status_code, 200)

    def test_unknown_share_id_returns_404(self):
        bogus = uuid.uuid4()
        response = self.client.post(f'/documents/document/{bogus}/bookmark/', {}, **self.headers)
        self.assertEqual(response.status_code, 404)

    def test_share_to_profile_private_denied(self):
        response = self.client.post(
            self.url('share', self.private_doc), {'share_type': 'profile'}, **self.headers)
        self.assertEqual(response.status_code, 404)
        from posts.models import Post
        self.assertFalse(Post.objects.filter(shared_document=self.private_doc, author=self.other).exists())
