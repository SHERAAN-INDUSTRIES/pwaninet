"""Authoritative call transitions. HTTP and future native adapters share these rules."""
import logging
import time
from datetime import timedelta

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework.exceptions import APIException, NotFound, PermissionDenied, Throttled

from messaging.models import Conversation, Message
from users.models import Block
from . import media
from .models import Call, CallParticipant
from .identity import display_name

logger = logging.getLogger(__name__)
OPEN = [Call.Status.INVITING, Call.Status.ACTIVE]


def _setting(name, default):
    return getattr(settings, name, default)


def abandon_seconds():
    return _setting('CALLING_ABANDON_SECONDS', 180)


def recall_cooldown_seconds():
    return _setting('CALLING_RECALL_COOLDOWN_SECONDS', 120)


def _cooldown_key(caller_id, peer_id):
    return f'calling:cooldown:{caller_id}:{peer_id}'


def _recall_cooldown_wait(caller_id, peer_id):
    """Seconds until a declined/missed cooldown expires, or None."""
    deadline = cache.get(_cooldown_key(caller_id, peer_id))
    if not deadline:
        return None
    remaining = float(deadline) - time.time()
    return max(0, int(remaining + 0.999)) if remaining > 0 else None


def _set_recall_cooldown(caller_id, peer_id):
    """Best-effort per-recipient cooldown after a declined/missed call."""
    seconds = recall_cooldown_seconds()
    try:
        cache.set(_cooldown_key(caller_id, peer_id), time.time() + seconds,
                  timeout=seconds + 30)
    except Exception:
        logger.exception('Call cooldown write failed for %s -> %s', caller_id, peer_id)


class Conflict(APIException):
    status_code = 409
    default_detail = 'This call action is no longer available.'


def _participant_avatar_url(user):
    """VPERF-01C: shared avatar resolution for call participant payloads."""
    from pwaninet.default_assets import resolve_avatar
    return resolve_avatar(user, bundled_default=False)['url']


def _participants(call):
    """Ordered participants, using the prefetch cache when the caller supplied one."""
    if 'participants' in getattr(call, '_prefetched_objects_cache', {}):
        return call.participants.all()
    return call.participants.select_related('user').order_by('user_id')


def snapshot(call):
    return {
        'id': str(call.pk), 'conversation_id': call.conversation_id,
        'caller_id': call.caller_id, 'status': call.status, 'revision': call.revision,
        'created_at': call.created_at.isoformat(), 'expires_at': call.expires_at.isoformat(),
        'accepted_at': call.accepted_at.isoformat() if call.accepted_at else None,
        'ended_at': call.ended_at.isoformat() if call.ended_at else None,
        'participants': [
            {'id': str(p.pk), 'user_id': p.user_id, 'status': p.status,
             'display_name': display_name(p.user),
             'avatar_url': _participant_avatar_url(p.user)}
            for p in _participants(call)
        ],
    }


def publish(call):
    """Best-effort live hint; clients recover authoritative state over HTTP.

    This is deliberately not a background/closed-app push delivery mechanism.
    """
    payload = snapshot(call)
    user_ids = list(call.participants.values_list('user_id', flat=True))

    def send():
        try:
            layer = get_channel_layer()
            for user_id in user_ids:
                async_to_sync(layer.group_send)(f'notifications_{user_id}', {
                    'type': 'call_update', 'call': payload,
                })
        except Exception:
            logger.exception('Call event delivery failed for call %s', call.pk)
    transaction.on_commit(send)


def authorize(call, user):
    participant = call.participants.filter(user=user).first()
    if participant is None:
        raise NotFound()
    if not call.conversation.members.filter(user=user).exists():
        raise PermissionDenied('Conversation membership is required.')
    ids = list(call.participants.values_list('user_id', flat=True))
    if Block.objects.filter(
        Q(blocker_id=call.caller_id, blocked_id__in=ids) |
        Q(blocked_id=call.caller_id, blocker_id__in=ids)
    ).exists():
        raise PermissionDenied('This call is unavailable.')
    return participant


