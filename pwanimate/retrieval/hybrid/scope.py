"""
Authorized retrieval scope resolution (RAG-I02-A).

Every candidate search begins here: the authoritative authorized document
set comes from ``DocumentAccessPolicy.authorized_documents`` BEFORE any
ranking, scoring or content exposure. Scope kinds mirror the SARA-C01
``RetrievalScope`` contract; unauthorized pins are dropped silently (no
existence oracle).
"""

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set

from django.db.models import Q

from documents.access_policy import DocumentAccessPolicy
from documents.models import Document, DocumentVersion

logger = logging.getLogger(__name__)

# Contract DocumentKind → best-effort DB mapping. 'other'/unknown kinds do
# not exclude documents — missing metadata must not hide relevant material.
_KIND_TO_CATEGORY_CODES = {
    'textbook': ['textbook'],
    'paper': ['paper', 'research_paper', 'article'],
    'notes': ['notes', 'lecture_notes'],
    'problem_set': ['problem_set', 'assignments', 'worksheets'],
    'syllabus': ['syllabus', 'course_outline'],
    'reference': ['reference', 'handbook'],
}


@dataclass
class RetrievalScopeResult:
    """Resolved, authorization-filtered retrieval scope."""
    document_ids: Set[int] = field(default_factory=set)
    documents: List[Document] = field(default_factory=list)
    version_pins: Dict[int, int] = field(default_factory=dict)   # doc_id -> version_id
    index_versions: Dict[int, int] = field(default_factory=dict)  # version_id -> index_version
    scope_kind: str = 'authorized_corpus'
    excluded_document_ids: Set[int] = field(default_factory=set)
    filters_applied: Dict[str, Any] = field(default_factory=dict)
    gaps: List[Dict[str, str]] = field(default_factory=list)


def _unit_code_to_id_map(unit_ids: List[str]) -> List[int]:
    """Resolve contract ``unit:<pk>``/``unit:<code>`` ids to AcademicUnit pks."""
    from documents.models import AcademicUnit
    out = []
    for raw in unit_ids or []:
        value = str(raw).split(':', 1)[1] if ':' in str(raw) else str(raw)
        unit = None
        if value.isdigit():
            unit = AcademicUnit.objects.filter(pk=int(value)).first()
        if unit is None:
            unit = (AcademicUnit.objects.filter(code__iexact=value).first()
                    or AcademicUnit.objects.filter(
                        code__iexact=AcademicUnit.format_canonical_code(value)).first())
        if unit:
            out.append(unit.pk)
        else:
            logger.debug("scope unit id did not resolve: %s", raw)
    return out


def _collection_slug(collection_id: str) -> Optional[str]:
    """``col:<slug>`` → slug; ``col:<pk>`` legacy numeric also tolerated."""
    raw = str(collection_id).split(':', 1)[1] if ':' in str(collection_id) else str(collection_id)
    return raw or None


def _authorized_queryset(user, filters: Optional[dict] = None):
    """Authorized, ready, available documents — the ONLY candidate source."""
    return DocumentAccessPolicy.authorized_documents(user, filters=filters or {})


