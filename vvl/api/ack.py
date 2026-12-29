"""Spark ingestion ack endpoint — contract §5.2 / example §6.

``POST /api/v1/vvl/spark/ingestion/ack`` — service credential only (the
indexer identity; no delegation header required or accepted). Writes
ONLY ``VvlSparkIngestionState`` fields. Idempotent on
``(document_version_id, index_version_id)``.

Contract request fields: ``document_version_id``,
``canonical_document_hash``, ``index_version_id``,
``status ∈ {partial, complete, failed, gone}``, ``indexed_elements``,
``chunks``, ``embedded_chunks``, ``failed_embeddings``, ``indexed_at``,
``error {class,message,retryable}``. Response:
``{ack_id, recorded, state}``.
"""

import hashlib
import logging

from django.utils import timezone
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from ..models import VvlDocumentVersion, VvlSparkIngestionState
from .permissions import IsVvlSparkService

logger = logging.getLogger(__name__)

# Contract §5.2 status vocabulary → internal AckStatus.
ACK_STATUS_MAP = {
    'partial': VvlSparkIngestionState.AckStatus.PARTIAL,
    'complete': VvlSparkIngestionState.AckStatus.ACKED,
    'failed': VvlSparkIngestionState.AckStatus.FAILED,
    'gone': VvlSparkIngestionState.AckStatus.GONE,
}

_DIAGNOSTIC_FIELDS = (
    'indexed_elements', 'chunks', 'embedded_chunks', 'failed_embeddings',
    'indexed_at',
)


def _ack_id(version: VvlDocumentVersion, idxver: str) -> str:
    """Deterministic ack identity — stable across duplicate deliveries so
    retries return the same ``ack_id`` (idempotency)."""
    digest = hashlib.sha256(
        f'{version.pk}:{idxver}'.encode('utf-8')).hexdigest()
    return f'ack:vvl.{digest[:26].upper()}'


class VvlIngestionAckView(APIView):
    permission_classes = [IsVvlSparkService]
    authentication_classes = []

    def get_authenticators(self):
        from rest_framework.authentication import TokenAuthentication
        return [TokenAuthentication()]

    def _err(self, code, message, http):
        return Response({'error': {'code': code, 'message': message}},
                        status=http)

    def post(self, request):
        payload = request.data if isinstance(request.data, dict) else {}
        version_id = payload.get('document_version_id')
        idxver = (payload.get('index_version_id') or '').strip()
        ack_status = payload.get('status')
        canonical_hash = (payload.get('canonical_document_hash') or '').strip()
        error = payload.get('error')

        if not version_id or not isinstance(version_id, str):
            return self._err('invalid_request',
                             'document_version_id required',
                             status.HTTP_400_BAD_REQUEST)
        if not idxver:
            return self._err('invalid_request',
                             'index_version_id required',
                             status.HTTP_400_BAD_REQUEST)
        if ack_status not in ACK_STATUS_MAP:
            return self._err('invalid_request',
                             'status must be one of '
                             f'{sorted(ACK_STATUS_MAP)}',
                             status.HTTP_400_BAD_REQUEST)
        if not canonical_hash:
            return self._err('invalid_request',
                             'canonical_document_hash required',
                             status.HTTP_400_BAD_REQUEST)

        # Resolve docver:vvl.<pk>
        try:
            pk = int(str(version_id).rsplit('.', 1)[-1])
            version = VvlDocumentVersion.objects.get(pk=pk)
        except (VvlDocumentVersion.DoesNotExist, ValueError):
            return self._err('not_found', 'unknown document_version_id',
                             status.HTTP_404_NOT_FOUND)

        # The ack must correspond to the announced canonical content —
        # this is the drift-detection field (contract §5.2).
        if (not version.canonical_document_hash
                or canonical_hash != version.canonical_document_hash):
            return self._err('hash_mismatch',
                             'canonical_document_hash does not match the '
                             'announced version hash',
                             status.HTTP_409_CONFLICT)

        diagnostics = {k: payload[k] for k in _DIAGNOSTIC_FIELDS
                       if k in payload}
        error_info = error if isinstance(error, dict) else {}
        if error_info:
            diagnostics['error'] = {
                'class': str(error_info.get('class', ''))[:200],
                'message': str(error_info.get('message', ''))[:2000],
                'retryable': bool(error_info.get('retryable', False)),
            }

        state, created = VvlSparkIngestionState.objects.get_or_create(
            version=version, index_version_id=idxver,
            defaults={'ack_status': VvlSparkIngestionState.AckStatus.ANNOUNCED})

        # Idempotent: duplicate acks are no-ops but still return ok.
        state.ack_status = ACK_STATUS_MAP[ack_status]
        state.announced_hash = version.canonical_document_hash
        state.indexed_diagnostics = diagnostics
        state.last_error = str(error_info.get('message', ''))[:2000]
        state.attempt_count += 0 if created else 1
        state.acked_at = timezone.now()
        state.save()

        # Settle the announce ledger row (``index_version_id=''``). A
        # ``complete`` ack means Spark finished the announced content, so
        # the announce is no longer unacked — ``reconcile_ingestion`` keys
        # its stale check off this row and would otherwise re-announce
        # every indexed version on every pass. Non-complete acks leave it
        # ANNOUNCED so a lost/failed ingestion is still retried.
        if ack_status == 'complete':
            announce, _ = VvlSparkIngestionState.objects.get_or_create(
                version=version, index_version_id='',
                defaults={
                    'ack_status': VvlSparkIngestionState.AckStatus.ANNOUNCED,
                    'announced_hash': version.canonical_document_hash,
                    'announced_at': timezone.now(),
                })
            announce.ack_status = VvlSparkIngestionState.AckStatus.ACKED
            announce.announced_hash = version.canonical_document_hash
            announce.acked_at = timezone.now()
            announce.save(update_fields=['ack_status', 'announced_hash',
                                         'acked_at', 'updated_at'])

        ack_id = _ack_id(version, idxver)
        logger.info('vvl spark ack version=%s idxver=%s status=%s ack=%s',
                    version_id, idxver, ack_status, ack_id)
        return Response({
            'ack_id': ack_id,
            'recorded': True,
            'state': state.ack_status,
        })
