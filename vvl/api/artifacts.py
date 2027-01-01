"""Canonical artifact retrieval for the Spark ingestion consumer.

``GET /api/v1/vvl/spark/documents/<document_version_id>/canonical/``

Service-credential read of the immutable canonical document
(``vvl-canonical/1.0``) for one document version — the artifact-fetch leg
of the ingestion contract (readiness audit §5/§6). The consumer reads the
announced canonical content, chunks/embeds/indexes it, then reports
through the existing ``spark/ingestion/ack`` endpoint.

Auth mirrors the capability surface: Spark service token plus either the
service-scoped indexer identity (``X-VVL-Indexer: service`` — restricted
to ``spark_eligible`` READY versions via ``access.can_index``) or a
delegated user (``X-Spark-Delegation`` + ``X-Spark-App: spark``) held to
``documents:read`` scope and ``VvlAccessPolicy`` read rules. The view
declares ``capability = 'documents.retrieve'`` so the shared permission
class resolves the correct scope/ capability gate without a new scope.

The response body IS the canonical JSON document verbatim; integrity
metadata travels in headers (``X-VVL-Canonical-Hash``,
``X-VVL-Schema-Version``). No storage paths, filesystem details or
unrelated artifacts are ever exposed.
"""

import logging

from django.http import JsonResponse
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from .. import access, hashing
from ..ids import parse_vvl_id
from ..models import (VvlCanonicalDocument, VvlDocumentVersion)
from .permissions import VvlIndexerOrDelegated

logger = logging.getLogger(__name__)

SUPPORTED_SCHEMA = 'vvl-canonical/1.0'
# Only artifact type currently served; kept as an explicit allowlist so
# future artifact kinds (structure.json, ir.json, …) require a deliberate
# contract decision rather than an accidental exposure.
SUPPORTED_ARTIFACTS = frozenset({'canonical'})


def _err(code, message, http):
    return Response({'error': {'code': code, 'message': message}},
                    status=http)


class VvlCanonicalArtifactView(APIView):
    """GET canonical artifact for a ``docver:vvl.<pk>`` identifier."""

    permission_classes = [VvlIndexerOrDelegated]
    authentication_classes = []
    # Resolved by VvlIndexerOrDelegated for scope/capability gating.
    capability = 'documents.retrieve'

    def get_authenticators(self):
        from rest_framework.authentication import TokenAuthentication
        return [TokenAuthentication()]

    # -- helpers ---------------------------------------------------------

    @staticmethod
    def _resolve_version(raw: str):
        """``docver:vvl.<pk>`` → VvlDocumentVersion or None."""
        parsed = parse_vvl_id(raw or '')
        if not parsed or parsed[0] != 'docver':
            return None
        try:
            pk = int(parsed[1].rsplit('.', 1)[-1])
        except (ValueError, IndexError):
            return None
        return (VvlDocumentVersion.objects
                .select_related('document')
                .filter(pk=pk)
                .first())

    def _authorize(self, request, version):
        """None if allowed, else error Response.

        Indexer identity: ``access.can_index`` (spark_eligible + READY).
        Delegated user: ``access.can_read`` — denials collapse to the same
        404 as unknown versions (no existence oracle).
        """
        if getattr(request, 'vvl_indexer', False):
            if not access.indexing_eligible(version):
                return _err('forbidden',
                            'document version is not eligible for indexing',
                            status.HTTP_403_FORBIDDEN)
            return None
        user = getattr(request, 'vvl_user', None)
        decision = access.can_read(
            user, version.document, version, surface='retrieval')
        if decision.deny:
            return _err('not_found', 'document version not found',
                        status.HTTP_404_NOT_FOUND)
        return None

    # -- handler ---------------------------------------------------------

    def get(self, request, document_version_id):
        artifact = (request.query_params.get('artifact') or 'canonical')
        if artifact not in SUPPORTED_ARTIFACTS:
            return _err('invalid_request',
                        f'artifact must be one of '
                        f'{sorted(SUPPORTED_ARTIFACTS)}',
                        status.HTTP_400_BAD_REQUEST)

        version = self._resolve_version(document_version_id)
        if version is None:
            return _err('not_found', 'document version not found',
                        status.HTTP_404_NOT_FOUND)

        auth_err = self._authorize(request, version)
        if auth_err is not None:
            return auth_err

        if version.status != VvlDocumentVersion.Status.READY:
            return _err('version_unavailable',
                        'canonical artifact is only available for ready '
                        'document versions',
                        status.HTTP_409_CONFLICT)

        row = (VvlCanonicalDocument.objects
               .filter(version=version)
               .order_by('-created_at')
               .first())
        if row is None:
            return _err('canonical_unavailable',
                        'no canonical document stored for this version',
                        status.HTTP_404_NOT_FOUND)

        canonical = row.canonical_json
        declared_schema = canonical.get('schema') if isinstance(canonical, dict) else None
        if declared_schema != SUPPORTED_SCHEMA:
            return _err('canonical_unavailable',
                        f'unsupported canonical schema {declared_schema!r}',
                        status.HTTP_404_NOT_FOUND)

        # Integrity: the stored hash must match both the DB column and a
        # fresh recomputation over the payload — never serve drifted
        # canonical content to the indexer.
        doc_block = canonical.get('document') or {}
        inline_hash = doc_block.get('canonical_document_hash')
        computed = hashing.canonical_document_hash(canonical)
        if (computed != row.canonical_document_hash
                or (inline_hash and inline_hash != row.canonical_document_hash)):
            logger.error(
                'vvl canonical integrity failure version=%s row_hash=%s '
                'computed=%s inline=%s',
                version.pk, row.canonical_document_hash, computed, inline_hash)
            return _err('integrity_error',
                        'canonical artifact failed integrity verification',
                        status.HTTP_500_INTERNAL_SERVER_ERROR)

        response = JsonResponse(canonical, safe=False)
        response['X-VVL-Canonical-Hash'] = row.canonical_document_hash
        response['X-VVL-Schema-Version'] = row.schema_version
        response['X-VVL-Document-Version-Id'] = f'docver:vvl.{version.pk}'
        response['Cache-Control'] = 'private, no-store'
        return response
