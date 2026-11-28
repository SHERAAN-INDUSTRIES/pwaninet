"""Asynchronous embedding task for approved Spark personal memory."""

import logging

from celery import shared_task

logger = logging.getLogger(__name__)


@shared_task(
    bind=True,
    max_retries=5,
    default_retry_delay=60,
    acks_late=True,
    reject_on_worker_lost=True,
    queue="docs_queue",
    name="pwanimate.tasks.memory_embeddings.embed_personal_memory",
)
def embed_personal_memory(self, fact_id, source_version=None):
    """Embed one approved fact; stale revisions and revoked consent are no-ops."""
    from pwanimate.services.memory_embeddings import MemoryEmbeddingService

    result = MemoryEmbeddingService.embed_fact(fact_id, source_version)
    if result.get("retry"):
        countdown = min(3600, 30 * (2 ** min(self.request.retries, 6)))
        raise self.retry(countdown=countdown)
    return result
