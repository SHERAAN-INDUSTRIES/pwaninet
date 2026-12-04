"""
Hierarchical evidence expansion (RAG-I02-A, evidence: RAG-R04 doc 06 A4).

Expands around relevant passages — previous/next chunks, same-section
siblings, parent-section context — strictly within the pinned
(document_version, index_version) pair and the authorized scope. Expansion
is budgeted (max items + max tokens) and never widens authorization.
"""

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set

from pwanimate.models import DocumentChunk

logger = logging.getLogger(__name__)


@dataclass
class ExpansionResult:
    items: List[DocumentChunk] = field(default_factory=list)
    expanded_from: Dict[int, str] = field(default_factory=dict)  # chunk pk -> relation
    budget_used: Dict[str, int] = field(default_factory=dict)
    gaps: List[Dict[str, str]] = field(default_factory=list)


def expand_around(seeds: List[DocumentChunk],
                  direction: str = 'both',
                  window: int = 1,
                  max_items: int = 12,
                  max_tokens: int = 4000,
                  authorized_ids: Optional[Set[int]] = None,
                  token_counter=None) -> ExpansionResult:
    """
    Expand seed chunks with neighbors / parent-section context.

    ``direction``: 'neighbors' (prev/next chunk_index), 'parent' (same
    section_path chunks), 'both'. ``window`` = neighbor radius in chunk
    index. Everything stays inside each seed's pinned
    (document_version, index_version) and the authorized chunk set.
    """
    result = ExpansionResult()
    if not seeds:
        return result
    window = max(0, min(int(window), 5))
    max_items = max(1, int(max_items))
    max_tokens = max(100, int(max_tokens))
    direction = direction if direction in ('neighbors', 'parent', 'both') else 'both'

    seen: Set[int] = set()
    token_budget = max_tokens
    counter = token_counter

    def _tokens(chunk: DocumentChunk) -> int:
        if counter is not None:
            try:
                return counter.content_tokens(chunk.content or '')
            except Exception:  # noqa: BLE001
                pass
        return len((chunk.content or '').split())

    def _add(chunk: Optional[DocumentChunk], relation: str):
        nonlocal token_budget
        if chunk is None or chunk.pk in seen:
            return False
        if authorized_ids is not None and chunk.document_id not in authorized_ids:
            return False
        t = _tokens(chunk)
        if len(result.items) >= max_items or t > token_budget:
            result.gaps.append({'kind': 'budget_truncated',
                                'ref': f'chunk:{chunk.pk}',
                                'detail': f'{relation} expansion exceeded budget'})
            return False
        seen.add(chunk.pk)
        result.items.append(chunk)
        result.expanded_from[chunk.pk] = relation
        token_budget -= t
        result.budget_used['items'] = len(result.items)
        result.budget_used['tokens_used'] = max_tokens - token_budget
        return True

    # Group seeds by (document_version, index_version) — never cross versions.
    groups: Dict[tuple, List[DocumentChunk]] = {}
    for s in seeds:
        groups.setdefault((s.document_version_id, s.index_version), []).append(s)

    for (vid, iv), group_seeds in groups.items():
        base_qs = (DocumentChunk.objects
                   .filter(document_version_id=vid, index_version=iv,
                           is_active=True)
                   .exclude(content='')
                   .order_by('chunk_index'))
        seed_ids = {s.pk for s in group_seeds}
        seed_indexes = {s.chunk_index for s in group_seeds}

        # --- neighbor expansion ---
        if direction in ('neighbors', 'both') and window > 0:
            lo = min(seed_indexes) - window
            hi = max(seed_indexes) + window
            neighbors = base_qs.filter(chunk_index__gte=lo, chunk_index__lte=hi)
            for nb in neighbors:
                if nb.pk in seed_ids:
                    continue
                rel = ('prev' if nb.chunk_index < min(seed_indexes)
                       else 'next' if nb.chunk_index > max(seed_indexes)
                       else 'adjacent')
                _add(nb, f'{rel}_chunk')

        # --- parent-section expansion ---
        if direction in ('parent', 'both'):
            paths = set()
            for s in group_seeds:
                sp = (s.metadata or {}).get('section_path') or []
                if sp:
                    paths.add(tuple(sp[:-1]))   # parent path
                elif s.section_heading:
                    paths.add(('__heading__', s.section_heading))
            for path in paths:
                if path and path[0] == '__heading__':
                    qs = base_qs.filter(section_heading=path[1])
                else:
                    # section_path stored normalized; match by suffix containment
                    qs = base_qs
                    for seg in path:
                        qs = qs.filter(metadata__section_path__contains=[seg])
                for sib in qs[:max_items]:
                    if sib.pk not in seed_ids:
                        _add(sib, 'parent_section')

    # Deterministic order: by document_version, chunk_index.
    result.items.sort(key=lambda c: (c.document_version_id, c.index_version,
                                     c.chunk_index, c.pk))
    return result
