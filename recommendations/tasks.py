"""VREA-01 Celery tasks — WP-0 scope.

``purge_user_telemetry`` is wired now but inert until WP-A/WP-B create the
telemetry tables: it deletes only models that actually exist, so it is safe
to run against the current schema. Explicit user controls
(``AuthorPreference``, ``HiddenPost``, ``HiddenAuthor``) are never touched —
they are user-set preferences, not telemetry (DATA-MODEL §4.2).
"""

import logging

from celery import shared_task

logger = logging.getLogger(__name__)

# Telemetry/derived tables owned by the recommendations app. Each entry is
# (app_label, model_name, extra_filters). Models that do not exist yet are
# skipped, so this task is correct both before and after WP-A/WP-B land.
_TELEMETRY_MODELS = (
    ('recommendations', 'PostEngagementEvent', {}),
    ('recommendations', 'UserAuthorAffinity', {}),
    ('recommendations', 'UserTopicAffinity', {}),
    ('recommendations', 'UserFormatAffinity', {}),
    ('recommendations', 'UserCommunityAffinity', {}),
    # Implicit negatives only — explicit negatives are user controls (§4.2).
    ('recommendations', 'UserNegativePreference', {'source': 'implicit'}),
    ('recommendations', 'FeedSession', {}),
)

_REDIS_KEY_PATTERNS = (
    'recs:session:{uid}:*',
    'recs:user:{uid}:*',
    'recs:consent:{uid}',
)

_DELETE_BATCH = 5000


def _delete_matching(model, filters):
    """Batched delete; returns rows removed."""
    qs = model.objects.filter(**filters)
    total = 0
    while True:
        pks = list(qs.values_list('pk', flat=True)[:_DELETE_BATCH])
        if not pks:
            break
        total += model.objects.filter(pk__in=pks).delete()[0]
    return total


def purge_user_telemetry_records(user_id):
    """Delete all recommendation telemetry/derived artefacts for a user.

    Safe to call before WP-A/WP-B: missing tables are skipped, Redis is
    best-effort, and explicit user preferences are never deleted.
    """
    from django.apps import apps

    deleted = {}
    for app_label, model_name, extra in _TELEMETRY_MODELS:
        try:
            model = apps.get_model(app_label, model_name)
        except LookupError:
            continue
        filters = {'user_id': user_id}
        filters.update(extra)
        try:
            deleted[f'{app_label}.{model_name}'] = _delete_matching(model, filters)
        except Exception:
            logger.exception(
                'recommendations: purge failed for %s.%s user=%s',
                app_label, model_name, user_id,
            )
            deleted[f'{app_label}.{model_name}'] = 'error'

    redis_deleted = 0
    try:
        from pwaninet import redis_client
        client = redis_client.get_redis_client()
        for pattern in _REDIS_KEY_PATTERNS:
            for key in client.scan_iter(match=pattern.format(uid=user_id)):
                client.delete(key)
                redis_deleted += 1
    except Exception:
        logger.warning(
            'recommendations: Redis purge failed for user %s (DB purge unaffected)',
            user_id,
        )

    logger.info(
        'recommendations: purge_user_telemetry user=%s deleted=%s redis_keys=%s',
        user_id, deleted, redis_deleted,
    )
    return {'user_id': user_id, 'deleted': deleted, 'redis_keys_deleted': redis_deleted}


@shared_task(bind=True, max_retries=3, default_retry_delay=30)
def purge_user_telemetry(self, user_id):
    """Async entry point — enqueued by the consent endpoint on withdrawal."""
    return purge_user_telemetry_records(user_id)
