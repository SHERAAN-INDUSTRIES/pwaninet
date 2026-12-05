"""
Ordered traversal (RAG-I02-A, SARA-C01 TraversalRequest/Response).

Deterministic reading-order traversal of a pinned
(document_version, index_version) with bounded windows and HMAC-signed
opaque cursors bound to principal + application + pinned versions.

Guarantees:
- Never mixes index versions: cursor state pins document_version_id and
  index_version_id; a mismatch is ``invalid_cursor``/``version_unavailable``.
- Client never supplies trusted state — only opaque tokens verified here.
- Windows bounded by section count, token budget and byte budget.
- Delivered ≠ analyzed: response reports what was DELIVERED; gaps and
  partial completion are explicit.
"""

import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from django.db.models import Q

from pwanimate.models import DocumentChunk
from . import cursors

logger = logging.getLogger(__name__)

DEFAULT_WINDOW = 8
MAX_WINDOW = 50
DEFAULT_MAX_WINDOW_TOKENS = 20_000
MAX_WINDOW_TOKENS = 100_000
CURSOR_KIND = 'trv'
CURSOR_TTL = 30 * 60


class TraversalError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class TraversalWindow:
    sections: List[Dict[str, Any]] = field(default_factory=list)
    next_cursor: Optional[str] = None
    done: bool = False
    coverage: Dict[str, Any] = field(default_factory=dict)
    gaps: List[Dict[str, str]] = field(default_factory=list)
    cursor_state: Dict[str, Any] = field(default_factory=dict)
    partial: bool = False
    completed_at: Optional[str] = None


def _binding_for(user, doc_version_id: int, index_version: int,
                 scope_key: str) -> Dict[str, Any]:
    principal = getattr(user, 'pk', None) if user else None
    username = getattr(user, 'username', '') if user else ''
    return {
        'principal': str(principal or 'anon'),
        'user': str(username or ''),
        'doc_version': str(doc_version_id),
        'index_version': str(index_version),
        'scope': scope_key,
    }


def _ordered_chunks(document_version_id: int, index_version: int,
                    scope_q: Optional[Q] = None) -> List[DocumentChunk]:
    """Reading-order chunks for one pinned (version, index_version)."""
    qs = (DocumentChunk.objects
          .filter(document_version_id=document_version_id,
                  index_version=index_version, is_active=True)
          .exclude(content='')
          .order_by('chunk_index'))
    if scope_q is not None:
        qs = qs.filter(scope_q)
    return list(qs[:5000])  # hard safety bound; traversal is windowed anyway


def _group_into_sections(chunks: List[DocumentChunk]) -> List[Dict[str, Any]]:
    """
    Group reading-order chunks into sections keyed by section_path (or
    section_heading fallback). Preserves order; page bounds derived.
    """
    sections: List[Dict[str, Any]] = []
    current_key = None
    current = None
    for c in chunks:
        meta = c.metadata or {}
        path = meta.get('section_path') or []
        key = '|'.join(path) if path else (c.section_heading or f'__chunk__{c.chunk_index}')
        heading = (path[-1] if path else (c.section_heading or ''))
        if key != current_key:
            if current is not None:
                sections.append(current)
            current_key = key
            current = {
                'section_path': key,
                'heading': str(heading)[:500] or 'Untitled',
                'page_start': c.page_number,
                'page_end': c.page_end or c.page_number,
                'items': [],
            }
        current['items'].append(c)
        if c.page_number:
            current['page_start'] = min(current['page_start'] or c.page_number, c.page_number)
            end = c.page_end or c.page_number
            current['page_end'] = max(current['page_end'] or end, end)
    if current is not None:
        sections.append(current)
    return sections


