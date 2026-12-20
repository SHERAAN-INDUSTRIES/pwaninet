"""Idle-conversation summarization for the personalized Spark empty state."""

import logging
import time
from typing import Any, Dict

from celery import shared_task
from django.db.models import F, Max, Q
from django.utils import timezone

logger = logging.getLogger(__name__)

IDLE_MINUTES = 10
BATCH_LIMIT = 25
INTER_CALL_DELAY_SECONDS = 0.5
# Only chats inside the empty-state recency window can ever be offered, so
# the sweep skips older conversations entirely.
RECENT_DAYS = 14


@shared_task(name="pwanimate.tasks.empty_state.summarize_idle_conversations", max_retries=0)
def summarize_idle_conversations() -> Dict[str, Any]:
    """
    Periodic sweep: summarize conversations idle for ~IDLE_MINUTES whose
    stored summary is older than their last message.

    Runs on Celery Beat; per-user generation failures are logged and skipped
    so one bad conversation never blocks the batch.
    """
    from pwanimate.models import PwanimateConversation
    from pwanimate.services.conversation_summary import summarize_conversation

    cutoff = timezone.now() - timezone.timedelta(minutes=IDLE_MINUTES)
    candidates = (
        PwanimateConversation.objects
        .annotate(last_message_at=Max("messages__created_at"))
        .filter(last_message_at__lte=cutoff)
        .filter(last_message_at__gte=timezone.now() - timezone.timedelta(days=RECENT_DAYS))
        .filter(
            Q(summarized_at__isnull=True)
            | Q(summarized_at__lt=F("last_message_at"))
        )
        .exclude(user__pwanimate_preferences__personalize_home=False)
        # Most recently active first: a user's latest chats reach the empty
        # state long before stale backlog entries.
        .order_by("-last_message_at")[:BATCH_LIMIT]
    )

    summarized = 0
    failed = 0
    for conversation in candidates:
        try:
            summarize_conversation(conversation)
            summarized += 1
        except Exception:
            failed += 1
            logger.warning(
                "Empty-state summary task failed for conversation %s",
                conversation.pk, exc_info=True,
            )
        time.sleep(INTER_CALL_DELAY_SECONDS)

    return {"candidates": len(candidates), "summarized": summarized, "failed": failed}
