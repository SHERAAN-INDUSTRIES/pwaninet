"""
Ordered traversal (SP-RI04-A, SARA-C02 TraversalRequest/Response).

Deterministic reading-order traversal of a pinned
(document_version, index_version) with bounded windows and HMAC-signed
opaque cursors bound to principal + application + session + pinned
versions.

Guarantees:
- Never mixes index versions: cursor state pins document_version +
  index_version; a mismatch is ``invalid_cursor``/``forbidden``.
- Client never supplies trusted state — only opaque tokens verified here.
- Windows bounded by section count, token budget and byte budget.
- Delivered ≠ analyzed: response reports what was DELIVERED; gaps and
  partial completion are explicit.
- Cursor payloads carry ONLY opaque ids, indexes and digests — never
  section headings, document text or user identifiers (contract 2.0
  cursor confidentiality).
- Sections deliver canonical ``EvidenceItem`` payloads (origin/trust/
  provenance), not raw chunk records.
"""

import hashlib
import logging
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
DEFAULT_MAX_WINDOW_BYTES = 400_000
MAX_WINDOW_BYTES = 1_000_000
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


def _cursor_binding(user, session_id: Optional[str]) -> Dict[str, Any]:
    """Canonical cursor binding — opaque principal id, app + session.

    When no server session exists (token-authenticated API calls), the
    binding falls back to a deterministic per-principal session scope so
    cursors remain resumable; it is still bound to the principal.
    """
    from ..capabilities import ids as cid
    pid = cid.principal_id(user)
    if not session_id:
        session_id = (f"sess:api:{pid}" if pid != 'principal:anonymous'
                      else 'sess:anonymous')
    binding = {
        'application_id': cid.app_id(),
        'session_id': session_id,
    }
    if pid and pid != 'principal:anonymous':
        binding['principal_id'] = pid
    return binding


def _cursor_expected(user, session_id: Optional[str],
                     document_id: Optional[str] = None,
                     document_version_id: Optional[str] = None,
                     index_version_id: Optional[str] = None
                     ) -> Dict[str, Any]:
    expected = dict(_cursor_binding(user, session_id))
    if document_id:
        expected['document_id'] = document_id
    if document_version_id:
        expected['document_version_id'] = document_version_id
    if index_version_id:
        expected['index_version_id'] = index_version_id
    return expected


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
            gaps.append({'kind': 'unresolved_evidence_requirement',
                         'ref': 'range',
                         'detail': 'page_to < page_from'})
            return Q(pk__in=[]), gaps
        return (Q(page_number__gte=p_from, page_number__lte=p_to) |
                Q(page_end__gte=p_from, page_end__lte=p_to) |
                Q(page_number__lte=p_from, page_end__gte=p_to)), gaps
    gaps.append({'kind': 'unresolved_evidence_requirement',
                 'ref': str(stype)[:256],
                 'detail': 'unknown traversal scope type'})
    return Q(pk__in=[]), gaps


