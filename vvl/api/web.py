"""Browser-facing VVL API — WP-F2.4 delivery + WP-F2.5 uploads.

Mounted at ``/api/vvl/`` (session-authenticated, CSRF-protected writes).
This is deliberately separate from the Spark service surface under
``/api/v1/vvl/``: browser callers authenticate as themselves and every
decision runs through ``vvl.access`` — Django remains the authorization
authority.

Endpoints::

    POST   /api/vvl/uploads/                                   multipart upload
    GET    /api/vvl/documents/                                 readable document list
    GET    /api/vvl/documents/<doc_id>/                        document detail
    GET    /api/vvl/documents/<doc_id>/versions/<ver_id>/processing/  status
    POST   /api/vvl/documents/<doc_id>/versions/<ver_id>/retry/        retry failed
    GET    /api/vvl/documents/<doc_id>/versions/<ver_id>/files/<ord>/  delivery

Delivery supports HTTP Range, HEAD, ETag/If-None-Match and streams from
the storage backend without buffering whole files. ``?disposition=
attachment`` selects the download axis (``access.can_download``);
default is the read axis (``access.can_read``). For ``public`` documents
a non-owner additionally requires ``moderation_state='approved'`` — the
same approved-publication gate WP-F2.3 applies to indexing.
"""

import io
import logging
import re
import urllib.parse

from django.conf import settings
from django.db import transaction
from django.http import HttpResponse, StreamingHttpResponse
from django.utils import timezone
from rest_framework import permissions, status
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from .. import access, ids, previews, processing, services, storage
from ..models import (VvlAccessGrant, VvlDocument, VvlDocumentVersion,
                      VvlOriginalFile)
from ..pipeline.detect import inspect_bytes

logger = logging.getLogger(__name__)

# Mime types safe to serve with ``Content-Disposition: inline`` — active
# content (text/html, svg, xml) is always forced to attachment so stored
# uploads can never execute script on the app origin.
_INLINE_SAFE_TYPES = frozenset({
    'application/pdf',
    'text/plain',
})
_INLINE_SAFE_PREFIXES = ('image/',)

_CHUNK = 64 * 1024
_SAFE_NAME = re.compile(r'[^A-Za-z0-9._ ()-]+')

UPLOAD_SOURCES = frozenset({'library', 'spark_chat'})

# Optional uploader-declared document type (WP-F2 shelf classification).
# Values mirror the frontend shelf buckets; anything else — including a
# missing field — falls back to pipeline/filename heuristics. Stored on
# ``VvlDocument.kind``; never treated as verified institutional metadata.
# ``textbook``/``other`` extend the set for the professional upload form's
# category picker (Books / Textbooks / Past Papers / Lecture Notes /
# Assignments / Research Papers / Other Academic Materials).
UPLOAD_KINDS = frozenset({
    'book', 'textbook', 'past_paper', 'exam', 'cat', 'assignment',
    'notes', 'research', 'slides', 'paper', 'other',
})

# Optional uploader-supplied descriptive metadata. Persisted on
# ``VvlDocument.metadata`` (never verified institutional data) and
# surfaced read-only on document payloads for the details page.
UPLOAD_AUTHOR_MAX = 200
UPLOAD_DESCRIPTION_MAX = 2000


def _err(code, message, http=status.HTTP_400_BAD_REQUEST):
    return Response({'error': {'code': code, 'message': message}},
                    status=http)


def _is_owner(user, document) -> bool:
    return (user is not None and getattr(user, 'is_authenticated', False)
            and document.owner_id is not None
            and user.pk == document.owner_id)


def _parse_doc_id(raw):
    parsed = ids.parse_vvl_id(raw or '')
    if not parsed or parsed[0] != 'doc':
        return None
    try:
        return int(parsed[1].rsplit('.', 1)[-1])
    except (ValueError, IndexError):
        return None


def _parse_version_id(raw):
    parsed = ids.parse_vvl_id(raw or '')
    if not parsed or parsed[0] != 'docver':
        return None
    try:
        return int(parsed[1].rsplit('.', 1)[-1])
    except (ValueError, IndexError):
        return None


def _get_document(pk):
    return (VvlDocument.objects
            .prefetch_related('versions__original_files',
                              'versions__metadata_assertions')
            .filter(pk=pk).first())


def _get_version(doc_id, ver_id):
    return (VvlDocumentVersion.objects
            .select_related('document')
            .prefetch_related('original_files')
            .filter(pk=ver_id, document_id=doc_id).first())


def _publication_gate(user, document) -> access.AccessDecision:
    """Approved-publication gate for public delivery (WP-F2.4).

    Non-owners may only receive bytes of a ``public`` document once it is
    ``approved`` — identical semantics to the WP-F2.3 indexing gate and
    the WP-F2.1 retrieval allowlist. Owners keep access to their own
    unreviewed upload (it is their content; moderation gates *public*
    exposure, not ownership).
    """
    if (document.visibility == 'public'
            and document.moderation_state
            != VvlDocument.ModerationState.APPROVED
            and not _is_owner(user, document)):
        return access.AccessDecision(False, 'publication_pending')
    return access.AccessDecision(True, 'ok')


def _delivery_decision(user, document, version, download):
    return access.can_expose(
        user, document, version, surface='delivery',
        download=bool(download))


