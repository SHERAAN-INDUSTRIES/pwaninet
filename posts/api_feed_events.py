"""VREA-01 WP-A telemetry ingest endpoint (API-CONTRACTS §2).

POST /api/v1/social/feed/events/

Session-authenticated batched client telemetry. Consent is checked before
any row is written; ingestion uses the canonical PostgreSQL
INSERT ... ON CONFLICT ... RETURNING path in ``recommendations.services.events``.
"""

import json
import logging

from django.views.decorators.http import require_http_methods

from pwaninet.api_bootstrap import _auth_gate
from users.api_auth import _error, _json

from recommendations.services import events as events_service
from recommendations.services.events import IngestError

logger = logging.getLogger(__name__)

MAX_BODY_BYTES = events_service.MAX_BODY_BYTES


def _parse_payload(request):
    """Accept JSON bodies and the pagehide sendBeacon form payload."""
    form_payload = None
    if request.POST and 'payload' in request.POST:
        form_payload = request.POST.get('payload')
    if form_payload is not None:
        try:
            return json.loads(form_payload)
        except (ValueError, TypeError):
            raise IngestError('validation_failed', 'Invalid JSON payload.', 400)
    raw = request.body or b''
    try:
        text = raw.decode('utf-8')
    except UnicodeDecodeError:
        raise IngestError('validation_failed', 'Payload must be UTF-8 JSON.', 400)
    try:
        return json.loads(text or '{}')
    except (ValueError, TypeError):
        raise IngestError('validation_failed', 'Invalid JSON payload.', 400)


@require_http_methods(['POST'])
def feed_events(request):
    denied = _auth_gate(request)
    if denied is not None:
        return denied

    if len(request.body or b'') > MAX_BODY_BYTES:
        return _error(
            'payload_too_large',
            'Telemetry batch exceeds the 64KB body cap.',
            status=413,
        )

    try:
        data = _parse_payload(request)
        payload = events_service.ingest_events(request.user, data)
    except IngestError as exc:
        response = _error(exc.code, exc.message, status=exc.status)
        if exc.retry_after:
            response['Retry-After'] = str(exc.retry_after)
        return response

    response = _json(payload, status=202)
    response['Cache-Control'] = 'private, no-store'
    return response
