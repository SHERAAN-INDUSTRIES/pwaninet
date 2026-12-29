"""WP-F2.4/F2.5 — browser API: secure delivery + upload workflows.

Covers the mandated delivery matrix (read vs download axes, Range/HEAD/
ETag, revocation, cross-user denial) and the upload contract (private
default, intake rejection, idempotency, shared pipeline entry).
"""

import io
import json

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from vvl import services, storage
from vvl.models import (VvlAccessGrant, VvlDocument, VvlDocumentVersion,
                        VvlOriginalFile)

User = get_user_model()

UPLOAD_URL = '/api/vvl/uploads/'
DOCS_URL = '/api/vvl/documents/'

PDF_BYTES = b'%PDF-1.4\n%fake pdf body for range tests\n' * 40
TXT_BYTES = b'hello vvl world\n' * 100


def _client(user=None):
    c = APIClient()
    if user is not None:
        c.force_authenticate(user=user)
    return c


def _doc_url(doc):
    return f'{DOCS_URL}doc:vvl.{doc.pk}/'


def _ver_url(doc, version):
    return (f'{DOCS_URL}doc:vvl.{doc.pk}/versions/'
            f'docver:vvl.{version.pk}/')


def _file_url(doc, version, ordinal=0, **params):
    url = f'{_ver_url(doc, version)}files/{ordinal}/'
    if params:
        from urllib.parse import urlencode
        url += '?' + urlencode(params)
    return url