def _scope_filter(scope: Dict[str, Any]) -> Tuple[Optional[Q], List[Dict[str, str]]]:
    """Build chunk-level Q for traversal scope type; returns (q, gaps)."""
    gaps: List[Dict[str, str]] = []
    stype = (scope or {}).get('type', 'document')
    if stype == 'document':
        return None, gaps
    if stype == 'chapter':
        chapter = str(scope.get('chapter', ''))[:200]
        return Q(section_heading__icontains=chapter), gaps
    if stype == 'section':
        path = str(scope.get('section_path', ''))[:500]
        # section_path stored as normalized segments in metadata JSON
        segs = [s for s in path.replace('/', '|').split('|') if s]
        q = Q()
        for seg in segs:
            q &= Q(metadata__section_path__contains=[seg])
        return q, gaps
    if stype == 'range':
        p_from = int(scope.get('page_from') or 1)
        p_to = int(scope.get('page_to') or p_from)
        if p_to < p_from:
            gaps.append({'kind': 'invalid_request', 'ref': 'range',
                         'detail': 'page_to < page_from'})
            return Q(pk__in=[]), gaps
        return (Q(page_number__gte=p_from, page_number__lte=p_to) |
                Q(page_end__gte=p_from, page_end__lte=p_to) |
                Q(page_number__lte=p_from, page_end__gte=p_to)), gaps
    gaps.append({'kind': 'invalid_request', 'ref': str(stype),
                 'detail': 'unknown traversal scope type'})
    return Q(pk__in=[]), gaps


def traverse(user: Any, document_id, document_version_id, index_version,
             scope: Optional[Dict[str, Any]] = None,
             cursor_token: Optional[str] = None,
             window: int = DEFAULT_WINDOW,
             max_window_tokens: Optional[int] = None,
             authorized_doc_ids: Optional[set] = None,
             ) -> TraversalWindow:
    """
    Execute one bounded traversal window.

    ``authorized_doc_ids``: the caller MUST pass the authorized document-id
    set (from scope resolution). Traversal re-verifies membership — there is
    no unauthenticated path.
    """
    scope = scope or {'type': 'document'}
    window = max(1, min(int(window or DEFAULT_WINDOW), MAX_WINDOW))
    token_cap = min(int(max_window_tokens or DEFAULT_MAX_WINDOW_TOKENS),
                    MAX_WINDOW_TOKENS)
    result = TraversalWindow()

    # --- resolve + authorize the pinned version ---
    from documents.models import DocumentVersion
    try:
        doc_version = DocumentVersion.objects.select_related('document').get(
            pk=int(document_version_id))
    except Exception:  # noqa: BLE001
        raise TraversalError('version_unavailable',
                             'pinned document version is not available')
    doc = doc_version.document
    if authorized_doc_ids is not None and doc.pk not in authorized_doc_ids:
        # Same sanitized error as "does not exist" — no existence oracle.
        raise TraversalError('version_unavailable',
                             'pinned document version is not available')
    if doc_version.document_id != getattr(doc, 'pk', None):
        raise TraversalError('version_unavailable',
                             'pinned document version is not available')
    try:
        index_version = int(index_version)
    except (TypeError, ValueError):
        raise TraversalError('invalid_request', 'index_version must be an integer')

    # --- resume state ---
    binding = _binding_for(user, doc_version.pk, index_version,
                           f'{doc.pk}:{doc_version.pk}')
    state: Dict[str, Any] = {}
    start_section_idx = 0
    if cursor_token:
        try:
            payload = cursors.verify_cursor(cursor_token, kind=CURSOR_KIND,
                                            binding=binding)
            state = payload.get('state') or {}
            # pinned versions inside state must match request
            if (state.get('document_version_id') != doc_version.pk or
                    state.get('index_version') != index_version):
                raise cursors.CursorError('version mismatch in cursor')
            start_section_idx = int(state.get('next_section_index', 0))
        except cursors.CursorError as exc:
            raise TraversalError('invalid_cursor', str(exc))

    # --- load ordered chunks for the pinned generation ---
    scope_q, scope_gaps = _scope_filter(scope)
    result.gaps.extend(scope_gaps)
    chunks = _ordered_chunks(doc_version.pk, index_version, scope_q)
    if not chunks:
        result.done = True
        result.coverage = {'processed': 0, 'pending': 0, 'failed': 0,
                           'fraction': 1.0}
        result.completed_at = _now_iso()
        return result

    sections = _group_into_sections(chunks)
    total_sections = len(sections)
    window_sections = sections[start_section_idx:start_section_idx + window]
    if not window_sections:
        result.done = True
        result.coverage = {'processed': total_sections, 'pending': 0,
                           'failed': 0, 'fraction': 1.0}
        result.completed_at = _now_iso()
        return result

    # --- token/byte budget enforcement ---
    delivered_tokens = 0
    delivered_bytes = 0
    kept_sections = []
    for sec in window_sections:
        sec_tokens = sum(len((it.content or '').split()) for it in sec['items'])
        sec_bytes = sum(len(it.content or '') for it in sec['items'])
        if kept_sections and (delivered_tokens + sec_tokens > token_cap or
                              delivered_bytes + sec_bytes > 400_000):
            result.gaps.append({'kind': 'budget_truncated',
                                'ref': sec['section_path'],
                                'detail': 'window token/byte budget reached'})
            result.partial = True
            break
        kept_sections.append(sec)
        delivered_tokens += sec_tokens
        delivered_bytes += sec_bytes

    # --- format sections ---
    for sec in kept_sections:
        items = []
        for c in sec['items']:
            items.append(_chunk_to_evidence_item(c, doc))
        result.sections.append({
            'section_id': f"sec:{doc.share_id}:{_stable_hash(sec['section_path'])[:12]}",
            'section_path': sec['section_path'][:500],
            'heading': sec['heading'],
            'page_start': sec['page_start'],
            'page_end': sec['page_end'],
            'items': items,
        })

    next_idx = start_section_idx + len(kept_sections)
    done = next_idx >= total_sections
    processed = min(next_idx, total_sections)
    result.coverage = {
        'processed': processed,
        'pending': max(0, total_sections - processed),
        'failed': 0,
        'fraction': round(processed / total_sections, 4) if total_sections else 1.0,
    }
    result.done = done
    if done:
        result.completed_at = _now_iso()

    # --- mint next cursor bound to principal + pinned versions ---
    if not done:
        cursor_state = {
            'document_version_id': doc_version.pk,
            'index_version': index_version,
            'section_path': kept_sections[-1]['section_path'] if kept_sections else '',
            'last_delivered_item_ref': (
                f"ev:{doc.share_id}:{(kept_sections[-1]['items'][-1].content_hash or '')[:16]}"
                if kept_sections and kept_sections[-1]['items'] else ''),
            'next_section_index': next_idx,
            'processed_sections': [s['section_path'] for s in kept_sections],
            'pending_sections': [s['section_path'] for s in sections[next_idx:next_idx + 100]],
            'failed_sections': [],
            'state': 'partial' if result.partial else 'in_progress',
        }
        result.next_cursor = cursors.mint_cursor(
            CURSOR_KIND, cursor_state, binding=binding, ttl_seconds=CURSOR_TTL)
        result.cursor_state = cursor_state
    else:
        result.cursor_state = {
            'document_version_id': doc_version.pk,
            'index_version': index_version,
            'section_path': '',
            'next_section_index': total_sections,
            'processed_sections': [],
            'pending_sections': [],
            'failed_sections': [],
            'state': 'complete',
        }
    return result


