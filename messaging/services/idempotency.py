"""
VCHAT-05B — server-side send idempotency for ``temp_id`` retries.

Clients generate a ``temp_id`` per outgoing message/batch and may retry when
the acknowledgement is lost. Without server dedupe a retry after commit
creates duplicate messages. This module uses the existing ``PendingMessage``
table (unique ``temp_id``, ``server_message_id``, ``media_metadata``) as the
idempotency ledger, scoped by ``{user_id}:{conversation_id}:{temp_id}``.

Semantics:
- first request            -> register 'sending', proceed, commit 'sent' + ids
- retry after commit       -> replay the originally created messages
- retry while in-flight    -> 409 (client retries later)
- retry after failure      -> ledger row dropped, request proceeds fresh
"""

import hashlib
import logging

from django.db import IntegrityError
from django.utils import timezone

from ..models import Message, PendingMessage

logger = logging.getLogger(__name__)

# PendingMessage.temp_id is unique + max_length=100; namespace keys keep the
# dedupe account/conversation-scoped as required.
_KEY_MAX_LEN = 90


def _scope_key(user_id: int, conversation_id: int, temp_id: str) -> str:
    raw = f'{user_id}:{conversation_id}:{temp_id}'
    if len(raw) <= _KEY_MAX_LEN:
        return raw
    return 'h:' + hashlib.sha256(raw.encode('utf-8')).hexdigest()[:60]


def lookup_send(user, conversation, temp_id):
    """Return the ledger row for this send attempt, or None."""
    if not temp_id:
        return None
    return PendingMessage.objects.filter(
        temp_id=_scope_key(user.id, conversation.id, temp_id)
    ).first()


def committed_messages(pending):
    """Message rows recorded by a committed send, oldest first."""
    ids = (pending.media_metadata or {}).get('message_ids') or []
    if not ids and pending.server_message_id:
        ids = [pending.server_message_id]
    if not ids:
        return []
    return list(Message.objects.filter(id__in=ids).order_by('id'))


def begin_send(user, conversation, temp_id, message_type='media'):
    """Claim the idempotency slot for a new send.

    Returns ``(pending, replay_messages, conflict)``:
    - ``replay_messages`` non-empty -> already committed; return them as-is.
    - ``conflict`` True -> same temp_id currently in-flight; ask client to retry.
    - otherwise ``pending`` is the claimed ledger row (or None when no
      temp_id was supplied).
    """
    if not temp_id:
        return None, [], False

    key = _scope_key(user.id, conversation.id, temp_id)
    pending = PendingMessage.objects.filter(temp_id=key).first()
    if pending is not None:
        if pending.status == 'sent':
            return pending, committed_messages(pending), False
        if pending.status == 'sending':
            return pending, [], True
        # failed/abandoned -> reclaim the slot
        pending.delete()

    try:
        pending = PendingMessage.objects.create(
            temp_id=key,
            user=user,
            conversation=conversation,
            message_type=(message_type or 'media')[:20],
            status='sending',
        )
    except IntegrityError:
        # Lost a create race — re-read the winner's state.
        pending = PendingMessage.objects.filter(temp_id=key).first()
        if pending is not None and pending.status == 'sent':
            return pending, committed_messages(pending), False
        return pending, [], True
    return pending, [], False


def commit_send(pending, message_ids):
    """Mark the ledger row committed with the created message ids."""
    if pending is None:
        return
    ids = [int(i) for i in (message_ids or []) if i]
    pending.status = 'sent'
    pending.server_message_id = ids[0] if ids else None
    pending.media_metadata = {'message_ids': ids}
    pending.synced_at = timezone.now()
    pending.sent_at = timezone.now()
    pending.save(update_fields=[
        'status', 'server_message_id', 'media_metadata', 'synced_at', 'sent_at',
    ])


def abort_send(pending):
    """Drop the ledger row when the send failed before any commit."""
    if pending is None:
        return
    try:
        pending.delete()
    except Exception:
        logger.debug('[IDEMPOTENCY] abort delete failed for %s', pending.temp_id)
