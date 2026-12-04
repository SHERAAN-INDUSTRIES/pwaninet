"""
SARA capability endpoint (SP-RI04-A, contract 2.0).

Thin authenticated adapter over SaraCapabilityService. The endpoint accepts a
capability name in the path and a JSON payload body; it returns the
CapabilityResponseEnvelope produced by the service. All
identity/authorization is server-derived — model-supplied principal or
consent fields are rejected by the service layer.

Transport notes (see docs/implementation/sp-ri04-a/coordination/):
- Capability id travels in the URL path; the body is the capability payload
  (equivalent to ``CapabilityRequestEnvelope.payload``).
- ``contract_version`` may be supplied in the payload or via the
  ``X-SARA-Contract-Version`` header; negotiation is fail-closed.
- ``X-Request-ID`` / ``X-Correlation-ID`` headers are normalized into the
  contract ``req:``/``corr:`` namespaces.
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
    'cursor_expired': status.HTTP_400_BAD_REQUEST,
    'unsupported_version': status.HTTP_400_BAD_REQUEST,
    'version_unavailable': status.HTTP_404_NOT_FOUND,
    'not_found': status.HTTP_404_NOT_FOUND,
    'forbidden': status.HTTP_403_FORBIDDEN,
    'unauthenticated': status.HTTP_401_UNAUTHORIZED,
    'authorization_expired': status.HTTP_403_FORBIDDEN,
    'consent_revoked': status.HTTP_403_FORBIDDEN,
    'upstream_unavailable': status.HTTP_503_SERVICE_UNAVAILABLE,
    'embedding_unavailable': status.HTTP_503_SERVICE_UNAVAILABLE,
    'budget_exceeded': status.HTTP_429_TOO_MANY_REQUESTS,
    'cancelled': 499,
}


class SaraCapabilityView(APIView):
    """POST /api/pwanimate/sara/capabilities/<capability>/"""

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, capability):
        if not getattr(settings, 'PWANIMATE_HYBRID_RETRIEVAL_ENABLED', True):
            return Response({
                'contract_version': '2.0',
                'capability': capability,
                'request_id': 'req:unavailable',
                'status': 'error',
                'error': {'code': 'upstream_unavailable',
                          'message': 'hybrid retrieval is disabled',
                          'retryable': False, 'details': {}},
            }, status=status.HTTP_503_SERVICE_UNAVAILABLE)

        payload = request.data if isinstance(request.data, dict) else {}
        request_id = request.headers.get('X-Request-ID', '')
        correlation_id = request.headers.get('X-Correlation-ID', '')
        offered_version = (
            request.headers.get('X-SARA-Contract-Version', '')
            or payload.get('contract_version'))
        session_id = None
        try:
            session = getattr(request, 'session', None)
            session_id = getattr(session, 'session_key', None) if session else None
        except Exception:  # noqa: BLE001
            session_id = None

        service = SaraCapabilityService()
        envelope = service.execute(
            capability, payload, request.user,
            request_id=request_id, correlation_id=correlation_id,
            session_id=session_id,
            offered_contract_version=offered_version or None)

        http_status = status.HTTP_200_OK
        if envelope.get('status') == 'error':
            code = (envelope.get('error') or {}).get('code', 'internal')
            http_status = _ERROR_HTTP.get(code, status.HTTP_500_INTERNAL_SERVER_ERROR)
        return Response(envelope, status=http_status)
