"""Authoritative catalogue taxonomy, metadata projection, filters and cursor.

Authorization is applied to the complete accessible set before filtering and
keyset pagination. Cursors are opaque, signed, filter-bound and contain no
authorization material or share credentials.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from dataclasses import dataclass
from typing import Iterable

from django.conf import settings
from django.db import transaction

from . import access
from .models import (
    VvlDocument, VvlDocumentCatalogueMetadata, VvlDocumentVersion,
    VvlMetadataAssertion, VvlSparkIngestionState, VvlStructureManifest,
)
from .ids import mint_document_id, mint_version_id

NORMALIZATION_VERSION = 'catalogue-v1'
CURSOR_MAX_AGE_SECONDS = 900

MATERIAL_TYPES = (
    'book', 'textbook', 'past_paper', 'notes', 'paper', 'problem_set',
    'syllabus', 'reference', 'slides', 'assignment', 'exam', 'cat',
    'other', 'unknown',
)
_MATERIAL_TYPE_SET = frozenset(MATERIAL_TYPES)
ALIASES = {
    'book': 'book',
    'textbook': 'textbook',
    'text_book': 'textbook',
    'past_paper': 'past_paper',
    'pastpaper': 'past_paper',
    'past-paper': 'past_paper',
    'notes': 'notes',
    'note': 'notes',
    'research': 'paper',
    'research_paper': 'paper',
    'paper': 'paper',
    'problem_set': 'problem_set',
    'problemset': 'problem_set',
    'problem-set': 'problem_set',
    'syllabus': 'syllabus',
    'reference': 'reference',
    'slides': 'slides',
    'slide': 'slides',
    'assignment': 'assignment',
    'exam': 'exam',
    'cat': 'cat',
    'other': 'other',
    '': 'unknown',
    'unknown': 'unknown',
}

FILTER_KEYS = frozenset({
    'material_types', 'categories', 'authors', 'institutions', 'languages',
})
REQUEST_KEYS = frozenset({
    'contract_version', 'query', 'filters', 'limit', 'cursor',
})


class CatalogueError(ValueError):
    def __init__(self, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


def normalize_material_type(raw) -> str:
    if raw is None:
        return 'unknown'
    value = str(raw).strip().lower().replace(' ', '_')
    return ALIASES.get(value, 'unknown')


def _split_list(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        items = value
    else:
        items = str(value).replace(';', ',').split(',')
    result: list[str] = []
    seen: set[str] = set()
    for item in items:
        text = str(item).strip()
        if not text:
            continue
        key = text.lower()
        if key not in seen:
            seen.add(key)
            result.append(text)
    return result


def _verified_assertions(document: VvlDocument) -> dict[str, str]:
    rows = (VvlMetadataAssertion.objects
            .filter(document=document,
                    verification_status=VvlMetadataAssertion.VerificationStatus.VERIFIED)
            .order_by('-created_at', '-pk'))
    values: dict[str, str] = {}
    allowed = {
        'material_type', 'kind', 'category', 'author', 'authors',
        'institution', 'institutions', 'language',
    }
    for row in rows:
        field = (row.field or '').strip().lower()
        if field in allowed and field not in values and str(row.value).strip():
            values[field] = str(row.value).strip()
    return values


def normalize_metadata(document: VvlDocument) -> dict:
    """Derive catalogue projection from declared/verified sources only."""
    meta = document.metadata if isinstance(document.metadata, dict) else {}
    verified = _verified_assertions(document)

    raw_type = (
        verified.get('material_type') or verified.get('kind')
        or document.kind or str(meta.get('kind') or '')
    )
    raw_type = str(raw_type or '').strip()
    material_type = normalize_material_type(raw_type)
    source = (
        VvlDocumentCatalogueMetadata.Source.VERIFIED_ASSERTION
        if (verified.get('material_type') or verified.get('kind'))
        else (VvlDocumentCatalogueMetadata.Source.DECLARED
              if raw_type else VvlDocumentCatalogueMetadata.Source.UNKNOWN)
    )

    def pick(primary: str, decl_keys=(), verified_keys=()):
        for key in verified_keys:
            if verified.get(key):
                return verified[key]
        for key in decl_keys:
            value = meta.get(key)
            if isinstance(value, (list, tuple)):
                value = '; '.join(str(v).strip() for v in value if str(v).strip())
            if value is not None and str(value).strip():
                return str(value).strip()
        return ''

    category = pick('category', ('category', 'subject'),
                    ('category',))[:128]
    author = pick('author', ('author', 'authors', 'creator'),
                  ('author', 'authors'))[:512]
    institution = pick('institution', ('institution', 'institutions',
                                       'publisher'),
                       ('institution', 'institutions'))[:256]
    language = pick('language', ('language', 'lang'),
                    ('language',))[:16].lower()
    if not language:
        language = (document.language or '').strip().lower()[:16]
    if source == VvlDocumentCatalogueMetadata.Source.DECLARED and any(
            verified.get(k) for k in ('category', 'author', 'authors',
                                       'institution', 'institutions',
                                       'language')):
        source = VvlDocumentCatalogueMetadata.Source.VERIFIED_ASSERTION

    search_text = ' '.join(
        part.lower() for part in (
            document.title or '', author, institution, category,
            str(meta.get('description') or ''),
        ) if part
    )
    return {
        'material_type': material_type,
        'category': category,
        'author': author,
        'institution': institution,
        'language': language,
        'search_text': search_text,
        'raw_material_type': raw_type[:64],
        'metadata_source': source,
        'normalization_version': NORMALIZATION_VERSION,
    }


def upsert_catalogue_metadata(document: VvlDocument, *, dry_run=False):
    values = normalize_metadata(document)
    if dry_run:
        return values
    with transaction.atomic():
        row, _ = VvlDocumentCatalogueMetadata.objects.update_or_create(
            document=document, defaults=values)
    return row


def authors_list(row: VvlDocumentCatalogueMetadata | dict) -> list[str]:
    raw = row['author'] if isinstance(row, dict) else row.author
    return _split_list(raw)


def institutions_list(row) -> list[str]:
    raw = row['institution'] if isinstance(row, dict) else row.institution
    return _split_list(raw)


def _metadata_for(document: VvlDocument):
    try:
        return document.catalogue_metadata
    except VvlDocumentCatalogueMetadata.DoesNotExist:
        return normalize_metadata(document)


def select_accessible_version(document: VvlDocument,
                              accessible: dict[int, list[VvlDocumentVersion]]):
    versions = accessible.get(document.pk) or []
    if not versions:
        return None
    by_id = {v.pk: v for v in versions}
    if document.current_version_id in by_id:
        return by_id[document.current_version_id]
    return max(versions, key=lambda v: (v.version_number, v.pk))


def _retrieval_state(version: VvlDocumentVersion):
    state = (VvlSparkIngestionState.objects
             .filter(version=version)
             .exclude(index_version_id='')
             .order_by('-updated_at', '-pk').first())
    if state is None:
        return None, False
    ready = state.ack_status in (
        VvlSparkIngestionState.AckStatus.ACKED,
        VvlSparkIngestionState.AckStatus.PARTIAL,
    )
    return state.index_version_id or None, ready


def page_count_for(version: VvlDocumentVersion) -> int | None:
    manifest = (VvlStructureManifest.objects
                .filter(version=version, is_current=True)
                .order_by('-updated_at', '-pk').first())
    if manifest and manifest.page_count:
        return manifest.page_count
    if version.canonical_documents.exists():
        row = version.canonical_documents.order_by('-created_at').first()
        doc = row.canonical_json.get('document', {})
        if isinstance(doc.get('page_count'), int):
            return doc['page_count']
    for original in version.original_files.all():
        if original.page_count:
            return original.page_count
    return None


# -- cursor -----------------------------------------------------------------
def _cursor_key() -> bytes:
    secret = getattr(settings, 'VVL_CATALOGUE_CURSOR_SECRET', None) \
        or settings.SECRET_KEY
    return hashlib.sha256(('vvl-catalogue-cursor:' + str(secret)).encode()).digest()


def _filter_digest(filters: dict) -> str:
    canonical = json.dumps(filters, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(canonical.encode()).hexdigest()[:24]


def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip('=')


def _b64decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + '=' * (-len(text) % 4))


def encode_cursor(last_title: str, last_pk: int, filters: dict) -> str:
    payload = {
        'v': 1,
        't': last_title,
        'p': last_pk,
        'f': _filter_digest(filters),
        'exp': int(time.time()) + CURSOR_MAX_AGE_SECONDS,
    }
    raw = json.dumps(payload, separators=(',', ':'), sort_keys=True).encode()
    sig = hmac.new(_cursor_key(), raw, hashlib.sha256).digest()
    return f'{_b64encode(raw)}.{_b64encode(sig)}'


def decode_cursor(cursor: str, filters: dict) -> tuple[str, int]:
    if not isinstance(cursor, str) or not cursor or len(cursor) > 1024:
        raise CatalogueError('invalid_cursor', 'Invalid catalogue cursor.')
    try:
        raw_b64, sig_b64 = cursor.split('.', 1)
        raw = _b64decode(raw_b64)
        sig = _b64decode(sig_b64)
        expected = hmac.new(_cursor_key(), raw, hashlib.sha256).digest()
        if not hmac.compare_digest(sig, expected):
            raise ValueError
        payload = json.loads(raw.decode())
        if not isinstance(payload, dict) or payload.get('v') != 1:
            raise ValueError
        if payload.get('f') != _filter_digest(filters):
            raise ValueError
        if int(payload.get('exp', 0)) < int(time.time()):
            raise ValueError
        title = payload.get('t')
        pk = payload.get('p')
        if not isinstance(title, str) or not isinstance(pk, int) \
                or isinstance(pk, bool):
            raise ValueError
        return title, pk
    except Exception as exc:  # noqa: BLE001
        raise CatalogueError(
            'invalid_cursor', 'Catalogue cursor is invalid or expired.',
            {'reason': 'invalid_cursor'},
        ) from exc


# -- request validation ------------------------------------------------------
def _validate_string_array(value, field: str) -> list[str]:
    if not isinstance(value, list):
        raise CatalogueError('invalid_request', f'filters.{field} must be an array.',
                             {'field': f'filters.{field}'})
    out = []
    for i, item in enumerate(value):
        if not isinstance(item, str) or not item.strip():
            raise CatalogueError(
                'invalid_request',
                f'filters.{field}[{i}] must be a non-empty string.',
                {'field': f'filters.{field}[{i}]'})
        out.append(item.strip())
    return out


def validate_search_request(payload: dict) -> dict:
    if not isinstance(payload, dict):
        raise CatalogueError('invalid_request', 'Payload must be an object.')
    unknown = sorted(set(payload) - REQUEST_KEYS)
    if unknown:
        raise CatalogueError('invalid_request', 'Unknown field.',
                             {'field': unknown[0], 'reason': 'unknown_field'})
    query = payload.get('query')
    if query is None:
        query = ''
    if not isinstance(query, str):
        raise CatalogueError('invalid_request', 'query must be a string.',
                             {'field': 'query'})
    query = query.strip()
    if len(query) > 200:
        raise CatalogueError('invalid_request', 'query is too long.',
                             {'field': 'query'})
    filters_raw = payload.get('filters')
    if filters_raw is None:
        filters_raw = {}
    if not isinstance(filters_raw, dict):
        raise CatalogueError('invalid_request', 'filters must be an object.',
                             {'field': 'filters'})
    unknown_filters = sorted(set(filters_raw) - FILTER_KEYS)
    if unknown_filters:
        raise CatalogueError('invalid_request', 'Unknown filter.',
                             {'field': f'filters.{unknown_filters[0]}',
                              'reason': 'unknown_field'})
    filters = {}
    for key in FILTER_KEYS:
        value = filters_raw.get(key, [])
        if value is None:
            value = []
        filters[key] = _validate_string_array(value, key)
    limit = payload.get('limit', 20)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
        raise CatalogueError('invalid_request', 'limit must be an integer 1-50.',
                             {'field': 'limit'})
    cursor = payload.get('cursor')
    if cursor is not None and not isinstance(cursor, str):
        raise CatalogueError('invalid_cursor', 'Invalid catalogue cursor.')
    return {
        'query': query.lower(),
        'filters': filters,
        'limit': limit,
        'cursor': cursor or None,
    }


def _matches_filters(meta, query: str, filters: dict) -> bool:
    if isinstance(meta, VvlDocumentCatalogueMetadata):
        get = lambda k: getattr(meta, k) or ''
    else:
        get = lambda k: meta.get(k) or ''
    if filters['material_types']:
        wanted = {normalize_material_type(v) for v in filters['material_types']}
        if get('material_type') not in wanted:
            return False
    if filters['categories']:
        wanted = {v.strip().lower() for v in filters['categories']}
        if (get('category') or '').strip().lower() not in wanted:
            return False
    if filters['authors']:
        have = get('author').lower()
        if not any(v.lower() in have for v in filters['authors']):
            return False
    if filters['institutions']:
        have = get('institution').lower()
        if not any(v.lower() in have for v in filters['institutions']):
            return False
    if filters['languages']:
        wanted = {v.strip().lower() for v in filters['languages']}
        if (get('language') or '').strip().lower() not in wanted:
            return False
    if query:
        haystack = (get('search_text') or '').lower()
        if not haystack:
            haystack = ' '.join(str(get(k)) for k in (
                'category', 'author', 'institution')).lower()
        if query not in haystack:
            return False
    return True


def search_catalogue(user, payload: dict) -> dict:
    params = validate_search_request(payload)
    filters = params['filters']
    after = None
    if params['cursor']:
        after = decode_cursor(params['cursor'], filters)

    # Authorization/publication/READY filtering first, before query filters
    # and pagination. Maps document pk -> accessible versions.
    accessible: dict[int, list[VvlDocumentVersion]] = {}
    docs: list[VvlDocument] = []
    seen_docs: set[int] = set()
    for document, version in access.iter_retrievable_versions(user):
        accessible.setdefault(document.pk, []).append(version)
        if document.pk not in seen_docs:
            seen_docs.add(document.pk)
            docs.append(document)

    entries = []
    for document in docs:
        version = select_accessible_version(document, accessible)
        if version is None:
            continue
        meta = _metadata_for(document)
        if not _matches_filters(meta, params['query'], filters):
            continue
        sort_title = (document.title or '').strip().lower()
        entries.append((sort_title, document.pk, document, version, meta))
    entries.sort(key=lambda item: (item[0], item[1]))
    if after is not None:
        entries = [e for e in entries if (e[0], e[1]) > after]

    page = entries[:params['limit']]
    has_more = len(entries) > params['limit']
    documents = []
    for _, _, document, version, meta in page:
        idxver, ready = _retrieval_state(version)
        if idxver and ready:
            retrieval_ready = True
        else:
            retrieval_ready = False
            idxver = None
        if isinstance(meta, VvlDocumentCatalogueMetadata):
            material_type = meta.material_type
            category = meta.category
            language = meta.language
            authors = authors_list(meta)
            institutions = institutions_list(meta)
            source = meta.metadata_source
            normalization = meta.normalization_version
        else:
            material_type = meta['material_type']
            category = meta['category']
            language = meta['language']
            authors = authors_list(meta)
            institutions = institutions_list(meta)
            source = meta['metadata_source']
            normalization = meta['normalization_version']
        record = {
            'document_id': mint_document_id(document.pk),
            'document_version_id': mint_version_id(version.pk),
            'title': document.title,
            'material_type': material_type,
            'category': category,
            'authors': authors,
            'institutions': institutions,
            'language': language,
            'page_count': page_count_for(version),
            'availability': 'ready',
            'retrieval_ready': retrieval_ready,
            'metadata_provenance': {
                'source': source,
                'normalization_version': normalization,
            },
        }
        if idxver:
            record['index_version_id'] = idxver
        documents.append(record)

    next_cursor = None
    if has_more and page:
        last = page[-1]
        next_cursor = encode_cursor(last[0], last[1], filters)
    return {'documents': documents, 'next_cursor': next_cursor}
