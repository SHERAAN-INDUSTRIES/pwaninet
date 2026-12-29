"""On-demand page-preview rendering for VVL originals.

Shelf covers need a small first-page (and second-leaf) image per document.
The pipeline stores originals privately and never exposes them; previews
are derived artifacts rendered lazily on the first authorized request and
cached as ``VvlDerivedArtifact(kind=PREVIEW)`` rows keyed by
(version, ordinal, page). Versions are immutable, so a preview can never
go stale — a new version gets new artifact keys and new URLs.

Only raster-friendly sources are supported: PDF (via PyMuPDF, already a
pipeline dependency) and raster images (via Pillow). Office/text originals
return ``None`` and the client renders its designed fallback — no fake
artwork is ever substituted.
"""

import io
import logging
import os
import tempfile

from . import storage
from .models import VvlDerivedArtifact, VvlOriginalFile, VvlDocumentVersion

logger = logging.getLogger('vvl.previews')

# Shelf mockups render covers ~150–320 px wide; 720 px keeps previews crisp
# on retina without storing multi-megabyte page renders.
PREVIEW_MAX_WIDTH = 720
_JPEG_QUALITY = 82
_MAX_PREVIEW_PAGE = 10000

_IMAGE_EXTENSIONS = {
    '.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp', '.tif', '.tiff',
}


def _is_pdf(original: VvlOriginalFile) -> bool:
    if original.mime_type == 'application/pdf':
        return True
    return (original.original_filename or '').lower().endswith('.pdf')


def _is_image(original: VvlOriginalFile) -> bool:
    if (original.mime_type or '').startswith('image/'):
        return True
    name = (original.original_filename or '').lower()
    return any(name.endswith(ext) for ext in _IMAGE_EXTENSIONS)


def preview_supported(original: VvlOriginalFile) -> bool:
    return _is_pdf(original) or _is_image(original)


def _artifact_key(document_id: int, version_id: int, ordinal: int,
                  page: int) -> str:
    return storage.storage_key(document_id, version_id, 'artifact',
                               f'preview-{ordinal}-p{page}.jpg')


def _spill_to_tempfile(fileobj) -> str:
    """Stream a storage object to a temp file for renderer libraries."""
    fd, path = tempfile.mkstemp(prefix='vvl-preview-', suffix='.bin')
    try:
        with os.fdopen(fd, 'wb') as out:
            while True:
                chunk = fileobj.read(1024 * 1024)
                if not chunk:
                    break
                out.write(chunk)
    except Exception:
        os.unlink(path)
        raise
    return path


def _render_pdf(path: str, page_index: int) -> tuple[bytes, int] | None:
    """Render one PDF page to JPEG. Returns (jpeg_bytes, page_count)."""
    import pymupdf
    from PIL import Image

    doc = pymupdf.open(path)
    try:
        page_count = doc.page_count
        if page_index < 0 or page_index >= page_count:
            return None
        page = doc[page_index]
        zoom = min(3.0, max(0.4, PREVIEW_MAX_WIDTH / page.rect.width))
        pixmap = page.get_pixmap(
            matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
        image = Image.frombytes('RGB', (pixmap.width, pixmap.height),
                                pixmap.samples)
    finally:
        doc.close()
    buf = io.BytesIO()
    image.save(buf, format='JPEG', quality=_JPEG_QUALITY, optimize=True)
    return buf.getvalue(), page_count


def _render_image(path: str) -> bytes | None:
    """Re-encode a raster original as a sized JPEG preview."""
    from PIL import Image

    image = Image.open(path)
    try:
        image.load()
        if image.mode in ('RGBA', 'LA', 'P'):
            rgba = image.convert('RGBA')
            background = Image.new('RGB', rgba.size, (255, 255, 255))
            background.paste(rgba, mask=rgba.split()[-1])
            image = background
        elif image.mode != 'RGB':
            image = image.convert('RGB')
        image.thumbnail((PREVIEW_MAX_WIDTH * 2, PREVIEW_MAX_WIDTH * 4))
        buf = io.BytesIO()
        image.save(buf, format='JPEG', quality=_JPEG_QUALITY, optimize=True)
        return buf.getvalue()
    finally:
        image.close()


def _save_preview(version: VvlDocumentVersion, original: VvlOriginalFile,
                  page: int, jpeg: bytes, page_count: int | None):
    backend = storage.get_storage()
    doc = version.document
    key = _artifact_key(doc.pk, version.pk, original.ordinal, page)
    checksum, size = storage.checksum_fileobj(io.BytesIO(jpeg))
    backend.save(key, io.BytesIO(jpeg))
    meta = {'ordinal': original.ordinal, 'page': page,
            'renderer': 'on_demand'}
    if page_count:
        meta['source_page_count'] = page_count
    artifact, _ = VvlDerivedArtifact.objects.get_or_create(
        version=version, kind=VvlDerivedArtifact.Kind.PREVIEW,
        storage_key=key,
        defaults={
            'mime_type': 'image/jpeg', 'size_bytes': size,
            'checksum': checksum, 'produced_by_stage': 'preview',
            'metadata': meta,
        })
    return artifact


def preview_for(version: VvlDocumentVersion,
                original: VvlOriginalFile,
                page: int) -> VvlDerivedArtifact | None:
    """Return the cached preview artifact for ``page``, rendering on miss.

    ``page`` is 1-based. Returns ``None`` for unsupported originals,
    out-of-range pages or render failures — callers map that to 404 and
    the client falls back to its designed placeholder.
    """
    if page < 1 or page > _MAX_PREVIEW_PAGE:
        return None
    if not preview_supported(original):
        return None

    doc = version.document
    key = _artifact_key(doc.pk, version.pk, original.ordinal, page)
    backend = storage.get_storage()
    existing = (VvlDerivedArtifact.objects
                .filter(version=version,
                        kind=VvlDerivedArtifact.Kind.PREVIEW,
                        storage_key=key)
                .first())
    if existing is not None and backend.exists(key):
        return existing

    tmp_path = None
    try:
        with backend.open(original.storage_key) as fh:
            tmp_path = _spill_to_tempfile(fh)
        if _is_pdf(original):
            rendered = _render_pdf(tmp_path, page - 1)
            if rendered is None:
                return None
            jpeg, page_count = rendered
            # Self-heal page_count for versions processed before the
            # extract stage recorded it.
            if original.page_count is None and page_count:
                original.page_count = page_count
                original.save(update_fields=['page_count'])
        else:
            jpeg = _render_image(tmp_path)
            if jpeg is None:
                return None
            page_count = None
        return _save_preview(version, original, page, jpeg, page_count)
    except Exception:  # noqa: BLE001 — preview is best-effort, never fatal
        logger.exception('vvl preview render failed doc=%s ver=%s ord=%s p=%s',
                         doc.pk, version.pk, original.ordinal, page)
        return None
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
