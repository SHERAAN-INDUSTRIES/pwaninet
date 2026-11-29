"""
VCHAT-05B — scoped global-presence distribution.

Presence truth lives in ``messaging.presence.PresenceService`` (Redis
heartbeats). This module decides *who may learn* a user's status and emits
the ``user_status`` channel-layer events consumed by
``realtime.consumers.NotificationConsumer``.

Recipient scope (approved): users with an existing relationship to the
subject — shared conversation membership or a follow relationship in either
direction — minus bidirectional blocks and deactivated accounts. Presence is
never broadcast to the whole user base.
"""

import logging
from typing import Iterable, Optional, Set

from asgiref.sync import sync_to_async
from channels.layers import get_channel_layer
from django.contrib.auth import get_user_model

logger = logging.getLogger(__name__)
User = get_user_model()

# Defensive cap so a hyper-connected account cannot fan out unboundedly.
MAX_WATCHERS = 2000


def _compute_presence_watchers(user_id: int) -> Set[int]:
    """User ids allowed to receive ``user_id``'s presence updates.

    Conversation peers + follow graph, excluding the subject, deactivated
    accounts and anyone in a block relationship with the subject.
    Synchronous — call ``get_presence_watchers`` from async contexts.
    """
    from messaging.models import Conversation, ConversationMember
    from users.models import Block, Follow

    watchers = set()

    # Two-step lookup: filtering and valuing across the same multi-valued
    # 'members' relation would only return the subject's own id.
    conv_ids = (
        Conversation.objects
        .filter(members__user_id=user_id)
        .values_list('id', flat=True)
        .distinct()
    )
    watchers.update(
        ConversationMember.objects
        .filter(conversation_id__in=conv_ids)
        .values_list('user_id', flat=True)
    )

    watchers.update(
        Follow.objects.filter(follower_id=user_id).values_list('followed_id', flat=True)
    )
    watchers.update(
        Follow.objects.filter(followed_id=user_id).values_list('follower_id', flat=True)
    )

    watchers.discard(user_id)
    if not watchers:
        return watchers

    watchers = set(
        User.objects.filter(id__in=watchers, is_active=True).values_list('id', flat=True)
    )
    blocked_ids = set(
        Block.objects.filter(blocker_id=user_id).values_list('blocked_id', flat=True)
    ) | set(
        Block.objects.filter(blocked_id=user_id).values_list('blocker_id', flat=True)
    )
    watchers -= blocked_ids

    if len(watchers) > MAX_WATCHERS:
        logger.warning(
            '[PRESENCE] watcher fan-out for user %s capped at %s (had %s)',
            user_id, MAX_WATCHERS, len(watchers),
        )
        watchers = set(sorted(watchers)[:MAX_WATCHERS])
    return watchers


@sync_to_async
def get_presence_watchers(user_id: int) -> Set[int]:
    """Async-safe wrapper around ``_compute_presence_watchers``."""
    return _compute_presence_watchers(user_id)


async def broadcast_user_status(
    user_id: int,
    username: str,
    is_online: bool,
    last_seen: Optional[str] = None,
    watcher_ids: Optional[Iterable[int]] = None,
) -> int:
    """Emit a scoped ``user_status`` event to a user's presence watchers.

    Returns the number of watcher groups notified. Failures are logged and
    swallowed — presence delivery must never break the socket or request
    that triggered it.
    """
    try:
        if watcher_ids is None:
            watcher_ids = await get_presence_watchers(user_id)
        else:
            watcher_ids = list(watcher_ids)
        if not watcher_ids:
            return 0

        layer = get_channel_layer()
        if layer is None:
            return 0

        event = {
            'type': 'user_status',
            'user_id': user_id,
            'username': username,
            'is_online': bool(is_online),
            'last_seen': last_seen,
        }
        for uid in watcher_ids:
            try:
                await layer.group_send(f'notifications_{uid}', event)
            except Exception:
                logger.debug('[PRESENCE] user_status send failed for watcher %s', uid)
        return len(watcher_ids)
    except Exception as e:
        logger.warning('[PRESENCE] broadcast_user_status failed for %s: %s', user_id, e)
        return 0


async def emit_online_transition(user_id: int, username: str) -> int:
    """Broadcast online for ``user_id`` to watchers (fresh heartbeat seen)."""
    return await broadcast_user_status(user_id, username, True, None)


async def emit_offline_transition(user_id: int, username: str, last_seen=None) -> int:
    """Broadcast offline for ``user_id`` to watchers (heartbeat expired)."""
    ls = last_seen.isoformat() if hasattr(last_seen, 'isoformat') else (
        str(last_seen) if last_seen else None
    )
    return await broadcast_user_status(user_id, username, False, ls)