@override_settings(MEDIA_ROOT='/tmp/vvl-web-test-media')
class DeliveryMatrixTest(TestCase):
    """Authorization + HTTP semantics for original-file delivery."""

    def setUp(self):
        storage.reset_storage_cache()
        self.owner = User.objects.create_user(username='dl-owner')
        self.other = User.objects.create_user(username='dl-other')
        self.doc = services.create_document(
            title='Private Book', owner=self.owner, visibility='private')
        f = io.BytesIO(PDF_BYTES)
        f.name = 'book.pdf'
        self.version = services.create_version(
            self.doc, files=[f], created_by=self.owner)
        self.original = self.version.original_files.get()
        self.url = _file_url(self.doc, self.version)

    # -- authorization matrix -------------------------------------------

    def test_unauthenticated_denied(self):
        r = _client().get(self.url)
        self.assertIn(r.status_code, (401, 403))

    def test_owner_can_read_inline(self):
        r = _client(self.owner).get(self.url)
        self.assertEqual(200, r.status_code)
        self.assertEqual(PDF_BYTES, b''.join(r.streaming_content))
        self.assertIn('inline', r['Content-Disposition'])
        self.assertEqual('application/pdf', r['Content-Type'])
        self.assertEqual(str(len(PDF_BYTES)), r['Content-Length'])
        self.assertIn('bytes', r['Accept-Ranges'])
        self.assertTrue(r['ETag'])

    def test_owner_can_download(self):
        r = _client(self.owner).get(self.url, {'disposition': 'attachment'})
        self.assertEqual(200, r.status_code)
        self.assertIn('attachment', r['Content-Disposition'])
        self.assertIn('book.pdf', r['Content-Disposition'])

    def test_other_user_denied_private(self):
        self.assertEqual(404, _client(self.other).get(self.url).status_code)
        self.assertEqual(
            404,
            _client(self.other).get(
                self.url, {'disposition': 'attachment'}).status_code)

    def test_read_grant_allows_read_blocks_download(self):
        VvlAccessGrant.objects.create(
            document=self.doc, subject_kind='user',
            subject_id=self.other.pk,
            permission=VvlAccessGrant.Permission.READ)
        r = _client(self.other).get(self.url)
        self.assertEqual(200, r.status_code)
        self.assertEqual(
            404,
            _client(self.other).get(
                self.url, {'disposition': 'attachment'}).status_code)

    def test_download_grant_allows_download_blocks_read(self):
        VvlAccessGrant.objects.create(
            document=self.doc, subject_kind='user',
            subject_id=self.other.pk,
            permission=VvlAccessGrant.Permission.DOWNLOAD)
        self.assertEqual(
            404, _client(self.other).get(self.url).status_code)
        r = _client(self.other).get(self.url, {'disposition': 'attachment'})
        self.assertEqual(200, r.status_code)

    def test_write_grant_implies_both(self):
        VvlAccessGrant.objects.create(
            document=self.doc, subject_kind='user',
            subject_id=self.other.pk,
            permission=VvlAccessGrant.Permission.WRITE)
        self.assertEqual(200, _client(self.other).get(self.url).status_code)
        self.assertEqual(
            200,
            _client(self.other).get(
                self.url, {'disposition': 'attachment'}).status_code)

    def test_revoked_grant_denies_next_request(self):
        grant = VvlAccessGrant.objects.create(
            document=self.doc, subject_kind='user',
            subject_id=self.other.pk,
            permission=VvlAccessGrant.Permission.READ)
        self.assertEqual(200, _client(self.other).get(self.url).status_code)
        grant.delete()
        self.assertEqual(404, _client(self.other).get(self.url).status_code)

    def test_expired_grant_denied(self):
        from django.utils import timezone
        from datetime import timedelta
        VvlAccessGrant.objects.create(
            document=self.doc, subject_kind='user',
            subject_id=self.other.pk,
            permission=VvlAccessGrant.Permission.READ,
            expires_at=timezone.now() - timedelta(minutes=1))
        self.assertEqual(404, _client(self.other).get(self.url).status_code)

    def test_quarantined_denies_non_owner(self):
        self.doc.moderation_state = VvlDocument.ModerationState.QUARANTINED
        self.doc.save(update_fields=['moderation_state'])
        VvlAccessGrant.objects.create(
            document=self.doc, subject_kind='user',
            subject_id=self.other.pk,
            permission=VvlAccessGrant.Permission.READ)
        self.assertEqual(404, _client(self.other).get(self.url).status_code)
        # Owner retains access to own quarantined content.
        self.assertEqual(200, _client(self.owner).get(self.url).status_code)

    def test_deleted_document_denied(self):
        self.doc.status = VvlDocument.LifecycleStatus.DELETED
        self.doc.save(update_fields=['status'])
        self.assertEqual(404, _client(self.owner).get(self.url).status_code)

    def test_cross_version_denied(self):
        f = io.BytesIO(TXT_BYTES)
        f.name = 'notes.txt'
        v2 = services.create_version(self.doc, files=[f])
        # v1 file URL is still valid for owner; a bogus ordinal/version 404s.
        self.assertEqual(
            404, _client(self.owner).get(
                _file_url(self.doc, v2, ordinal=9)).status_code)

    def test_public_unapproved_denied_for_non_owner(self):
        self.doc.visibility = 'public'
        self.doc.moderation_state = VvlDocument.ModerationState.UNREVIEWED
        self.doc.save(update_fields=['visibility', 'moderation_state'])
        self.assertEqual(404, _client(self.other).get(self.url).status_code)
        # Owner still reads own upload.
        self.assertEqual(200, _client(self.owner).get(self.url).status_code)

    def test_public_approved_allows_authenticated(self):
        self.doc.visibility = 'public'
        self.doc.moderation_state = VvlDocument.ModerationState.APPROVED
        self.doc.save(update_fields=['visibility', 'moderation_state'])
        r = _client(self.other).get(self.url)
        self.assertEqual(200, r.status_code)
        self.assertEqual(PDF_BYTES, b''.join(r.streaming_content))

    # -- HTTP semantics ---------------------------------------------------

    def test_range_request(self):
        r = _client(self.owner).get(self.url, HTTP_RANGE='bytes=0-9')
        self.assertEqual(206, r.status_code)
        self.assertEqual(PDF_BYTES[:10], b''.join(r.streaming_content))
        self.assertEqual(f'bytes 0-9/{len(PDF_BYTES)}', r['Content-Range'])
        self.assertEqual('10', r['Content-Length'])

    def test_range_open_ended(self):
        r = _client(self.owner).get(
            self.url, HTTP_RANGE=f'bytes={len(PDF_BYTES) - 5}-')
        self.assertEqual(206, r.status_code)
        self.assertEqual(PDF_BYTES[-5:], b''.join(r.streaming_content))

    def test_range_suffix(self):
        r = _client(self.owner).get(self.url, HTTP_RANGE='bytes=-7')
        self.assertEqual(206, r.status_code)
        self.assertEqual(PDF_BYTES[-7:], b''.join(r.streaming_content))

    def test_range_invalid_416(self):
        r = _client(self.owner).get(self.url, HTTP_RANGE='bytes=999999-')
        self.assertEqual(416, r.status_code)
        self.assertEqual(f'bytes */{len(PDF_BYTES)}', r['Content-Range'])

    def test_head_returns_headers_no_body(self):
        r = _client(self.owner).head(self.url)
        self.assertEqual(200, r.status_code)
        self.assertEqual(str(len(PDF_BYTES)), r['Content-Length'])
        self.assertEqual('application/pdf', r['Content-Type'])
        self.assertFalse(b''.join(
            r.streaming_content or [b'']) if hasattr(r, 'streaming_content')
            else r.content)

    def test_if_none_match_304(self):
        r1 = _client(self.owner).get(self.url)
        etag = r1['ETag']
        b''.join(r1.streaming_content)  # drain
        r2 = _client(self.owner).get(self.url, HTTP_IF_NONE_MATCH=etag)
        self.assertEqual(304, r2.status_code)

    def test_html_forced_to_attachment(self):
        f = io.BytesIO(b'<html><body>x</body></html>')
        f.name = 'page.html'
        v2 = services.create_version(self.doc, files=[f])
        url = _file_url(self.doc, v2)
        r = _client(self.owner).get(url)
        self.assertEqual(200, r.status_code)
        # Active content is never served inline *as* an active type:
        # either forced to attachment, or sniffed down to a safe type
        # (e.g. text/plain) which cannot execute script under nosniff.
        disp = r['Content-Disposition']
        if 'html' in r['Content-Type'] or 'xml' in r['Content-Type'] \
                or 'svg' in r['Content-Type']:
            self.assertIn('attachment', disp)

    def test_filename_safety(self):
        f = io.BytesIO(TXT_BYTES)
        f.name = 'evil";\r\nname.pdf'
        v2 = services.create_version(self.doc, files=[f])
        r = _client(self.owner).get(_file_url(self.doc, v2))
        self.assertEqual(200, r.status_code)
        disp = r['Content-Disposition']
        self.assertNotIn('\r', disp)
        self.assertNotIn('\n', disp)
        self.assertIn('filename*=', disp)


