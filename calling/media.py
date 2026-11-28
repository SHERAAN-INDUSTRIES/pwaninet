"""LiveKit boundary. No client-visible secrets or arbitrary room selection."""
import logging
from datetime import timedelta

from asgiref.sync import async_to_sync
from django.conf import settings
from rest_framework.exceptions import APIException

logger = logging.getLogger(__name__)


class CallingUnavailable(APIException):
    status_code = 503
    default_detail = 'Voice calling is not configured.'


def require_configured():
    if not settings.CALLING_ENABLED or not all((
        settings.LIVEKIT_URL, settings.LIVEKIT_API_KEY, settings.LIVEKIT_API_SECRET,
    )):
        raise CallingUnavailable()


def connection_details(call, participant):
    require_configured()
    from livekit import api

    token = (api.AccessToken(settings.LIVEKIT_API_KEY, settings.LIVEKIT_API_SECRET)
             .with_identity(str(participant.pk))
             .with_ttl(timedelta(seconds=120))
             .with_grants(api.VideoGrants(
                 room_join=True, room=call.room_name, can_publish=True,
                 can_subscribe=True, can_publish_data=False,
                 can_publish_sources=['microphone'], can_update_own_metadata=False,
             )).to_jwt())
    return {'server_url': settings.LIVEKIT_URL, 'participant_token': token}


def _timeout_seconds():
    return getattr(settings, 'CALLING_LIVEKIT_TIMEOUT_SECONDS', 5.0)


def _livekit_client():
    import aiohttp
    from livekit.api import LiveKitAPI

    return LiveKitAPI(
        settings.LIVEKIT_URL, settings.LIVEKIT_API_KEY, settings.LIVEKIT_API_SECRET,
        timeout=aiohttp.ClientTimeout(total=_timeout_seconds()),
    )


def room_participant_count(room_name):
    """Connected participants in a LiveKit room.

    Returns an int (0 when the room does not exist or is empty) or None when
    LiveKit cannot be reached — callers must treat None as 'unknown', not as
    'empty', and fall back to signaling heartbeats.
    """
    if not all((settings.LIVEKIT_URL, settings.LIVEKIT_API_KEY,
                settings.LIVEKIT_API_SECRET)):
        return None

    async def _count():
        from livekit.api.room_service import ListParticipantsRequest
        async with _livekit_client() as livekit:
            response = await livekit.room.list_participants(
                ListParticipantsRequest(room=room_name))
            return len(response.participants)

    try:
        return async_to_sync(_count)()
    except Exception:
        logger.exception('LiveKit participant lookup failed for room %s', room_name)
        return None


def delete_room(room_name):
    """Delete a LiveKit room, disconnecting every participant.

    Best-effort and bounded by CALLING_LIVEKIT_TIMEOUT_SECONDS. Returns True
    on success (including 'room already gone'), False on failure so callers
    can schedule a retry. Deleting a room does NOT revoke already-issued
    join tokens; callers must re-check call state before minting new ones.
    """
    if not all((settings.LIVEKIT_URL, settings.LIVEKIT_API_KEY,
                settings.LIVEKIT_API_SECRET)):
        return False

    async def _delete():
        from livekit.api.room_service import DeleteRoomRequest
        async with _livekit_client() as livekit:
            await livekit.room.delete_room(DeleteRoomRequest(room=room_name))

    try:
        async_to_sync(_delete)()
        return True
    except Exception as exc:
        # A missing room is already in the desired end state.
        try:
            from livekit.api.twirp_client import TwirpError, TwirpErrorCode
            if isinstance(exc, TwirpError) and exc.code == TwirpErrorCode.NOT_FOUND:
                return True
        except Exception:
            pass
        logger.exception('LiveKit room deletion failed for room %s', room_name)
        return False