def resolve_retrieval_scope(user: Any, scope: Optional[Dict[str, Any]],
                            filters: Optional[Dict[str, Any]] = None,
                            version_pins: Optional[Dict[int, Optional[int]]] = None,
                            ) -> RetrievalScopeResult:
    """
    Resolve a contract RetrievalScope + filters into an authorized scope.

    ``version_pins`` maps contract document_id → (document pk, version pk or
    None for latest) already resolved by the capability layer; when absent,
    latest versions are used.
    """
    scope = scope or {'kind': 'auto'}
    filters = filters or {}
    kind = scope.get('kind', 'auto')
    result = RetrievalScopeResult(scope_kind=kind)

    # Start from the authorized set — always.
    doc_qs = _authorized_queryset(user)

    # --- scope narrowing (all intersected with authorization) ---
    if kind == 'explicit_documents':
        pins = scope.get('documents') or []
        wanted_doc_ids = set()
        for pin in pins:
            pk = _contract_doc_pk(pin.get('document_id'))
            if pk is not None:
                wanted_doc_ids.add(pk)
        if not wanted_doc_ids:
            result.document_ids = set()
            result.documents = []
            return result
        doc_qs = doc_qs.filter(pk__in=wanted_doc_ids)
        result.excluded_document_ids = wanted_doc_ids - set(
            doc_qs.values_list('pk', flat=True))
    elif kind == 'academic_unit':
        unit_ids = scope.get('unit_ids') or []
        unit_pks = _unit_code_to_id_map(unit_ids)
        if unit_pks:
            doc_qs = doc_qs.filter(academic_units__academic_unit_id__in=unit_pks)
    elif kind == 'document_collection':
        slug = _collection_slug(scope.get('collection_id', ''))
        doc_ids = _collection_document_ids(user, slug,
                                           scope.get('document_ids'))
        doc_qs = doc_qs.filter(pk__in=doc_ids) if doc_ids else doc_qs.none()
    elif kind == 'authorized_corpus':
        excluded = {_contract_doc_pk(d) for d in (scope.get('exclude_document_ids') or [])}
        excluded.discard(None)
        if excluded:
            doc_qs = doc_qs.exclude(pk__in=excluded)
            result.excluded_document_ids = excluded
    # 'auto' → full authorized corpus (+ optional unit hints below)

    # unit hints on auto scope narrow but never widen
    hint_units = scope.get('unit_ids') if kind == 'auto' else None
    if hint_units:
        unit_pks = _unit_code_to_id_map(hint_units)
        if unit_pks:
            doc_qs = doc_qs.filter(academic_units__academic_unit_id__in=unit_pks)

    # --- typed filters ---
    doc_qs = _apply_document_filters(doc_qs, filters)

    docs = list(doc_qs.distinct().order_by('-updated_at'))
    result.documents = docs
    result.document_ids = {d.pk for d in docs}
    result.filters_applied = _filter_summary(filters)

    # --- version + index-version resolution ---
    _resolve_versions(result, docs, version_pins)
    return result


def _contract_doc_pk(doc_id: Any) -> Optional[int]:
    """``doc:<share_id>`` → Document pk, or None. Never raises."""
    if not doc_id:
        return None
    raw = str(doc_id).split(':', 1)[1] if ':' in str(doc_id) else str(doc_id)
    try:
        return Document.objects.filter(share_id=raw).values_list('pk', flat=True).first()
    except Exception:  # noqa: BLE001
        return None


def _collection_document_ids(user, slug: Optional[str],
                             narrow_ids: Optional[List[str]]) -> Set[int]:
    """Documents inside a collection the principal may see; intersect authz later."""
    from documents.collections.models import Collection, CollectionItem
    if not slug:
        return set()
    qs = Collection.objects.filter(slug=slug)
    if user and getattr(user, 'is_authenticated', False):
        qs = qs.filter(Q(owner=user) | Q(visibility__in=('public', 'unlisted')))
    else:
        qs = qs.filter(visibility='public')
    col = qs.first()
    if not col:
        return set()
    items = CollectionItem.objects.filter(collection=col).values_list('document_id', flat=True)
    if narrow_ids:
        wanted = {_contract_doc_pk(d) for d in narrow_ids}
        wanted.discard(None)
        items = [i for i in items if i in wanted]
    return set(items)


def _apply_document_filters(doc_qs, filters: Dict[str, Any]):
    f = filters or {}
    if f.get('document_ids'):
        pks = {_contract_doc_pk(d) for d in f['document_ids']}
        pks.discard(None)
        doc_qs = doc_qs.filter(pk__in=pks) if pks else doc_qs.none()
    if f.get('unit_ids'):
        unit_pks = _unit_code_to_id_map(f['unit_ids'])
        doc_qs = doc_qs.filter(academic_units__academic_unit_id__in=unit_pks) if unit_pks else doc_qs.none()
    kinds = f.get('kinds') or []
    if kinds:
        codes = set()
        for k in kinds:
            codes.update(_KIND_TO_CATEGORY_CODES.get(str(k), []))
        if codes:
            doc_qs = doc_qs.filter(category__code__in=codes)
        # kinds without a mapping are not excluded (missing metadata ≠ irrelevant)
    if f.get('title_contains'):
        doc_qs = doc_qs.filter(title__icontains=str(f['title_contains'])[:200])
    if f.get('published_after'):
        doc_qs = doc_qs.filter(published_at__gte=f['published_after'])
    if f.get('published_before'):
        doc_qs = doc_qs.filter(published_at__lte=f['published_before'])
    return doc_qs


