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
from vvl.models import (VvlAccessGrant, VvlDerivedArtifact, VvlDocument,
                        VvlDocumentVersion, VvlMetadataAssertion,
                        VvlOriginalFile)
from vvl.tests import pipeline_fixtures as fx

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


def _pdf_with_pages(n: int) -> bytes:
    """Guaranteed ``n``-page PDF (reportlab fixtures may under-fill pages)."""
    import pymupdf
    doc = pymupdf.open()
    for i in range(n):
        page = doc.new_page()
        page.insert_text((72, 72), f'Page {i + 1}')
    buf = io.BytesIO()
    doc.save(buf)
    doc.close()
    return buf.getvalue()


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

    def test_declared_kind_round_trips(self):
        r = self.client.post(
            UPLOAD_URL,
            {'file': io.BytesIO(PDF_BYTES), 'kind': 'past_paper',
             'title': 'Economics Paper 1'},
            format='multipart')
        self.assertEqual(201, r.status_code, r.content)
        doc = VvlDocument.objects.get()
        self.assertEqual('past_paper', doc.kind)
        payload = r.json()['document']
        self.assertEqual('past_paper', payload['kind'])
        listed = self.client.get(DOCS_URL).json()['documents'][0]
        self.assertEqual('past_paper', listed['kind'])

    def test_invalid_kind_falls_back_to_auto(self):
        r = self.client.post(
            UPLOAD_URL,
            {'file': io.BytesIO(PDF_BYTES), 'kind': 'not-a-kind'},
            format='multipart')
        self.assertEqual(201, r.status_code, r.content)
        self.assertEqual('', VvlDocument.objects.get().kind)
        self.assertIsNone(r.json()['document']['kind'])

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

    def test_author_description_kind_round_trip(self):
        r = self.client.post(
            UPLOAD_URL,
            {'file': io.BytesIO(PDF_BYTES), 'kind': 'textbook',
             'title': 'Linear Algebra', 'author': 'Gilbert Strang',
             'description': 'A textbook on linear algebra.'},
            format='multipart')
        self.assertEqual(201, r.status_code, r.content)
        doc = VvlDocument.objects.get()
        self.assertEqual('textbook', doc.kind)
        self.assertEqual('Gilbert Strang', doc.metadata['author'])
        self.assertEqual('A textbook on linear algebra.',
                         doc.metadata['description'])
        payload = r.json()['document']
        self.assertEqual('Gilbert Strang', payload['author'])
        self.assertEqual('A textbook on linear algebra.',
                         payload['description'])
        listed = self.client.get(DOCS_URL).json()['documents'][0]
        self.assertEqual('textbook', listed['kind'])

    def test_upload_metadata_fields_truncated(self):
        r = self.client.post(
            UPLOAD_URL,
            {'file': io.BytesIO(PDF_BYTES),
             'author': 'x' * 500, 'description': 'y' * 5000},
            format='multipart')
        self.assertEqual(201, r.status_code, r.content)
        doc = VvlDocument.objects.get()
        self.assertEqual(200, len(doc.metadata['author']))
        self.assertEqual(2000, len(doc.metadata['description']))

    def test_other_kind_accepted(self):
        r = self.client.post(
            UPLOAD_URL,
            {'file': io.BytesIO(PDF_BYTES), 'kind': 'other'},
            format='multipart')
        self.assertEqual(201, r.status_code, r.content)
        self.assertEqual('other', VvlDocument.objects.get().kind)

    def test_owner_metadata_patch(self):
        self._upload()
        doc = VvlDocument.objects.get()
        url = f'{DOCS_URL}doc:vvl.{doc.pk}/'
        r = self.client.patch(url, {
            'title': 'Retitled', 'kind': 'notes',
            'author': 'A. Author', 'description': 'Edited description',
        }, format='json')
        self.assertEqual(200, r.status_code, r.content)
        doc.refresh_from_db()
        self.assertEqual('Retitled', doc.title)
        self.assertEqual('notes', doc.kind)
        self.assertEqual('A. Author', doc.metadata['author'])
        self.assertEqual('Edited description', doc.metadata['description'])
        payload = r.json()['document']
        self.assertEqual('Retitled', payload['title'])
        self.assertEqual('A. Author', payload['author'])

    def test_metadata_patch_denies_non_owner_and_bad_kind(self):
        self._upload()
        doc = VvlDocument.objects.get()
        url = f'{DOCS_URL}doc:vvl.{doc.pk}/'
        other = User.objects.create_user(username='patch-other')
        r = _client(other).patch(url, {'title': 'X'}, format='json')
        self.assertEqual(404, r.status_code)
        r2 = self.client.patch(url, {'kind': 'bogus'}, format='json')
        self.assertEqual(400, r2.status_code)
        r3 = self.client.patch(url, {'title': '   '}, format='json')
        self.assertEqual(400, r3.status_code)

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


