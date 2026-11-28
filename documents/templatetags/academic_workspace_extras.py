"""
Template helpers for the VASTO Student Dashboard workspace.
Exposes the per-unit tint palette from documents.academic.workspace to
templates so units and timetable blocks colour-code consistently.
"""
from django import template

from ..academic.workspace import unit_tint

register = template.Library()


@register.filter
def unit_tint_var(unit_code, which="ubg"):
    """`{{ unit.code|unit_tint_var:'uac' }}` → CSS value for the given tint var."""
    mapping = unit_tint(unit_code)
    return mapping.get(which, mapping["ubg"])


_DOC_FILE_ICON_EXTENSIONS = {
    "pdf": "file-text", "doc": "file-text", "docx": "file-text",
    "odt": "file-text", "rtf": "file-text", "txt": "file-text", "md": "file-text",
    "xls": "file-spreadsheet", "xlsx": "file-spreadsheet", "csv": "file-spreadsheet",
    "ods": "file-spreadsheet",
    "ppt": "presentation", "pptx": "presentation", "odp": "presentation", "key": "presentation",
    "zip": "file-archive", "rar": "file-archive", "7z": "file-archive",
    "tar": "file-archive", "gz": "file-archive",
    "jpg": "file-image", "jpeg": "file-image", "png": "file-image",
    "gif": "file-image", "webp": "file-image", "svg": "file-image", "bmp": "file-image",
    "mp3": "file-audio", "wav": "file-audio", "ogg": "file-audio",
    "flac": "file-audio", "m4a": "file-audio",
    "mp4": "file-video", "mov": "file-video", "mkv": "file-video",
    "avi": "file-video", "webm": "file-video",
}


@register.filter
def doc_file_icon(extension):
    """`{{ ext|doc_file_icon }}` → Lucide icon name for a document file type."""
    return _DOC_FILE_ICON_EXTENSIONS.get(str(extension or "").strip().lower().lstrip("."), "file")
