"""SARA-C01 capability endpoint — Phase-1 implementation surface.

Serves ``POST /api/v1/vvl/spark/capabilities/<capability>/`` per
integration/01 v2 (D-BOUND-1). Envelope shape mirrors the existing Spark
bridge ``CapabilityResponseEnvelope``:

    {contract_version, capability, request_id, status, payload|error,
     provenance{provider_id, capability, pipeline_revision, generated_at}}

Phase-1 scope:
- ``documents.resolve`` — implemented (direct IDs + permanent aliases).
- ``documents.list``    — implemented (delegated-user visibility only).
- ``documents.retrieve``— NOT served (Spark-owned; unsupported_capability).
- All other served capabilities — honest ``unavailable`` until their
  Phase-2/3 backing lands; ``documents.inspect`` returns
  ``unsupported_capability`` for ``vlm_describe``/``ocr_region`` (ADR-016).
"""

import logging
import uuid

from django.utils import timezone
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from .. import access, aliases
from ..ids import (mint_document_id, mint_version_id, parse_vvl_id)
from ..models import VvlDocument, VvlDocumentVersion
from .permissions import CAPABILITY_SCOPES, VvlIndexerOrDelegated

logger = logging.getLogger(__name__)

CONTRACT_VERSION = '2.0'
SUPPORTED_VERSIONS = frozenset({'2.0'})
PROVIDER_ID = 'provider:vvl'
PIPELINE_REVISION = 'vvl-foundation-1'

_ERROR_HTTP = {
    'invalid_request': status.HTTP_400_BAD_REQUEST,
    'invalid_cursor': status.HTTP_400_BAD_REQUEST,
    'unsupported_version': status.HTTP_400_BAD_REQUEST,
    'unsupported_capability': status.HTTP_400_BAD_REQUEST,
    'unsupported_inspection': status.HTTP_400_BAD_REQUEST,
    'not_found': status.HTTP_404_NOT_FOUND,
    'forbidden': status.HTTP_403_FORBIDDEN,
    'ambiguous': status.HTTP_409_CONFLICT,
    'version_unavailable': status.HTTP_404_NOT_FOUND,
    'unavailable': status.HTTP_503_SERVICE_UNAVAILABLE,
    'unauthenticated': status.HTTP_401_UNAUTHORIZED,
    'context_unavailable': status.HTTP_404_NOT_FOUND,
    'structure_unavailable': status.HTTP_409_CONFLICT,
    'scope_outside_selection': status.HTTP_403_FORBIDDEN,
}

# Capabilities VVL declares but does not implement yet — honest gap, not
# a contract violation.
_DEFERRED = frozenset({
    'documents.discover', 'documents.structure', 'documents.traverse',
    'documents.expand', 'documents.coverage', 'citations.resolve',
})

_INSPECT_DEFERRED_OPS = frozenset({'vlm_describe', 'ocr_region'})


def _error(capability, code, message, *, retryable=False, details=None,
           http=None, request_id=''):
    return Response({
        'contract_version': CONTRACT_VERSION,
        'capability': capability,
        'request_id': request_id or f'req:{uuid.uuid4()}',
        'status': 'error',
        'error': {'code': code, 'message': message,
                  'retryable': retryable,
                  **({'details': details} if details else {})},
        'provenance': {
            'provider_id': PROVIDER_ID,
            'capability': capability,
            'pipeline_revision': PIPELINE_REVISION,
            'generated_at': timezone.now().isoformat(),
        },
    }, status=http or _ERROR_HTTP.get(code, status.HTTP_500_INTERNAL_SERVER_ERROR))


def _ok(capability, payload, request_id=''):
    return Response({
        'contract_version': CONTRACT_VERSION,
        'capability': capability,
        'request_id': request_id or f'req:{uuid.uuid4()}',
        'status': 'ok',
        'payload': payload,
        'provenance': {
            'provider_id': PROVIDER_ID,
            'capability': capability,
            'pipeline_revision': PIPELINE_REVISION,
            'generated_at': timezone.now().isoformat(),
        },
    })