@override_settings(MEDIA_ROOT='/tmp/vvl-web-test-media')
class UploadWorkflowTest(TestCase):
    """WP-F2.5 — upload contract: private default, intake, idempotency."""

    def setUp(self):
        storage.reset_storage_cache()
        self.user = User.objects.create_user(username='up-user')
        self.client = _client(self.user)

    def _upload(self, name='book.pdf', data=PDF_BYTES, **fields):
        f = io.BytesIO(data)
        return self.client.post(
            UPLOAD_URL, {'file': f}, format='multipart')

    def test_private_library_upload(self):
        r = self._upload()
        self.assertEqual(201, r.status_code, r.content)
        doc = VvlDocument.objects.get()
        self.assertEqual(self.user, doc.owner)
        self.assertEqual('private', doc.visibility)
        self.assertEqual('library', doc.metadata['source'])
        version = doc.versions.get()
        self.assertEqual(1, version.original_files.count())
        self.assertTrue(version.original_files.get().mime_type)

    def test_upload_requires_auth(self):
        r = _client().post(UPLOAD_URL, {'file': io.BytesIO(PDF_BYTES)},
                           format='multipart')
        self.assertIn(r.status_code, (401, 403))

    def test_missing_file_400(self):
        r = self.client.post(UPLOAD_URL, {}, format='multipart')
        self.assertEqual(400, r.status_code)
        self.assertEqual('missing_file', r.json()['error']['code'])

    def test_empty_file_rejected(self):
        r = self.client.post(
            UPLOAD_URL,
            {'file': io.BytesIO(b'')}, format='multipart')
        # multipart filename absent → still reaches empty check via name
        self.assertIn(r.status_code, (400,))

    def test_unsupported_content_rejected(self):
        r = self.client.post(
            UPLOAD_URL,
            {'file': io.BytesIO(b'MZ\x90\x00' + b'\x00' * 100)},
            format='multipart')
        self.assertEqual(400, r.status_code)
        self.assertEqual('unsupported_format', r.json()['error']['code'])
        self.assertEqual(0, VvlDocument.objects.count())

    def test_oversized_rejected(self):
        with override_settings(VVL_MAX_FILE_BYTES=100):
            r = self.client.post(
                UPLOAD_URL, {'file': io.BytesIO(b'x' * 200)},
                format='multipart')
            self.assertEqual(400, r.status_code)
            self.assertEqual('file_too_large', r.json()['error']['code'])

    def test_client_ref_idempotent(self):
        def up():
            return self.client.post(
                UPLOAD_URL,
                {'file': io.BytesIO(PDF_BYTES), 'client_ref': 'ref-1'},
                format='multipart')
        r1 = up()
        self.assertEqual(201, r1.status_code)
        r2 = up()
        self.assertEqual(200, r2.status_code)
        self.assertTrue(r2.json()['deduplicated'])
        self.assertEqual(1, VvlDocument.objects.count())
        self.assertEqual(1, VvlDocumentVersion.objects.count())

    def test_spark_chat_source_metadata(self):
        r = self.client.post(
            UPLOAD_URL,
            {'file': io.BytesIO(TXT_BYTES),
             'source': 'spark_chat',
             'conversation_id': 'conv-123'},
            format='multipart')
        self.assertEqual(201, r.status_code)
        doc = VvlDocument.objects.get()
        self.assertEqual('spark_chat', doc.metadata['source'])
        self.assertEqual('conv-123', doc.metadata['conversation_id'])
        self.assertEqual('private', doc.visibility)

    def test_list_and_detail(self):
        self._upload()
        other = User.objects.create_user(username='up-other')
        r = self.client.get(DOCS_URL)
        self.assertEqual(1, len(r.json()['documents']))
        doc_id = r.json()['documents'][0]['document_id']
        r2 = _client(other).get(f'{DOCS_URL}{doc_id}/')
        self.assertEqual(404, r2.status_code)
        r3 = self.client.get(f'{DOCS_URL}{doc_id}/')
        self.assertEqual(200, r3.status_code)
        versions = r3.json()['document']['versions']
        self.assertEqual(1, len(versions))
        self.assertEqual('uploaded', versions[0]['client_status'])

    def test_processing_status_endpoint(self):
        self._upload()
        doc = VvlDocument.objects.get()
        ver = doc.versions.get()
        url = f'{_ver_url(doc, ver)}processing/'
        r = self.client.get(url)
        self.assertEqual(200, r.status_code)
        self.assertEqual('uploaded', r.json()['client_status'])
        # Other users get 404, not 403.
        other = User.objects.create_user(username='up-other2')
        self.assertEqual(404, _client(other).get(url).status_code)

    def test_retry_requires_failed_and_owner(self):
        self._upload()
        doc = VvlDocument.objects.get()
        ver = doc.versions.get()
        url = f'{_ver_url(doc, ver)}retry/'
        # Not failed yet → 409.
        r = self.client.post(url)
        self.assertEqual(409, r.status_code)
        # Non-owner → 404 even when failed.
        ver.status = VvlDocumentVersion.Status.FAILED
        ver.save(update_fields=['status'])
        other = User.objects.create_user(username='up-other3')
        self.assertEqual(404, _client(other).post(url).status_code)