def _iso(dt):
    return dt.isoformat() if dt else None


def _client_status(version, run_status=''):
    """Map internal version/run state to the client contract:
    uploaded → queued → processing → ready/failed."""
    if version.status == VvlDocumentVersion.Status.READY:
        return 'ready'
    if version.status == VvlDocumentVersion.Status.FAILED:
        return 'failed'
    if run_status == 'pending':
        return 'queued'
    if run_status == 'running':
        return 'processing'
    if version.status == VvlDocumentVersion.Status.PROCESSING:
        return 'processing'
    if version.status == VvlDocumentVersion.Status.PENDING:
        return 'uploaded'
    return 'uploaded'


# Metadata-assertion fields surfaced on version payloads for shelf cover
# rendering (spine author, subject line, format kind). These are *unverified*
# pipeline candidates — the API exposes them as hints, never as verified
# institutional metadata, and institutional fields are never guessed
# upstream (vvl/pipeline/metadata.py).
_VERSION_META_FIELDS = frozenset({'author', 'subject', 'kind'})


def _version_metadata(version) -> dict:
    """Best unverified assertion per allowlisted field for ``version``."""
    best: dict[str, tuple[float, str]] = {}
    for assertion in version.metadata_assertions.all():
        if assertion.field not in _VERSION_META_FIELDS:
            continue
        if assertion.verification_status != 'unverified':
            continue
        value = (assertion.value or '').strip()
        if not value:
            continue
        confidence = assertion.confidence or 0.0
        current = best.get(assertion.field)
        if current is None or confidence > current[0]:
            best[assertion.field] = (confidence, value[:200])
    return {field: value for field, (_, value) in best.items()}


def _version_payload(version, user, include_files=True):
    status_info = processing.processing_status(version)
    run = status_info.get('run') or {}
    payload = {
        'document_version_id': ids.mint_version_id(version.pk),
        'version_number': version.version_number,
        'status': version.status,
        'client_status': _client_status(version, run.get('status', '')),
        'spark_eligible': version.spark_eligible,
        'published_at': _iso(version.published_at),
        'created_at': _iso(version.created_at),
        'can_read': access.can_read(user, version.document,
                                    version).allowed,
        'can_download': access.can_download(user, version.document,
                                            version).allowed,
    }
    if include_files:
        payload['files'] = [{
            'ordinal': f.ordinal,
            'filename': f.original_filename,
            'mime_type': f.mime_type,
            'size_bytes': f.size_bytes,
            'page_count': f.page_count,
        } for f in version.original_files.all()]
    metadata = _version_metadata(version)
    if metadata:
        payload['metadata'] = metadata
    return payload


def _document_payload(document, user, detail=False):
    current = document.current_version
    readable_versions = [
        v for v in document.versions.all()
        if v.status != VvlDocumentVersion.Status.DELETED
        and (access.can_read(user, document, v).allowed
             or _is_owner(user, document))]
    payload = {
        'document_id': ids.mint_document_id(document.pk),
        'title': document.title,
        'kind': document.kind or None,
        'visibility': document.visibility,
        'moderation_state': document.moderation_state,
        'status': document.status,
        'owner_id': document.owner_id,
        'is_owner': _is_owner(user, document),
        'can_manage_grants': access.can_manage_grants(user, document),
        'is_moderator': _is_moderator(user),
        'current_version_id': (ids.mint_version_id(current.pk)
                               if current else None),
        'created_at': _iso(document.created_at),
        'updated_at': _iso(document.updated_at),
    }
    meta = document.metadata or {}
    author = str(meta.get('author') or '').strip()
    description = str(meta.get('description') or '').strip()
    if author:
        payload['author'] = author[:UPLOAD_AUTHOR_MAX]
    if description:
        payload['description'] = description[:UPLOAD_DESCRIPTION_MAX]
    # Owner identity is only surfaced to principals already trusted with
    # management-level access — never to plain readers of shared docs.
    if (_is_owner(user, document) or _is_moderator(user)
            or access.can_manage_grants(user, document)):
        payload['owner_username'] = (
            document.owner.username if document.owner else None)
    if detail:
        payload['versions'] = [
            _version_payload(v, user) for v in readable_versions]
    else:
        latest = readable_versions[-1] if readable_versions else None
        payload['latest_version'] = (
            _version_payload(latest, user) if latest else None)
    return payload


# ---------------------------------------------------------------------------
# Upload (WP-F2.5)
# ---------------------------------------------------------------------------

class _NamedBlob:
    """Minimal file-like with ``.name`` for ``services.create_version``."""

    def __init__(self, name: str, data: bytes):
        self.name = name
        self._buf = io.BytesIO(data)

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)


