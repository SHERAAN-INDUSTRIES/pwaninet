"""Stage A — intake validation and content-based format detection.

Two entry points:

- ``validate_upload(files)`` — pre-storage check for upload paths (the
  future HTTP API calls this *before* ``services.create_version``).
- ``inspect_file(path)`` — in-pipeline S0/S1 inspection of stored
  originals; content sniffing via libmagic, never the filename.

Deny-by-default: anything outside ``SUPPORTED_MIMES`` fails with a
machine-readable ``error_code``. Archives, executables, scripts, OLE
documents (``.doc/.xls/.ppt``) and macro-enabled formats are rejected or
explicitly unsupported — uploaded content is never executed or expanded.
"""

import os
from dataclasses import dataclass, field

# ---------------------------------------------------------------------------
# MIME → processing family routing table
# ---------------------------------------------------------------------------

FAMILY_PDF = 'pdf'
FAMILY_DOCX = 'docx'
FAMILY_PPTX = 'pptx'
FAMILY_XLSX = 'xlsx'
FAMILY_TEXT = 'text'
FAMILY_HTML = 'html'
FAMILY_CSV = 'csv'
FAMILY_IMAGE = 'image'

OOXML = 'application/vnd.openxmlformats-officedocument'

SUPPORTED_MIMES = {
    # PDF
    'application/pdf': FAMILY_PDF,
    # OOXML
    f'{OOXML}.wordprocessingml.document': FAMILY_DOCX,
    f'{OOXML}.presentationml.presentation': FAMILY_PPTX,
    f'{OOXML}.spreadsheetml.sheet': FAMILY_XLSX,
    # Plain formats
    'text/plain': FAMILY_TEXT,
    'text/html': FAMILY_HTML,
    'text/csv': FAMILY_CSV,
    # Raster images (OCR path)
    'image/png': FAMILY_IMAGE,
    'image/jpeg': FAMILY_IMAGE,
    'image/tiff': FAMILY_IMAGE,
    'image/bmp': FAMILY_IMAGE,
    'image/webp': FAMILY_IMAGE,
    'image/gif': FAMILY_IMAGE,
}

# Explicitly recognized but unsupported — fail with a precise reason rather
# than a generic "unknown" so operators can see *why*.
KNOWN_UNSUPPORTED_MIMES = {
    'application/msword': 'legacy_doc_ole',
    'application/vnd.ms-excel': 'legacy_xls_ole',
    'application/vnd.ms-powerpoint': 'legacy_ppt_ole',
    'application/zip': 'archive_or_ooxml_unrecognized',
    'application/x-zip-compressed': 'archive_or_ooxml_unrecognized',
    'application/x-rar-compressed': 'archive',
    'application/gzip': 'archive',
    'application/x-tar': 'archive',
    'application/x-7z-compressed': 'archive',
    'application/x-bzip2': 'archive',
    'application/x-msdownload': 'executable',
    'application/x-executable': 'executable',
    'application/x-dosexec': 'executable',
    'application/x-sh': 'script',
    'application/x-python-code': 'script',
    'application/javascript': 'script',
    'text/x-python': 'script',
    'application/vnd.ms-word.document.macroEnabled.12': 'macro_enabled',
    'application/vnd.ms-excel.sheet.macroEnabled.12': 'macro_enabled',
    'application/vnd.ms-powerpoint.presentation.macroEnabled.12': 'macro_enabled',
}

_EXTENSION_HINTS = {
    '.pdf': FAMILY_PDF,
    '.docx': FAMILY_DOCX,
    '.pptx': FAMILY_PPTX,
    '.xlsx': FAMILY_XLSX,
    '.txt': FAMILY_TEXT,
    '.md': FAMILY_TEXT,
    '.html': FAMILY_HTML,
    '.htm': FAMILY_HTML,
    '.csv': FAMILY_CSV,
    '.png': FAMILY_IMAGE,
    '.jpg': FAMILY_IMAGE,
    '.jpeg': FAMILY_IMAGE,
    '.tif': FAMILY_IMAGE,
    '.tiff': FAMILY_IMAGE,
    '.bmp': FAMILY_IMAGE,
    '.webp': FAMILY_IMAGE,
    '.gif': FAMILY_IMAGE,
}

_HEADER_BYTES = 8192


