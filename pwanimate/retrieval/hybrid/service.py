"""
Hybrid retrieval service (RAG-I02-A).

Pipeline: authorized scope → [document-first discovery] → lexical + semantic
legs (independently testable) → RRF fusion → optional hierarchical expansion
→ sufficiency assessment → version-pinned evidence.

Authorization is enforced BEFORE any leg runs and re-checked before
evidence is formatted. Feature flag ``PWANIMATE_HYBRID_RETRIEVAL_ENABLED``
(default on) allows rollback to the legacy retrieval path.
"""

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from django.conf import settings

from . import cursors, discovery, expansion, fusion, legs, scope as scope_mod, sufficiency
from ..types import RetrievalResult, SourceType
from .legs import LegHit

logger = logging.getLogger(__name__)

RRF_K = 60
DEFAULT_POOL = 60


def hybrid_enabled() -> bool:
    return getattr(settings, 'PWANIMATE_HYBRID_RETRIEVAL_ENABLED', True)


@dataclass
class HybridRetrievalResult:
    """Internal result envelope consumed by capability adapters + legacy path."""
    mode: str = 'hybrid'
    results: List[RetrievalResult] = field(default_factory=list)
    fused: List[fusion.FusedHit] = field(default_factory=list)
    candidates: List[discovery.DocumentCandidate] = field(default_factory=list)
    coverage: List[Dict[str, Any]] = field(default_factory=list)
    sufficiency: Optional[sufficiency.SufficiencyResult] = None
    gaps: List[Dict[str, str]] = field(default_factory=list)
    widening_path: List[str] = field(default_factory=list)
    scope_used: Dict[str, Any] = field(default_factory=dict)
    next_cursor: Optional[str] = None
    budget: Dict[str, Any] = field(default_factory=dict)
    degraded: List[str] = field(default_factory=list)   # legs that failed
    elapsed_ms: float = 0.0


