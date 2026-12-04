"""
SARA capability endpoint (RAG-I02-A).

Thin authenticated adapter over SaraCapabilityService. The endpoint accepts a
capability name in the path and a JSON payload body conforming to the SARA-C01
capability request schema; it returns the CapabilityResponseEnvelope produced by
the service. All identity/authorization is server-derived — model-supplied
principal or consent fields are rejected by the service layer.
"""

import logging

from django.conf import settings
from rest_framework import permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView

from pwanimate.retrieval.capabilities.service import SaraCapabilityService

logger = logging.getLogger(__name__)

_ERROR_HTTP = {
    'invalid_request': status.HTTP_400_BAD_REQUEST,
    'invalid_cursor': status.HTTP_400_BAD_REQUEST,
    'not_found': status.HTTP_404_NOT_FOUND,
    'forbidden': status.HTTP_403_FORBIDDEN,
    'unavailable': status.HTTP_503_SERVICE_UNAVAILABLE,
}


class SaraCapabilityView(APIView):
    """POST /api/pwanimate/sara/capabilities/<capability>/"""

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, capability):
        if not getattr(settings, 'PWANIMATE_HYBRID_RETRIEVAL_ENABLED', True):
            return Response({
                'contract_version': '1.0',
                'capability': capability,
                'status': 'error',
                'error': {'code': 'unavailable',
                          'message': 'hybrid retrieval is disabled',
                          'retryable': False, 'details': {}},
            }, status=status.HTTP_503_SERVICE_UNAVAILABLE)

        payload = request.data if isinstance(request.data, dict) else {}
        request_id = request.headers.get('X-Request-ID', '')
        correlation_id = request.headers.get('X-Correlation-ID', '')

        service = SaraCapabilityService()
        envelope = service.execute(
            capability, payload, request.user,
            request_id=request_id, correlation_id=correlation_id)

        http_status = status.HTTP_200_OK
        if envelope.get('status') == 'error':
            code = (envelope.get('error') or {}).get('code', 'internal')
            http_status = _ERROR_HTTP.get(code, status.HTTP_500_INTERNAL_SERVER_ERROR)
        return Response(envelope, status=http_status)