class VvlUploadView(APIView):
    """``POST /api/vvl/uploads/`` — multipart ``file`` field.

    Optional fields: ``title``, ``source`` (``library``|``spark_chat``,
    default ``library``), ``kind`` (uploader-declared document type from
    ``UPLOAD_KINDS``; empty = auto-classify), ``conversation_id`` (opaque
    Spark conversation
    reference stored as metadata only — VVL never imports pwanimate
    models), ``client_ref`` (idempotency key).

    Every upload becomes a ``private`` document owned by the requester;
    visibility is never client-selectable here. Both entry points funnel
    into ``services.create_version`` → the existing Celery pipeline.
    """

    permission_classes = [permissions.IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        upload = request.FILES.get('file')
        if upload is None:
            return _err('missing_file', "Expected multipart 'file' field.")

        max_bytes = int(getattr(settings, 'VVL_MAX_FILE_BYTES',
                                50 * 1024 * 1024))
        if upload.size and upload.size > max_bytes:
            return _err('file_too_large',
                        f'file exceeds the {max_bytes} byte limit.')

        filename = (upload.name or 'upload.bin').rsplit('/', 1)[-1]
        data = upload.read()
        if len(data) > max_bytes:
            return _err('file_too_large',
                        f'file exceeds the {max_bytes} byte limit.')
        if len(data) == 0:
            return _err('empty_file', 'file is empty.')

        # Content-sniffed intake — same policy the pipeline enforces,
        # applied *before* any bytes are persisted.
        inspection = inspect_bytes(filename, data)
        if not inspection.ok:
            return _err(inspection.error_code or 'unsupported_format',
                        inspection.error_message or 'file rejected')

        source = (request.data.get('source') or 'library').strip()
        if source not in UPLOAD_SOURCES:
            source = 'library'
        kind = (request.data.get('kind') or '').strip()
        if kind not in UPLOAD_KINDS:
            kind = ''
        conversation_id = (request.data.get('conversation_id') or '')[:128]
        client_ref = (request.data.get('client_ref') or '')[:128]

        # Idempotent submission: a repeated client_ref returns the
        # existing document instead of creating a duplicate pipeline run.
        if client_ref:
            existing = (VvlDocument.objects
                        .filter(owner=request.user,
                                metadata__client_ref=client_ref)
                        .exclude(status=VvlDocument.LifecycleStatus.DELETED)
                        .order_by('-created_at').first())
            if existing is not None:
                return Response(
                    {'document': _document_payload(existing, request.user,
                                                   detail=True),
                     'deduplicated': True},
                    status=status.HTTP_200_OK)

        title = (request.data.get('title') or '').strip()
        if not title:
            title = filename.rsplit('.', 1)[0][:200] or 'Untitled upload'

        try:
            document = services.create_document(
                title=title[:512], owner=request.user, visibility='private',
                kind=kind)
            author = str(request.data.get('author') or '').strip()
            description = str(
                request.data.get('description') or '').strip()
            document.metadata = {
                **(document.metadata or {}),
                'source': source,
                'original_filename': filename[:512],
                'client_ref': client_ref or None,
                'conversation_id': conversation_id or None,
                **({'author': author[:UPLOAD_AUTHOR_MAX]}
                   if author else {}),
                **({'description': description[:UPLOAD_DESCRIPTION_MAX]}
                   if description else {}),
            }
            document.save(update_fields=['metadata', 'updated_at'])
            version = services.create_version(
                document, files=[_NamedBlob(filename, data)],
                created_by=request.user)
        except Exception:  # noqa: BLE001 — never leak internals
            logger.exception('vvl upload failed user=%s file=%s',
                             request.user.pk, filename)
            return _err('upload_failed',
                        'upload could not be stored',
                        status.HTTP_500_INTERNAL_SERVER_ERROR)

        return Response(
            {'document': _document_payload(document, request.user,
                                           detail=True)},
            status=status.HTTP_201_CREATED)


# ---------------------------------------------------------------------------
# Document reads (WP-F2.4/2.5 status surface)
# ---------------------------------------------------------------------------

class VvlDocumentListView(APIView):
    """``GET /api/vvl/documents/`` — documents the caller may read."""

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        docs = (VvlDocument.objects
                .exclude(status=VvlDocument.LifecycleStatus.DELETED)
                .prefetch_related('versions__original_files',
                                  'versions__metadata_assertions')
                .order_by('-updated_at'))
        out = []
        for doc in docs:
            if (access.can_read(request.user, doc,
                                doc.current_version).deny
                    and not access.can_expose(
                        request.user, doc, surface='management').allowed):
                continue
            out.append(_document_payload(doc, request.user))
        return Response({'documents': out})


class VvlDocumentDetailView(APIView):
    """``GET /api/vvl/documents/<doc_id>/`` — detail + per-version state."""

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, doc_id):
        pk = _parse_doc_id(doc_id)
        document = _get_document(pk) if pk else None
        if document is None:
            return _err('not_found', 'document not found',
                        status.HTTP_404_NOT_FOUND)
        # Document-level read gate; per-version filtering happens in the
        # payload so unauthorized versions never leak metadata.
        if access.can_read(request.user, document,
                           document.current_version).deny \
                and not access.can_expose(
                    request.user, document, surface='management').allowed:
            return _err('not_found', 'document not found',
                        status.HTTP_404_NOT_FOUND)
        return Response({'document': _document_payload(
            document, request.user, detail=True)})

    def patch(self, request, doc_id):
        """``PATCH /api/vvl/documents/<doc_id>/`` — owner-only descriptive
        metadata edit (title, kind, author, description). Canonical
        content and versions are immutable; only document-level fields
        the uploader supplied or declared are editable."""
        pk = _parse_doc_id(doc_id)
        document = _get_document(pk) if pk else None
        if document is None or not _is_owner(request.user, document):
            return _err('not_found', 'document not found',
                        status.HTTP_404_NOT_FOUND)
        data = request.data if isinstance(request.data, dict) else {}
        update_fields = []

        if 'title' in data:
            title = str(data.get('title') or '').strip()
            if not title or len(title) > 512:
                return _err('invalid_title',
                            'title must be 1-512 characters',
                            status.HTTP_400_BAD_REQUEST)
            document.title = title
            update_fields.append('title')

        if 'kind' in data:
            kind = str(data.get('kind') or '').strip().lower()
            if kind and kind not in UPLOAD_KINDS:
                return _err('invalid_kind',
                            'kind must be one of: ' + ', '.join(
                                sorted(UPLOAD_KINDS)),
                            status.HTTP_400_BAD_REQUEST)
            document.kind = kind
            update_fields.append('kind')

        meta_updates = {}
        for field, max_len in (('author', UPLOAD_AUTHOR_MAX),
                               ('description', UPLOAD_DESCRIPTION_MAX)):
            if field in data:
                meta_updates[field] = str(
                    data.get(field) or '').strip()[:max_len]
        if meta_updates:
            document.metadata = {
                **(document.metadata or {}), **meta_updates}
            update_fields.append('metadata')

        if not update_fields:
            return _err('empty_update',
                        'no editable fields provided',
                        status.HTTP_400_BAD_REQUEST)
        document.save(update_fields=update_fields + ['updated_at'])
        return Response({'document': _document_payload(
            document, request.user, detail=True)})


