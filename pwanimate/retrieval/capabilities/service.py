"""
SARA capability adapters (RAG-I02-A).

Implements the authorized provider side of the SARA-C01 document contracts:
``documents.list|discover|resolve|retrieve|coverage|structure|traverse|
expand|inspect`` and ``citations.resolve``.

Security invariants:
- Identity/authorization are SERVER-DERIVED from the Django ``user`` —
  payloads carrying principal/user/consent fields are rejected before
  dispatch (strict-object rule).
- Every operation resolves the authorized scope FIRST via
  ``DocumentAccessPolicy``; inaccessible resources surface as sanitized
  ``not_found``/``version_unavailable`` — never an existence oracle.
- Unsupported inspect modes return explicit capability errors.
"""

import logging
import re
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

from django.utils import timezone

from ..hybrid import cursors, service as hybrid_mod, traversal
from ..hybrid import scope as scope_mod
from pwanimate.models import DocumentChunk
from . import ids as cid
from . import serializers as ser

logger = logging.getLogger(__name__)

CONTRACT_VERSION = '2.0'
# Contract 2.0: 1.0 payloads MUST be rejected with `unsupported_version` —
# there is no silent 1.0↔2.0 compatibility. Only 2.0 is served.
SUPPORTED_CONTRACT_VERSIONS = ('2.0',)
PROVIDER_PIPELINE = 'rag-i02-a-v2'

# Payload fields that must NEVER appear in a model-visible payload.
_FORBIDDEN_PAYLOAD_KEYS = {
    'principal', 'user_id', 'user', 'scopes', 'consent', 'tenant_id',
    'application_id', 'provider_id', 'session_id', 'enrolled_unit_ids',
    'pinned_document_ids', 'authorization', 'auth', 'is_staff', 'is_superuser',
}

SUPPORTED_CAPABILITIES = {
    'documents.list', 'documents.discover', 'documents.resolve',
    'documents.retrieve', 'documents.coverage', 'documents.structure',
    'documents.traverse', 'documents.expand', 'documents.inspect',
    'citations.resolve',
}

# Canonical citation/evidence anchor hash: lowercase sha256 prefix minted
# by ``ids.citation_id``/``ids.evidence_id`` (``content_hash[:16]``).
# Restricting to hex also neutralizes ``__startswith`` LIKE wildcards.
_ANCHOR_HASH_RE = re.compile(r'^[0-9a-fA-F]{16,64}$')


