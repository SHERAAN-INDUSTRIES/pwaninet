"""
Document-first discovery (RAG-I02-A, evidence: RAG-R04 doc 06/07).

Ranks DOCUMENTS first — fusing semantic chunk-score aggregation, lexical
document hits, exact/approximate title match, author/edition hints, active
academic-unit associations and bounded personalization — then scopes passage
retrieval to the discovered set. This was the single largest measured gain
in RAG-R04 (+10pt passage recall vs chunk-first hybrid).

Personalization is deliberately bounded: relevance is computed first and
personalization contributes at most ``PERSONALIZATION_CAP`` of the final
score, per RAG-R04's rejection of dominant boosts (the old arbitrary ~2%
lexical weighting and oversized academic boosts are not reused).
"""

import logging
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set

from django.db.models import Q

logger = logging.getLogger(__name__)

PERSONALIZATION_CAP = 0.05   # ≤5% influence — RAG-R04 §3 recommendation
_GENERIC_TITLE_TOKENS = {
    'document', 'documents', 'notes', 'note', 'summary', 'assignment',
    'homework', 'uploaded', 'upload', 'final', 'copy', 'file', 'files',
    'page', 'pages', 'part', 'chapter', 'untitled', 'scan', 'image',
    'photo', 'book', 'books', 'pdf', 'docx', 'text', 'question', 'questions',
    'answers', 'answer', 'lecture', 'slides', 'paper',
}


@dataclass
class DocumentCandidate:
    document: Any
    score: float = 0.0
    signals: Dict[str, float] = field(default_factory=dict)
    matched_units: List[str] = field(default_factory=list)
    edition: str = ''
    ambiguous: bool = False
    rank: int = 0


def _tokens(text: str) -> Set[str]:
    return {t for t in re.findall(r'[a-z0-9]{3,}', (text or '').lower())
            if t not in _GENERIC_TITLE_TOKENS}


def discover_documents(scope, query: str, limit: int = 10,
                       chunk_scores: Optional[Dict[int, float]] = None,
                       lexical_doc_hits: Optional[Dict[int, float]] = None,
                       user: Any = None) -> List[DocumentCandidate]:
    """
    Rank authorized documents in ``scope`` for ``query``.

    ``chunk_scores``/``lexical_doc_hits`` are optional leg aggregations keyed
    by document pk — when absent they are derived cheaply from the scope's
    chunk queryset by the caller (kept injectable for testability).
    """
    docs = list(scope.documents)
    if not docs:
        return []
    limit = max(1, int(limit))
    q_tokens = _tokens(query)
    q_lower = (query or '').lower()

    # Precompute per-document cheap signals in bounded queries.
    doc_ids = [d.pk for d in docs]
    unit_map = _document_units(doc_ids)
    author_map = _document_authors(doc_ids)
    latest_version_numbers = _latest_version_numbers(doc_ids)

    # Semantic aggregation supplied by caller (max chunk cosine per doc).
    sem = chunk_scores or {}
    lex = lexical_doc_hits or {}

    # Personalization context (bounded): enrolled units + saved/own docs.
    enrolled_units = _enrolled_unit_ids(user)
    saved_ids, own_ids = _personalization_sets(user)

    candidates: List[DocumentCandidate] = []
    for doc in docs:
        sig: Dict[str, float] = {}
        title = (doc.title or '')
        title_tokens = _tokens(title)

        # --- relevance signals (unbounded stage) ---
        sem_score = sem.get(doc.pk, 0.0)
        if sem_score:
            sig['semantic'] = sem_score
        lex_score = lex.get(doc.pk, 0.0)
        if lex_score:
            sig['lexical'] = lex_score

        # Exact / approximate title match.
        if title:
            if q_lower and q_lower in title.lower():
                sig['title_exact'] = 1.0
            overlap = len(q_tokens & title_tokens)
            if overlap:
                sig['title_token_overlap'] = overlap / max(1, len(q_tokens))

        # Author / uploader mention.
        author_names = ' '.join(author_map.get(doc.pk, [])).lower()
        if author_names and any(t in author_names for t in q_tokens if len(t) >= 4):
            sig['author_match'] = 0.5

        # Academic-unit association (relevance, not personalization):
        # documents tagged to units named/hinted in the query.
        doc_units = unit_map.get(doc.pk, [])
        unit_text = ' '.join(
            f"{code} {name}" for _, code, name in doc_units).lower()
        if unit_text and any(t in unit_text for t in q_tokens if len(t) >= 3):
            sig['unit_mentioned'] = 0.6
            matched = [f"unit:{pk}" for pk, _, _ in doc_units]
        else:
            matched = []

        # Edition hint: latest version_number>1 or '(ed.'/'edition' in title.
        edition = ''
        vn = latest_version_numbers.get(doc.pk)
        if vn and vn > 1:
            edition = f'v{vn}'
        if re.search(r'\b(ed\.?|edition)\b', title, re.I):
            m = re.search(r'(\d+)(?:st|nd|rd|th)?\s*ed', title, re.I)
            edition = edition or (f'{m.group(1)}ed' if m else 'edition')

        # --- bounded personalization (≤ PERSONALIZATION_CAP total) ---
        pers = 0.0
        if doc.pk in own_ids:
            pers += 0.03
        if doc.pk in saved_ids:
            pers += 0.04
        if enrolled_units and {pk for pk, _, _ in doc_units} & enrolled_units:
            pers += 0.02   # enrolled-unit association — relevance-adjacent but capped
        sig['personalization'] = round(min(pers, PERSONALIZATION_CAP), 4)

        # Composite: relevance dominates; personalization is additive-capped.
        relevance = (0.45 * sig.get('semantic', 0.0)
                     + 0.35 * sig.get('lexical', 0.0)
                     + 0.30 * sig.get('title_exact', 0.0)
                     + 0.20 * sig.get('title_token_overlap', 0.0)
                     + 0.15 * sig.get('author_match', 0.0)
                     + 0.25 * sig.get('unit_mentioned', 0.0))
        # Normalize semantic (cosine ~0.75-1.0) and lexical (rank-derived 0..1)
        # into comparable [0,1] contributions already assumed by caller maps.
        score = min(1.0, relevance + sig['personalization'])
        candidates.append(DocumentCandidate(
            document=doc, score=round(score, 4), signals=sig,
            matched_units=matched, edition=edition))

    # Ambiguity detection: near-equal top scores with different documents →
    # flag rather than silently pick (resolve handles the hard case).
    candidates.sort(key=lambda c: (-c.score, c.document.title or ''))
    if len(candidates) >= 2 and candidates[0].score > 0:
        if abs(candidates[0].score - candidates[1].score) < 0.03 \
                and candidates[0].document.pk != candidates[1].document.pk:
            candidates[0].ambiguous = True
            candidates[1].ambiguous = True
    for i, c in enumerate(candidates, 1):
        c.rank = i
    return candidates[:limit]