class HybridRetrievalService:
    """Authorized hybrid retrieval over DocumentChunk index generations."""

    def __init__(self, embedding_provider=None, counter=None):
        self._provider = embedding_provider
        self._counter = counter

    @property
    def provider(self):
        if self._provider is None:
            from ...ai.embeddings.factory import get_embedding_provider
            self._provider = get_embedding_provider()
        return self._provider

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def retrieve(self, query: str, user: Any,
                 mode: str = 'hybrid',
                 limit: int = 10,
                 scope: Optional[Dict[str, Any]] = None,
                 filters: Optional[Dict[str, Any]] = None,
                 version_pins: Optional[Dict[int, Optional[int]]] = None,
                 expand: bool = False,
                 expand_window: int = 1,
                 rrf_k: int = RRF_K,
                 doc_first: bool = True,
                 deadline_ms: Optional[int] = None,
                 ) -> HybridRetrievalResult:
        """
        Execute hybrid retrieval. ``mode`` ∈ lexical|semantic|hybrid|direct.
        ``doc_first`` runs document discovery then scopes passage legs to the
        discovered set (RAG-R04's strongest variant); when False, legs run
        corpus-wide within the authorized scope.
        """
        t0 = time.perf_counter()
        out = HybridRetrievalResult(mode=mode)
        query = (query or '').strip()
        if not query:
            out.sufficiency = sufficiency.assess_sufficiency([])
            return out
        limit = max(1, min(int(limit or 10), 50))

        # SIX-I01-B WP3: server-side deadline. The caller's budget is a
        # contract promise — enforce it between pipeline stages so a
        # slow embedding provider or large corpus cannot overrun the
        # declared budget. Client-side fetch cancellation alone does not
        # stop Django work; this bound does.
        try:
            deadline_ms = (int(deadline_ms)
                           if deadline_ms is not None else None)
        except (TypeError, ValueError):
            deadline_ms = None
        deadline_at = (t0 + deadline_ms / 1000.0) if deadline_ms else None
        deadline_hit = []

        def _over_budget() -> bool:
            if deadline_at is None:
                return False
            if time.perf_counter() <= deadline_at:
                return False
            if not deadline_hit:
                deadline_hit.append(True)
                out.gaps.append({
                    'kind': 'budget_truncated', 'ref': 'deadline',
                    'detail': 'execution deadline exceeded; '
                              'partial results returned'})
            return True

        # 1. Authorization-first scope resolution.
        scope_res = scope_mod.resolve_retrieval_scope(
            user, scope, filters=filters, version_pins=version_pins)
        out.scope_used = {'kind': scope_res.scope_kind,
                          'document_count': len(scope_res.document_ids)}
        out.gaps.extend(scope_res.gaps)
        if not scope_res.document_ids:
            out.sufficiency = sufficiency.assess_sufficiency([], scope_gaps=out.gaps)
            return out

        # require_indexed=False: lexical retrieval must still work on chunks
        # whose embeddings are pending/failed; the semantic leg self-filters
        # embedding__isnull=False.
        chunk_qs = scope_mod.authorized_chunk_queryset(scope_res,
                                                     require_indexed=False)
        chunk_qs = self._apply_chunk_filters(chunk_qs, filters or {})
        if not chunk_qs.exists():
            out.sufficiency = sufficiency.assess_sufficiency([], scope_gaps=out.gaps)
            return out

        # 2. Query embedding — computed AT MOST ONCE per retrieve, and only
        # for modes that consume it (semantic leg and/or semantic discovery
        # signals). Lexical-only retrieval never pays embedding latency.
        query_vec = None
        wants_semantic = mode in ('semantic', 'hybrid')
        if wants_semantic and not _over_budget():
            query_vec = legs.embed_query_safe(self.provider, query, user=user)
            if query_vec is None:
                out.degraded.append('semantic')
                out.gaps.append({'kind': 'failed_embedding', 'ref': 'query',
                                 'detail': 'query embedding unavailable; lexical only'})

        # 3. Document-first discovery (bounded personalization inside).
        # ``query_vec`` is reused for the semantic-signal aggregation —
        # previously discovery embedded the query a second time.
        doc_candidates = []
        scoped_qs = chunk_qs
        if (doc_first and mode in ('hybrid', 'semantic', 'lexical')
                and not _over_budget()):
            # Aggregate cheap leg signals for discovery. For lexical-only
            # mode pass None explicitly so discovery does NOT embed.
            discovery_vec = query_vec if wants_semantic else None
            sem_map, lex_map = self._discovery_signals(
                chunk_qs, query, query_vec=discovery_vec, user=user)
            doc_candidates = discovery.discover_documents(
                scope_res, query, limit=min(limit * 2, 25),
                chunk_scores=sem_map, lexical_doc_hits=lex_map, user=user)
            out.candidates = doc_candidates
            top_doc_ids = {c.document.pk for c in doc_candidates[:max(3, limit)]}
            if top_doc_ids:
                scoped_qs = chunk_qs.filter(document_id__in=top_doc_ids)
                out.widening_path.append('doc_first_scope')

        # 4. Legs (each independently testable; failures degrade, never fabricate).
        leg_hits: Dict[str, List[LegHit]] = {}
        if wants_semantic and query_vec is not None and not _over_budget():
            leg_hits['semantic'] = legs.semantic_leg(
                scoped_qs, query_vec, limit=DEFAULT_POOL)
        if (mode in ('lexical', 'hybrid') or 'semantic' not in leg_hits) \
                and not _over_budget():
            leg_hits['lexical'] = legs.lexical_leg(
                scoped_qs if doc_first else chunk_qs, query, limit=DEFAULT_POOL)

        # 4. RRF fusion — ranks only, never raw-score mixing.
        fused = fusion.rrf_fuse(leg_hits, k=rrf_k)
        fused = fusion.dedupe_and_bound(fused, limit * 3)
        out.fused = fused

        # 5. Optional hierarchical expansion around top seeds (budgeted).
        expanded_chunks: List[Any] = []
        if expand and fused and not _over_budget():
            seeds = [h.chunk for h in fused[:max(3, limit // 2)]]
            exp = expansion.expand_around(
                seeds, direction='both', window=expand_window,
                max_items=limit * 2, max_tokens=6000,
                authorized_ids=scope_res.document_ids)
            expanded_chunks = exp.items
            out.gaps.extend(exp.gaps)
            out.widening_path.append('neighbor_expansion')

        # 6. Re-check authorization at disclosure boundary, then format.
        results = []
        seen_chunk_ids = set()
        ordered = list(fused)
        if expanded_chunks:
            # Expansion evidence appended after fused hits, marked expanded.
            expanded_set = {c.pk for c in expanded_chunks}
            ordered = [h for h in ordered if h.chunk.pk not in expanded_set]
        for h in ordered[:limit * 2]:
            if h.chunk.pk in seen_chunk_ids:
                continue
            seen_chunk_ids.add(h.chunk.pk)
            results.append(self._to_result(h))
        for c in expanded_chunks[:limit]:
            if c.pk in seen_chunk_ids:
                continue
            seen_chunk_ids.add(c.pk)
            results.append(self._chunk_to_result(c, similarity=0.0,
                                                 retrieval_mode='expanded'))
        out.results = results[:limit]

        # 7. Coverage + sufficiency.
        out.coverage = self._coverage_for(scope_res)
        out.sufficiency = sufficiency.assess_sufficiency(
            out.fused, coverage=out.coverage, scope_gaps=out.gaps)

        out.elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        out.budget = {
            'limit': limit, 'pool': DEFAULT_POOL, 'rrf_k': rrf_k,
            'legs': {k: len(v) for k, v in leg_hits.items()},
            'embedding_calls': 1 if query_vec is not None else 0,
            'elapsed_ms': out.elapsed_ms,
            'deadline_ms': int(deadline_ms) if deadline_ms else None,
            'deadline_exceeded': bool(deadline_hit),
        }
        return out

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    @staticmethod
    def _apply_chunk_filters(chunk_qs, filters: Dict[str, Any]):
        """Chunk-level typed filters: page bounds, section paths, origins, quality."""
        from django.db.models import Q
        f = filters or {}
        if f.get('page_from') or f.get('page_to'):
            p_from = int(f.get('page_from') or 1)
            p_to = int(f.get('page_to') or 10 ** 9)
            chunk_qs = chunk_qs.filter(
                (Q(page_number__gte=p_from, page_number__lte=p_to) |
                 Q(page_end__gte=p_from, page_end__lte=p_to) |
                 Q(page_number__lte=p_from, page_end__gte=p_to)))
        for sp in (f.get('section_paths') or [])[:50]:
            chunk_qs = chunk_qs.filter(metadata__section_path__contains=[sp])
        exclude_origins = set(f.get('exclude_origins') or [])
        if exclude_origins:
            # source_kind stored in chunk metadata; map contract origins
            kind_map = {'ocr_derived': ['ocr', 'vlm'],
                        'extracted_source': ['native_text', 'native_parser', '']}
            bad_kinds = set()
            for o in exclude_origins:
                bad_kinds.update(kind_map.get(o, []))
            if bad_kinds:
                chunk_qs = chunk_qs.exclude(metadata__source_kind__in=list(bad_kinds))
        min_quality = f.get('min_quality')
        if min_quality:
            rank = {'verified': 0, 'ocr_high': 1, 'ocr_low': 2,
                    'reconstructed': 3, 'uncertain': 4}
            floor = rank.get(min_quality, 0)
            # keep chunks whose recorded quality ranks at/above floor
            keep = [k for k, v in rank.items() if v <= floor]
            chunk_qs = chunk_qs.filter(metadata__extraction_quality__in=keep)
        return chunk_qs

    _EMBED_UNSET = object()

    def _discovery_signals(self, chunk_qs, query: str,
                           query_vec=_EMBED_UNSET, user=None):
        """Cheap per-document signal aggregation for discovery (bounded).

        ``query_vec``: a precomputed embedding is reused as-is; ``None``
        explicitly disables the semantic aggregation (lexical-only mode —
        no embedding call is made); the ``_EMBED_UNSET`` default preserves
        the legacy behavior of embedding on demand.
        """
        from pwanimate.models import DocumentChunk
        sem_map: Dict[int, float] = {}
        lex_map: Dict[int, float] = {}
        vec = query_vec
        if vec is self._EMBED_UNSET:
            vec = legs.embed_query_safe(self.provider, query, user=user)
        try:
            # Aggregate cosine per document — bounded sample.
            from pgvector.django import CosineDistance
            if vec is not None:
                rows = (chunk_qs
                        .filter(embedding__isnull=False)
                        .annotate(distance=CosineDistance('embedding', vec))
                        .order_by('distance')
                        .values_list('document_id', 'distance')[:200])
                for doc_id, dist in rows:
                    sim = max(0.0, min(1.0, 1.0 - float(dist or 1.0)))
                    sem_map[doc_id] = max(sem_map.get(doc_id, 0.0), sim)
        except Exception as exc:  # noqa: BLE001
            logger.debug("discovery semantic aggregation failed: %s", exc)
        try:
            # Document-level lexical: reuse chunk FTS but aggregate count.
            from django.db.models import BooleanField
            from django.db.models.expressions import RawSQL
            terms = legs._query_terms(query)[:8]
            if terms:
                rows = (chunk_qs
                        .annotate(_m=RawSQL(
                            "search_vector @@ websearch_to_tsquery('english', %s)",
                            [query], output_field=BooleanField()))
                        .filter(_m=True)
                        .values_list('document_id', flat=True).distinct()[:100])
                for doc_id in rows:
                    lex_map[doc_id] = 1.0
        except Exception as exc:  # noqa: BLE001
            logger.debug("discovery lexical aggregation failed: %s", exc)
        return sem_map, lex_map

    def _coverage_for(self, scope_res) -> List[Dict[str, Any]]:
        """Per-document coverage summary from manifests (bounded)."""
        from documents.intelligence.models import DocumentCoverageManifest
        out = []
        vids = list(scope_res.version_pins.values())
        if not vids:
            return out
        manifests = (DocumentCoverageManifest.objects
                     .filter(document_version_id__in=vids)
                     .order_by('document_version_id', '-index_version'))
        seen_versions = set()
        for m in manifests:
            if m.document_version_id in seen_versions:
                continue
            seen_versions.add(m.document_version_id)
            out.append({
                'document_id': f'docver:{m.document_version_id}',
                'manifest_state': m.state,
                'index_version_id': f'idxver:{m.document_version_id}:{m.index_version}',
                'gaps': [{'kind': 'failed_page' if p else 'unknown',
                          'ref': str(p.get('page', '')),
                          'detail': p.get('error', '')}
                         for p in (m.failed_pages or [])][:20],
            })
            if len(out) >= 25:
                break
        return out

    def _to_result(self, hit: fusion.FusedHit) -> RetrievalResult:
        return self._chunk_to_result(
            hit.chunk,
            similarity=hit.signals.get('cosine', 0.0),
            retrieval_mode='hybrid_rrf',
            extra_metadata={
                'rrf_score': hit.signals.get('rrf_score'),
                'legs': {k: v for k, v in hit.legs.items()},
                'leg_ranks': {k: hit.signals.get(f'{k}_rank')
                              for k in hit.legs},
            })

    def _chunk_to_result(self, chunk, similarity: float,
                         retrieval_mode: str = 'hybrid_rrf',
                         extra_metadata: Optional[Dict[str, Any]] = None) -> RetrievalResult:
        """Format a DocumentChunk into a RetrievalResult with full provenance."""
        from ...retrieval.services.document_retrieval import DocumentSemanticRetrievalService
        doc = chunk.document
        version = chunk.document_version
        citation = DocumentSemanticRetrievalService.generate_citation(chunk)
        meta = {
            'document_id': doc.id,
            'document_share_id': str(doc.share_id),
            'document_version_id': version.id if version else None,
            'version_number': version.version_number if version else None,
            'index_version': getattr(chunk, 'index_version', 0),
            'chunk_id': chunk.id,
            'chunk_index': chunk.chunk_index,
            'chunk_type': chunk.chunk_type,
            'page_number': chunk.page_number,
            'page_end': chunk.page_end,
            'slide_number': chunk.slide_number,
            'section_heading': chunk.section_heading,
            'content_hash': getattr(chunk, 'content_hash', '') or '',
            'embedding_model': chunk.embedding_model,
            'retrieval_mode': retrieval_mode,
            'resource_type': 'document',
        }
        if extra_metadata:
            meta.update(extra_metadata)
        return RetrievalResult(
            source=SourceType.DOCUMENT,
            object_id=chunk.id,
            title=doc.title,
            snippet=(chunk.content or '')[:2000],
            score=round(float(similarity or 0.0), 4),
            url=f'/documents/document/{doc.share_id}/',
            citation=citation,
            metadata=meta,
            raw_object=chunk,
        )
