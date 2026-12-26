"""VREA-01 WP-0 recommendation-privacy consent endpoints (API-CONTRACTS §6).

Mounted at ``/api/v1/social/privacy/recommendations/``. Consent is
fail-closed: enabling telemetry requires an explicit ``telemetry: true``
plus the current ``policy_version``; disabling is always allowed and
triggers the telemetry purge workflow.
"""

import logging

from django.views.decorators.http import require_http_methods

from pwaninet.api_bootstrap import _auth_gate
from users.api_auth import _body, _error, _json

from .services import consent as consent_service

logger = logging.getLogger(__name__)


def _valid_policy_version(value):
    return isinstance(value, str) and value == consent_service.CURRENT_POLICY_VERSION


@require_http_methods(['GET', 'PUT'])
def recommendation_consent(request):
    denied = _auth_gate(request)
    if denied is not None:
        return denied

    if request.method == 'GET':
        return _json(consent_service.consent_payload(request.user))

    data = _body(request)
    telemetry = data.get('telemetry')
    if not isinstance(telemetry, bool):
        return _error(
            'validation_failed',
            'telemetry must be a boolean.',
            status=400,
            fields={'telemetry': ['Must be true or false.']},
        )

    if telemetry:
        # Explicit consent must reference the privacy notice version the
        # user actually saw. A missing or stale version cannot enable
        # collection — this is the fail-closed gate (D11 pending).
        policy_version = data.get('policy_version')
        if not _valid_policy_version(policy_version):
            return _error(
                'unsupported_policy_version',
                'A current policy_version is required to enable telemetry.',
                status=400,
            )
    else:
        policy_version = data.get('policy_version')
        if policy_version is not None and not _valid_policy_version(policy_version):
            return _error(
                'unsupported_policy_version',
                'Unknown policy_version.',
                status=400,
            )

    payload, withdrawn = consent_service.set_consent(
        request.user, telemetry=telemetry, policy_version=policy_version,
    )

    if withdrawn:
        # Withdrawal is effective immediately at the ingest boundary
        # (consent cache already invalidated); purge runs async.
        from .tasks import purge_user_telemetry
        try:
            purge_user_telemetry.delay(request.user.pk)
        except Exception:
            logger.exception(
                'recommendations: failed to enqueue purge_user_telemetry for user %s',
                request.user.pk,
            )

    return _json(payload)