def _document_units(doc_ids: List[int]) -> Dict[int, List[tuple]]:
    """doc_id -> [(unit_pk, code, name)] for contract-safe unit ids."""
    from documents.models import DocumentAcademicUnit
    out: Dict[int, List[tuple]] = {}
    try:
        for du in (DocumentAcademicUnit.objects
                   .filter(document_id__in=doc_ids)
                   .select_related('academic_unit')):
            unit = du.academic_unit
            out.setdefault(du.document_id, []).append((
                unit.pk,
                getattr(unit, 'code', '') or '',
                getattr(unit, 'name', '') or '',
            ))
    except Exception:  # noqa: BLE001
        pass
    return out


def _latest_version_numbers(doc_ids: List[int]) -> Dict[int, int]:
    """Latest (is_latest) version_number per document — one query total.

    Replaces the previous per-document ``versions.exists()`` +
    ``versions.filter(is_latest=True).first()`` pair (2N round-trips).
    """
    from documents.models import DocumentVersion
    out: Dict[int, int] = {}
    try:
        for vid_doc, vn in (DocumentVersion.objects
                            .filter(document_id__in=doc_ids, is_latest=True)
                            .values_list('document_id', 'version_number')):
            out[vid_doc] = max(out.get(vid_doc, 0), vn)
    except Exception:  # noqa: BLE001
        pass
    return out


def _document_authors(doc_ids: List[int]) -> Dict[int, List[str]]:
    from documents.models import DocumentAuthor
    out: Dict[int, List[str]] = {}
    try:
        for a in DocumentAuthor.objects.filter(document_id__in=doc_ids).select_related('user'):
            name = ''
            if a.user:
                name = f"{a.user.first_name or ''} {a.user.last_name or ''} {a.user.username or ''}".strip()
            elif getattr(a, 'name', None):
                name = a.name
            if name:
                out.setdefault(a.document_id, []).append(name)
    except Exception:  # noqa: BLE001
        pass
    return out


def _enrolled_unit_ids(user) -> Set[int]:
    if not user or not getattr(user, 'is_authenticated', False):
        return set()
    try:
        from documents.models import StudentUnitEnrollment

        def _load():
            return sorted(
                StudentUnitEnrollment.objects
                .filter(user_id=user.pk, is_active=True)
                .values_list('academic_unit_id', flat=True))

        # RAG-I03 L3: principal-scoped, epoch-invalidated read-through.
        # Falls back to the authoritative query on any cache failure.
        try:
            from pwanimate.cache.capabilities import cached_capability_read
            return set(cached_capability_read(
                "enrolled_units", user, _load,
                params={"consumer": "discovery"}))
        except Exception:  # noqa: BLE001
            return set(_load())
    except Exception:  # noqa: BLE001
        return set()


def _personalization_sets(user) -> tuple:
    saved, own = set(), set()
    if not user or not getattr(user, 'is_authenticated', False):
        return saved, own
    try:
        from documents.collections.models import CollectionItem
        from documents.models import Document
        saved = set(CollectionItem.objects
                     .filter(collection__owner=user)
                     .values_list('document_id', flat=True))
    except Exception:  # noqa: BLE001
        pass
    try:
        own = set(Document.objects.filter(uploaded_by=user)
                  .values_list('pk', flat=True))
    except Exception:  # noqa: BLE001
        pass
    return saved, own