def finish(call, status):
    """Terminal transition. Re-locks the row so every caller (HTTP action,
    reconciliation task, webhook, management command) serializes on it and
    call-history creation stays idempotent. Returns the authoritative instance."""
    with transaction.atomic():
        call = Call.objects.select_for_update().get(pk=call.pk)
        if call.status not in OPEN:
            return call
        call.status = status
        call.ended_at = timezone.now()
        call.revision += 1
        # Media cleanup is always required on termination; the flag lets the
        # reconciliation task retry if the immediate dispatch fails.
        call.media_cleanup_pending = True
        call.save(update_fields=['status', 'ended_at', 'revision',
                                 'media_cleanup_pending'])
        call.participants.filter(status__in=['invited', 'ringing']).update(
            status='missed' if status == 'missed' else 'cancelled')
        call.participants.filter(status='accepted').update(status='left')
        # The caller owns the bubble, independently of who hangs up.
        message = Message.objects.create(
            conversation=call.conversation, sender=call.caller,
            message_type='voice_call', content={
                'ended': 'Voice call', 'missed': 'Missed voice call',
                'declined': 'Declined voice call', 'cancelled': 'Cancelled voice call',
            }.get(status, 'Voice call'),
        )
        call.history_message = message
        call.save(update_fields=['history_message'])
        call.conversation.save()
        if status in (Call.Status.DECLINED, Call.Status.MISSED):
            peer_id = call.participants.exclude(
                user_id=call.caller_id).values_list('user_id', flat=True).first()
            if peer_id:
                _set_recall_cooldown(call.caller_id, peer_id)
        def deliver_history():
            try:
                from messaging.serializers import MessageSerializer
                from messaging.services.chat_notification_service import ChatNotificationService
                async_to_sync(get_channel_layer().group_send)(f'chat_{call.conversation_id}', {
                    'type': 'chat_message', 'message': MessageSerializer(message).data,
                })
                ChatNotificationService.notify_new_message(message)
            except Exception:
                logger.exception('Call history delivery failed for call %s', call.pk)
        def dispatch_media_cleanup():
            try:
                from .tasks import cleanup_call_media
                cleanup_call_media.delay(str(call.pk))
            except Exception:
                logger.exception('Call media cleanup dispatch failed for call %s', call.pk)
        transaction.on_commit(deliver_history)
        transaction.on_commit(dispatch_media_cleanup)
        publish(call)
        return call


def expire(call):
    if call.status == Call.Status.INVITING and call.expires_at <= timezone.now():
        return finish(call, Call.Status.MISSED)
    return call


def _heartbeat_stale(call, cutoff):
    """True when no participant has signaled within the abandon window."""
    return not call.participants.filter(last_seen_at__gte=cutoff).exists()


def reconcile_active_call(call_id):
    """Reap one active call whose participants vanished without `leave`.

    A call is only ended when every participant heartbeat is stale beyond
    CALLING_ABANDON_SECONDS AND LiveKit reports no connected participants in
    the room (or LiveKit is unreachable, in which case dead signaling plus
    unverifiable media is treated as abandoned). LiveKit presence overrides a
    stale heartbeat so refreshes, network switches and suspended tabs that
    still hold a media connection are not falsely terminated.
    """
    call = Call.objects.filter(pk=call_id, status=Call.Status.ACTIVE).first()
    if call is None:
        return 'not-active'
    cutoff = timezone.now() - timedelta(seconds=abandon_seconds())
    if not _heartbeat_stale(call, cutoff):
        return 'alive'
    if media.room_participant_count(call.room_name):
        return 'alive-media'
    with transaction.atomic():
        locked = Call.objects.select_for_update().filter(
            pk=call_id, status=Call.Status.ACTIVE).first()
        if locked is None:
            return 'terminal'
        if not _heartbeat_stale(locked, cutoff):
            return 'alive'
        finish(locked, Call.Status.ENDED)
    return 'ended'


def reconcile_stale_active_calls(user_ids):
    """Lazy counterpart of the periodic reaper, used by start() so an
    abandoned call cannot block a new one until the next beat tick."""
    cutoff = timezone.now() - timedelta(seconds=abandon_seconds())
    candidates = CallParticipant.objects.filter(
        user_id__in=user_ids, call__status=Call.Status.ACTIVE,
    ).values('call_id')
    fresh = CallParticipant.objects.filter(
        call_id__in=candidates, last_seen_at__gte=cutoff,
    ).values('call_id')
    stale_ids = Call.objects.filter(pk__in=candidates).exclude(
        pk__in=fresh).values_list('pk', flat=True)
    for call_id in stale_ids:
        reconcile_active_call(call_id)