class VvlVersionProcessingView(APIView):
    """``GET .../versions/<ver_id>/processing/`` — pipeline status."""

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, doc_id, version_id):
        doc_pk, ver_pk = _parse_doc_id(doc_id), _parse_version_id(version_id)
        version = (_get_version(doc_pk, ver_pk)
                   if doc_pk and ver_pk else None)
        if version is None:
            return _err('not_found', 'version not found',
                        status.HTTP_404_NOT_FOUND)
        if access.can_read(request.user, version.document,
                           version).deny \
                and not access.can_expose(
                    request.user, version.document, surface='management').allowed:
            return _err('not_found', 'version not found',
                        status.HTTP_404_NOT_FOUND)
        info = processing.processing_status(version)
        run = info.get('run') or {}
        return Response({
            'document_version_id': ids.mint_version_id(version.pk),
            'status': version.status,
            'client_status': _client_status(version, run.get('status', '')),
            'run': run,
            'stages': info.get('stages', {}),
        })


class VvlVersionRetryView(APIView):
    """``POST .../versions/<ver_id>/retry/`` — owner-only pipeline retry."""

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, doc_id, version_id):
        doc_pk, ver_pk = _parse_doc_id(doc_id), _parse_version_id(version_id)
        version = (_get_version(doc_pk, ver_pk)
                   if doc_pk and ver_pk else None)
        if version is None or not _is_owner(request.user, version.document):
            return _err('not_found', 'version not found',
                        status.HTTP_404_NOT_FOUND)
        if version.status != VvlDocumentVersion.Status.FAILED:
            return _err('not_retryable',
                        'only failed versions can be retried',
                        status.HTTP_409_CONFLICT)
        run = processing.retry_processing(version, created_by=request.user)
        return Response({
            'document_version_id': ids.mint_version_id(version.pk),
            'client_status': 'queued',
            'run_id': run.pk,
        }, status=status.HTTP_202_ACCEPTED)


# ---------------------------------------------------------------------------
# Secure delivery (WP-F2.4)
# ---------------------------------------------------------------------------

def _safe_filename(name: str) -> str:
    cleaned = _SAFE_NAME.sub('_', name or '').strip(' .')
    return cleaned[:200] or 'download'


def _content_disposition(kind: str, filename: str) -> str:
    ascii_name = _safe_filename(filename).encode('ascii', 'replace') \
        .decode('ascii')
    utf8 = urllib.parse.quote(filename or 'download', safe='')
    return (f'{kind}; filename="{ascii_name}"; '
            f"filename*=UTF-8''{utf8}")


def _etag_for(original: VvlOriginalFile) -> str:
    # checksum is 'sha256:<hex>' — the hex alone is a strong validator.
    digest = (original.checksum or '').split(':', 1)[-1]
    return f'"{digest}"' if digest else ''


def _parse_range(header: str, size: int):
    """Parse a single ``bytes=`` Range. Returns (start, end) inclusive,
    ``None`` for no/unsupported range, or ``'invalid'``."""
    if not header:
        return None
    if not header.startswith('bytes='):
        return None
    spec = header[6:].strip()
    if ',' in spec:  # multi-range unsupported → serve full content
        return None
    if '-' not in spec:
        return 'invalid'
    start_s, _, end_s = spec.partition('-')
    try:
        if start_s == '':  # suffix range: last N bytes
            n = int(end_s)
            if n <= 0:
                return 'invalid'
            return (max(0, size - n), size - 1)
        start = int(start_s)
        end = int(end_s) if end_s else size - 1
    except ValueError:
        return 'invalid'
    if start < 0 or start >= size or end < start:
        return 'invalid'
    return (start, min(end, size - 1))


def _iter_file(fileobj, offset: int, length):
    try:
        if offset:
            fileobj.seek(offset)
        remaining = length
        while remaining is None or remaining > 0:
            want = _CHUNK if remaining is None else min(_CHUNK, remaining)
            chunk = fileobj.read(want)
            if not chunk:
                break
            if remaining is not None:
                remaining -= len(chunk)
            yield chunk
    finally:
        try:
            fileobj.close()
        except Exception:  # noqa: BLE001
            pass


