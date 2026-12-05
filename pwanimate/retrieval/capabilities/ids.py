"""
Opaque SARA identifier codec (RAG-I02-A).

Contract ids are ``namespace:value`` strings; Vasto integer PKs never cross
the boundary — share_ids (UUIDs), unit codes, collection slugs and content
hashes are used as the opaque values.
"""

import uuid
from typing import Optional, Tuple


def doc_id(document) -> str:
    return f"doc:{document.share_id}"


def share_id_from_doc_id(doc_id_str: str) -> Optional[str]:
    raw = str(doc_id_str or '')
    if not raw.startswith('doc:'):
        return None
    val = raw[4:]
    try:
        uuid.UUID(val)
        return val
    except (ValueError, AttributeError):
        return None


def docver_id(document, version) -> str:
    return f"docver:{document.share_id}:v{version.version_number}"


def docver_pk_from_id(docver_id_str: str):
    """Parse ``docver:<share_id>:v<n>`` → (share_id, version_number)."""
    raw = str(docver_id_str or '')
    if not raw.startswith('docver:'):
        return None, None
    body = raw[len('docver:'):]
    if ':v' not in body:
        return None, None
    share, _, v = body.rpartition(':v')
    try:
        return share, int(v)
    except ValueError:
        return None, None


def idxver_id(document_version_id: int, index_version: int,
              document=None) -> str:
    """idxver ids embed the version pk scope server-side; the contract only
    requires the ``idxver:`` namespace + opaque value."""
    return f"idxver:{document_version_id}:i{index_version}"


def idxver_parse(idxver_id_str: str) -> Tuple[Optional[int], Optional[int]]:
    raw = str(idxver_id_str or '')
    if not raw.startswith('idxver:'):
        return None, None
    body = raw[len('idxver:'):]
    if ':i' not in body:
        return None, None
    scope, _, iv = body.rpartition(':i')
    try:
        return int(scope), int(iv)
    except ValueError:
        return None, None


def unit_id(academic_unit) -> str:
    """``unit:<pk>`` — codes contain spaces which are invalid in contract ids."""
    pk = getattr(academic_unit, 'pk', None) or getattr(academic_unit, 'id', None)
    if pk is None and str(academic_unit).isdigit():
        pk = int(str(academic_unit))
    return f"unit:{pk}" if pk is not None else f"unit:{str(academic_unit)[:100]}"


def unit_code_from_id(unit_id_str: str) -> Optional[str]:
    raw = str(unit_id_str or '')
    return raw[5:] if raw.startswith('unit:') else (raw or None)


def col_id(collection) -> str:
    return f"col:{collection.slug}"


def col_slug_from_id(col_id_str: str) -> Optional[str]:
    raw = str(col_id_str or '')
    return raw[4:] if raw.startswith('col:') else (raw or None)


def evidence_id(document, chunk) -> str:
    h = (getattr(chunk, 'content_hash', '') or '')[:16] or str(chunk.pk)
    return f"ev:{document.share_id}:{h}"


def citation_id(document, chunk) -> str:
    h = (getattr(chunk, 'content_hash', '') or '')[:16] or str(chunk.pk)
    return f"cit:{document.share_id}:{h}"


def section_id(document, section_path: str) -> str:
    import hashlib
    return f"sec:{document.share_id}:{hashlib.sha256((section_path or '').encode()).hexdigest()[:12]}"


def provider_id() -> str:
    return "provider:vasto"


def app_id() -> str:
    return "app:vasto"


def principal_id(user) -> str:
    if user and getattr(user, 'is_authenticated', False):
        return f"principal:user:{user.pk}"
    return "principal:anonymous"