def traverse(user: Any, document_id, document_version_id, index_version,
             scope: Optional[Dict[str, Any]] = None,
             cursor_token: Optional[str] = None,
             window: int = DEFAULT_WINDOW,
             max_window_tokens: Optional[int] = None,
             max_window_bytes: Optional[int] = None,
             authorized_doc_ids: Optional[set] = None,
             session_id: Optional[str] = None,
             contract_ids: Optional[Dict[str, str]] = None,
             ) -> TraversalWindow:
    """
    Execute one bounded traversal window.

    ``authorized_doc_ids``: the caller MUST pass the authorized document-id
    set (from scope resolution). Traversal re-verifies membership — there is
    no unauthenticated path.

    ``contract_ids``: optional ``{'document_id','document_version_id',
    'index_version_id'}`` opaque contract ids used for cursor binding and
    the contract-shaped cursor state.
    """
    scope = scope or {'type': 'document'}
    window = max(1, min(int(window or DEFAULT_WINDOW), MAX_WINDOW))
    token_cap = min(int(max_window_tokens or DEFAULT_MAX_WINDOW_TOKENS),
                    MAX_WINDOW_TOKENS)
    byte_cap = min(int(max_window_bytes or DEFAULT_MAX_WINDOW_BYTES),
                   MAX_WINDOW_BYTES)
    result = TraversalWindow()
    cids = contract_ids or {}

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
    binding = _cursor_binding(user, session_id)
    expected = _cursor_expected(
        user, session_id,
        document_id=cids.get('document_id'),
        document_version_id=cids.get('document_version_id'),
        index_version_id=cids.get('index_version_id'))
    start_section_idx = 0
    if cursor_token:
        try:
            payload = cursors.verify_cursor(cursor_token, kind=CURSOR_KIND,
                                            expected=expected)
            state = payload.get('state') or {}
            # Pinned versions inside state must match request (defense in
            # depth — the signed top-level pins are authoritative).
            if (state.get('document_version_pk') != doc_version.pk or
                    state.get('index_version') != index_version):
                raise cursors.CursorError('version mismatch in cursor')
            start_section_idx = int(state.get('next_section_index', 0))
        except cursors.CursorError as exc:
            raise TraversalError(exc.code, str(exc))

    # --- load ordered chunks for the pinned generation ---
    scope_q, scope_gaps = _scope_filter(scope)
    result.gaps.extend(scope_gaps)
    chunks = _ordered_chunks(doc_version.pk, index_version, scope_q)
    if not chunks:
        result.done = True
        result.coverage = {'processed': 0, 'pending': 0, 'failed': 0,
                           'fraction': 1.0}
        result.completed_at = _now_iso()
        _set_cursor_state(result, doc, doc_version, index_version,
                          cids, total_sections=0, next_idx=0, state='complete')
        return result

    sections = _group_into_sections(chunks)
    total_sections = len(sections)
    window_sections = sections[start_section_idx:start_section_idx + window]
    if not window_sections:
        result.done = True
        result.coverage = {'processed': total_sections, 'pending': 0,
                           'failed': 0, 'fraction': 1.0}
        result.completed_at = _now_iso()
        _set_cursor_state(result, doc, doc_version, index_version,
                          cids, total_sections=total_sections,
                          next_idx=total_sections, state='complete')
        return result

    # --- token/byte budget enforcement ---
    delivered_tokens = 0
    delivered_bytes = 0
    kept_sections = []
    for sec in window_sections:
        sec_tokens = sum(len((it.content or '').split()) for it in sec['items'])
        sec_bytes = sum(len((it.content or '').encode('utf-8'))
                        for it in sec['items'])
        if kept_sections and (delivered_tokens + sec_tokens > token_cap or
                              delivered_bytes + sec_bytes > byte_cap):
            result.gaps.append({'kind': 'budget_truncated',
                                'ref': _section_digest(sec['section_path']),
                                'detail': 'window token/byte budget reached'})
            result.partial = True
            break
        kept_sections.append(sec)
        delivered_tokens += sec_tokens
        delivered_bytes += sec_bytes

    # --- format sections (contract EvidenceItems) ---
    for sec in kept_sections:
        items = []
        for c in sec['items']:
            item = _chunk_to_evidence_item(c, doc)
            if item is not None:
                items.append(item)
        if not items:
            continue
        result.sections.append({
            'section_id': f"sec:{doc.share_id}:{_stable_hash(sec['section_path'])[:12]}",
            'section_path': sec['section_path'][:500],
            'heading': sec['heading'],
            'page_start': sec['page_start'],
            'page_end': sec['page_end'],
            'items': items[:200],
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

    # --- mint next cursor: opaque state only, canonical binding ---
    if not done:
        cursor_state = {
            # Internal pins for defense-in-depth verification (ints stay
            # server-side inside the signed payload — they are not
            # confidential, but contract pins are also carried top-level).
            'document_version_pk': doc_version.pk,
            'index_version': index_version,
            'next_section_index': next_idx,
            'sections_processed': processed,
            'sections_total': total_sections,
            'last_section_digest': _section_digest(
                kept_sections[-1]['section_path']) if kept_sections else '',
            'state': 'partial' if result.partial else 'in_progress',
        }
        result.next_cursor = cursors.mint_cursor(
            CURSOR_KIND, cursor_state, binding=binding,
            document_id=cids.get('document_id'),
            document_version_id=cids.get('document_version_id'),
            index_version_id=cids.get('index_version_id'),
            ttl_seconds=CURSOR_TTL)
        # Response-side cursor state is the CONTRACT shape — opaque
        # digests only, never section headings or content.
        _set_cursor_state(
            result, doc, doc_version, index_version, cids,
            sections=sections, next_idx=next_idx,
            state='partial' if result.partial else 'in_progress')
    else:
        _set_cursor_state(result, doc, doc_version, index_version,
                          cids, total_sections=total_sections,
                          next_idx=total_sections, state='complete')
    return result


def _set_cursor_state(result: TraversalWindow, doc, doc_version,
                      index_version: int, cids: Dict[str, str],
                      state: str, sections: Optional[List[Dict[str, Any]]] = None,
                      total_sections: int = 0, next_idx: int = 0) -> None:
    """Contract-shaped TraversalCursorState (no confidential content).

    ``processed_sections``/``pending_sections`` carry opaque digests of
    section paths — enough for a client to correlate progress without
    exposing document structure text.
    """
    from ..capabilities import ids as cid
    processed_digests = []
    pending_digests = []
    last_digest = ''
    if sections is not None:
        processed_digests = [_section_digest(s['section_path'])
                             for s in sections[:next_idx]][:100]
        pending_digests = [_section_digest(s['section_path'])
                           for s in sections[next_idx:next_idx + 100]]
        if next_idx > 0 and sections[next_idx - 1]['section_path']:
            last_digest = _section_digest(sections[next_idx - 1]['section_path'])
    state_out = {
        'document_id': cids.get('document_id') or cid.doc_id(doc),
        'document_version_id': (cids.get('document_version_id')
                                or cid.docver_id(doc, doc_version)),
        'index_version_id': (cids.get('index_version_id')
                             or cid.idxver_id(doc_version.pk, index_version)),
        'section_path': last_digest or 'document',
        'processed_sections': processed_digests,
        'pending_sections': pending_digests,
        'failed_sections': [],
        'state': state,
    }
    result.cursor_state = state_out


def _section_digest(section_path: str) -> str:
    """Opaque digest of a section path — safe inside client-visible state."""
    return hashlib.sha256((section_path or '').encode()).hexdigest()[:16]


def _stable_hash(text: str) -> str:
    return hashlib.sha256((text or '').encode()).hexdigest()


def _now_iso() -> str:
    from django.utils import timezone
    return timezone.now().isoformat()


def _chunk_to_evidence_item(chunk: DocumentChunk, doc) -> Optional[Dict[str, Any]]:
    """Serialize a chunk as a contract EvidenceItem (canonical 2.0 shape)."""
    from ..capabilities.serializers import chunk_to_evidence_item as ser_item
    return ser_item(chunk, doc)