class CapabilityError(Exception):
    def __init__(self, code: str, message: str, retryable: bool = False,
                 details: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.details = details or {}


def _err(code: str, message: str, retryable: bool = False,
         details: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    return {'code': code, 'message': message, 'retryable': retryable,
            'details': {k: str(v)[:200] for k, v in (details or {}).items()}}


class SaraCapabilityService:
    """Dispatch + execute SARA document capabilities for a Django user."""

    def __init__(self, retrieval_service=None):
        self._retrieval = retrieval_service or hybrid_mod.HybridRetrievalService()

    # ------------------------------------------------------------------
    # Envelope-level entry point
    # ------------------------------------------------------------------
    def execute(self, capability: str, payload: Dict[str, Any], user: Any,
                request_id: str = '', correlation_id: str = '',
                session_id: Optional[str] = None,
                offered_contract_version: Optional[str] = None,
                ) -> Dict[str, Any]:
        """
        Execute one capability. Returns a CapabilityResponseEnvelope-shaped
        dict (status ok|partial|error + payload/error).

        Contract-version negotiation happens BEFORE dispatch: an offered
        version outside ``SUPPORTED_CONTRACT_VERSIONS`` fails closed with
        ``unsupported_version`` — never a silent downgrade.
        """
        envelope = {
            'contract_version': CONTRACT_VERSION,
            'capability': capability,
            'status': 'ok',
        }
        envelope['provenance'] = {
            'provider_id': cid.provider_id(),
            'capability': capability,
            'pipeline_revision': PROVIDER_PIPELINE,
            'generated_at': timezone.now().isoformat(),
        }
        self._session_id = session_id
        # Envelope ids are contract-namespaced (req:/corr:); normalize
        # transport-supplied values rather than emitting invalid ids.
        envelope['request_id'] = _namespaced_id(request_id, 'req') or _req_id()
        correlation_id = _namespaced_id(correlation_id, 'corr')
        if correlation_id:
            envelope['correlation_id'] = correlation_id
        try:
            offered = (offered_contract_version
                       or (payload or {}).get('contract_version'))
            negotiated = _negotiated_version(offered)
            if negotiated is None:
                raise CapabilityError(
                    'unsupported_version',
                    f'contract version {offered!r} is not supported; '
                    f'supported: {", ".join(SUPPORTED_CONTRACT_VERSIONS)}')
            envelope['contract_version'] = negotiated
            self._reject_identity_fields(payload)
            if capability not in SUPPORTED_CAPABILITIES:
                # Canonical taxonomy has no dedicated unsupported-capability
                # code; `invalid_request` + retryable=False is the aligned
                # signal (Spark classifies it as permanently unsupported).
                raise CapabilityError(
                    'invalid_request',
                    f'unsupported capability: {capability}',
                    details={'reason': 'unsupported_capability'})
            handler = getattr(self, f'_cap_{capability.replace(".", "_")}')
            status, body, extra = handler(payload or {}, user)
            envelope['status'] = status
            if body is not None:
                envelope['payload'] = body
            if extra:
                envelope.update(extra)
        except CapabilityError as exc:
            envelope['status'] = 'error'
            envelope['error'] = _err(exc.code, exc.message, exc.retryable, exc.details)
        except traversal.TraversalError as exc:
            envelope['status'] = 'error'
            envelope['error'] = _err(exc.code, exc.message)
        except cursors.CursorError as exc:
            envelope['status'] = 'error'
            envelope['error'] = _err(exc.code, str(exc))
        except Exception as exc:  # noqa: BLE001
            logger.exception('capability %s failed', capability)
            envelope['status'] = 'error'
            # Unexpected failures may be transient — mark retryable so
            # clients may retry once; deterministic errors above stay
            # non-retryable (SIX-I01-B WP3).
            envelope['error'] = _err('internal', 'capability execution failed',
                                     retryable=True)
        return envelope

    @staticmethod
    def _reject_identity_fields(payload: Dict[str, Any]):
        bad = _FORBIDDEN_PAYLOAD_KEYS & set((payload or {}).keys())
        if bad:
            raise CapabilityError(
                'invalid_request',
                f'payload contains server-derived fields: {sorted(bad)}')

    # ------------------------------------------------------------------
    # documents.list
    # ------------------------------------------------------------------
    def _cap_documents_list(self, payload, user):
        filters = payload.get('filters') or {}
        pagination = payload.get('pagination') or {}
        limit = int(pagination.get('limit') or 25)
        limit = max(1, min(limit, 100))
        sort = payload.get('sort') or 'updated_desc'

        # Resume cursor for list pagination (canonical binding).
        start_offset = 0
        session_id = getattr(self, '_session_id', None)
        if pagination.get('cursor'):
            try:
                state = cursors.cursor_state(
                    pagination['cursor'], 'lst',
                    _cursor_expected_for(user, session_id))
                start_offset = int(state.get('offset', 0))
            except cursors.CursorError as exc:
                raise CapabilityError(exc.code, str(exc))

        scope_res = scope_mod.resolve_retrieval_scope(user, {'kind': 'auto'},
                                                      filters=self._list_filters(filters))
        docs = list(scope_res.documents)

        # Contract DocumentFilter fields that are not expressible as
        # queryset filters are applied here — never silently dropped.
        collection_ids = filters.get('collection_ids') or []
        if collection_ids:
            allowed_pks = set()
            for raw in collection_ids[:20]:
                slug = scope_mod._collection_slug(raw)
                allowed_pks |= scope_mod._collection_document_ids(
                    user, slug, None)
            docs = [d for d in docs if d.pk in allowed_pks]
        coverage_states = filters.get('coverage_states') or []
        if coverage_states:
            wanted = {str(s) for s in coverage_states}
            state_map = self._coverage_state_map(scope_res)
            docs = [d for d in docs
                    if state_map.get(d.pk, 'unknown') in wanted]

        if sort == 'title':
            docs.sort(key=lambda d: (d.title or '').lower())
        elif sort == 'updated_asc':
            docs.sort(key=lambda d: d.updated_at)
        else:
            docs.sort(key=lambda d: d.updated_at, reverse=True)

        page = docs[start_offset:start_offset + limit]
        refs = []
        for doc in page:
            version = scope_res.version_pins.get(doc.pk)
            v = None
            if version:
                from documents.models import DocumentVersion
                v = DocumentVersion.objects.filter(pk=version).first()
            iv = scope_res.index_versions.get(version, 0) if version else 0
            refs.append(ser.document_reference(
                doc, v, iv,
                coverage_state=ser.coverage_state_for(doc, v, iv)))
        body = {'documents': refs}
        next_offset = start_offset + len(page)
        if next_offset < len(docs):
            body['next_cursor'] = cursors.mint_cursor(
                'lst', {'offset': next_offset},
                _cursor_binding_for(user, session_id))
        return 'ok', body, {}

    # ------------------------------------------------------------------
    # documents.discover
    # ------------------------------------------------------------------
    def _cap_documents_discover(self, payload, user):
        intent = str(payload.get('intent') or '').strip()
        if not intent:
            raise CapabilityError('invalid_request', 'intent is required')
        limit = int(payload.get('limit') or 10)
        limit = max(1, min(limit, 50))
        filters = payload.get('filters') or {}
        hint = payload.get('scope_hint')
        scope_kind = {'unit': 'academic_unit', 'collection': 'document_collection',
                      'enrolled': 'auto', 'all_authorized': 'authorized_corpus'}.get(hint, 'auto')
        scope = {'kind': scope_kind}
        if hint == 'unit' and (filters.get('unit_ids')):
            scope['unit_ids'] = filters['unit_ids']
        scope_res = scope_mod.resolve_retrieval_scope(user, scope, filters=filters)

        # Signal aggregation for discovery.
        sem_map, lex_map = self._retrieval._discovery_signals(
            scope_mod.authorized_chunk_queryset(scope_res), intent,
            user=user)
        from ..hybrid import discovery as disc
        cands = disc.discover_documents(scope_res, intent, limit=limit,
                                        chunk_scores=sem_map,
                                        lexical_doc_hits=lex_map, user=user)
        candidates = []
        for c in cands:
            version = None
            if c.document.pk in scope_res.version_pins:
                from documents.models import DocumentVersion
                version = DocumentVersion.objects.filter(
                    pk=scope_res.version_pins[c.document.pk]).first()
            iv = scope_res.index_versions.get(scope_res.version_pins.get(c.document.pk), 0)
            candidates.append({
                'document': ser.document_reference(c.document, version, iv),
                'score': c.score,
                'signals': {k: round(float(v), 4) for k, v in c.signals.items()},
                'matched_units': [cid.unit_id(u) if ':' not in str(u) else str(u)
                                  for u in c.matched_units],
                'edition': c.edition or None,
            })
            candidates[-1] = {k: v for k, v in candidates[-1].items() if v is not None}
        return 'ok', {'candidates': candidates,
                      'scope_used': hint or 'all_authorized'}, {}

    # ------------------------------------------------------------------
    # documents.resolve
    # ------------------------------------------------------------------
    def _cap_documents_resolve(self, payload, user):
        target = payload.get('target') or {}
        by = target.get('by')
        version_pin = (payload.get('version') or {'pin': 'latest'})

        doc = None
        candidates = []
        if by == 'share_ref':
            share = str(target.get('share_ref') or '')
            try:
                uuid.UUID(share)
                from documents.models import Document
                doc = Document.objects.filter(share_id=share).first()
            except (ValueError, AttributeError):
                doc = None
        elif by == 'document_id':
            doc = self._doc_from_contract_id(target.get('document_id'))
        elif by == 'title':
            title = str(target.get('title') or '').strip()
            if not title:
                raise CapabilityError('invalid_request', 'title is required')
            scope_res = scope_mod.resolve_retrieval_scope(user, {'kind': 'auto'})
            matches = [d for d in scope_res.documents
                       if title.lower() in (d.title or '').lower()]
            # exact then prefix then substring ordering
            matches.sort(key=lambda d: (0 if (d.title or '').lower() == title.lower()
                                        else 1 if (d.title or '').lower().startswith(title.lower())
                                        else 2, d.title or ''))
            if len(matches) == 1:
                doc = matches[0]
            elif len(matches) > 1:
                candidates = matches[:20]
        elif by == 'locator':
            doc = self._doc_from_contract_id(target.get('document_id')) \
                or self._doc_from_share(target.get('share_ref'))
        else:
            raise CapabilityError('invalid_request', f'unknown resolve target: {by}')

        if doc is None and not candidates:
            raise CapabilityError('not_found', 'document not found or not accessible')

        # Authorization re-check at disclosure boundary.
        if doc is not None and not self._is_authorized(user, doc):
            raise CapabilityError('not_found', 'document not found or not accessible')

        if candidates:
            # Ambiguous: return candidates, never silently pick an edition.
            refs = [ser.document_reference(d, self._latest_version(d), 0)
                    for d in candidates[:10]]
            return 'ok', {'document': refs[0], 'candidates': refs[1:]}, \
                {'partial': {'partial': True,
                             'gaps': [{'kind': 'unresolved_evidence_requirement',
                                       'ref': 'resolve',
                                       'detail': 'ambiguous title; candidates returned'}]}}

        version = self._resolve_version(doc, version_pin)
        iv = self._live_index_version(version)
        return 'ok', {'document': ser.document_reference(doc, version, iv)}, {}

    # ------------------------------------------------------------------
    # documents.retrieve
    # ------------------------------------------------------------------
    def _cap_documents_retrieve(self, payload, user):
        query = str(payload.get('query') or '').strip()
        if not query:
            raise CapabilityError('invalid_request', 'query is required')
        mode = payload.get('mode') or 'hybrid'
        if mode in ('none', 'traversal'):
            raise CapabilityError('invalid_request',
                                  f'mode {mode} not valid for documents.retrieve')
        # SIX-I01-B WP1: report the mode actually executed. 'iterative' is a
        # contract-valid mode but this provider does not implement bounded
        # iterative retrieval — fail honestly instead of silently running
        # hybrid and misreporting the mode. Same for continuation fields
        # that only have meaning under iterative/paginated retrieval.
        if mode == 'iterative' or payload.get('iteration'):
            raise CapabilityError(
                'invalid_request',
                'iterative retrieval is not implemented by this provider; '
                'use mode "hybrid" or documents.traverse for bounded windows')
        if payload.get('page_cursor'):
            raise CapabilityError(
                'invalid_request',
                'page_cursor pagination is not supported for documents.retrieve; '
                'use documents.list or documents.traverse cursors')
        if mode not in ('lexical', 'semantic', 'hybrid', 'direct'):
            raise CapabilityError('invalid_request',
                                  f'unknown retrieval mode: {mode}')
        limit = int(payload.get('limit') or 10)
        limit = max(1, min(limit, 50))
        filters = self._contract_filters(payload.get('filters'))
        scope, version_pins = self._contract_scope(payload.get('scope'), user)
        expand = bool((payload.get('filters') or {}).get('expand'))

        t0 = time.perf_counter()
        result = self._retrieval.retrieve(
            query, user, mode=mode,
            limit=limit, scope=scope, filters=filters,
            version_pins=version_pins, expand=expand,
            deadline_ms=_budget_deadline_ms(payload.get('budget')))

        # Serialize evidence.
        evidence = []
        gaps = [ser.result_gap(g.get('kind', 'unknown'), g.get('ref', ''),
                               g.get('detail', '')) for g in result.gaps]
        for r in result.results:
            items = ser.retrieval_result_to_evidence_items(r)
            if items:
                # attach leg ranking signals
                meta = getattr(r, 'metadata', {}) or {}
                for item in items:
                    if meta.get('rrf_score') is not None:
                        item['ranking_signals'] = {
                            'rrf_score': float(meta['rrf_score']),
                            **{f'{k}_rank': float(v) for k, v in (meta.get('leg_ranks') or {}).items() if v},
                        }
                    evidence.append(item)
            else:
                gaps.append(ser.result_gap('uncertain_region',
                                           str(getattr(r, 'object_id', '')),
                                           'content not representable as contract evidence'))

        # Sufficiency → contract shape (unresolved refs must be strings
        # when present — null is not schema-valid).
        suff = result.sufficiency
        sufficiency_payload = {
            'state': suff.state if suff else 'unknown',
            'top_score': round(suff.top_score, 4) if suff else 0.0,
            'unique_documents': suff.unique_documents if suff else 0,
            'evidence_count': suff.evidence_count if suff else 0,
            'reasons': (suff.reasons if suff else [])[:50],
            'unresolved': [
                {k: v for k, v in {
                    'kind': u.get('kind', 'needs_wider_scope'),
                    'detail': str(u.get('detail', ''))[:500] or 'unspecified',
                    'ref': (str(u['ref'])[:256] if u.get('ref') else None),
                }.items() if v is not None}
                for u in (suff.unresolved if suff else [])[:50]
            ],
        }

        status = 'ok'
        if sufficiency_payload['state'] == 'insufficient' and not evidence:
            status = 'partial'
        elif result.gaps or sufficiency_payload['state'] != 'sufficient':
            status = 'partial'

        body = {
            'contract_version': CONTRACT_VERSION,
            # SIX-I01-B WP1: `mode` reports the mode actually executed —
            # previously 'direct' was mislabeled 'hybrid' and 'iterative'
            # was silently downgraded to hybrid.
            'mode': mode,
            'scope_used': self._scope_used_contract(scope if not isinstance(scope, tuple) else scope[0]),
            'evidence': evidence[:200],
            'coverage': result.coverage[:100],
            'sufficiency': sufficiency_payload,
            'budget': _budget_report(payload.get('budget'), result),
            'partial': status == 'partial',
            'gaps': gaps[:500],
            'widening_path': result.widening_path[:20],
            'retrieved_at': timezone.now().isoformat(),
        }
        extra = {}
        if status == 'partial':
            extra['partial'] = {'partial': True, 'gaps': gaps[:500]}
        if result.degraded:
            body['degraded_legs'] = result.degraded
        return status, body, extra

    # ------------------------------------------------------------------
    # documents.coverage
    # ------------------------------------------------------------------
    def _cap_documents_coverage(self, payload, user):
        pin = payload.get('document') or {}
        doc, version = self._resolve_pin(pin, user, require_auth=True)
        iv = self._pin_index_version(pin, version)
        from documents.intelligence.models import DocumentCoverageManifest
        manifests = list(DocumentCoverageManifest.objects
                         .filter(document_version=version)
                         .order_by('-index_version'))
        chosen = None
        for m in manifests:
            if m.index_version == iv:
                chosen = m
                break
        if chosen is None and manifests:
            chosen = manifests[0]
        if chosen is not None:
            coverage = ser.manifest_to_coverage_report(chosen, doc)
        else:
            # No manifest → honest 'unknown' coverage report, never a
            # fabricated 'complete'. SIX-I01-B WP6: chunk counters are
            # still REAL measured counts for the pinned generation —
            # 'unknown' describes manifest absence, not zero content.
            base_qs = (DocumentChunk.objects
                       .filter(document_version=version, index_version=iv,
                               is_active=True)
                       .exclude(content=''))
            persisted = base_qs.count()
            embedded = base_qs.filter(
                embedding_status='completed',
                embedding__isnull=False).count()
            coverage = {
                'contract_version': CONTRACT_VERSION,
                'document_id': cid.doc_id(doc),
                'document_version_id': cid.docver_id(doc, version),
                'index_version_id': cid.idxver_id(version.pk, iv),
                'state': 'unknown',
                'pages': [],
                'extracted_elements': 0,
                'expected_chunks': 0,
                'persisted_chunks': persisted,
                'chunking_complete': False,
                # Every active chunk carries a generated search_vector —
                # lexical indexing is a storage-level fact, not a manifest
                # claim, so it is reported from the real row count.
                'lexically_indexed_chunks': persisted,
                'embedded_chunks': embedded,
                'indexing_complete': False,
                'extraction_complete': False,
            }
        return 'ok', {'coverage': coverage}, {}

    # ------------------------------------------------------------------
    # documents.structure
    # ------------------------------------------------------------------
    def _cap_documents_structure(self, payload, user):
        pin = payload.get('document') or {}
        doc, version = self._resolve_pin(pin, user, require_auth=True)
        iv = self._pin_index_version(pin, version)
        subtree = payload.get('section_path')
        # section_path arrives as a display string; segments may be joined
        # by '/' or '|' (same convention as traversal scope). Chunk
        # metadata stores normalized segment arrays, so filter per segment.
        subtree_segs = ([s for s in str(subtree).replace('/', '|').split('|')
                         if s] if subtree else [])

        chunks = (DocumentChunk.objects
                  .filter(document_version=version, index_version=iv,
                          is_active=True)
                  .exclude(content='')
                  .order_by('chunk_index'))
        for seg in subtree_segs:
            chunks = chunks.filter(metadata__section_path__contains=[seg])

        # Build section tree from section_path metadata. The canonical
        # contract requires every node path to be non-empty; the tree is
        # rooted at '/' (or the requested subtree path), matching the
        # sp-ri04-c bridge doc.
        root_path = '|'.join(subtree_segs)[:500] if subtree_segs else '/'
        root = {'section_id': cid.section_id(doc, ''),
                'path': root_path,
                'heading': (str(subtree_segs[-1])[:500] if subtree_segs
                            else (doc.title or 'Document')),
                'depth': 0, 'children': []}
        nodes = {(): root}
        for c in chunks[:2000]:
            path = tuple((c.metadata or {}).get('section_path') or [])
            if subtree_segs:
                if path[:len(subtree_segs)] != tuple(subtree_segs):
                    continue
                path = path[len(subtree_segs):]
            node = nodes.get(path)
            if node is None:
                # create ancestors
                parent_path = path[:-1] if path else ()
                parent = nodes.get(parent_path, root)
                heading = path[-1] if path else (c.section_heading or 'Section')
                node = {
                    'section_id': cid.section_id(doc, '|'.join(path)),
                    'path': '|'.join(path)[:500],
                    'heading': str(heading)[:500],
                    'depth': len(path),
                    'page_start': c.page_number,
                    'page_end': c.page_end or c.page_number,
                    'children': [],
                }
                parent.setdefault('children', []).append(node)
                nodes[path] = node
            elif c.page_number and not node.get('page_start'):
                node['page_start'] = c.page_number
                node['page_end'] = c.page_end or c.page_number
        # strip empty children lists
        def _clean(n):
            if not n.get('children'):
                n.pop('children', None)
            for ch in n.get('children', []) or []:
                _clean(ch)
        _clean(root)
        return 'ok', {'document': ser.document_reference(doc, version, iv),
                      'root': root,
                      'index_version_id': cid.idxver_id(version.pk, iv)}, {}

    # ------------------------------------------------------------------
    # documents.traverse
    # ------------------------------------------------------------------
    def _cap_documents_traverse(self, payload, user):
        # Canonical TraversalRequest (contract 2.0): pinned ids at top
        # level. The legacy ``document`` pin shape is still accepted for
        # in-flight consumers but canonical ids take precedence.
        pin = payload.get('document') or {}
        doc_id_str = payload.get('document_id') or pin.get('document_id')
        docver_id_str = (payload.get('document_version_id')
                         or pin.get('document_version_id'))
        idxver_id_str = (payload.get('index_version_id')
                         or pin.get('index_version_id'))
        doc, version = self._resolve_ids_pin(
            doc_id_str, docver_id_str, user, require_auth=True)
        scope = payload.get('scope') or {'type': 'document'}
        cursor_token = payload.get('cursor')
        window = int(payload.get('window') or 8)
        max_tokens = payload.get('max_window_tokens')
        max_bytes = payload.get('max_window_bytes')

        # Contract pins index_version explicitly.
        iv_scope, iv_val = cid.idxver_parse(idxver_id_str or '')
        index_version = iv_val if iv_val is not None else self._live_index_version(version)

        auth_ids = self._authorized_doc_ids(user)
        contract_ids = {
            'document_id': doc_id_str or cid.doc_id(doc),
            'document_version_id': docver_id_str or cid.docver_id(doc, version),
            'index_version_id': idxver_id_str or cid.idxver_id(version.pk, index_version),
        }
        try:
            res = traversal.traverse(
                user, doc.pk, version.pk, index_version,
                scope=scope, cursor_token=cursor_token, window=window,
                max_window_tokens=max_tokens, max_window_bytes=max_bytes,
                authorized_doc_ids=auth_ids,
                session_id=getattr(self, '_session_id', None),
                contract_ids=contract_ids)
        except traversal.TraversalError:
            raise

        status = 'ok'
        if res.partial or res.gaps:
            status = 'partial'
        body = {
            'contract_version': CONTRACT_VERSION,
            'sections': res.sections[:50],
            'cursor': res.cursor_state,
            'coverage': res.coverage,
            'done': res.done,
            'gaps': [ser.result_gap(g.get('kind', 'uncertain_region'),
                                    g.get('ref', ''), g.get('detail', ''))
                     for g in res.gaps][:500],
        }
        if res.next_cursor:
            body['next_cursor'] = res.next_cursor
        if res.completed_at:
            body['completed_at'] = res.completed_at
        if res.partial:
            body['partial'] = {'partial': True, 'gaps': body['gaps']}
        extra = {}
        if status == 'partial':
            extra['partial'] = {'partial': True, 'gaps': body['gaps']}
        return status, body, extra

    # ------------------------------------------------------------------
    # documents.expand
    # ------------------------------------------------------------------
    def _cap_documents_expand(self, payload, user):
        evidence_ids = payload.get('evidence_ids') or []
        if not evidence_ids:
            raise CapabilityError('invalid_request', 'evidence_ids required')
        direction = payload.get('direction') or 'neighbors'
        window = int(payload.get('window') or 2)
        window = max(1, min(window, 10))

        # Resolve evidence ids → chunks (authorized only). Anchors that do
        # not resolve are reported in unresolved_refs — never silently
        # substituted with unrelated content.
        chunks, resolved_ids, unresolved_ids = self._chunks_from_evidence_ids(
            evidence_ids, user)
        if not chunks:
            raise CapabilityError('not_found',
                                  'no accessible evidence matched the ids')
        auth_ids = self._authorized_doc_ids(user)
        from ..hybrid import expansion
        exp = expansion.expand_around(
            chunks, direction=direction, window=window,
            max_items=50, max_tokens=8000, authorized_ids=auth_ids)

        # Contract 2.0 response: sections of EvidenceItems + anchor report.
        sections = self._expanded_to_sections(exp.items)
        body = {
            'sections': sections[:50],
            'resolved_anchors': len(resolved_ids),
            'unresolved_refs': unresolved_ids[:50],
        }
        gaps = [ser.result_gap(g.get('kind', 'uncertain_region'),
                               g.get('ref', ''), g.get('detail', ''))
                for g in exp.gaps][:100]
        status = 'partial' if gaps else 'ok'
        extra = {}
        if status == 'partial':
            extra['partial'] = {'partial': True, 'gaps': gaps}
        return status, body, extra

    def _expanded_to_sections(self, chunks) -> List[Dict[str, Any]]:
        """Group expanded chunks into contract EvidenceSection objects."""
        groups: Dict[tuple, Dict[str, Any]] = {}
        order: List[tuple] = []
        for c in chunks:
            item = ser.chunk_to_evidence_item(c)
            if item is None:
                continue
            doc = c.document
            meta = c.metadata or {}
            spath = '|'.join(meta.get('section_path') or []) or \
                f"chunk-{c.chunk_index}"
            key = (str(doc.share_id), spath)
            if key not in groups:
                groups[key] = {
                    'section_id': cid.section_id(doc, spath),
                    'section_path': spath[:500],
                    'heading': str(c.section_heading or doc.title or 'Section')[:500],
                    'page_start': c.page_number,
                    'page_end': c.page_end or c.page_number,
                    'items': [],
                }
                order.append(key)
            groups[key]['items'].append(item)
        sections = [groups[k] for k in order]
        for s in sections:
            s['items'] = s['items'][:200]
            if not s.get('page_start'):
                s.pop('page_start', None)
                s.pop('page_end', None)
        return sections[:50]

    # ------------------------------------------------------------------
    # documents.inspect — consent/egress gated; explicit unsupported errors
    # ------------------------------------------------------------------
    def _cap_documents_inspect(self, payload, user):
        mode = payload.get('inspect')
        if mode == 'render':
            # Safe local render: metadata-only descriptor (no pixels/egress).
            # Contract InspectResult kind 'render' — no artifact is emitted
            # because no rasterizer is wired; media_type describes the
            # descriptor payload, not an image.
            pin = payload.get('document') or {}
            doc, version = self._resolve_pin(pin, user, require_auth=True)
            page = int(payload.get('page') or 1)
            return 'ok', {
                'document': ser.document_reference(doc, version,
                                                   self._live_index_version(version)),
                'page': page,
                'index_version_id': cid.idxver_id(version.pk,
                                                  self._live_index_version(version)),
                'result': {
                    'kind': 'render',
                    'media_type': 'application/json',
                },
            }, {}
        # VLM/OCR-region/layout egress is consent-gated and not enabled in
        # this build. The canonical error taxonomy has no dedicated
        # "unsupported inspection" code, so this stays `invalid_request`
        # with a machine-readable reason in details (SIX-I01-B WP1).
        raise CapabilityError(
            'invalid_request',
            f'inspect mode "{mode}" is not supported by this provider '
            '(consent-gated egress disabled)',
            details={'reason': 'unsupported_inspection'})

    # ------------------------------------------------------------------
    # citations.resolve
    # ------------------------------------------------------------------
    def _cap_citations_resolve(self, payload, user):
        cit_id = str(payload.get('citation_id') or '')
        if not cit_id.startswith('cit:'):
            raise CapabilityError('invalid_request', 'malformed citation_id')
        body = cit_id[4:]
        share, _, h = body.rpartition(':')
        # SIX-I01-B WP2: validate BOTH components before any lookup.
        #  - share must be a UUID (Document.share_id) — an arbitrary string
        #    previously reached the ORM and surfaced as an internal error.
        #  - h must be a lowercase hex content-hash prefix — the minted
        #    format is sha256[:16]. Anything else (including '%', '_'
        #    LIKE wildcards or Spark-local ids like 'cit:spark-1') is
        #    malformed, never resolved.
        try:
            uuid.UUID(share)
        except (ValueError, AttributeError, TypeError):
            raise CapabilityError('invalid_request', 'malformed citation_id')
        h = h.lower()
        if not h or not _ANCHOR_HASH_RE.match(h):
            raise CapabilityError('invalid_request', 'malformed citation_id')
        from documents.models import Document
        doc = Document.objects.filter(share_id=share).first()
        # Sanitized: inaccessible and nonexistent both → unavailable.
        if doc is None or not self._is_authorized(user, doc):
            return 'ok', {'status': 'unavailable'}, {}
        # Revalidate access AND pin consistency on every resolve: the
        # citation is bound to the document's currently-live index
        # generation — a superseded generation reports stale_version with
        # the pinned ids rather than serving stale evidence.
        chunk = (DocumentChunk.objects
                 .filter(document=doc, content_hash__startswith=h)
                 .order_by('-document_version__version_number',
                           '-index_version', 'chunk_index').first())
        if chunk is None:
            return 'ok', {'status': 'unavailable'}, {}
        # Stale-version check: pinned index no longer live?
        live_iv = self._live_index_version(chunk.document_version)
        if getattr(chunk, 'index_version', 0) != live_iv:
            return 'ok', {
                'status': 'stale_version',
                'pinned': {
                    'document_version_id': cid.docver_id(doc, chunk.document_version),
                    'index_version_id': cid.idxver_id(chunk.document_version_id,
                                                       getattr(chunk, 'index_version', 0)),
                },
            }, {}
        item = ser.chunk_to_evidence_item(chunk, doc)
        citation = {
            'citation_id': cit_id,
            'label': f"[{doc.title}, v{chunk.document_version.version_number}, p. {chunk.page_number or chunk.chunk_index + 1}]",
            'evidence_id': cid.evidence_id(doc, chunk),
            'document_id': cid.doc_id(doc),
            'resolvable': True,
        }
        return 'ok', {'status': 'resolved', 'citation': citation,
                      'evidence': item}, {}

    # ------------------------------------------------------------------
    # Shared helpers
    # ------------------------------------------------------------------
    def _doc_from_contract_id(self, doc_id_str):
        share = cid.share_id_from_doc_id(doc_id_str)
        if not share:
            return None
        from documents.models import Document
        return Document.objects.filter(share_id=share).first()

    def _doc_from_share(self, share_ref):
        if not share_ref:
            return None
        try:
            uuid.UUID(str(share_ref))
        except (ValueError, AttributeError):
            return None
        from documents.models import Document
        return Document.objects.filter(share_id=str(share_ref)).first()

    def _is_authorized(self, user, doc) -> bool:
        from documents.access_policy import DocumentAccessPolicy
        return DocumentAccessPolicy.can_read(user, doc)

    def _authorized_doc_ids(self, user) -> set:
        from documents.access_policy import DocumentAccessPolicy
        return set(DocumentAccessPolicy.authorized_documents(user)
                   .values_list('pk', flat=True))

    def _latest_version(self, doc):
        return doc.versions.filter(is_latest=True).first() \
            or doc.versions.order_by('-version_number').first()

    def _resolve_version(self, doc, version_pin):
        if isinstance(version_pin, dict) and version_pin.get('pin') == 'version':
            dvid = version_pin.get('document_version_id')
            share, vnum = cid.docver_pk_from_id(dvid)
            if share and str(doc.share_id) == share and vnum is not None:
                v = doc.versions.filter(version_number=vnum).first()
                if v is not None:
                    return v
        return self._latest_version(doc)

    def _live_index_version(self, version) -> int:
        from pwanimate.services.coverage import live_index_version
        return live_index_version(version) if version else 0

    def _pin_index_version(self, pin: Dict[str, Any], version) -> int:
        iv = pin.get('index_version_id')
        if iv:
            _, val = cid.idxver_parse(iv)
            if val is not None:
                return val
        return self._live_index_version(version)

    def _resolve_ids_pin(self, doc_id_str, docver_id_str, user,
                         require_auth=True):
        """Resolve contract id strings → (doc, version); authz-checked."""
        doc = self._doc_from_contract_id(doc_id_str)
        if doc is None or (require_auth and not self._is_authorized(user, doc)):
            raise CapabilityError('not_found',
                                  'document not found or not accessible')
        version = (self._resolve_version(
            doc, {'pin': 'version',
                  'document_version_id': docver_id_str})
            if docver_id_str else self._latest_version(doc))
        if version is None:
            raise CapabilityError('version_unavailable',
                                  'document has no indexable version')
        return doc, version

    def _resolve_pin(self, pin: Dict[str, Any], user, require_auth=True):
        """Resolve a DocumentVersionPin → (doc, version); authz-checked."""
        doc = self._doc_from_contract_id(pin.get('document_id')) \
            or self._doc_from_share(pin.get('share_ref'))
        if doc is None or (require_auth and not self._is_authorized(user, doc)):
            raise CapabilityError('not_found',
                                  'document not found or not accessible')
        version = self._resolve_version(doc, {'pin': 'version',
                                              'document_version_id': pin.get('document_version_id')}) \
            if pin.get('document_version_id') else self._latest_version(doc)
        if version is None:
            raise CapabilityError('version_unavailable',
                                  'document has no indexable version')
        return doc, version

    def _contract_scope(self, scope: Optional[Dict[str, Any]], user):
        """Translate contract RetrievalScope → internal scope dict."""
        scope = scope or {'kind': 'auto'}
        kind = scope.get('kind', 'auto')
        if kind == 'explicit_documents':
            docs = scope.get('documents') or []
            # resolve pins to internal version_pins
            version_pins = {}
            for pin in docs[:25]:
                doc = self._doc_from_contract_id(pin.get('document_id'))
                if doc is None or not self._is_authorized(user, doc):
                    continue
                version = self._resolve_version(
                    doc, {'pin': 'version',
                          'document_version_id': pin.get('document_version_id')})
                if version is not None:
                    version_pins[doc.pk] = version.pk
            return {'kind': 'authorized_corpus'}, version_pins
        if kind == 'academic_unit':
            return {'kind': 'academic_unit',
                    'unit_ids': scope.get('unit_ids') or []}, None
        if kind == 'document_collection':
            return {'kind': 'document_collection',
                    'collection_id': scope.get('collection_id'),
                    'document_ids': scope.get('document_ids')}, None
        if kind == 'authorized_corpus':
            return {'kind': 'authorized_corpus',
                    'exclude_document_ids': scope.get('exclude_document_ids')}, None
        return {'kind': 'auto', 'unit_ids': scope.get('unit_ids')}, None

    def _contract_filters(self, filters: Optional[Dict[str, Any]]):
        f = filters or {}
        out = {}
        if f.get('document_ids'):
            out['document_ids'] = f['document_ids']
        if f.get('unit_ids'):
            out['unit_ids'] = f['unit_ids']
        if f.get('kinds'):
            out['kinds'] = f['kinds']
        if f.get('page_from') or f.get('page_to'):
            out['page_from'] = f.get('page_from')
            out['page_to'] = f.get('page_to')
        if f.get('published_after') or f.get('published_before'):
            out['published_after'] = f.get('published_after')
            out['published_before'] = f.get('published_before')
        return out

    def _scope_used_contract(self, scope) -> Dict[str, Any]:
        return {'kind': (scope or {}).get('kind', 'auto')}

    def _list_filters(self, filters: Dict[str, Any]) -> Dict[str, Any]:
        """Map contract DocumentFilter fields onto the keys that
        ``scope._apply_document_filters`` actually consumes. Previously this
        emitted ``academic_units`` which the filter layer never read —
        ``unit_ids`` filters were silently ignored (SIX-I01-B WP1)."""
        out = {}
        for key in ('title_contains', 'kinds', 'unit_ids',
                    'published_after', 'published_before'):
            if filters.get(key):
                out[key] = filters[key]
        return out

    def _coverage_state_map(self, scope_res) -> Dict[int, str]:
        """Batched contract ManifestState per scoped document.

        Mirrors ``serializers.coverage_state_for`` semantics — manifest
        matching the pinned index version wins, else the version's latest
        manifest, else ``unknown`` — in two queries total.
        """
        states: Dict[int, str] = {}
        version_ids = [v for v in scope_res.version_pins.values() if v]
        if not version_ids:
            return states
        from documents.intelligence.models import DocumentCoverageManifest
        by_version: Dict[int, list] = {}
        for m in (DocumentCoverageManifest.objects
                  .filter(document_version_id__in=version_ids)
                  .order_by('document_version_id', '-index_version')
                  .values('document_version_id', 'index_version', 'state')):
            by_version.setdefault(m['document_version_id'], []).append(m)
        for doc_pk, vid in scope_res.version_pins.items():
            if not vid:
                states[doc_pk] = 'unknown'
                continue
            wanted_iv = scope_res.index_versions.get(vid, 0)
            manifests = by_version.get(vid, [])
            chosen = next((m for m in manifests
                           if m['index_version'] == wanted_iv), None)
            if chosen is None and manifests:
                chosen = manifests[0]
            states[doc_pk] = (ser._manifest_state(chosen['state'])
                              if chosen else 'unknown')
        return states

    def _chunks_from_evidence_ids(self, evidence_ids: List[str], user):
        """Map ev:/cit: ids → (authorized chunks, resolved ids, unresolved ids).

        An anchor whose content hash does not match any chunk is reported
        unresolved — it is NEVER substituted with an unrelated chunk.
        """
        from documents.models import Document
        out = []
        resolved, unresolved = [], []
        auth_ids = self._authorized_doc_ids(user)
        for eid in evidence_ids[:50]:
            eid = str(eid)
            matched = False
            for prefix in ('ev:', 'cit:'):
                if eid.startswith(prefix):
                    body = eid[len(prefix):]
                    share, _, h = body.rpartition(':')
                    # SIX-I01-B WP2: malformed anchors (non-UUID share,
                    # non-hex hash incl. LIKE wildcards) resolve to
                    # ``unresolved`` — never an ORM error, never a match.
                    try:
                        uuid.UUID(share)
                        h_ok = bool(h) and bool(_ANCHOR_HASH_RE.match(h.lower()))
                    except (ValueError, AttributeError, TypeError):
                        h_ok = False
                    if not h_ok:
                        break
                    doc = Document.objects.filter(share_id=share).first()
                    if doc is None or doc.pk not in auth_ids:
                        break
                    chunk = (DocumentChunk.objects
                             .filter(document=doc)
                             .filter(content_hash__startswith=h.lower())
                             .order_by('-document_version__version_number',
                                       'index_version', 'chunk_index')
                             .first())
                    if chunk is not None:
                        out.append(chunk)
                        resolved.append(eid)
                        matched = True
                    break
            if not matched:
                unresolved.append(eid)
        return out, resolved, unresolved


def _req_id() -> str:
    import uuid as _u
    return f"req:{_u.uuid4()}"


def _negotiated_version(offered: Optional[str]) -> Optional[str]:
    """Mirror of the TS ``negotiatedContractVersion``: absent → latest;
    supported → itself; anything else → None (caller fails closed)."""
    if offered is None or offered == '':
        return CONTRACT_VERSION
    return offered if offered in SUPPORTED_CONTRACT_VERSIONS else None


def _namespaced_id(value: Optional[str], prefix: str) -> Optional[str]:
    """Normalize a transport id to the contract ``<prefix>:<value>`` form."""
    if not value:
        return None
    value = str(value).strip()
    if not value:
        return None
    if value.startswith(f'{prefix}:'):
        return value[:256]
    # Wrap rather than reject: the caller's correlation intent is preserved
    # inside the contract namespace.
    return f'{prefix}:{value}'[:256]


def _budget_deadline_ms(requested: Optional[Dict[str, Any]]) -> int:
    """Clamp the caller's ``budget.deadline_ms`` to the contract bounds and
    pass it to the retrieval pipeline for server-side enforcement."""
    req = requested or {}
    try:
        return max(1, min(int(req.get('deadline_ms') or 10_000), 120_000))
    except (TypeError, ValueError):
        return 10_000


def _budget_report(requested: Optional[Dict[str, Any]],
                   result) -> Dict[str, Any]:
    """RetrievalBudgetReport — echoes the caller budget honestly."""
    req = requested or {}
    internal = getattr(result, 'budget', {}) or {}
    return {
        'max_calls': max(1, min(int(req.get('max_calls') or 4), 20)),
        'calls_used': 1,
        'max_iterations': max(1, min(int(req.get('max_iterations') or 1), 6)),
        'iterations_used': 1,
        'deadline_ms': _budget_deadline_ms(requested),
        'elapsed_ms': int(getattr(result, 'elapsed_ms', 0) or 0),
        'embedding_calls': int(internal.get('embedding_calls', 0) or 0),
        'cache_hits': int(internal.get('cache_hits', 0) or 0),
    }


def _cursor_binding_for(user, session_id: Optional[str]) -> Dict[str, Any]:
    """Canonical cursor binding context (application + session + principal)."""
    from ..hybrid import traversal as _tr
    return _tr._cursor_binding(user, session_id)


def _cursor_expected_for(user, session_id: Optional[str],
                         document_id=None, document_version_id=None,
                         index_version_id=None) -> Dict[str, Any]:
    from ..hybrid import traversal as _tr
    return _tr._cursor_expected(user, session_id, document_id,
                                document_version_id, index_version_id)


def models_q_page_end(page: int):
    """Q helper: chunk's page range contains ``page`` (page_end null → page_number)."""
    from django.db.models import Q
    return (Q(page_end__isnull=True, page_number=page) |
            Q(page_end__gte=page, page_number__lte=page))
