"""LiveKit webhook endpoint: signature-verified, replay-safe reconciliation.

LiveKit Cloud signs each webhook JWT with the project API secret; the token
carries a sha256 of the raw body which WebhookReceiver validates. Events are
deduplicated through the shared cache and every handler re-checks the
authoritative Django call state under a row lock, so duplicates, retries and
out-of-order delivery are all no-ops.
"""
import hashlib
import logging
import uuid

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt

from . import media, services
from .models import Call

logger = logging.getLogger(__name__)

_DEDUPE_TTL = 3600
_RECONCILE_DEBOUNCE = 30
_ROOM_PREFIX = 'call_'

_receiver = None


def _get_receiver():
    global _receiver
    if _receiver is None:
        from livekit.api import TokenVerifier, WebhookReceiver
        _receiver = WebhookReceiver(TokenVerifier(
            settings.LIVEKIT_API_KEY, settings.LIVEKIT_API_SECRET))
    return _receiver


def _call_id_for_room(room_name):
    if not room_name or not room_name.startswith(_ROOM_PREFIX):
        return None
    try:
        return uuid.UUID(hex=room_name[len(_ROOM_PREFIX):])
    except (ValueError, AttributeError):
        return None


def _dedupe(event):
    """True when this event was already processed. Falls open (processes the
    event) if the cache is unavailable — handlers are idempotent anyway."""
    key = f'calling:lkwh:{event.id or hashlib.sha256(repr(event).encode()).hexdigest()[:32]}'
    try:
        return not cache.add(key, 1, timeout=_DEDUPE_TTL)
    except Exception:
        logger.exception('LiveKit webhook dedupe cache failed')
        return False


def _trigger_reconcile(call_id):
    """Debounced opportunistic reconciliation after media presence changes."""
    try:
        if cache.add(f'calling:lkwh:recon:{call_id}', 1, timeout=_RECONCILE_DEBOUNCE):
            services.reconcile_active_call(call_id)
    except Exception:
        logger.exception('LiveKit webhook reconcile trigger failed for call %s', call_id)


def _handle_room_finished(call_id):
    """The LiveKit room is gone for good (empty timeout or deletion): an
    accepted call can no longer have media, so end it through the state
    machine. Inviting calls never owned media and are left to expiry."""
    with transaction.atomic():
        call = Call.objects.select_for_update().filter(
            pk=call_id, status=Call.Status.ACTIVE).first()
        if call is not None:
            services.finish(call, Call.Status.ENDED)


def _handle_participant_joined(call):
    """A participant joined the room of a terminal call: a stale (<=120 s)
    join token is being reused after termination. Delete the room again so
    the rejoin cannot establish media."""
    if media.delete_room(call.room_name):
        Call.objects.filter(pk=call.pk).update(media_cleanup_pending=False)


def dispatch(event):
    """Route a verified WebhookEvent. Always safe to call twice."""
    room_name = event.room.name if event.room else ''
    call_id = _call_id_for_room(room_name)
    if call_id is None:
        return 'ignored-room'
    if _dedupe(event):
        return 'duplicate'

    kind = event.event
    if kind == 'room_finished':
        _handle_room_finished(call_id)
        return 'room-finished'
    if kind == 'participant_joined':
        call = Call.objects.filter(pk=call_id).first()
        if call is not None and call.status not in services.OPEN:
            _handle_participant_joined(call)
        elif call is not None:
            _trigger_reconcile(call_id)
        return 'participant-joined'
    if kind in ('participant_left', 'participant_connection_aborted'):
        _trigger_reconcile(call_id)
        return 'participant-left'
    return 'ignored-event'


@csrf_exempt
def livekit_webhook(request):
    """POST-only endpoint. Authentication is the LiveKit JWT signature; there
    is intentionally no session auth or CSRF token because LiveKit Cloud is
    the caller."""
    if request.method != 'POST':
        return JsonResponse({'detail': 'Method not allowed.'}, status=405)
    if not all((settings.LIVEKIT_API_KEY, settings.LIVEKIT_API_SECRET)):
        return JsonResponse({'detail': 'Webhook is not configured.'}, status=503)
    auth_token = request.headers.get('Authorization', '')
    try:
        event = _get_receiver().receive(request.body.decode('utf-8'), auth_token)
    except Exception:
        logger.warning('Rejected LiveKit webhook with invalid signature')
        return JsonResponse({'detail': 'Invalid signature.'}, status=400)
    try:
        outcome = dispatch(event)
    except Exception:
        logger.exception('LiveKit webhook processing failed')
        # 200 anyway: LiveKit retries on non-2xx, and every handler is
        # idempotent — a retry cannot make state worse, but a 500 loop can.
        return JsonResponse({'detail': 'Accepted.'}, status=200)
    return JsonResponse({'detail': 'Accepted.', 'result': outcome}, status=200)