def _inline_allowed(mime: str) -> bool:
    return mime in _INLINE_SAFE_TYPES or mime.startswith(_INLINE_SAFE_PREFIXES)


class VvlFileContentView(APIView):
    """``GET .../files/<ordinal>/`` — authorized original-file delivery.

    ``?disposition=attachment`` selects the download permission axis;
    anything else is the read axis. Range/HEAD/ETag supported; bytes are
    streamed from the storage backend in 64 KiB chunks — the whole file
    is never buffered in application memory.
    """

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, doc_id, version_id, ordinal):
        return self._serve(request, doc_id, version_id, ordinal)

    def head(self, request, doc_id, version_id, ordinal):
        return self._serve(request, doc_id, version_id, ordinal)

    def _serve(self, request, doc_id, version_id, ordinal):
        doc_pk = _parse_doc_id(doc_id)
        ver_pk = _parse_version_id(version_id)
        version = (_get_version(doc_pk, ver_pk)
                   if doc_pk and ver_pk else None)
        if version is None:
            return _err('not_found', 'file not found',
                        status.HTTP_404_NOT_FOUND)

        try:
            ordinal_int = int(ordinal)
        except (TypeError, ValueError):
            return _err('not_found', 'file not found',
                        status.HTTP_404_NOT_FOUND)
        original = (version.original_files
                    .filter(ordinal=ordinal_int).first())
        if original is None:
            return _err('not_found', 'file not found',
                        status.HTTP_404_NOT_FOUND)

        download = (request.query_params.get('disposition')
                    == 'attachment')
        decision = _delivery_decision(request.user, version.document,
                                      version, download)
        if decision.deny:
            # Uniform 404 — never confirm existence to unauthorized
            # callers (mirrors the attachment media endpoints).
            return _err('not_found', 'file not found',
                        status.HTTP_404_NOT_FOUND)

        backend = storage.get_storage()
        size = original.size_bytes or backend.size(original.storage_key)
        mime = original.mime_type or 'application/octet-stream'
        etag = _etag_for(original)
        filename = original.original_filename or 'download'

        disposition_kind = 'attachment'
        if not download and _inline_allowed(mime):
            disposition_kind = 'inline'

        headers = {
            'Content-Type': mime,
            'X-Content-Type-Options': 'nosniff',
            'Accept-Ranges': 'bytes',
            'Cache-Control': 'private, no-cache',
            'Content-Disposition': _content_disposition(
                disposition_kind, filename),
            'ETag': etag,
            'Last-Modified': _http_date(version.created_at),
        }

        # Conditional request → 304 (authorization already rechecked
        # above, so cached validators can never bypass policy).
        if_none_match = request.META.get('HTTP_IF_NONE_MATCH', '')
        if etag and if_none_match:
            candidates = {t.strip() for t in if_none_match.split(',')}
            if etag in candidates or '*' in candidates:
                resp = HttpResponse(status=status.HTTP_304_NOT_MODIFIED)
                for k, v in headers.items():
                    if k not in ('Content-Type', 'Content-Disposition',
                                 'Last-Modified'):
                        resp[k] = v
                return resp

        if request.method == 'HEAD':
            resp = HttpResponse(status=status.HTTP_200_OK)
            for k, v in headers.items():
                resp[k] = v
            resp['Content-Length'] = str(size)
            return resp

        # Range handling.
        range_header = request.META.get('HTTP_RANGE', '')
        if_range = request.META.get('HTTP_IF_RANGE', '')
        parsed = _parse_range(range_header, size) if range_header else None
        if parsed == 'invalid':
            resp = HttpResponse(status=status.HTTP_416_REQUESTED_RANGE_NOT_SATISFIABLE)
            resp['Content-Range'] = f'bytes */{size}'
            resp['Accept-Ranges'] = 'bytes'
            return resp
        if parsed is not None and if_range and etag \
                and if_range.strip() != etag:
            parsed = None  # validator mismatch → ignore Range

        try:
            fileobj = backend.open(original.storage_key)
        except FileNotFoundError:
            return _err('not_found', 'file not found',
                        status.HTTP_404_NOT_FOUND)
        except Exception:  # noqa: BLE001
            logger.exception('vvl storage open failed key=%s',
                             original.storage_key)
            return _err('storage_error', 'file could not be read',
                        status.HTTP_500_INTERNAL_SERVER_ERROR)

        if parsed is not None:
            start, end = parsed
            length = end - start + 1
            resp = StreamingHttpResponse(
                _iter_file(fileobj, start, length), status=206)
            resp['Content-Range'] = f'bytes {start}-{end}/{size}'
        else:
            resp = StreamingHttpResponse(
                _iter_file(fileobj, 0, size), status=200)
        for k, v in headers.items():
            resp[k] = v
        resp['Content-Length'] = str(
            (parsed[1] - parsed[0] + 1) if parsed is not None else size)
        return resp