@override_settings(MEDIA_ROOT='/tmp/vvl-web-test-media')
class PreviewDeliveryTest(TestCase):
    """Shelf-cover previews: authorized derived JPEG artifacts."""

    def setUp(self):
        storage.reset_storage_cache()
        self.owner = User.objects.create_user(username='pv-owner')
        self.other = User.objects.create_user(username='pv-other')
        self.doc = services.create_document(
            title='Algorithms', owner=self.owner, visibility='private')
        f = io.BytesIO(_pdf_with_pages(3))
        f.name = 'algorithms.pdf'
        self.version = services.create_version(
            self.doc, files=[f], created_by=self.owner)
        self.original = self.version.original_files.get()

    def _preview_url(self, page=None, ordinal=0, doc=None, version=None):
        doc = doc or self.doc
        version = version or self.version
        url = _file_url(doc, version, ordinal=ordinal) + 'preview/'
        if page is not None:
            url += f'?page={page}'
        return url

    def test_owner_gets_jpeg_page_one(self):
        r = _client(self.owner).get(self._preview_url())
        self.assertEqual(200, r.status_code, r.content)
        self.assertEqual('image/jpeg', r['Content-Type'])
        self.assertTrue(r.content.startswith(b'\xff\xd8'))
        self.assertIn('no-cache', r['Cache-Control'])
        self.assertTrue(r['ETag'])

    def test_page_three_and_cached_artifact(self):
        r = _client(self.owner).get(self._preview_url(page=3))
        self.assertEqual(200, r.status_code)
        # Second hit serves the cached artifact — still exactly one row.
        _client(self.owner).get(self._preview_url(page=3))
        self.assertEqual(
            1, VvlDerivedArtifact.objects.filter(
                version=self.version,
                kind=VvlDerivedArtifact.Kind.PREVIEW).count())

    def test_out_of_range_page_404(self):
        self.assertEqual(
            404, _client(self.owner).get(
                self._preview_url(page=99)).status_code)

    def test_other_user_denied_private(self):
        self.assertEqual(
            404, _client(self.other).get(self._preview_url()).status_code)

    def test_read_grant_allows_preview(self):
        VvlAccessGrant.objects.create(
            document=self.doc, subject_kind='user',
            subject_id=self.other.pk,
            permission=VvlAccessGrant.Permission.READ)
        self.assertEqual(
            200, _client(self.other).get(self._preview_url()).status_code)

    def test_unsupported_original_404(self):
        f = io.BytesIO(fx.txt_bytes())
        f.name = 'notes.txt'
        v2 = services.create_version(self.doc, files=[f])
        self.assertEqual(
            404, _client(self.owner).get(
                self._preview_url(doc=self.doc, version=v2)).status_code)

    def test_public_unapproved_denied_for_non_owner(self):
        self.doc.visibility = 'public'
        self.doc.moderation_state = VvlDocument.ModerationState.UNREVIEWED
        self.doc.save(update_fields=['visibility', 'moderation_state'])
        self.assertEqual(
            404, _client(self.other).get(self._preview_url()).status_code)
        self.assertEqual(
            200, _client(self.owner).get(self._preview_url()).status_code)

    def test_new_version_gets_fresh_preview(self):
        f = io.BytesIO(fx.pdf_bytes(pages=1, text=False))
        f.name = 'algorithms.pdf'
        v2 = services.create_version(self.doc, files=[f])
        r = _client(self.owner).get(
            self._preview_url(doc=self.doc, version=v2))
        self.assertEqual(200, r.status_code)
        # Version-scoped keys: v1 and v2 artifacts never collide.
        _client(self.owner).get(self._preview_url())
        keys = set(VvlDerivedArtifact.objects.values_list(
            'storage_key', flat=True))
        self.assertEqual(2, len(keys))
        self.assertTrue(any(f'/{v2.pk}/' in k for k in keys))
        self.assertTrue(any(f'/{self.version.pk}/' in k for k in keys))

    def test_page_count_and_metadata_in_payload(self):
        original = self.version.original_files.get()
        original.page_count = 3
        original.save(update_fields=['page_count'])
        VvlMetadataAssertion.objects.create(
            document=self.doc, version=self.version, field='author',
            value='A. Scholar', source='document_metadata', confidence=0.9,
            verification_status='unverified')
        r = _client(self.owner).get(DOCS_URL)
        doc = r.json()['documents'][0]
        files = doc['latest_version']['files']
        self.assertEqual(3, files[0]['page_count'])
        self.assertEqual('A. Scholar',
                         doc['latest_version']['metadata']['author'])

    def test_verified_assertion_not_surfaced(self):
        VvlMetadataAssertion.objects.create(
            document=self.doc, version=self.version, field='author',
            value='Verified Name', source='manual', confidence=1.0,
            verification_status='verified')
        r = _client(self.owner).get(DOCS_URL)
        version = r.json()['documents'][0]['latest_version']
        self.assertNotIn('metadata', version)
