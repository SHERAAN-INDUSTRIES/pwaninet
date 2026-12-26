from django.conf import settings
from django.db import models


class RecommendationConsent(models.Model):
    """VREA-01 WP-0 telemetry consent state (DATA-MODEL §2.10).

    Fail-closed: ``telemetry`` defaults to False and no behavioural row may
    be written for a user without ``telemetry=True`` and ``withdrawn_at``
    unset. The legal default for users with no row is a founder decision
    (D11) and is configurable via ``RECS_CONSENT_DEFAULT_TELEMETRY`` —
    it ships disabled so collection can never start accidentally.
    """

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='recommendation_consent',
    )
    telemetry = models.BooleanField(default=False)
    consented_at = models.DateTimeField(null=True, blank=True)
    withdrawn_at = models.DateTimeField(null=True, blank=True)
    policy_version = models.CharField(max_length=16, blank=True, default='')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Recommendation Consent'
        verbose_name_plural = 'Recommendation Consents'

    def __str__(self):
        return f'RecommendationConsent(user={self.user_id}, telemetry={self.telemetry})'