class VvlFilePreviewView(APIView):
    """``GET .../files/<ordinal>/preview/?page=N`` — rendered page preview.

    Same read-axis authorization and approved-publication gate as original
    delivery; the bytes are a derived JPEG artifact, never the original
    file. Unsupported originals and out-of-range pages return a uniform
    404 so the client can render its designed fallback. Previews are
    cached per (version, ordinal, page) — versions are immutable, so a
    new version can never serve a stale image.
    """

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, doc_id, version_id, ordinal):
        doc_pk = _parse_doc_id(doc_id)
        ver_pk = _parse_version_id(version_id)
        version = (_get_version(doc_pk, ver_pk)
                   if doc_pk and ver_pk else None)
        if version is None:
            return _err('not_found', 'file not found',
                        status.HTTP_404_NOT_FOUND)
        try:
            ordinal_int = int(ordinal)
        except (TypeError, ValueError):
            return _err('not_found', 'file not found',
                        status.HTTP_404_NOT_FOUND)
        original = (version.original_files
                    .filter(ordinal=ordinal_int).first())
        if original is None:
            return _err('not_found', 'file not found',
                        status.HTTP_404_NOT_FOUND)

        decision = _delivery_decision(request.user, version.document,
                                      version, download=False)
        if decision.deny:
            return _err('not_found', 'file not found',
                        status.HTTP_404_NOT_FOUND)

        try:
            page = int(request.query_params.get('page') or 1)
        except (TypeError, ValueError):
            return _err('invalid_request', 'page must be an integer')
        if page < 1:
            return _err('invalid_request', 'page must be >= 1')

        artifact = previews.preview_for(version, original, page)
        if artifact is None:
            return _err('preview_unavailable',
                        'no preview available for this file',
                        status.HTTP_404_NOT_FOUND)

        backend = storage.get_storage()
        try:
            size = backend.size(artifact.storage_key)
            with backend.open(artifact.storage_key) as fh:
                payload = fh.read()
        except Exception:  # noqa: BLE001
            logger.exception('vvl preview read failed key=%s',
                             artifact.storage_key)
            return _err('storage_error', 'preview could not be read',
                        status.HTTP_500_INTERNAL_SERVER_ERROR)

        digest = (artifact.checksum or '').split(':', 1)[-1]
        resp = HttpResponse(payload,
                            content_type=artifact.mime_type
                            or 'image/jpeg')
        resp['X-Content-Type-Options'] = 'nosniff'
        # Authorization is rechecked on every request — never allow a
        # shared cache to outlive a revoked grant.
        resp['Cache-Control'] = 'private, no-cache'
        resp['Content-Length'] = str(size)
        if digest:
            resp['ETag'] = f'"{digest}"'
        return resp


def _http_date(dt) -> str:
    from django.utils.http import http_date
    return http_date(dt.timestamp()) if dt else ''


# ---------------------------------------------------------------------------
# Authenticated sharing — grant management (WP-F2.6)
# ---------------------------------------------------------------------------

_GRANT_PERMISSION_VALUES = frozenset(
    p for p in VvlAccessGrant.Permission.values)


def _is_moderator(user) -> bool:
    return bool(user is not None
                and getattr(user, 'is_authenticated', False)
                and (getattr(user, 'is_staff', False)
                     or getattr(user, 'is_superuser', False)))


def _grant_payload(grant: VvlAccessGrant,
                   usernames: dict | None = None) -> dict:
    return {
        'grant_id': grant.pk,
        'subject_kind': grant.subject_kind,
        'subject_id': grant.subject_id,
        'subject_username': (
            (usernames or {}).get(grant.subject_id)
            if grant.subject_kind == VvlAccessGrant.SubjectKind.USER
            else None),
        'permission': grant.permission,
        'version_id': (ids.mint_version_id(grant.version_id)
                       if grant.version_id else None),
        'expires_at': _iso(grant.expires_at),
        'created_at': _iso(grant.created_at),
    }


