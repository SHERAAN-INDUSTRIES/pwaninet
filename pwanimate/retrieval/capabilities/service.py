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
                ) -> Dict[str, Any]:
        """
        Execute one capability. Returns a CapabilityResponseEnvelope-shaped
        dict (status ok|partial|error + payload/error).
        """
        envelope = {
            'contract_version': CONTRACT_VERSION,
            'capability': capability,
            'request_id': request_id or _req_id(),
            'status': 'ok',
        }
        if correlation_id:
            envelope['correlation_id'] = correlation_id
        envelope['provenance'] = {
            'provider_id': cid.provider_id(),
            'capability': capability,
            'pipeline_revision': PROVIDER_PIPELINE,
            'generated_at': timezone.now().isoformat(),
        }
        try:
            self._reject_identity_fields(payload)
            if capability not in SUPPORTED_CAPABILITIES:
                raise CapabilityError('invalid_request',
                                      f'unsupported capability: {capability}')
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
            envelope['error'] = _err('invalid_cursor', str(exc))
        except Exception as exc:  # noqa: BLE001
            logger.exception('capability %s failed', capability)
            envelope['status'] = 'error'
            envelope['error'] = _err('internal', 'capability execution failed')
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

        # Resume cursor for list pagination.
        start_offset = 0
        if pagination.get('cursor'):
            try:
                state = cursors.cursor_state(pagination['cursor'], 'lst',
                                             _list_binding(user))
                start_offset = int(state.get('offset', 0))
            except cursors.CursorError as exc:
                raise CapabilityError('invalid_cursor', str(exc))

        scope_res = scope_mod.resolve_retrieval_scope(user, {'kind': 'auto'},
                                                      filters=self._list_filters(filters))
        docs = list(scope_res.documents)
        if sort == 'title':
            docs.sort(key=lambda d: (d.title or '').lower())
        elif sort == 'updated_asc':
            docs.sort(key=lambda d: d.updated_at)
        else:
            docs.sort(key=lambda d: d.updated_at, reverse=True)

        page = docs[start_offset:start_offset + limit]
        refs = []
        for doc in page:
            pin_pk = scope_res.version_pins.get(doc.pk)
            v = None
            if pin_pk:
                from documents.models import DocumentVersion
                v = DocumentVersion.objects.filter(pk=pin_pk).first()
            if v is None:
                v = (doc.versions.filter(is_latest=True).first()
                     or doc.versions.order_by('-version_number').first())
            if v is None:
                continue  # no pinnable version → not contract-referenceable
            iv = scope_res.index_versions.get(pin_pk or v.pk, 0)
            refs.append(ser.document_reference(
                doc, v, iv,
                coverage_state=self._coverage_state_for(v, iv)))
        body = {'documents': refs}
        next_offset = start_offset + len(page)
        if next_offset < len(docs):
            body['next_cursor'] = cursors.mint_cursor(
                'lst', {'offset': next_offset}, _list_binding(user))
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
            scope_mod.authorized_chunk_queryset(scope_res), intent)
        from ..hybrid import discovery as disc
        cands = disc.discover_documents(scope_res, intent, limit=limit,
                                        chunk_scores=sem_map,
                                        lexical_doc_hits=lex_map, user=user)
        candidates = []
        for c in cands:
            version = None
            pin_pk = scope_res.version_pins.get(c.document.pk)
            if pin_pk:
                from documents.models import DocumentVersion
                version = DocumentVersion.objects.filter(pk=pin_pk).first()
            if version is None:
                version = (c.document.versions.filter(is_latest=True).first()
                           or c.document.versions.order_by('-version_number').first())
            iv = scope_res.index_versions.get(pin_pk or (version.pk if version else 0), 0)
            candidates.append({
                'document': ser.document_reference(
                    c.document, version, iv,
                    coverage_state=self._coverage_state_for(version, iv)),
                'score': max(0.0, min(1.0, float(c.score or 0.0))),
                'signals': {k: round(float(v), 4) for k, v in c.signals.items()},
                'matched_units': [self._unit_ref(u) for u in c.matched_units],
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
            refs = []
            for d in candidates[:10]:
                v = self._latest_version(d)
                refs.append(ser.document_reference(
                    d, v, self._live_index_version(v),
                    coverage_state=self._coverage_state_for(
                        v, self._live_index_version(v))))
            return 'ok', {'document': refs[0], 'candidates': refs[1:]}, \
                {'partial': {'partial': True,
                             'gaps': [{'kind': 'unresolved_evidence_requirement',
                                       'ref': 'resolve',
                                       'detail': 'ambiguous title; candidates returned'}]}}

        version = self._resolve_version(doc, version_pin)
        iv = self._live_index_version(version)
        return 'ok', {'document': ser.document_reference(
            doc, version, iv,
            coverage_state=self._coverage_state_for(version, iv))}, {}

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
        limit = int(payload.get('limit') or 10)
        limit = max(1, min(limit, 50))
        filters = self._contract_filters(payload.get('filters'))
        scope, version_pins = self._contract_scope(payload.get('scope'), user)
        expand = bool((payload.get('filters') or {}).get('expand'))

        t0 = time.perf_counter()
        contract_scope = payload.get('scope') or {'kind': 'auto'}
        result = self._retrieval.retrieve(
            query, user, mode=mode if mode in ('lexical', 'semantic', 'hybrid', 'direct', 'iterative') else 'hybrid',
            limit=limit, scope=scope, filters=filters,
            version_pins=version_pins, expand=expand)

        # Serialize evidence.
        evidence = []
        result_gaps, gap_unresolved = ser.split_gaps(result.gaps)
        gaps = list(result_gaps)
        for r in result.results:
            item = ser.retrieval_result_to_evidence(r)
            if item is not None:
                # attach leg ranking signals
                meta = getattr(r, 'metadata', {}) or {}
                if meta.get('rrf_score') is not None:
                    item['ranking_signals'] = {
                        'rrf_score': float(meta['rrf_score']),
                        **{f'{k}_rank': float(v) for k, v in (meta.get('leg_ranks') or {}).items() if v},
                    }
                evidence.append(item)
            else:
                gaps.append({'kind': 'uncertain_region',
                             'ref': str(getattr(r, 'object_id', '')) or 'unknown',
                             'detail': 'content not representable as contract evidence'})

        # Sufficiency → contract shape. Unresolved requirements merge the
        # semantic shortfalls from sufficiency with partitioned delivery gaps.
        suff = result.sufficiency
        unresolved = list(suff.unresolved if suff else [])
        unresolved.extend(gap_unresolved)
        sufficiency_payload = {
            'state': suff.state if suff else 'unknown',
            'top_score': round(suff.top_score, 4) if suff else 0.0,
            'unique_documents': suff.unique_documents if suff else 0,
            'evidence_count': suff.evidence_count if suff else 0,
            'reasons': [str(r)[:300] for r in (suff.reasons if suff else [])][:50],
            'unresolved': self._contract_unresolved(unresolved),
        }

        status = 'ok'
        if sufficiency_payload['state'] == 'insufficient' and not evidence:
            status = 'partial'
        elif result.gaps or sufficiency_payload['state'] != 'sufficient':
            status = 'partial'

        body = {
            'contract_version': CONTRACT_VERSION,
            'mode': mode if mode in ('lexical', 'semantic', 'hybrid', 'direct', 'iterative') else 'hybrid',
            'scope_used': self._scope_used_contract(contract_scope),
            'evidence': evidence[:200],
            'coverage': self._contract_coverage(result.coverage),
            'sufficiency': sufficiency_payload,
            'budget': {
                'max_calls': 4, 'calls_used': 1,
                'max_iterations': 1, 'iterations_used': 1,
                'deadline_ms': 10000,
                'elapsed_ms': int(result.elapsed_ms),
                'embedding_calls': result.budget.get('embedding_calls', 0),
                'cache_hits': 0,
            },
            'partial': status == 'partial',
            'gaps': gaps[:500],
            'widening_path': [str(w)[:128] for w in result.widening_path[:20]],
            'retrieved_at': timezone.now().isoformat(),
        }
        if result.degraded:
            body['gaps'] = (gaps + [{'kind': 'uncertain_region',
                                     'ref': 'retrieval',
                                     'detail': 'degraded legs: ' + ','.join(
                                         str(d) for d in result.degraded)[:200]}]
                            )[:500]
            gaps = body['gaps']
        extra = {}
        if status == 'partial':
            extra['partial'] = {'partial': True, 'gaps': gaps[:500]}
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
        report_iv = chosen.index_version if chosen else iv
        report = ser.coverage_report_for(chosen, doc, version, report_iv)
        return 'ok', {'coverage': report}, {}

    # ------------------------------------------------------------------
    # documents.structure
    # ------------------------------------------------------------------
    def _cap_documents_structure(self, payload, user):
        pin = payload.get('document') or {}
        doc, version = self._resolve_pin(pin, user, require_auth=True)
        iv = self._pin_index_version(pin, version)
        subtree = payload.get('section_path')

        chunks = (DocumentChunk.objects
                  .filter(document_version=version, index_version=iv,
                          is_active=True)
                  .exclude(content='')
                  .order_by('chunk_index'))
        if subtree:
            chunks = chunks.filter(metadata__section_path__contains=[subtree])

        # Build section tree from section_path metadata.
        root = {'section_id': cid.section_id(doc, ''),
                'path': '/', 'heading': doc.title or 'Document',
                'depth': 0, 'children': []}
        nodes = {(): root}
        for c in chunks[:2000]:
            path = tuple((c.metadata or {}).get('section_path') or [])
            if subtree:
                path = tuple([s for s in path if s != subtree]) or path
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
        # Contract 2.0 pins are flat; the legacy RAG-I02-A web payload nests
        # them under ``document``. Both resolve through the same authz path.
        pin = payload.get('document') or {}
        if payload.get('document_version_id'):
            pin = {
                'document_id': payload.get('document_id'),
                'document_version_id': payload.get('document_version_id'),
                'index_version_id': payload.get('index_version_id'),
                'share_ref': pin.get('share_ref'),
            }
        doc, version = self._resolve_pin(pin, user, require_auth=True)
        scope = payload.get('scope') or {'type': 'document'}
        cursor_token = payload.get('cursor')
        window = int(payload.get('window') or 8)
        max_tokens = payload.get('max_window_tokens')

        # Contract pins index_version explicitly.
        iv_scope, iv_val = cid.idxver_parse(pin.get('index_version_id', ''))
        index_version = iv_val if iv_val is not None else self._live_index_version(version)

        auth_ids = self._authorized_doc_ids(user)
        try:
            res = traversal.traverse(
                user, doc.pk, version.pk, index_version,
                scope=scope, cursor_token=cursor_token, window=window,
                max_window_tokens=max_tokens,
                authorized_doc_ids=auth_ids)
        except traversal.TraversalError:
            raise

        status = 'partial' if (res.partial or res.gaps) else 'ok'
        result_gaps, _ = ser.split_gaps(res.gaps)
        gaps = result_gaps[:500]
        sections, dropped = self._traversal_sections(res.sections, doc)
        if dropped:
            gaps = (gaps + [{'kind': 'uncertain_region', 'ref': 'traversal',
                             'detail': f'{dropped} chunk(s) not representable as contract evidence'}])[:500]

        body = {
            'contract_version': CONTRACT_VERSION,
            'sections': sections[:50],
            'cursor': self._contract_cursor_state(res.cursor_state, doc, version,
                                                  index_version, res.next_cursor),
            'coverage': res.coverage,
            'done': res.done,
            'gaps': gaps,
        }
        if res.next_cursor:
            body['next_cursor'] = res.next_cursor
        if res.completed_at:
            body['completed_at'] = res.completed_at
        if status == 'partial':
            body['partial'] = {'partial': True, 'gaps': gaps}
        extra = {}
        if status == 'partial':
            extra['partial'] = {'partial': True, 'gaps': gaps}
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

        # Resolve evidence ids → chunks (authorized only), keeping the
        # anchor→chunk mapping so unresolved refs can be reported honestly.
        anchor_map = self._resolve_evidence_anchors(evidence_ids, user)
        chunks = list(anchor_map.values())
        if not chunks:
            raise CapabilityError('not_found',
                                  'no accessible evidence matched the ids')
        auth_ids = self._authorized_doc_ids(user)
        from ..hybrid import expansion
        exp = expansion.expand_around(
            chunks, direction=direction, window=window,
            max_items=50, max_tokens=8000, authorized_ids=auth_ids)

        # Group delivered chunks into contract EvidenceSections (reading order).
        sections, dropped = self._chunks_to_sections(exp.items)
        result_gaps, _ = ser.split_gaps(exp.gaps)
        status = 'partial' if result_gaps or dropped else 'ok'
        gaps = (result_gaps + ([{'kind': 'uncertain_region', 'ref': 'expand',
                                'detail': f'{dropped} chunk(s) not representable as contract evidence'}]
                               if dropped else []))[:500]
        body = {
            'sections': sections[:50],
            'resolved_anchors': len(anchor_map),
            'unresolved_refs': [str(eid) for eid in evidence_ids
                                if str(eid) not in anchor_map][:50],
        }
        extra = {}
        if status == 'partial':
            extra['partial'] = {'partial': True, 'gaps': gaps}
        return status, body, extra

    # ------------------------------------------------------------------
    # documents.inspect — consent/egress gated; explicit unsupported errors
    # ------------------------------------------------------------------
    def _cap_documents_inspect(self, payload, user):
        mode = payload.get('inspect')
        if mode != 'layout':
            # render/ocr_region/vlm_describe require pixel egress or a VLM
            # provider — neither is enabled in this build. Explicit error,
            # never a fabricated interpretation.
            raise CapabilityError(
                'invalid_request',
                f'inspect mode "{mode}" is not supported by this provider '
                '(page-render artifacts and VLM/OCR egress are not enabled)')
        pin = payload.get('document') or {}
        doc, version = self._resolve_pin(pin, user, require_auth=True)
        iv = self._pin_index_version(pin, version)
        page = int(payload.get('page') or 1)

        # Layout is served from the stored RAG-I01 extraction snapshot —
        # real extracted structure, no re-interpretation.
        from documents.intelligence.models import DocumentCoverageManifest
        manifest = (DocumentCoverageManifest.objects
                     .filter(document_version=version, index_version=iv)
                     .order_by('-index_version').first())
        if manifest is None:
            manifest = (DocumentCoverageManifest.objects
                        .filter(document_version=version)
                        .order_by('-index_version').first())
        elements = []
        snapshot = (manifest.extraction_snapshot or {}) if manifest else {}
        for el in (snapshot.get('elements') or [])[:5000]:
            if not isinstance(el, dict):
                continue
            loc = el.get('location') or {}
            pg = loc.get('page_number') if isinstance(loc, dict) else None
            if pg != page:
                continue
            entry = {
                'element_kind': str(el.get('element_type') or 'element')[:64],
                'page': page,
            }
            bbox = el.get('bbox')
            if (isinstance(bbox, dict)
                    and all(isinstance(bbox.get(k), (int, float))
                            for k in ('x', 'y', 'w', 'h'))
                    and 0 <= bbox['x'] <= 1 and 0 <= bbox['y'] <= 1
                    and 0 < bbox['w'] <= 1 and 0 < bbox['h'] <= 1
                    and bbox['x'] + bbox['w'] <= 1.000001
                    and bbox['y'] + bbox['h'] <= 1.000001):
                entry['bbox'] = {k: float(bbox[k]) for k in ('x', 'y', 'w', 'h')}
            text = el.get('text')
            if isinstance(text, str) and text.strip():
                entry['text_preview'] = text[:500]
            elements.append(entry)
            if len(elements) >= 2000:
                break

        return 'ok', {
            'document': ser.document_reference(
                doc, version, iv,
                coverage_state=self._coverage_state_for(version, iv)),
            'page': page,
            'index_version_id': cid.idxver_id(version.pk, iv, doc),
            'result': {'kind': 'layout', 'elements': elements},
        }, {}

    # ------------------------------------------------------------------
    # citations.resolve
    # ------------------------------------------------------------------
    def _cap_citations_resolve(self, payload, user):
        cit_id = str(payload.get('citation_id') or '')
        if not cit_id.startswith('cit:'):
            raise CapabilityError('invalid_request', 'malformed citation_id')
        body = cit_id[4:]
        share, _, h = body.rpartition(':')
        if not share or not h:
            raise CapabilityError('invalid_request', 'malformed citation_id')
        from documents.models import Document
        doc = Document.objects.filter(share_id=share).first()
        # Sanitized: inaccessible and nonexistent both → unavailable.
        if doc is None or not self._is_authorized(user, doc):
            return 'ok', {'status': 'unavailable'}, {}
        chunk = (DocumentChunk.objects
                 .filter(document=doc, content_hash__startswith=h)
                 .order_by('-document_version__version_number').first())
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
            'label': (f"[{doc.title}, v{chunk.document_version.version_number}, "
                      f"p. {chunk.page_number or chunk.chunk_index + 1}]")[:300],
            'evidence_id': cid.evidence_id(doc, chunk),
            'document_id': cid.doc_id(doc),
            'resolvable': True,
        }
        body = {'status': 'resolved', 'citation': citation}
        if item is not None:
            body['evidence'] = item
        return 'ok', body, {}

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
        """Echo a normalized, schema-valid RetrievalScope for scope_used."""
        s = scope if isinstance(scope, dict) else {}
        kind = s.get('kind', 'auto')
        if kind == 'auto':
            out = {'kind': 'auto'}
            if s.get('unit_ids'):
                out['unit_ids'] = s['unit_ids'][:50]
            return out
        if kind == 'explicit_documents' and s.get('documents'):
            return {'kind': 'explicit_documents',
                    'documents': s['documents'][:25]}
        if kind == 'document_collection' and s.get('collection_id'):
            out = {'kind': 'document_collection',
                   'collection_id': s['collection_id']}
            if s.get('document_ids'):
                out['document_ids'] = s['document_ids'][:50]
            return out
        if kind == 'academic_unit' and s.get('unit_ids'):
            out = {'kind': 'academic_unit',
                   'unit_ids': s['unit_ids'][:20]}
            if s.get('collection_id'):
                out['collection_id'] = s['collection_id']
            return out
        if kind == 'authorized_corpus':
            out = {'kind': 'authorized_corpus'}
            if s.get('exclude_document_ids'):
                out['exclude_document_ids'] = s['exclude_document_ids'][:50]
            return out
        return {'kind': 'auto'}

    def _list_filters(self, filters: Dict[str, Any]) -> Dict[str, Any]:
        out = {}
        if filters.get('title_contains'):
            out['title_contains'] = filters['title_contains']
        if filters.get('unit_ids'):
            out['academic_units'] = filters['unit_ids']
        return out

    # ------------------------------------------------------------------
    # Contract 2.0 serialization helpers
    # ------------------------------------------------------------------
    def _coverage_state_for(self, version, index_version: int) -> str:
        """Manifest state for a (version, index_version) pin → contract enum."""
        if version is None:
            return 'unknown'
        from documents.intelligence.models import DocumentCoverageManifest
        m = (DocumentCoverageManifest.objects
             .filter(document_version=version, index_version=index_version)
             .first())
        if m is None:
            m = (DocumentCoverageManifest.objects
                 .filter(document_version=version)
                 .order_by('-index_version').first())
        return ser._manifest_state(m.state) if m else 'unknown'

    @staticmethod
    def _unit_ref(unit) -> str:
        """Normalize a matched-unit value to a ``unit:`` contract id."""
        raw = str(unit or '')
        if raw.startswith('unit:'):
            return raw[:128]
        code = getattr(unit, 'code', None) or raw
        return f"unit:{str(code)[:120]}" if code else 'unit:unknown'

    def _contract_coverage(self, raw_coverage) -> List[Dict[str, Any]]:
        """Hybrid internal coverage entries → contract RetrievalCoverage[]."""
        from documents.models import DocumentVersion
        from documents.intelligence.models import DocumentCoverageManifest
        out = []
        for cov in (raw_coverage or [])[:100]:
            doc_id_raw = str(cov.get('document_id') or '')
            iv_raw = str(cov.get('index_version_id') or '')
            version = None
            iv = 0
            if doc_id_raw.startswith('docver:'):
                try:
                    version = DocumentVersion.objects.select_related(
                        'document').get(pk=int(doc_id_raw.split(':', 1)[1]))
                except Exception:  # noqa: BLE001
                    version = None
            if iv_raw.startswith('idxver:') and ':' in iv_raw:
                try:
                    iv = int(iv_raw.rsplit(':', 1)[1])
                except ValueError:
                    iv = 0
            if version is None:
                continue
            manifest = (DocumentCoverageManifest.objects
                        .filter(document_version=version, index_version=iv)
                        .first())
            if manifest is not None:
                out.append(ser.manifest_to_coverage(manifest, version.document))
            else:
                doc = version.document
                out.append({
                    'document': ser.document_reference(doc, version, iv,
                                                       coverage_state='unknown'),
                    'manifest_state': 'unknown',
                    'index_version_id': cid.idxver_id(version.pk, iv, doc),
                    'gaps': [],
                })
        return out

    _UNRESOLVED_KINDS = {
        'document_not_covered', 'section_not_indexed', 'page_failed',
        'needs_semantic_search', 'needs_traversal', 'needs_wider_scope',
        'needs_user_clarification',
    }

    @classmethod
    def _contract_unresolved(cls, raw) -> List[Dict[str, Any]]:
        out = []
        for u in raw or []:
            if isinstance(u, str):
                u = {'kind': 'needs_wider_scope', 'detail': u}
            kind = str((u or {}).get('kind') or 'needs_wider_scope')
            if kind not in cls._UNRESOLVED_KINDS:
                kind = 'needs_wider_scope'
            detail = str((u or {}).get('detail') or kind)[:500] or kind
            entry = {'kind': kind, 'detail': detail}
            ref = (u or {}).get('ref')
            if ref:
                entry['ref'] = str(ref)[:256]
            out.append(entry)
            if len(out) >= 50:
                break
        return out

    def _contract_cursor_state(self, internal: Dict[str, Any], doc, version,
                               index_version: int,
                               next_cursor: Optional[str]) -> Dict[str, Any]:
        """Internal traversal cursor state → contract TraversalCursorState."""
        internal = internal or {}
        state = str(internal.get('state') or 'in_progress')
        if state not in ('in_progress', 'complete', 'partial', 'cancelled'):
            state = 'in_progress'
        section_path = str(internal.get('section_path') or 'document')[:500]
        cursor = {
            'document_id': cid.doc_id(doc),
            'document_version_id': cid.docver_id(doc, version),
            'index_version_id': cid.idxver_id(version.pk, index_version, doc),
            'section_path': section_path or 'document',
            'processed_sections': [str(s)[:500]
                                   for s in (internal.get('processed_sections') or [])][:10_000],
            'pending_sections': [str(s)[:500]
                                 for s in (internal.get('pending_sections') or [])][:10_000],
            'failed_sections': [
                {'path': str(f.get('path') or 'unknown')[:500],
                 'reason': str(f.get('reason') or 'failed')[:300]}
                for f in (internal.get('failed_sections') or [])
                if isinstance(f, dict)
            ][:10_000],
            'state': state,
        }
        last_ref = internal.get('last_delivered_item_ref')
        if last_ref:
            cursor['last_delivered_item_ref'] = str(last_ref)[:128]
        if section_path and section_path != 'document':
            cursor['section_id'] = cid.section_id(doc, section_path)
        if next_cursor:
            cursor['cursor_token'] = next_cursor
            from datetime import timedelta
            cursor['expires_at'] = (
                timezone.now() + timedelta(seconds=traversal.CURSOR_TTL)
            ).isoformat()
        return cursor

    def _traversal_sections(self, internal_sections, doc):
        """Traversal internal sections → contract EvidenceSection[]."""
        pks = [it.get('chunk_pk') for sec in internal_sections
               for it in (sec.get('items') or []) if it.get('chunk_pk')]
        chunks = {}
        if pks:
            chunks = {c.pk: c for c in DocumentChunk.objects
                      .filter(pk__in=set(pks))
                      .select_related('document', 'document_version')}
        out = []
        dropped = 0
        for sec in internal_sections:
            items = []
            for it in (sec.get('items') or []):
                chunk = chunks.get(it.get('chunk_pk'))
                item = ser.chunk_to_evidence_item(chunk, doc) if chunk else None
                if item is not None:
                    items.append(item)
                else:
                    dropped += 1
            section_path = str(sec.get('section_path') or 'document')[:500] or 'document'
            entry = {
                'section_id': sec.get('section_id') or cid.section_id(doc, section_path),
                'section_path': section_path,
                'heading': str(sec.get('heading') or '')[:500],
                'items': items[:200],
            }
            if sec.get('page_start'):
                entry['page_start'] = int(sec['page_start'])
            if sec.get('page_end'):
                entry['page_end'] = int(sec['page_end'])
            out.append(entry)
        return out, dropped

    def _chunks_to_sections(self, chunks):
        """Ordered DocumentChunks → contract EvidenceSection[] (expand)."""
        from collections import OrderedDict
        groups = OrderedDict()
        dropped = 0
        for c in chunks:
            doc = getattr(c, 'document', None)
            if doc is None:
                dropped += 1
                continue
            meta = c.metadata or {}
            path = '|'.join(meta.get('section_path') or []) or 'document'
            key = (doc.pk, path)
            group = groups.get(key)
            if group is None:
                group = {'doc': doc, 'path': path, 'items': [],
                         'heading': c.section_heading or path.split('|')[-1] or 'Section',
                         'page_start': None, 'page_end': None}
                groups[key] = group
            item = ser.chunk_to_evidence_item(c, doc)
            if item is None:
                dropped += 1
                continue
            group['items'].append(item)
            if c.page_number:
                group['page_start'] = (min(group['page_start'], c.page_number)
                                       if group['page_start'] else c.page_number)
                end = c.page_end or c.page_number
                group['page_end'] = (max(group['page_end'], end)
                                     if group['page_end'] else end)
        sections = []
        for group in groups.values():
            if not group['items']:
                continue
            entry = {
                'section_id': cid.section_id(group['doc'], group['path']),
                'section_path': group['path'][:500],
                'heading': str(group['heading'] or '')[:500],
                'items': group['items'][:200],
            }
            if group['page_start']:
                entry['page_start'] = group['page_start']
            if group['page_end']:
                entry['page_end'] = group['page_end']
            sections.append(entry)
        return sections, dropped

    def _resolve_evidence_anchors(self, evidence_ids: List[str], user):
        """Map ev:/cit: ids → {eid: authorized chunk} (existence-safe)."""
        from documents.models import Document
        out: Dict[str, Any] = {}
        auth_ids = self._authorized_doc_ids(user)
        for eid in evidence_ids[:50]:
            eid = str(eid)
            for prefix in ('ev:', 'cit:'):
                if eid.startswith(prefix):
                    body = eid[len(prefix):]
                    share, _, h = body.rpartition(':')
                    doc = Document.objects.filter(share_id=share).first()
                    if doc is None or doc.pk not in auth_ids:
                        break
                    chunk = (DocumentChunk.objects
                             .filter(document=doc)
                             .filter(content_hash__startswith=h)
                             .order_by('-document_version__version_number',
                                       'index_version', 'chunk_index')
                             .first())
                    if chunk is None:
                        chunk = (DocumentChunk.objects
                                 .filter(document=doc, is_active=True)
                                 .order_by('-document_version__version_number',
                                           'index_version', 'chunk_index')
                                 .first())
                    if chunk is not None:
                        out[eid] = chunk
                    break
        return out


def _req_id() -> str:
    import uuid as _u
    return f"req:{_u.uuid4()}"


def _list_binding(user) -> Dict[str, Any]:
    return {'principal': str(getattr(user, 'pk', None) or 'anon'),
            'user': str(getattr(user, 'username', '') or '')}


def models_q_page_end(page: int):
    """Q helper: chunk's page range contains ``page`` (page_end null → page_number)."""
    from django.db.models import Q
    return (Q(page_end__isnull=True, page_number=page) |
            Q(page_end__gte=page, page_number__lte=page))
