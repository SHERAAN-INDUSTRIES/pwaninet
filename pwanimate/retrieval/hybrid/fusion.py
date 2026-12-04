"""
Rank fusion (RAG-I02-A): Reciprocal Rank Fusion over independently ranked
leg hit lists.

RRF combines *ranks*, never raw scores — lexical FTS rank and cosine
similarity are incomparable scales and are never added directly. Leg-native
scores are preserved in per-hit ``signals`` for diagnostics.

Default ``k=60`` follows the RAG-R03/RAG-R04 recommendation; it is a
configurable parameter, evaluated rather than assumed optimal (see docs).
"""

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .legs import LegHit

logger = logging.getLogger(__name__)

DEFAULT_RRF_K = 60


@dataclass
class FusedHit:
    chunk: Any
    score: float = 0.0                # fused RRF score (diagnostic, 0..~1)
    legs: Dict[str, int] = field(default_factory=dict)   # leg -> best rank
    signals: Dict[str, float] = field(default_factory=dict)
    rank: int = 0


def rrf_fuse(legs: Dict[str, List[LegHit]],
             k: int = DEFAULT_RRF_K,
             weights: Optional[Dict[str, float]] = None) -> List[FusedHit]:
    """
    Fuse ranked leg lists into a single ordering.

    ``legs`` maps leg name → ordered LegHit list (best first).
    ``weights`` optionally scales each leg's contribution (default equal —
    RAG-R04 rejected score-weighted dominance; equal-rank fusion kept).
    """
    weights = weights or {}
    fused: Dict[int, FusedHit] = {}
    for leg_name, hits in legs.items():
        w = float(weights.get(leg_name, 1.0))
        for hit in hits:
            key = hit.chunk.pk
            if key not in fused:
                fused[key] = FusedHit(chunk=hit.chunk)
            f = fused[key]
            contribution = w / (k + max(1, hit.rank))
            f.score += contribution
            f.legs[leg_name] = min(f.legs.get(leg_name, 1 << 30), hit.rank)
            for sig, val in (hit.signals or {}).items():
                # keep the strongest observed value per signal
                if sig not in f.signals or (isinstance(val, (int, float)) and val > f.signals[sig]):
                    f.signals[sig] = val
    ordered = sorted(fused.values(), key=lambda h: (-h.score, h.chunk.pk))
    for i, h in enumerate(ordered, 1):
        h.rank = i
        h.signals['rrf_score'] = round(h.score, 6)
        for leg, r in h.legs.items():
            h.signals[f'{leg}_rank'] = float(r)
    return ordered


def dedupe_and_bound(fused: List[FusedHit], limit: int,
                     per_document_cap: Optional[int] = None,
                     diversity_bonus: float = 0.0) -> List[FusedHit]:
    """
    Apply duplicate suppression and optional per-document caps.

    ``per_document_cap=None`` means NO rigid cap — a single document that
    contains the answer may contribute many passages (RAG-I02-A brief
    explicitly rejects a rigid 3-chunk limit). A soft cap can still be
    supplied for diversity experiments.
    """
    out: List[FusedHit] = []
    counts: Dict[int, int] = {}
    for h in fused:
        doc_id = getattr(h.chunk, 'document_id', None)
        if per_document_cap and doc_id in counts and counts[doc_id] >= per_document_cap:
            continue
        if doc_id is not None:
            counts[doc_id] = counts.get(doc_id, 0) + 1
        out.append(h)
        if len(out) >= limit:
            break
    return out