def _filter_summary(filters: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in (filters or {}).items()
            if k in ('document_ids', 'unit_ids', 'kinds', 'title_contains',
                     'published_after', 'published_before', 'section_paths',
                     'page_from', 'page_to', 'exclude_origins', 'min_quality')}


def _resolve_versions(result: RetrievalScopeResult, docs: List[Document],
                      version_pins: Optional[Dict[int, Optional[int]]]):
    """Pin (document_version, index_version) per document — never mixed.

    Batched implementation: two queries total regardless of corpus size
    (all scoped versions, then all live manifests). The previous
    per-document/per-version lookups produced O(docs + versions)
    round-trips inside every retrieval call.
    """
    from documents.intelligence.models import DocumentCoverageManifest
    from pwanimate.services.coverage import LIVE_INDEX_STATES

    pins = version_pins or {}
    doc_ids = [d.pk for d in docs]

    # Every version of every scoped document, newest first per document.
    by_doc: Dict[int, List[DocumentVersion]] = {}
    for v in (DocumentVersion.objects
              .filter(document_id__in=doc_ids)
              .order_by('document_id', '-version_number')
              .only('pk', 'document_id', 'version_number', 'is_latest')):
        by_doc.setdefault(v.document_id, []).append(v)

    chosen: Dict[int, DocumentVersion] = {}
    for doc in docs:
        wanted = pins.get(doc.pk)
        if wanted:
            match = next((v for v in by_doc.get(doc.pk, [])
                          if v.pk == wanted), None)
            if match is None:
                result.gaps.append({'kind': 'stale_version',
                                    'ref': f'doc:{doc.share_id}',
                                    'detail': 'pinned version no longer exists'})
                continue
            chosen[doc.pk] = match
        else:
            vs = by_doc.get(doc.pk, [])
            latest = next((v for v in vs if v.is_latest), None) or \
                (vs[0] if vs else None)
            if latest is None:
                continue
            chosen[doc.pk] = latest

    result.version_pins = {dpk: v.pk for dpk, v in chosen.items()}

    # Live index generation per chosen version — one grouped query.
    version_ids = [v.pk for v in chosen.values()]
    live: Dict[int, int] = {vid: 0 for vid in version_ids}
    if version_ids:
        rows = (DocumentCoverageManifest.objects
                .filter(document_version_id__in=version_ids,
                        state__in=LIVE_INDEX_STATES)
                .order_by('document_version_id', '-index_version')
                .values_list('document_version_id', 'index_version'))
        seen = set()
        for vid, iv in rows:
            if vid in seen:
                continue
            seen.add(vid)
            live[vid] = iv
    result.index_versions = {v.pk: live[v.pk] for v in chosen.values()}


def authorized_chunk_queryset(scope: RetrievalScopeResult,
                              require_indexed: bool = True):
    """
    Build the chunk queryset for an already-authorized scope.

    Chunks are pinned to (document_version, index_version) resolved above —
    a retrieval snapshot can never silently mix index generations.
    """
    from pwanimate.models import DocumentChunk

    if not scope.document_ids:
        return DocumentChunk.objects.none()

    pairs = [(vid, iv) for vid, iv in
             ((scope.version_pins.get(dpk), scope.index_versions.get(scope.version_pins.get(dpk)))
              for dpk in scope.document_ids)]
    # pairs may contain Nones for docs without versions; filter cleanly
    pair_q = Q()
    any_pair = False
    for vid, iv in pairs:
        if vid is None:
            continue
        any_pair = True
        pair_q |= Q(document_version_id=vid, index_version=(iv or 0))
    if not any_pair:
        return DocumentChunk.objects.none()

    qs = (DocumentChunk.objects
          .filter(pair_q, is_active=True)
          .exclude(content=''))
    if require_indexed:
        qs = qs.filter(embedding_status='completed', embedding__isnull=False)
    return qs.select_related('document', 'document_version').distinct()
