"""
Retrieval legs (RAG-I02-A): independently testable lexical and semantic
candidate generators over an ALREADY-AUTHORIZED, version-pinned queryset.

Neither leg performs authorization — that happened in ``scope.py``. Legs
return ranked candidate lists with leg-specific signals preserved for
diagnostics and rank fusion.
"""

import logging
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from django.db.models import BooleanField, FloatField, Q
from django.db.models.expressions import RawSQL
from pgvector.django import CosineDistance

from pwanimate.models import DocumentChunk

logger = logging.getLogger(__name__)

# Tokens FTS 'english' config cannot represent usefully: identifiers,
# math/symbol-heavy terms, very short tokens, snake_case, numbers+letters.
_EXACT_FALLBACK_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\d[A-Za-z0-9_]*|"
                                r"[A-Za-z_][A-Za-z0-9_]*_[A-Za-z0-9_]+|"
                                r"\$[^\s$]+\$|\\[a-zA-Z]+|[∀∃∑∏∫√≤≥≠±×÷∈∉⊂⊆∪∩∞∂∇∑∏][^\s]*|"
                                r"[A-Za-z]{1,2}\d+[A-Za-z]?|\b\d+\.\d+\b")
_WORD_RE = re.compile(r"[^\W_]{2,}", re.UNICODE)


@dataclass
class LegHit:
    """One ranked candidate from a single retrieval leg."""
    chunk: DocumentChunk
    rank: int = 0
    score: float = 0.0               # leg-native score (rank-based downstream)
    leg: str = ''
    signals: Dict[str, float] = field(default_factory=dict)


def _query_terms(query: str) -> List[str]:
    """Distinct lowercase terms for FTS, bounded."""
    seen, out = set(), []
    for m in _WORD_RE.finditer((query or '').lower()):
        t = m.group(0)
        if t not in seen:
            seen.add(t)
            out.append(t)
        if len(out) >= 24:
            break
    return out


def _exact_terms(query: str) -> List[str]:
    """Terms needing exact substring matching (FTS-insufficient)."""
    out = []
    for m in _EXACT_FALLBACK_RE.finditer(query or ''):
        t = m.group(0).strip()
        if t and t not in out:
            out.append(t)
    return out[:16]


