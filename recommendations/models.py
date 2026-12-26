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


class PostEngagementEvent(models.Model):
    """VREA-01 WP-A durable behavioural event log (DATA-MODEL §2.1).

    PostgreSQL is the authority. ``event_id`` is the client/server generated
    idempotency key and is DB-enforced unique; ingestion uses a parameterised
    multi-row ``INSERT ... ON CONFLICT (event_id) DO NOTHING RETURNING`` so
    accepted/deduped counts are exact. Consent is checked at ingest: no row
    is written for an unconsented or withdrawn user.
    """

    SOURCE_CLIENT = 'client'
    SOURCE_SERVER = 'server'
    SOURCE_CHOICES = [
        (SOURCE_CLIENT, 'Client'),
        (SOURCE_SERVER, 'Server'),
    ]

    # Client telemetry (observational, non-authoritative — A2 trust tier).
    CLIENT_EVENT_TYPES = (
        'impression',
        'watch_start',
        'watch_25',
        'watch_50',
        'watch_95',
        'watch_complete',
        'replay',
        'skip_fast',
        'profile_tap',
        'dwell',
    )
    # Server-authoritative social mutations (A1 trust tier).
    SERVER_EVENT_TYPES = (
        'like',
        'comment',
        'repost',
        'share_dm',
        'share_external',
        'follow_from_post',
        'not_interested',
        'save',
        'hide',
    )
    EVENT_TYPE_CHOICES = [
        (event_type, event_type)
        for event_type in (*CLIENT_EVENT_TYPES, *SERVER_EVENT_TYPES)
    ]

    id = models.BigAutoField(primary_key=True)
    event_id = models.UUIDField(unique=True, db_index=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        db_index=True,
        related_name='post_engagement_events',
    )
    post = models.ForeignKey(
        'posts.Post',
        on_delete=models.CASCADE,
        db_index=True,
        related_name='engagement_events',
    )
    event_type = models.CharField(max_length=32, choices=EVENT_TYPE_CHOICES, db_index=True)
    source = models.CharField(max_length=8, choices=SOURCE_CHOICES, default=SOURCE_CLIENT)
    session_id = models.CharField(max_length=36, null=True, blank=True, db_index=True)
    playback_id = models.CharField(max_length=64, null=True, blank=True, db_index=True)
    value = models.FloatField(null=True, blank=True)
    metadata = models.JSONField(default=dict, blank=True)
    occurred_at = models.DateTimeField(db_index=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        verbose_name = 'Post Engagement Event'
        verbose_name_plural = 'Post Engagement Events'
        indexes = [
            models.Index(fields=['user', 'occurred_at'], name='recs_ev_user_occ_idx'),
            models.Index(fields=['post', 'event_type', 'occurred_at'], name='recs_ev_post_type_occ_idx'),
            models.Index(fields=['event_type', 'occurred_at'], name='recs_ev_type_occ_idx'),
            models.Index(fields=['session_id', 'occurred_at'], name='recs_ev_session_occ_idx'),
            models.Index(fields=['user', 'created_at'], name='recs_ev_user_created_idx'),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(value__isnull=True) | models.Q(value__gte=0),
                name='recs_ev_value_nonnegative',
            ),
        ]

    def __str__(self):
        return f'PostEngagementEvent({self.event_type} user={self.user_id} post={self.post_id})'