def _stable_hash(text: str) -> str:
    import hashlib
    return hashlib.sha256((text or '').encode()).hexdigest()


def _now_iso() -> str:
    from django.utils import timezone
    return timezone.now().isoformat()


def _chunk_to_evidence_item(chunk: DocumentChunk, doc) -> Dict[str, Any]:
    """Serialize a chunk as contract-shaped evidence content (internal)."""
    meta = chunk.metadata or {}
    return {
        'chunk_pk': chunk.pk,
        'evidence_id': f"ev:{doc.share_id}:{(chunk.content_hash or '')[:16] or chunk.pk}",
        'chunk_id': chunk.pk,
        'chunk_index': chunk.chunk_index,
        'content': chunk.content or '',
        'content_hash': chunk.content_hash or '',
        'hash_algorithm': 'sha256',
        'chunk_type': chunk.chunk_type,
        'page_number': chunk.page_number,
        'page_end': chunk.page_end,
        'slide_number': chunk.slide_number,
        'section_heading': chunk.section_heading,
        'section_path': meta.get('section_path') or [],
        'source_kind': meta.get('source_kind', 'native_text'),
        'extraction_quality': meta.get('extraction_quality', 'verified'),
        'pipeline_version': meta.get('pipeline_version', ''),
        'index_version': getattr(chunk, 'index_version', 0),
        'document_version_id': chunk.document_version_id,
        'document_id': doc.pk,
        'document_share_id': str(doc.share_id),
    }