class VvlGrantListCreateView(APIView):
    """``GET|POST /api/vvl/documents/<doc_id>/grants/``.

    GET lists active+expired grants (manager only). POST body::

        {"username": "...", "permissions": ["read", "download"],
         "version_id": "docver:vvl.N" (optional), "expires_at": ISO (optional)}

    One ``VvlAccessGrant`` row is created per requested permission.
    Permissions are ceiling-checked against
    ``access.grantable_permissions`` — a non-owner ADMIN grantee cannot
    mint ADMIN grants, and nobody can grant what they do not hold.
    """

    permission_classes = [permissions.IsAuthenticated]

    def _document_or_404(self, request, doc_id):
        pk = _parse_doc_id(doc_id)
        document = _get_document(pk) if pk else None
        if document is None:
            return None, _err('not_found', 'document not found',
                              status.HTTP_404_NOT_FOUND)
        return document, None

    def get(self, request, doc_id):
        document, err = self._document_or_404(request, doc_id)
        if err:
            return err
        if not access.can_manage_grants(request.user, document):
            return _err('forbidden', 'grant management requires owner '
                        'or admin grant', status.HTTP_403_FORBIDDEN)
        grants = list(document.access_grants
                      .select_related('version')
                      .order_by('subject_id', 'permission'))
        from django.contrib.auth import get_user_model
        user_ids = [g.subject_id for g in grants
                    if g.subject_kind == VvlAccessGrant.SubjectKind.USER]
        usernames = dict(get_user_model().objects
                         .filter(pk__in=user_ids)
                         .values_list('pk', 'username'))
        return Response({'grants': [
            _grant_payload(g, usernames) for g in grants]})

    def post(self, request, doc_id):
        document, err = self._document_or_404(request, doc_id)
        if err:
            return err
        if document.status == VvlDocument.LifecycleStatus.DELETED:
            return _err('not_found', 'document not found',
                        status.HTTP_404_NOT_FOUND)
        if not access.can_manage_grants(request.user, document):
            return _err('forbidden', 'grant management requires owner '
                        'or admin grant', status.HTTP_403_FORBIDDEN)

        data = request.data or {}
        username = (data.get('username') or '').strip()
        if not username:
            return _err('invalid_request', 'username is required')
        from django.contrib.auth import get_user_model
        subject = (get_user_model().objects
                   .filter(username__iexact=username).first())
        if subject is None:
            return _err('user_not_found', 'user not found',
                        status.HTTP_404_NOT_FOUND)

        raw_perms = data.get('permissions')
        if isinstance(raw_perms, str):
            raw_perms = [raw_perms]
        if not raw_perms:
            return _err('invalid_request', 'permissions is required')
        requested = []
        for p in raw_perms:
            p = str(p).strip().lower()
            if p not in _GRANT_PERMISSION_VALUES:
                return _err('invalid_permission',
                            f'unknown permission: {p}')
            requested.append(p)
        requested = sorted(set(requested))

        grantable = access.grantable_permissions(request.user, document)
        overreach = [p for p in requested if p not in grantable]
        if overreach:
            return _err('permission_denied',
                        'cannot grant permissions you do not hold: '
                        + ', '.join(overreach),
                        status.HTTP_403_FORBIDDEN)

        # Optional version scope — must belong to this document.
        version = None
        version_raw = data.get('version_id')
        if version_raw:
            ver_pk = _parse_version_id(version_raw)
            if ver_pk is None:
                return _err('invalid_version', 'bad version_id')
            version = (VvlDocumentVersion.objects
                       .filter(pk=ver_pk, document=document).first())
            if version is None:
                return _err('invalid_version',
                            'version does not belong to document')

        expires_at = None
        expires_raw = data.get('expires_at')
        if expires_raw:
            from django.utils.dateparse import parse_datetime
            expires_at = parse_datetime(str(expires_raw))
            if expires_at is None:
                return _err('invalid_request', 'bad expires_at')

        # Granting to the owner is a no-op — ownership already covers it.
        created, existing = [], []
        now = timezone.now()
        with transaction.atomic():
            for perm in requested:
                dup = (VvlAccessGrant.objects
                       .filter(document=document, version=version,
                               subject_kind=VvlAccessGrant.SubjectKind.USER,
                               subject_id=subject.pk, permission=perm)
                       .first())
                if dup is not None and (
                        dup.expires_at is None or dup.expires_at > now):
                    existing.append(dup)
                    continue
                grant = VvlAccessGrant.objects.create(
                    document=document, version=version,
                    subject_kind=VvlAccessGrant.SubjectKind.USER,
                    subject_id=subject.pk, permission=perm,
                    granted_by=request.user, expires_at=expires_at)
                created.append(grant)
                services.record_moderation(
                    document, request.user, 'grant_created',
                    metadata={'subject_id': subject.pk,
                              'subject_username': subject.username,
                              'permission': perm,
                              'version_id': (ids.mint_version_id(version.pk)
                                             if version else None)})
        return Response({
            'grants': [_grant_payload(g, {subject.pk: subject.username})
                       for g in created + existing],
            'deduplicated': len(existing),
        }, status=status.HTTP_201_CREATED)


class VvlGrantRevokeView(APIView):
    """``POST /api/vvl/documents/<doc_id>/grants/<grant_id>/revoke/``.

    Deletes the grant row (revocation must deny the *next* request —
    ``_active_grants`` reads live rows, and the WP-F2.1 allowlist is
    resolved per retrieval invocation, so no event or cache is needed).
    """

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, doc_id, grant_id):
        pk = _parse_doc_id(doc_id)
        document = _get_document(pk) if pk else None
        if document is None:
            return _err('not_found', 'document not found',
                        status.HTTP_404_NOT_FOUND)
        if not access.can_manage_grants(request.user, document):
            return _err('forbidden', 'grant management requires owner '
                        'or admin grant', status.HTTP_403_FORBIDDEN)
        grant = (document.access_grants.filter(pk=grant_id).first())
        if grant is None:
            return _err('not_found', 'grant not found',
                        status.HTTP_404_NOT_FOUND)
        with transaction.atomic():
            services.record_moderation(
                document, request.user, 'grant_revoked',
                metadata={'grant_id': grant.pk,
                          'subject_id': grant.subject_id,
                          'permission': grant.permission})
            grant.delete()
        return Response({'revoked': True, 'grant_id': grant_id})


# ---------------------------------------------------------------------------
# Publication lifecycle — submit / moderate (WP-F2.7)
# ---------------------------------------------------------------------------

class VvlModerationSubmitView(APIView):
    """``POST /api/vvl/documents/<doc_id>/submit/`` — owner only.

    Moves ``unreviewed``/``rejected`` → ``pending_review``. Visibility is
    never touched: the document remains private throughout review.
    """

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, doc_id):
        pk = _parse_doc_id(doc_id)
        document = _get_document(pk) if pk else None
        if document is None or not _is_owner(request.user, document):
            return _err('not_found', 'document not found',
                        status.HTTP_404_NOT_FOUND)
        try:
            services.submit_for_review(document, request.user)
        except services.ModerationError as exc:
            return _err(exc.code, exc.message, status.HTTP_409_CONFLICT)
        return Response({'document': _document_payload(
            document, request.user, detail=True)})