class IntakeError(ValueError):
    """Validation failure with a machine-readable ``code``."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class FileInspection:
    """Result of content-based inspection for one file."""

    filename: str
    size_bytes: int
    detected_mime: str
    family: str = ''
    supported: bool = False
    error_code: str = ''
    error_message: str = ''
    warnings: list = field(default_factory=list)
    extension_family: str = ''
    magic_used: bool = False

    @property
    def ok(self) -> bool:
        return self.supported and not self.error_code


def _magic_mime(header: bytes) -> str:
    """libmagic MIME detection; returns '' when unavailable."""
    try:
        import magic  # python-magic, lazy import
        return (magic.from_buffer(header, mime=True) or '').strip()
    except Exception:  # noqa: BLE001 — detection is best-effort layered
        return ''


def sniff_mime(header: bytes) -> str:
    """Best-effort MIME from raw bytes: libmagic first, then signatures."""
    mime = _magic_mime(header)
    if mime:
        return mime
    # Minimal signature fallback when libmagic is absent.
    if header[:5] == b'%PDF-':
        return 'application/pdf'
    if header[:4] == b'PK\x03\x04':
        return 'application/zip'  # OOXML without libmagic is ambiguous
    if header[:8] == b'\x89PNG\r\n\x1a\n':
        return 'image/png'
    if header[:3] == b'\xff\xd8\xff':
        return 'image/jpeg'
    if header[:4] == b'GIF8':
        return 'image/gif'
    if header[:2] == b'BM':
        return 'image/bmp'
    if header[:4] in (b'II*\x00', b'MM\x00*'):
        return 'image/tiff'
    try:
        header.decode('utf-8')
        return 'text/plain'
    except UnicodeDecodeError:
        return 'application/octet-stream'


def extension_family(filename: str) -> str:
    ext = os.path.splitext(filename or '')[1].lower()
    return _EXTENSION_HINTS.get(ext, '')


def _apply_detected(insp: FileInspection, mime: str) -> FileInspection:
    insp.detected_mime = mime
    insp.magic_used = bool(_magic_mime(
        getattr(insp, '_header', b'') or b''))
    if mime in SUPPORTED_MIMES:
        insp.family = SUPPORTED_MIMES[mime]
        insp.supported = True
    elif mime in KNOWN_UNSUPPORTED_MIMES:
        reason = KNOWN_UNSUPPORTED_MIMES[mime]
        insp.error_code = 'unsupported_format'
        insp.error_message = (
            f'detected type {mime!r} is not supported ({reason})')
    else:
        insp.error_code = 'unsupported_format'
        insp.error_message = f'detected type {mime!r} is not supported'
    if insp.extension_family and insp.family \
            and insp.extension_family != insp.family:
        insp.warnings.append(
            f'extension suggests {insp.extension_family} but content is '
            f'{insp.family}')
    return insp


def inspect_head(filename: str, size_bytes: int,
                 header: bytes) -> FileInspection:
    """Inspect from (filename, size, head-bytes) — pipeline S0 path that
    avoids materializing the whole file."""
    from django.conf import settings
    max_bytes = int(getattr(settings, 'VVL_MAX_FILE_BYTES',
                            50 * 1024 * 1024))
    insp = FileInspection(filename=filename or 'upload.bin',
                          size_bytes=size_bytes, detected_mime='',
                          magic_used=False)
    insp.extension_family = extension_family(insp.filename)
    insp._header = header  # type: ignore[attr-defined]
    if size_bytes == 0:
        insp.error_code, insp.error_message = 'empty_file', 'file is empty'
        return insp
    if size_bytes > max_bytes:
        insp.error_code = 'file_too_large'
        insp.error_message = (
            f'file size {size_bytes} exceeds limit {max_bytes}')
        return insp
    return _apply_detected(insp, sniff_mime(header))


def inspect_bytes(filename: str, data: bytes, *,
                  max_file_bytes: int | None = None) -> FileInspection:
    """Inspect in-memory bytes (pre-storage path)."""
    from django.conf import settings

    max_bytes = (max_file_bytes
                 if max_file_bytes is not None
                 else int(getattr(settings, 'VVL_MAX_FILE_BYTES',
                                   50 * 1024 * 1024)))
    size = len(data)
    insp = FileInspection(filename=filename or 'upload.bin',
                          size_bytes=size,
                          detected_mime='', magic_used=False)
    insp.extension_family = extension_family(insp.filename)

    if size == 0:
        insp.error_code, insp.error_message = 'empty_file', 'file is empty'
        return insp
    if size > max_bytes:
        insp.error_code = 'file_too_large'
        insp.error_message = (
            f'file size {size} exceeds limit {max_bytes}')
        return insp

    header = data[:_HEADER_BYTES]
    insp._header = header  # type: ignore[attr-defined]
    return _apply_detected(insp, sniff_mime(header))


def inspect_file(path: str, *, max_file_bytes: int | None = None) -> FileInspection:
    """Inspect a stored file on disk (pipeline S0). Reads head + size only."""
    from django.conf import settings

    max_bytes = (max_file_bytes
                 if max_file_bytes is not None
                 else int(getattr(settings, 'VVL_MAX_FILE_BYTES',
                                   50 * 1024 * 1024)))
    filename = os.path.basename(path)
    size = os.path.getsize(path)
    insp = FileInspection(filename=filename, size_bytes=size,
                          detected_mime='', magic_used=False)
    insp.extension_family = extension_family(filename)

    if size == 0:
        insp.error_code, insp.error_message = 'empty_file', 'file is empty'
        return insp
    if size > max_bytes:
        insp.error_code = 'file_too_large'
        insp.error_message = (
            f'file size {size} exceeds limit {max_bytes}')
        return insp

    with open(path, 'rb') as fh:
        header = fh.read(_HEADER_BYTES)
    insp._header = header  # type: ignore[attr-defined]
    return _apply_detected(insp, sniff_mime(header))


def validate_upload(files) -> list:
    """Pre-storage intake check. ``files``: iterable of file-like objects
    with ``.name``. Reads each fully into memory (same buffering model as
    ``services.create_version`` — streaming ingest is a documented deferral).

    Returns list of ``FileInspection``; raises ``IntakeError`` on the first
    hard failure so callers fail fast before any bytes are persisted.
    """
    verdicts = []
    for f in files:
        name = getattr(f, 'name', 'upload.bin') or 'upload.bin'
        data = f.read()
        try:
            f.seek(0)
        except (AttributeError, OSError):
            pass
        insp = inspect_bytes(name, data)
        if not insp.ok:
            raise IntakeError(insp.error_code or 'validation_failed',
                              insp.error_message)
        verdicts.append(insp)
    return verdicts