def lexical_leg(qs, query: str, limit: int = 50,
                pool_size: Optional[int] = None) -> List[LegHit]:
    """
    Lexical leg over the authorized chunk queryset.

    Primary: PostgreSQL FTS on the I01 generated ``search_vector`` (GIN-backed)
    with section-heading boost. Fallback: exact substring match for
    identifiers/math/code terms that 'english' FTS cannot represent.
    Returns rank-ordered LegHits; raw scores kept in ``signals``.
    """
    terms = _query_terms(query)
    if not terms:
        return []
    limit = max(1, int(limit))
    pool = max(limit * 4, pool_size or limit * 4, 50)

    hits: Dict[int, LegHit] = {}
    try:
        # Stored tsvector column: Django's SearchVectorField exposes no @@
        # lookup, so emit the operator directly. websearch_to_tsquery keeps
        # websearch semantics (phrases, OR, -) consistent with SearchQuery.
        # The predicate is indexable by the docchunk_sv_gin GIN index.
        ranked = (qs
                  .annotate(_lex_match=RawSQL(
                      "search_vector @@ websearch_to_tsquery('english', %s)",
                      [query], output_field=BooleanField()))
                  .annotate(_lex_rank=RawSQL(
                      "ts_rank_cd(search_vector, "
                      "websearch_to_tsquery('english', %s))",
                      [query], output_field=FloatField()))
                  .filter(_lex_match=True)
                  .order_by('-_lex_rank', 'id')[:pool])
        for rank, chunk in enumerate(ranked, 1):
            hits[chunk.pk] = LegHit(
                chunk=chunk, rank=rank, leg='lexical',
                score=float(getattr(chunk, '_lex_rank', 0.0) or 0.0),
                signals={'fts_rank': float(getattr(chunk, '_lex_rank', 0.0) or 0.0),
                         'all_terms': float(getattr(chunk, '_lex_rank', 0.0) or 0.0)})

        # Recall fallback: websearch AND semantics are too strict for long
        # natural-language queries. When the AND pass underfills the pool,
        # union an OR tsquery over the same terms — ts_rank still orders.
        if len(hits) < pool // 2 and len(terms) > 1:
            or_query = ' | '.join(
                t.replace("'", "''") for t in terms if t.strip())
            try:
                extra = (qs
                         .annotate(_lex_match=RawSQL(
                             "search_vector @@ to_tsquery('english', %s)",
                             [or_query], output_field=BooleanField()))
                         .annotate(_lex_rank=RawSQL(
                             "ts_rank_cd(search_vector, "
                             "to_tsquery('english', %s))",
                             [or_query], output_field=FloatField()))
                         .filter(_lex_match=True)
                         .order_by('-_lex_rank', 'id')[:pool])
                for chunk in extra:
                    if chunk.pk in hits:
                        continue
                    hits[chunk.pk] = LegHit(
                        chunk=chunk, rank=0, leg='lexical_or',
                        score=float(getattr(chunk, '_lex_rank', 0.0) or 0.0) * 0.9,
                        signals={'fts_rank': float(
                                     getattr(chunk, '_lex_rank', 0.0) or 0.0) * 0.9,
                                 'or_recall': 1.0})
            except Exception as exc:  # noqa: BLE001
                logger.debug("lexical OR-recall pass failed: %s", exc)
    except Exception as exc:  # noqa: BLE001
        logger.warning("lexical FTS leg failed, falling back to exact match: %s", exc)

    # Exact-match fallback for FTS-insufficient terms (math, code, ids).
    exact_terms = _exact_terms(query)
    if exact_terms:
        eq = Q()
        for t in exact_terms:
            # $-wrapped math may appear unwrapped or with interior spaces in
            # source text — match both the literal and the stripped variant.
            eq |= Q(content__icontains=t)
            stripped = t.strip('$')
            if stripped and stripped != t:
                eq |= Q(content__icontains=stripped)
        try:
            exact_qs = qs.filter(eq).order_by('id')[:pool]
            for chunk in exact_qs:
                if chunk.pk in hits:
                    hits[chunk.pk].signals['exact_match'] = 1.0
                    hits[chunk.pk].signals['exact_terms'] = float(
                        sum(1 for t in exact_terms if t.lower() in (chunk.content or '').lower()))
                else:
                    hits[chunk.pk] = LegHit(
                        chunk=chunk, rank=0, leg='lexical_exact',
                        score=0.5,
                        signals={'exact_match': 1.0,
                                 'exact_terms': float(sum(
                                     1 for t in exact_terms
                                     if t.lower() in (chunk.content or '').lower()))})
        except Exception as exc:  # noqa: BLE001
            logger.warning("exact-match lexical fallback failed: %s", exc)

    # Final ordering: FTS hits by rank first, exact-only appended by signal.
    ordered = sorted(hits.values(),
                     key=lambda h: (h.leg == 'lexical_exact',
                                    -h.score if h.leg == 'lexical' else 0,
                                    h.rank or 9999))
    for i, h in enumerate(ordered, 1):
        h.rank = i
    return ordered[:limit]


def semantic_leg(qs, query_vector: List[float], limit: int = 50,
                 pool_size: Optional[int] = None) -> List[LegHit]:
    """
    Semantic leg: authorized, version-pinned, EXACT cosine search.

    Uses the same pgvector cosine ordering as the existing service — the
    correctness baseline. HNSW is not introduced here (see doc 05); exact
    scan is correct-by-construction for the authorized subset.
    """
    limit = max(1, int(limit))
    pool = max(limit * 4, pool_size or limit * 4, 50)
    hits = []
    try:
        ranked = (qs
                  .filter(embedding__isnull=False)
                  .annotate(distance=CosineDistance('embedding', query_vector))
                  .order_by('distance')[:pool])
        for rank, chunk in enumerate(ranked, 1):
            dist = float(chunk.distance) if chunk.distance is not None else 1.0
            sim = max(0.0, min(1.0, 1.0 - dist))
            hits.append(LegHit(
                chunk=chunk, rank=rank, leg='semantic', score=sim,
                signals={'cosine': round(sim, 6)}))
    except Exception as exc:  # noqa: BLE001
        logger.warning("semantic leg failed: %s", exc)
    return hits[:limit]


def embed_query_safe(provider, query: str, user: Any = None) -> Optional[List[float]]:
    """Embed a query; return None on provider failure (graceful degrade).

    Authenticated principals go through the RAG-I03 L3 query-embedding
    cache (principal-scoped, model-revision-bound, epoch-invalidated).
    Anonymous callers bypass the shared cache entirely — private query
    text never enters a reusable key.
    """
    try:
        if user is not None and getattr(user, 'is_authenticated', False):
            from pwanimate.cache.capabilities import cached_query_embedding
            vec = cached_query_embedding(
                user, query,
                lambda q: provider.embed_query(q),
                embedding_model_revision=provider.get_model_name())
        else:
            vec = provider.embed_query(query)
        if vec and len(vec) == provider.get_dimensions():
            return vec
    except Exception as exc:  # noqa: BLE001
        logger.warning("query embedding failed: %s", exc)
    return None