class VvlModerationActionView(APIView):
    """``POST /api/vvl/documents/<doc_id>/moderation/<action>/``.

    ``action`` ∈ approve | reject | publish | unpublish.
    approve/reject/publish are staff-only; unpublish also allows the
    document owner. All transitions write ``VvlModerationRecord`` and
    emit ``access_changed`` for every READY version.
    """

    permission_classes = [permissions.IsAuthenticated]
    _ACTIONS = {
        'approve': services.approve,
        'reject': services.reject,
        'publish': services.publish,
        'unpublish': services.unpublish,
    }

    def post(self, request, doc_id, action):
        fn = self._ACTIONS.get(action)
        if fn is None:
            return _err('not_found', 'unknown moderation action',
                        status.HTTP_404_NOT_FOUND)
        pk = _parse_doc_id(doc_id)
        document = _get_document(pk) if pk else None
        if document is None:
            return _err('not_found', 'document not found',
                        status.HTTP_404_NOT_FOUND)
        staff = _is_moderator(request.user)
        if action == 'unpublish':
            allowed = staff or _is_owner(request.user, document)
        else:
            allowed = staff
        if not allowed:
            # Uniform 404 — do not confirm the document exists to users
            # who can neither own nor moderate it.
            return _err('not_found', 'document not found',
                        status.HTTP_404_NOT_FOUND)
        reason = str((request.data or {}).get('reason') or '')[:2000]
        try:
            fn(document, request.user, reason=reason)
        except services.ModerationError as exc:
            return _err(exc.code, exc.message, status.HTTP_409_CONFLICT)
        return Response({'document': _document_payload(
            document, request.user, detail=True)})


class VvlModerationQueueView(APIView):
    """``GET /api/vvl/moderation/queue/`` — staff-only pending-review
    list for the moderation UI."""

    permission_classes = [permissions.IsAuthenticated]

    # Lifecycle states the queue can surface. Default (no ``state`` param)
    # preserves the original pending-review + approved-unpublished view.
    _QUEUE_STATES = {
        'pending_review': [VvlDocument.ModerationState.PENDING_REVIEW],
        'approved': [VvlDocument.ModerationState.APPROVED],
        'rejected': [VvlDocument.ModerationState.REJECTED],
        'published': ['__published__'],
        'all': ['__all__'],
    }

    def get(self, request):
        if not _is_moderator(request.user):
            return _err('forbidden', 'moderator access required',
                        status.HTTP_403_FORBIDDEN)
        state = str(request.query_params.get('state') or '').strip()
        states = self._QUEUE_STATES.get(state)
        if state and states is None:
            return _err('invalid_state',
                        'state must be one of: pending_review, approved, '
                        'rejected, published, all',
                        status.HTTP_400_BAD_REQUEST)
        query = str(request.query_params.get('q') or '').strip()

        docs = VvlDocument.objects.exclude(
            status=VvlDocument.LifecycleStatus.DELETED)
        if states is None:
            docs = docs.filter(
                moderation_state__in=[
                    VvlDocument.ModerationState.PENDING_REVIEW,
                    VvlDocument.ModerationState.APPROVED],
            ).exclude(visibility='public')
        elif '__all__' in states:
            pass
        elif '__published__' in states:
            docs = docs.filter(visibility='public')
        else:
            docs = docs.filter(moderation_state__in=states)
            if state == 'approved':
                docs = docs.exclude(visibility='public')
        if query:
            docs = docs.filter(title__icontains=query)
        docs = (docs
                .select_related('owner', 'current_version')
                .prefetch_related('versions__original_files',
                                  'versions__metadata_assertions',
                                  'moderation_records')
                .order_by('updated_at')[:100])
        out = []
        for doc in docs:
            payload = _document_payload(doc, request.user, detail=False)
            payload['owner_username'] = (
                doc.owner.username if doc.owner else None)
            payload['submitted_at'] = _iso(
                doc.moderation_records.filter(action='submitted')
                .order_by('-created_at').values_list(
                    'created_at', flat=True).first())
            out.append(payload)
        return Response({'documents': out})


class VvlModerationHistoryView(APIView):
    """``GET /api/vvl/documents/<doc_id>/moderation/history/`` —
    immutable moderation audit trail. Visible to owner and staff."""

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, doc_id):
        pk = _parse_doc_id(doc_id)
        document = _get_document(pk) if pk else None
        if document is None:
            return _err('not_found', 'document not found',
                        status.HTTP_404_NOT_FOUND)
        if not (_is_owner(request.user, document)
                or _is_moderator(request.user)):
            return _err('not_found', 'document not found',
                        status.HTTP_404_NOT_FOUND)
        records = (document.moderation_records
                   .select_related('actor')
                   .order_by('-created_at')[:100])
        return Response({'records': [{
            'action': r.action,
            'reason': r.reason,
            'actor': r.actor.username if r.actor else None,
            'actor_id': r.actor_id,
            'metadata': r.metadata,
            'created_at': _iso(r.created_at),
        } for r in records]})
