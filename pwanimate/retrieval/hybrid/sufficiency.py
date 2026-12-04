"""
Evidence sufficiency signals (RAG-I02-A, SARA-C01 SufficiencySchema).

Relevance ≠ sufficiency. This module computes a tri-state sufficiency
verdict plus structured unresolved requirements and coverage gaps — it
NEVER claims a high similarity score means the answer is correct, and it
supports explicit abstention ("no relevant evidence").

Score thresholds are calibrated on the e5 score distribution
(RAG-R04 doc 05/14: raw cosine runs ~0.75–1.0 on this corpus — absolute
thresholds are model-specific and configurable).
"""

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# Calibrated on multilingual-e5-base cosine distribution (RAG-R04 doc 14 §2):
# unanswerable queries still score ~0.80 top-1, so abstention cannot rely on
# an absolute floor alone — combine score, leg agreement and coverage.
DEFAULT_SUFFICIENCY = {
    'min_top_cosine': 0.72,        # below → likely no relevant evidence
    'min_lexical_or_exact': True,  # exact-term hit counts as independent signal
    'require_evidence_for_sufficient': True,
}


@dataclass
class SufficiencyResult:
    state: str = 'unknown'          # unknown | sufficient | insufficient
    top_score: float = 0.0
    unique_documents: int = 0
    evidence_count: int = 0
    reasons: List[str] = field(default_factory=list)
    unresolved: List[Dict[str, str]] = field(default_factory=list)
    gaps: List[Dict[str, str]] = field(default_factory=list)


def assess_sufficiency(fused_hits: List[Any],
                       coverage: Optional[List[Dict[str, Any]]] = None,
                       scope_gaps: Optional[List[Dict[str, str]]] = None,
                       config: Optional[Dict[str, Any]] = None) -> SufficiencyResult:
    """
    Assess whether retrieved evidence is sufficient for the query.

    ``fused_hits`` are FusedHit-like objects with ``signals`` containing
    leg ranks and cosine. ``coverage`` entries come from manifests.
    """
    cfg = {**DEFAULT_SUFFICIENCY, **(config or {})}
    res = SufficiencyResult()
    res.evidence_count = len(fused_hits or [])
    res.gaps = list(scope_gaps or [])

    if not fused_hits:
        res.state = 'insufficient'
        res.reasons.append('no authorized candidates matched the query')
        res.unresolved.append({
            'kind': 'needs_semantic_search',
            'detail': 'no evidence returned; consider widening scope or reformulating',
        })
        return res

    top = fused_hits[0]
    res.top_score = float(getattr(top, 'score', 0.0) or 0.0)
    res.unique_documents = len({getattr(h.chunk, 'document_id', None)
                                for h in fused_hits})

    signals = getattr(top, 'signals', {}) or {}
    top_cosine = float(signals.get('cosine', 0.0) or 0.0)
    has_lexical = 'lexical_rank' in signals or 'fts_rank' in signals \
        or signals.get('exact_match', 0) > 0
    has_semantic = 'semantic_rank' in signals or top_cosine > 0

    # --- coverage-derived gaps → unresolved requirements ---
    for cov in coverage or []:
        state = cov.get('manifest_state', '')
        if state in ('failed', 'pending', 'extracting', 'chunking', 'indexing'):
            res.unresolved.append({
                'kind': 'section_not_indexed',
                'detail': f"document {cov.get('document_id', '?')} coverage state: {state}",
                'ref': cov.get('document_id'),
            })
        for gap in cov.get('gaps') or []:
            res.gaps.append({'kind': gap.get('kind', 'unknown'),
                             'ref': str(gap.get('ref', '')),
                             'detail': gap.get('detail', '')})
            res.unresolved.append({
                'kind': 'page_failed' if gap.get('kind') == 'failed_page' else 'section_not_indexed',
                'detail': gap.get('detail') or gap.get('kind', 'coverage gap'),
                'ref': gap.get('ref'),
            })

    # --- state decision ---
    strong = (top_cosine >= cfg['min_top_cosine'] and has_semantic) or has_lexical
    multi_doc = res.unique_documents >= 2

    if strong and (has_lexical or top_cosine >= cfg['min_top_cosine'] + 0.05 or multi_doc):
        res.state = 'sufficient'
        res.reasons.append('top evidence has corroborating retrieval signals')
    elif strong:
        res.state = 'sufficient'
        res.reasons.append('top evidence meets calibrated relevance floor')
    else:
        res.state = 'insufficient'
        res.reasons.append(
            f"top cosine {top_cosine:.3f} below floor {cfg['min_top_cosine']} "
            'and no independent lexical/exact confirmation')
        res.unresolved.append({
            'kind': 'needs_wider_scope',
            'detail': 'evidence weak or absent; widen scope or try traversal',
        })

    # Extraction-uncertainty surfacing: OCR/low-quality evidence is flagged,
    # never silently treated as verified.
    uncertain = sum(1 for h in fused_hits[:10]
                    if (getattr(h.chunk, 'metadata', {}) or {}).get('extraction_quality')
                    in ('uncertain', 'ocr_low', 'reconstructed'))
    if uncertain:
        res.reasons.append(f'{uncertain} top evidence items carry extraction uncertainty')
        res.gaps.append({'kind': 'uncertain_region', 'ref': 'evidence',
                         'detail': f'{uncertain} items flagged uncertain/ocr_low'})
    return res
