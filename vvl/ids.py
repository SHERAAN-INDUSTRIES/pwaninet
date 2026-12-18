"""Opaque contract ID minting and parsing for VVL.

ID conventions follow SARA-C01 / the VVL foundation docs:

- ``doc:vvl.<pk>``      canonical document identity
- ``docver:vvl.<pk>``   document version identity
- ``pg:vvl.<docver>.<n>`` page identity (derived, deterministic)
- ``el:vvl.<docver>.<seq>`` element identity (sequence-derived per canonical row)
- ``sec:vvl.<path>``    section identity (normalized path-derived)
- ``src:vvl.<docver>.<ordinal>`` source file identity
- ``ast:vvl.<docver>.<key>``  derived asset identity
- ``evt:vvl.<ulid>``    event identity
- ``unit:vvl.*`` / ``org:vvl.*`` / ``subj:vvl.*`` taxonomy identities (Phase 5+)

Legacy ``doc:vasto.*`` / ``docver:vasto.*`` IDs are NEVER minted here; they
exist only as ``VvlAliasMapping`` inputs.
"""

import re
import uuid

DOC_PREFIX = 'doc:vvl.'
DOCVER_PREFIX = 'docver:vvl.'

_ID_RE = re.compile(r'^(?P<kind>[a-z]+):vvl\.(?P<rest>.+)$')


def mint_document_id(pk) -> str:
    return f'{DOC_PREFIX}{pk}'


def mint_version_id(pk) -> str:
    return f'{DOCVER_PREFIX}{pk}'


def mint_page_id(docver_pk, number: int) -> str:
    return f'pg:vvl.{docver_pk}.{number}'


def mint_element_id(docver_pk, seq: int) -> str:
    return f'el:vvl.{docver_pk}.{seq:06d}'


def mint_source_file_id(docver_pk, ordinal: int) -> str:
    return f'src:vvl.{docver_pk}.{ordinal}'


def mint_asset_id(docver_pk, key: str) -> str:
    return f'ast:vvl.{docver_pk}.{key}'


def mint_event_id() -> str:
    return f'evt:vvl.{uuid.uuid4().hex[:26].upper()}'


def section_id_from_path(path_segments) -> str:
    """sec:vvl.<normalized /-joined path> — deterministic per canonical rules."""
    normalized = [
        ' '.join(seg.split()) for seg in path_segments if seg and seg.strip()
    ]
    return 'sec:vvl.' + '/'.join(normalized)


def parse_vvl_id(value: str):
    """Return (kind, rest) for a ``<kind>:vvl.<rest>`` ID, else None."""
    if not isinstance(value, str):
        return None
    m = _ID_RE.match(value)
    if not m:
        return None
    return m.group('kind'), m.group('rest')


def is_vvl_id(value: str) -> bool:
    return parse_vvl_id(value) is not None


def pk_from_id(value: str):
    """Extract trailing pk for doc:/docver: IDs (the part after the last dot
    group is the pk for minted IDs; for path-derived sec: IDs returns None)."""
    parsed = parse_vvl_id(value)
    if not parsed:
        return None
    kind, rest = parsed
    if kind in ('doc', 'docver', 'pg', 'el', 'src', 'ast'):
        # minted IDs end with .<pk-or-seq>; return last segment
        return rest.rsplit('.', 1)[-1]
    return None