def _latest_index_version(version: VvlDocumentVersion):
    """Most recent Spark-minted idxver VVL has recorded for this version.

    VVL never mints ``idxver:*`` identities (contract §6) — it only echoes
    values Spark reported through the ingestion ack surface.
    """
    from ..models import VvlSparkIngestionState
    return (VvlSparkIngestionState.objects
            .filter(version=version, index_version_id__gt='')
            .order_by('-updated_at')
            .values_list('index_version_id', flat=True)
            .first())


def _coverage_state(version: VvlDocumentVersion) -> str:
    """Map VVL ingestion state onto SARA ManifestState (primitives.ts)."""
    from ..models import VvlSparkIngestionState
    state = (VvlSparkIngestionState.objects
             .filter(version=version)
             .order_by('-updated_at')
             .first())
    if state is None:
        return 'unknown'
    return {
        VvlSparkIngestionState.AckStatus.ACKED: 'complete',
        VvlSparkIngestionState.AckStatus.PARTIAL: 'complete_with_gaps',
        VvlSparkIngestionState.AckStatus.FAILED: 'failed',
        VvlSparkIngestionState.AckStatus.GONE: 'superseded',
        VvlSparkIngestionState.AckStatus.ANNOUNCED: 'pending',
    }.get(state.ack_status, 'unknown')


def _doc_ref(document: VvlDocument, version: VvlDocumentVersion = None) -> dict:
    """SARA ``DocumentReference`` shape (contracts/src/documents.ts).

    ``index_version_id`` is included only when Spark has reported one via
    the ack surface — VVL never fabricates idxver identities.
    """
    version = version or document.current_version
    if version is None:
        return {
            'document_id': mint_document_id(document.pk),
            'title': document.title,
            'provider_id': PROVIDER_ID,
            'version_number': 0,
            'coverage_state': 'unknown',
        }
    ref = {
        'document_id': mint_document_id(document.pk),
        'title': document.title,
        'provider_id': PROVIDER_ID,
        'document_version_id': mint_version_id(version.pk),
        'version_number': version.version_number,
        'coverage_state': _coverage_state(version),
    }
    idxver = _latest_index_version(version)
    if idxver:
        ref['index_version_id'] = idxver
    return ref


def _principal(request):
    """Return (user_or_None, is_indexer)."""
    if getattr(request, 'vvl_indexer', False):
        return None, True
    return getattr(request, 'vvl_user', None), False


def _resolve_target(raw: str):
    """Resolve a by-target to (document, version|None) or raise ValueError."""
    if not raw or not isinstance(raw, str):
        raise ValueError('empty target')

    parsed = parse_vvl_id(raw)
    if parsed:
        kind, rest = parsed
        if kind == 'doc':
            pk = rest.rsplit('.', 1)[-1]
            try:
                doc = VvlDocument.objects.get(pk=int(pk))
            except (VvlDocument.DoesNotExist, ValueError):
                return None, None
            return doc, doc.current_version
        if kind == 'docver':
            pk = rest.rsplit('.', 1)[-1]
            try:
                ver = (VvlDocumentVersion.objects
                       .select_related('document').get(pk=int(pk)))
            except (VvlDocumentVersion.DoesNotExist, ValueError):
                return None, None
            return ver.document, ver
        # sec:/unit:/etc are not resolve targets at document level
        raise ValueError('unsupported id kind')

    # share_ref (raw UUID on VvlDocument.share_ref) or legacy alias value
    import uuid as _uuid
    try:
        share_uuid = _uuid.UUID(str(raw))
    except (ValueError, AttributeError, TypeError):
        share_uuid = None
    if share_uuid is not None:
        doc = VvlDocument.objects.filter(share_ref=share_uuid).first()
        if doc is not None:
            return doc, doc.current_version

    resolved = aliases.resolve(raw)
    if resolved is not None:
        return resolved
    raise ValueError('unresolvable target')


