"""canonical_document_hash recipe — document-schema/02 (D-SCH-4).

SHA-256 over a JCS-compatible canonical JSON serialization of the
vvl-canonical/1.0 document, after volatile-field exclusion.

Volatile exclusions (normative):
  - document.created_at
  - document.published_at
  - document.canonical_document_hash   (self-reference)
  - assets[].storage_key
"""

import copy
import hashlib
import json
import unicodedata

VOLATILE_DOC_FIELDS = frozenset({'created_at', 'published_at', 'canonical_document_hash'})


def strip_volatile(document: dict) -> dict:
    """Return a deep copy of the canonical doc minus volatile fields."""
    doc = copy.deepcopy(document)
    metadata = doc.get('document')
    if isinstance(metadata, dict):
        for key in VOLATILE_DOC_FIELDS:
            metadata.pop(key, None)
    for asset in doc.get('assets') or []:
        if isinstance(asset, dict):
            asset.pop('storage_key', None)
    return doc


def canonical_json(document: dict) -> str:
    """JCS-compatible subset: sorted keys, no whitespace, NFC strings,
    UTF-8 raw non-ASCII, shortest round-trip numbers."""
    stripped = strip_volatile(document)
    text = json.dumps(
        stripped, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    return unicodedata.normalize('NFC', text)


def content_hash_bytes(data: bytes) -> str:
    return 'sha256:' + hashlib.sha256(data).hexdigest()


def element_content_hash(text: str) -> str:
    """Per-element content_hash: SHA-256 of element.text UTF-8 (schema §6.5)."""
    return 'sha256:' + hashlib.sha256(text.encode('utf-8')).hexdigest()


def canonical_document_hash(document: dict) -> str:
    return content_hash_bytes(canonical_json(document).encode('utf-8'))


def source_files_hash(checksums) -> str:
    """SHA-256 over the ordered list of original-file checksums.

    ``checksums`` is an iterable of 'sha256:…' strings in ordinal order.
    """
    payload = json.dumps(list(checksums), separators=(',', ':')).encode('utf-8')
    return 'sha256:' + hashlib.sha256(payload).hexdigest()
