"""Authenticated adapters for the reusable call service."""
import hashlib
import logging
import re
import uuid
from functools import wraps

from django.conf import settings
from django.db import transaction
from django.db.models import Prefetch
from django.utils import timezone
from rest_framework import serializers
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import APIException, Throttled
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from . import media, services
from .models import Call, CallParticipant
from .throttling import CallStartThrottle

logger = logging.getLogger(__name__)

# VCHAT-05H WP1 — sanitized request correlation. The React client sends a
# client-generated X-Request-ID on every API call; echo it back (validated)
# so support can join client traces to backend logs. Anything unexpected is
# replaced with a fresh id — header content is never trusted verbatim.
_REQUEST_ID_RE = re.compile(r'^[A-Za-z0-9_-]{1,80}$')


def request_id(request):
    rid = request.META.get('HTTP_X_REQUEST_ID', '')
    return rid if _REQUEST_ID_RE.match(rid) else uuid.uuid4().hex[:12]


def result(request, data, status=200):
    response = Response(data, status=status)
    response['Cache-Control'] = 'private, no-store'
    response['X-Request-ID'] = request_id(request)
    return response


def json_errors(view):
    """VCHAT-05H WP3 — calling endpoints never return Django's HTML 500.

    Expected failures (DRF APIException subclasses: 400/403/404/409/429/503)
    propagate to the normal DRF handler untouched. Only unexpected
    exceptions are converted to a structured JSON 500 that is logged with
    the request correlation id — the failure stays visible, it is not
    hidden or converted into a fake success.
    """
    @wraps(view)
    def inner(request, *args, **kwargs):
        try:
            return view(request, *args, **kwargs)
        except APIException:
            raise
        except Exception:
            rid = request_id(request)
            logger.exception(
                'Calling API failure request_id=%s method=%s path=%s',
                rid, request.method, request.path)
            response = Response({
                'detail': 'The call service hit an unexpected error.',
                'code': 'call_internal_error',
                'request_id': rid,
            }, status=500)
            response['Cache-Control'] = 'private, no-store'
            response['X-Request-ID'] = rid
            return response
    return inner


class StartInput(serializers.Serializer):
    conversation_id = serializers.IntegerField(min_value=1)


class ActionInput(serializers.Serializer):
    action = serializers.ChoiceField(choices=['ringing', 'accept', 'decline', 'cancel', 'leave'])


def device_key(request):
    credential = str(request.auth) if request.auth else request.session.session_key
    if not credential:
        from rest_framework.exceptions import PermissionDenied
        raise PermissionDenied('An authenticated session or API token is required.')
    return hashlib.sha256(credential.encode()).hexdigest()


@api_view(['GET', 'POST'])
@permission_classes([IsAuthenticated])
@json_errors
def collection(request):
    if request.method == 'POST':
        media.require_configured()
        # Call-scoped initiation throttle; raises Throttled (429) when the
        # per-account rate is exceeded. Hang-up/decline actions are not
        # throttled so users can always terminate calls safely.
        throttle = CallStartThrottle()
        if not throttle.allow_request(request, collection):
            raise Throttled(wait=throttle.wait(),
                            detail='Too many call attempts. Please try again later.')
        data = StartInput(data=request.data)
        data.is_valid(raise_exception=True)
        call = services.start(data.validated_data['conversation_id'], request.user, device_key(request))
        return result(request, services.snapshot(call), 201)
    if not settings.CALLING_ENABLED:
        return result(request, {'calls': []})
    calls = Call.objects.filter(
        participants__user=request.user, status__in=services.OPEN,
        conversation__members__user=request.user,
    ).exclude(status='inviting', expires_at__lte=timezone.now()).order_by('-created_at')
    calls = calls.prefetch_related(Prefetch(
        'participants',
        queryset=CallParticipant.objects.select_related('user').order_by('user_id'),
    ))[:20]
    return result(request, {'calls': [services.snapshot(call) for call in calls]})


@api_view(['GET', 'POST'])
@permission_classes([IsAuthenticated])
@json_errors
def detail(request, call_id):
    if request.method == 'POST':
        data = ActionInput(data=request.data)
        data.is_valid(raise_exception=True)
        call = services.transition(call_id, request.user, device_key(request), data.validated_data['action'])
        return result(request, services.snapshot(call))
    with transaction.atomic():
        call, _ = services.owned_call(call_id, request.user)
        return result(request, services.snapshot(call))


@api_view(['POST'])
@permission_classes([IsAuthenticated])
@json_errors
def connection(request, call_id):
    with transaction.atomic():
        call, participant = services.owned_call(call_id, request.user)
        if call.status not in services.OPEN or participant.status != 'accepted':
            raise services.Conflict({'detail': 'This call is no longer available for connection.', 'code': 'call_not_active'})
        if participant.answered_by != device_key(request):
            raise services.Conflict({'detail': 'This call belongs to another device session.', 'code': 'answered_elsewhere'})
        return result(request, media.connection_details(call, participant))
