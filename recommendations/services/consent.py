"""VREA-01 WP-0 consent state helpers (DATA-MODEL §2.10, §4.2; API §6).

Fail-closed by construction: users with no ``RecommendationConsent`` row
are treated as ``telemetry=False`` unless the founder-approved D11 default
(``RECS_CONSENT_DEFAULT_TELEMETRY``) is explicitly enabled. That setting
ships disabled; flipping it is a legal/product decision, not a code change.
"""

import logging

from django.conf import settings
from django.utils import timezone

from ..models import RecommendationConsent

logger = logging.getLogger(__name__)

# Provisional privacy-notice version — pending founder/legal review (D11).
# Bump when the notice copy is approved; enabling consent records this value.
CURRENT_POLICY_VERSION = 'wp0-provisional'

CONSENT_CACHE_TTL = 60 * 60  # 1h — mirrors DATA-MODEL §3 `recs:consent:{uid}`


def _default_telemetry():
    return bool(getattr(settings, 'RECS_CONSENT_DEFAULT_TELEMETRY', False))


def consent_payload(user, row=None):
    """Serialise consent state. ``row`` may be a RecommendationConsent or None."""
    if row is None:
        row = RecommendationConsent.objects.filter(user=user).first()
    if row is None:
        return {
            'telemetry': _default_telemetry(),
            'policy_version': CURRENT_POLICY_VERSION,
            'consented_at': None,
            'withdrawn_at': None,
        }
    return {
        'telemetry': bool(row.telemetry) and row.withdrawn_at is None,
        'policy_version': row.policy_version or CURRENT_POLICY_VERSION,
        'consented_at': row.consented_at.isoformat() if row.consented_at else None,
        'withdrawn_at': row.withdrawn_at.isoformat() if row.withdrawn_at else None,
    }


def telemetry_allowed(user):
    """Ingest-boundary predicate (WP-A will call this per batch).

    True only when a persisted consent row explicitly grants telemetry and
    has not been withdrawn. The configurable default never grants through
    this path — collection always requires a recorded consent row, keeping
    WP-0 fail-closed even if the D11 default is later flipped.
    """
    row = RecommendationConsent.objects.filter(user=user).only(
        'telemetry', 'withdrawn_at').first()
    return bool(row and row.telemetry and row.withdrawn_at is None)


def invalidate_consent_cache(user_id):
    """Drop the 1h Redis consent cache so the ingest fast-path re-reads."""
    try:
        from pwaninet import redis_client
        client = redis_client.get_redis_client()
        client.delete(f'recs:consent:{user_id}')
    except Exception:
        logger.warning('recommendations: consent cache invalidation failed for user %s', user_id)


def set_consent(user, telemetry, policy_version=None):
    """Apply a consent change. Returns (payload, was_withdrawn).

    Enabling records ``consented_at`` and clears ``withdrawn_at``.
    Disabling sets ``telemetry=False`` and stamps ``withdrawn_at``; the
    caller is responsible for enqueuing ``purge_user_telemetry`` when the
    user was previously consented.
    """
    now = timezone.now()
    row, _created = RecommendationConsent.objects.get_or_create(
        user=user,
        defaults={'telemetry': False},
    )
    was_consented = bool(row.telemetry) and row.withdrawn_at is None

    if telemetry:
        row.telemetry = True
        row.consented_at = now
        row.withdrawn_at = None
        if policy_version:
            row.policy_version = policy_version
    else:
        row.telemetry = False
        if row.withdrawn_at is None:
            row.withdrawn_at = now
    row.save()

    invalidate_consent_cache(user.pk)
    return consent_payload(user, row=row), was_consented and not telemetry