def _resolve_share_ref(raw: str):
    """Resolve a contract ``share_ref`` target → (document, version|None).

    Native ``VvlDocument.share_ref`` UUIDs first, then permanent
    ``legacy_share_id`` alias mappings (D-PROV-1a). Returns ``(None, None)``
    when nothing matches; raises ValueError for malformed input.
    """
    if not raw or not isinstance(raw, str):
        raise ValueError('empty share_ref')
    import uuid as _uuid
    try:
        share_uuid = _uuid.UUID(str(raw).strip())
    except (ValueError, AttributeError, TypeError):
        share_uuid = None
    if share_uuid is not None:
        doc = VvlDocument.objects.filter(share_ref=share_uuid).first()
        if doc is not None:
            return doc, doc.current_version
    resolved = aliases.resolve(str(raw).strip())
    if resolved is not None:
        return resolved
    return None, None


class VvlCapabilityView(APIView):
    """Single dispatch endpoint for all SARA capabilities."""

    permission_classes = [VvlIndexerOrDelegated]
    authentication_classes = []  # set in get_authenticators

    def get_authenticators(self):
        from rest_framework.authentication import TokenAuthentication
        return [TokenAuthentication()]

    # -- helpers ---------------------------------------------------------

    def _check_version_header(self, request):
        offered = (request.headers.get('X-SARA-Contract-Version', '')
                   or (request.data or {}).get('contract_version') or '')
        if offered and offered not in SUPPORTED_VERSIONS:
            return _error(
                getattr(self, 'capability', ''), 'unsupported_version',
                f'contract version {offered!r} not supported',
                details={'supported': sorted(SUPPORTED_VERSIONS)})
        return None

    def _authorize(self, request, document, version, share_ref=None):
        """Returns None if allowed, else an error Response."""
        user, is_indexer = _principal(request)
        capability = self.capability
        if is_indexer:
            if version is None or not access.indexing_eligible(version):
                return _error(capability, 'forbidden',
                              'document not eligible for indexing',
                              http=status.HTTP_403_FORBIDDEN)
            return None
        decision = access.can_read(
            user, document, version, share_ref=share_ref,
            surface='retrieval' if capability.startswith(('vvl.', 'documents.authorized')) else 'delivery')
        if decision.deny:
            # Sanitized: same shape for missing vs forbidden (no oracle).
            return _error(capability, 'not_found', 'document not found',
                          http=status.HTTP_404_NOT_FOUND)
        return None

    # -- dispatch --------------------------------------------------------

    def post(self, request, capability):
        self.capability = capability
        if capability not in CAPABILITY_SCOPES:
            return _error(capability, 'invalid_request',
                          f'capability {capability} is not supported by this provider',
                          details={'reason': 'unsupported_capability'})
        header_err = self._check_version_header(request)
        if header_err is not None:
            return header_err
        payload = request.data if isinstance(request.data, dict) else {}
        handler = getattr(self, f'_cap_{capability.replace(".", "_")}', None)
        if handler is None:
            return self._deferred_or_unavailable(capability, payload, request)
        try:
            return handler(request, payload)
        except Exception as exc:  # noqa: BLE001 — sanitized boundary
            logger.exception('vvl capability %s failed', capability)
            return _error(capability, 'unavailable',
                          'capability temporarily unavailable',
                          retryable=True)

    # -- capability implementations --------------------------------------

    _RESOLVE_BY_FORMS = frozenset(
        {'share_ref', 'document_id', 'title', 'locator'})

    def _resolve_version_pin(self, payload, document):
        """Apply the contract ``version`` discriminator (default latest)."""
        pin = payload.get('version')
        if pin is None:
            return document.current_version
        if not isinstance(pin, dict):
            raise ValueError('malformed version pin')
        mode = pin.get('pin')
        if mode == 'latest' or mode is None:
            return document.current_version
        if mode == 'version':
            raw = pin.get('document_version_id')
            parsed = parse_vvl_id(raw) if isinstance(raw, str) else None
            if not parsed or parsed[0] != 'docver':
                raise ValueError('malformed document_version_id')
            try:
                pk = int(parsed[1].rsplit('.', 1)[-1])
            except ValueError:
                raise ValueError('malformed document_version_id')
            ver = (VvlDocumentVersion.objects
                   .filter(pk=pk, document=document).first())
            if ver is None:
                raise LookupError('unknown document_version_id')
            return ver
        raise ValueError('unsupported version pin')

    def _cap_documents_resolve(self, request, payload):
        """SARA ``documents.resolve`` — ``target.by`` discriminated union.

        Contract shape (contracts/src/documents.ts):
            {"target": {"by": "share_ref"|"document_id"|"title"|"locator", …},
             "version": {"pin": "latest"|"version", …}}
        """
        target = payload.get('target')
        if not isinstance(target, dict):
            return _error(self.capability, 'invalid_request',
                          'resolve requires a target object')
        by = target.get('by')
        if by not in self._RESOLVE_BY_FORMS:
            return _error(self.capability, 'invalid_request',
                          'target.by must be one of '
                          f'{sorted(self._RESOLVE_BY_FORMS)}')

        presented_share_ref = None
        candidates = []
        try:
            if by == 'share_ref':
                presented_share_ref = target.get('share_ref')
                document, version = _resolve_share_ref(presented_share_ref)
                if document is None:
                    return _error(self.capability, 'not_found',
                                  'document not found')
            elif by == 'document_id':
                document, version = _resolve_target(target.get('document_id'))
                if document is None:
                    return _error(self.capability, 'not_found',
                                  'document not found')
            elif by == 'locator':
                # locator resolves the document; section/page hints are
                # Phase-2 traversal concerns — the pinned docver is returned.
                raw = target.get('document_id') or target.get('share_ref')
                if not raw:
                    return _error(self.capability, 'invalid_request',
                                  'locator target requires document_id or share_ref')
                if target.get('share_ref'):
                    presented_share_ref = target['share_ref']
                    document, version = _resolve_share_ref(presented_share_ref)
                else:
                    document, version = _resolve_target(raw)
                if document is None:
                    return _error(self.capability, 'not_found',
                                  'document not found')
            else:  # by == 'title'
                title = target.get('title')
                if not isinstance(title, str) or not title.strip():
                    return _error(self.capability, 'invalid_request',
                                  'title target requires a non-empty title')
                user, is_indexer = _principal(request)
                matches = []
                for doc in (VvlDocument.objects
                            .exclude(status=VvlDocument.LifecycleStatus.DELETED)
                            .filter(title__icontains=title.strip())
                            .order_by('title')[:20]):
                    ver = doc.current_version
                    if is_indexer:
                        if ver is None or not access.can_index(user, ver):
                            continue
                    elif access.can_read(user, doc, ver).deny:
                        continue
                    matches.append(doc)
                if not matches:
                    return _error(self.capability, 'not_found',
                                  'document not found')
                if len(matches) > 1:
                    return _error(
                        self.capability, 'ambiguous',
                        'title target matched multiple documents',
                        details={'candidates': [
                            _doc_ref(d) for d in matches[:20]]})
                document = matches[0]
                version = document.current_version
        except ValueError:
            logger.info('vvl resolve invalid target audit principal=%s',
                        getattr(getattr(request, 'vvl_user', None), 'pk', 'indexer'))
            return _error(self.capability, 'invalid_request',
                          'unresolvable target')

        try:
            version = self._resolve_version_pin(payload, document)
        except LookupError:
            return _error(self.capability, 'not_found',
                          'document version not found')
        except ValueError:
            return _error(self.capability, 'invalid_request',
                          'malformed version pin')

        auth_err = self._authorize(request, document, version,
                                   share_ref=presented_share_ref)
        if auth_err is not None:
            return auth_err
        result = {'document': _doc_ref(document, version or document.current_version)}
        if candidates:
            result['candidates'] = candidates
        return _ok(self.capability, result)

    def _cap_documents_authorized_versions(self, request, payload):
        """WP-F2.1 retrieval allowlist — every docver ``user`` may read.

        Delegated-user only (indexer mode is denied by
        ``INDEXER_CAPABILITIES``). The payload is the Django-authoritative
        input to Spark's SQL-level retrieval filter; it is recomputed on
        every call so revocation is immediate. Unpaginated by design —
        docver ids are small and the current corpus is modest; revisit
        with cursor pagination if libraries grow.
        """
        user, is_indexer = _principal(request)
        if is_indexer:
            return _error(self.capability, 'forbidden',
                          'capability not available to indexer',
                          http=status.HTTP_403_FORBIDDEN)
        versions = [{
            'document_id': mint_document_id(document.pk),
            'document_version_id': mint_version_id(version.pk),
            'version_number': version.version_number,
            'title': document.title,
        } for document, version in access.iter_retrievable_versions(user)]
        return _ok(self.capability, {'document_versions': versions})

    def _cap_documents_list(self, request, payload):
        user, is_indexer = _principal(request)
        limit = payload.get('limit', 50)
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            return _error(self.capability, 'invalid_request',
                          'limit must be a positive integer')
        pairs = []
        if is_indexer:
            from ..models import VvlDocumentVersion
            for version in (VvlDocumentVersion.objects
                            .select_related('document')
                            .filter(document__status__in=[
                                VvlDocument.LifecycleStatus.READY,
                                VvlDocument.LifecycleStatus.PROCESSING,
                                VvlDocument.LifecycleStatus.DRAFT,
                                VvlDocument.LifecycleStatus.RESTRICTED,
                                VvlDocument.LifecycleStatus.ARCHIVED])
                            .order_by('-document__updated_at', '-pk')):
                if access.indexing_eligible(version):
                    pairs.append((version.document, version))
        else:
            pairs = list(access.iter_retrievable_versions(user))
        # Authorization happens above, before slicing/order pagination.
        seen = set()
        selected = []
        for document, version in sorted(
                pairs, key=lambda p: (-p[0].updated_at.timestamp(), p[1].pk)):
            if document.pk in seen:
                continue
            seen.add(document.pk)
            selected.append((document, version))
        refs = [_doc_ref(d, v) for d, v in selected[:limit]]
        return _ok(self.capability, {
            'documents': refs,
            'next_cursor': None,
        })

    def _cap_vvl_catalogue_search(self, request, payload):
        from .. import catalogue
        user, is_indexer = _principal(request)
        if is_indexer:
            return _error(self.capability, 'forbidden',
                          'capability not available to indexer',
                          http=status.HTTP_403_FORBIDDEN)
        try:
            result = catalogue.search_catalogue(user, payload)
        except catalogue.CatalogueError as exc:
            return _error(self.capability, exc.code, exc.message,
                          details=exc.details)
        return _ok(self.capability, result)

    def _cap_vvl_documents_resolve_scope(self, request, payload):
        from .. import structure_quality
        user, is_indexer = _principal(request)
        if is_indexer:
            return _error(self.capability, 'forbidden',
                          'capability not available to indexer',
                          http=status.HTTP_403_FORBIDDEN)
        allowed_keys = {'contract_version', 'purpose', 'requests'}
        if not isinstance(payload, dict):
            return _error(self.capability, 'invalid_request',
                          'payload must be an object')
        unknown = sorted(set(payload) - allowed_keys)
        if unknown:
            return _error(self.capability, 'invalid_request', 'unknown field',
                          details={'field': unknown[0],
                                   'reason': 'unknown_field'})
        purpose = payload.get('purpose', 'selected_context')
        if purpose not in ('selected_context', 'retrieval'):
            return _error(self.capability, 'invalid_request',
                          'purpose must be selected_context or retrieval')
        requests = payload.get('requests')
        if not isinstance(requests, list) or not 1 <= len(requests) <= 5:
            return _error(self.capability, 'invalid_request',
                          'requests must contain 1-5 items')
        resolved = []
        allowed_versions = []
        request_keys = {'document_id', 'document_version_id', 'scope',
                        'share_ref'}
        for index, item in enumerate(requests):
            if not isinstance(item, dict):
                return _error(self.capability, 'invalid_request',
                              'request must be an object')
            unknown = sorted(set(item) - request_keys)
            if unknown:
                return _error(
                    self.capability, 'invalid_request', 'unknown field',
                    details={'field': f'requests[{index}].{unknown[0]}',
                             'reason': 'unknown_field'})
            doc_id = item.get('document_id')
            docver_id = item.get('document_version_id')
            if not isinstance(doc_id, str) or not isinstance(docver_id, str):
                return _error(self.capability, 'invalid_request',
                              'document ids are required')
            pd = parse_vvl_id(doc_id)
            pv = parse_vvl_id(docver_id)
            if (not pd or pd[0] != 'doc' or not pv or pv[0] != 'docver'):
                return _error(self.capability, 'not_found',
                              'document not found')
            try:
                doc_pk = int(pd[1].rsplit('.', 1)[-1])
                ver_pk = int(pv[1].rsplit('.', 1)[-1])
            except ValueError:
                return _error(self.capability, 'not_found',
                              'document not found')
            version = (VvlDocumentVersion.objects.select_related('document')
                       .filter(pk=ver_pk, document_id=doc_pk).first())
            if version is None:
                return _error(self.capability, 'not_found',
                              'document not found')
            share_ref = item.get('share_ref')
            if share_ref is not None:
                if purpose != 'selected_context' or not isinstance(share_ref, str):
                    return _error(self.capability, 'invalid_request',
                                  'share_ref is not permitted',
                                  details={'field': f'requests[{index}].share_ref'})
            decision = access.can_expose(
                user, version.document, version, surface='retrieval',
                share_ref=share_ref)
            if decision.deny:
                # Uniform, non-leaking shape for unknown/unauthorized.
                return _error(self.capability, 'not_found',
                              'document not found')
            try:
                scope_result = structure_quality.resolve_scope(
                    version, item.get('scope'), index=index, purpose=purpose)
            except structure_quality.StructureError as exc:
                return _error(self.capability, exc.code, exc.message,
                              details=exc.details)
            resolved.append({
                'document_id': doc_id,
                'document_version_id': docver_id,
                'title': version.document.title,
                'scope_label': scope_result.get('scope_label', ''),
                'normalized_scope': scope_result['normalized_scope'],
                'structure': scope_result['structure'],
            })
            allowed_versions.append(docver_id)
        return _ok(self.capability, {
            'resolved': resolved,
            'allowed_document_version_ids': list(dict.fromkeys(allowed_versions)),
        })

    def _deferred_or_unavailable(self, capability, payload, request):
        if capability == 'documents.retrieve':
            return _error(capability, 'invalid_request',
                          'documents.retrieve is not served by this provider',
                          details={'reason': 'unsupported_capability'})
        if capability == 'documents.inspect':
            op = (payload.get('operation') or payload.get('inspect') or '')
            if op in _INSPECT_DEFERRED_OPS:
                return _error(capability, 'unsupported_inspection',
                              f'inspect operation {op!r} is not available '
                              'until VLM integration (ADR-016)',
                              details={'reason': 'unsupported_capability',
                                       'operation': op})
            return _error(capability, 'unavailable',
                          'documents.inspect not yet implemented',
                          retryable=True)
        if capability in _DEFERRED:
            return _error(capability, 'unavailable',
                          f'{capability} is declared but not yet implemented',
                          retryable=True)
        return _error(capability, 'invalid_request',
                      f'capability {capability} is not supported by this provider',
                      details={'reason': 'unsupported_capability'})