def start(conversation_id, user, device):
    # Phase 1 — unlocked reads + network reconciliation. LiveKit presence
    # checks inside reconcile_stale_active_calls are synchronous network
    # I/O (bounded by CALLING_LIVEKIT_TIMEOUT_SECONDS) and must never run
    # while holding conversation/user row locks, or a slow LiveKit stalls
    # every concurrent call operation on those rows.
    conversation = Conversation.objects.filter(pk=conversation_id).first()
    if not conversation or not conversation.members.filter(user=user).exists():
        raise NotFound()
    # Participant model supports groups; invitation policy is intentionally direct-only for now.
    if conversation.type != Conversation.DIRECT or conversation.group_id is not None:
        raise Conflict('Group calling is not enabled yet.')
    ids = sorted(conversation.members.values_list('user_id', flat=True))
    if len(ids) != 2:
        raise Conflict('A direct call requires exactly two conversation members.')
    reconcile_stale_active_calls(ids)
    # Phase 2 — locked create. Membership and openness are re-validated
    # inside the transaction because reconciliation may have changed state.
    with transaction.atomic():
        conversation = Conversation.objects.select_for_update().filter(pk=conversation_id).first()
        if not conversation or not conversation.members.filter(user=user).exists():
            raise NotFound()
        # Stable user locking serializes starts across different conversations on PostgreSQL.
        list(get_user_model().objects.select_for_update().filter(pk__in=ids).order_by('pk'))
        stale_ids = CallParticipant.objects.filter(user_id__in=ids).values('call_id')
        for stale in Call.objects.select_for_update().filter(
            pk__in=stale_ids, status='inviting', expires_at__lte=timezone.now(),
        ).order_by('pk'):
            expire(stale)
        if CallParticipant.objects.filter(user_id__in=ids, call__status__in=OPEN).exists():
            raise Conflict('A participant is already in a call.')
        if Block.objects.filter(blocker_id__in=ids, blocked_id__in=ids).exists():
            raise PermissionDenied('This call is unavailable.')
        peer_id = ids[0] if ids[1] == user.pk else ids[1]
        wait = _recall_cooldown_wait(user.pk, peer_id)
        if wait:
            raise Throttled(wait=wait, detail='Please wait before calling this person again.')
        call = Call.objects.create(
            conversation=conversation, caller=user,
            expires_at=timezone.now() + timedelta(seconds=settings.CALLING_RING_SECONDS),
        )
        CallParticipant.objects.bulk_create([
            CallParticipant(call=call, user_id=uid,
                            status='accepted' if uid == user.pk else 'invited',
                            answered_by=device if uid == user.pk else '') for uid in ids
        ])
        publish(call)
        return call


def owned_call(call_id, user):
    call = Call.objects.select_for_update().filter(pk=call_id).first()
    if not call:
        raise NotFound()
    participant = authorize(call, user)
    call = expire(call)
    participant.refresh_from_db()
    if call.status in OPEN:
        # Authorized polling/actions double as the liveness heartbeat the
        # reconciliation task uses to detect abandoned calls.
        participant.last_seen_at = timezone.now()
        participant.save(update_fields=['last_seen_at'])
    return call, participant


@transaction.atomic
def transition(call_id, user, device, action):
    call, participant = owned_call(call_id, user)
    # Return terminal state to dismiss stale notifications without resurrecting a call.
    if call.status not in OPEN:
        return call
    if action == 'ringing':
        if user.pk == call.caller_id or participant.status not in ['invited', 'ringing']:
            raise Conflict()
        if participant.status == 'ringing':
            return call
        participant.status = 'ringing'
    elif action == 'accept':
        if user.pk == call.caller_id:
            raise Conflict('Only the invited participant can accept.')
        if participant.status == 'accepted':
            if participant.answered_by != device:
                raise Conflict({'detail': 'This call was answered on another device.', 'code': 'answered_elsewhere'})
            return call
        if user.pk == call.caller_id or participant.status not in ['invited', 'ringing']:
            raise Conflict()
        participant.status = 'accepted'
        participant.answered_by = device
        call.status = Call.Status.ACTIVE
        call.accepted_at = timezone.now()
    elif action == 'decline':
        if user.pk == call.caller_id or participant.status not in ['invited', 'ringing']:
            raise Conflict()
        participant.status = 'declined'
        participant.save(update_fields=['status'])
        call = finish(call, Call.Status.DECLINED)
        return call
    elif action == 'cancel':
        if user.pk != call.caller_id or call.status != Call.Status.INVITING:
            raise Conflict()
        call = finish(call, Call.Status.CANCELLED)
        return call
    elif action == 'leave':
        if participant.status != 'accepted' or participant.answered_by != device:
            raise Conflict()
        call = finish(call, Call.Status.ENDED if call.status == 'active' else Call.Status.CANCELLED)
        return call
    else:
        raise Conflict()
    participant.save(update_fields=['status', 'answered_by'])
    call.revision += 1
    call.save(update_fields=['status', 'accepted_at', 'revision'])
    publish(call)
    return call
