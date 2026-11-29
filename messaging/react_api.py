"""
VCH-01 — additive JSON contracts for the React messaging client.

These endpoints mirror the data the Django templates assemble inline
(build_user_conversation_data, get_conversation_media_items, followed-user
search) so the React shell can consume the same authoritative state without
parsing HTML partials. All access checks reuse groups.services.chat_service
and the existing serializers; nothing here weakens authorization.
"""

import json

from django.contrib.auth.decorators import login_required
from django.db import models
from django.db.models import Count, IntegerField, Q, Case, When
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.http import require_GET

from groups.services.chat_service import accessible_conversations
from .models import Conversation, ConversationMember, Message, MessageAttachment
from .serializers import MessageSerializer
from .views import build_user_conversation_data, get_conversation_media_items


def _json(payload, status=200):
    return JsonResponse(payload, status=status, safe=not isinstance(payload, list))


def _member_state(conversation, user):
    return next((m for m in conversation.members.all() if m.user_id == user.id), None)


def _partner_for(conversation, user):
    if conversation.type != Conversation.DIRECT:
        return None
    member = next((m for m in conversation.members.all() if m.user_id != user.id), None)
    return member.user if member else None


def _partner_relationship(request_user, partner):
    if partner is None:
        return 'Connected on vasto'
    try:
        from users.models import Follow
        pairs = set(
            Follow.objects.filter(
                Q(follower=request_user, followed=partner)
                | Q(follower=partner, followed=request_user)
            ).values_list('follower_id', 'followed_id')
        )
        if (request_user.id, partner.id) in pairs and (partner.id, request_user.id) in pairs:
            return 'Mutual Follower'
    except Exception:
        pass
    if getattr(request_user, 'course_id', None) and request_user.course_id == getattr(partner, 'course_id', None):
        return 'Classmate'
    return 'Connected on vasto'


def _chat_user_payload(user, cache=None):
    """ChatUserSerializer-equivalent dict without per-instance DRF overhead.

    VPERF-E: the conversations list builds ~100 serializer instances per
    request and DRF ``get_fields()`` introspection dominated wall time.
    This emits the identical field set — verified against
    ``ChatUserSerializer`` output — and memoizes per request so repeated
    members across conversations serialize once.
    """
    if user is None:
        return None
    if cache is not None and user.pk in cache:
        return cache[user.pk]
    from pwaninet.default_assets import resolve_avatar
    url = resolve_avatar(user, bundled_default=False)['url']
    payload = {
        'id': user.pk,
        'username': user.username,
        'first_name': user.first_name,
        'second_name': user.second_name,
        'last_name': user.last_name,
        'profile_pic': url,
        'profile_pic_url': url,
        'is_online': bool(user.is_online),
    }
    if cache is not None:
        cache[user.pk] = payload
    return payload


def _conversation_payload(item, user, user_cache=None):
    conv = item['conversation']
    member = _member_state(conv, user)
    partner = _partner_for(conv, user)
    last = conv.last_message
    payload = {
        'id': conv.id,
        'type': conv.type,
        'name': conv.name or '',
        'is_encrypted': bool(getattr(conv, 'is_encrypted', False)),
        'created_at': conv.created_at.isoformat() if conv.created_at else None,
        'updated_at': conv.updated_at.isoformat() if conv.updated_at else None,
        'unread_count': item['unread_count'],
        'is_pinned': item['is_pinned'],
        'is_muted': bool(member and member.is_muted),
        'read_status': item['read_status'],
        'preview': item['preview'],
        'last_message': MessageSerializer(last, context={'request': None}).data if last else None,
        'last_message_at': (last.created_at.isoformat() if last and last.created_at else
                            (conv.updated_at.isoformat() if conv.updated_at else None)),
        'members': [
            {'id': m.id, 'user': _chat_user_payload(m.user, user_cache),
             'is_muted': bool(m.is_muted), 'is_pinned': bool(m.is_pinned)}
            for m in conv.members.all()
        ],
        'partner': _chat_user_payload(partner, user_cache),
        'partner_relationship': _partner_relationship(user, partner) if partner else None,
        'member_count': len(conv.members.all()),
    }
    return payload


@login_required
@require_GET
def react_conversations(request):
    """Conversation list payload for the React chat sidebar."""
    active = request.GET.get('active')
    data = build_user_conversation_data(request.user, active_conversation_id=active)
    user_cache = {}
    return _json({'conversations': [
        _conversation_payload(item, request.user, user_cache) for item in data
    ]})


@login_required
@require_GET
def react_contacts(request):
    """Followed users, unmessaged friends and suggestions for the new-chat modal."""
    from users.models import User, Follow
    from users.services.friend_suggestion_service import get_friend_suggestions_for_user

    q = (request.GET.get('q') or '').strip()
    followed = User.objects.filter(
        follower_relationships__follower=request.user
    ).exclude(id=request.user.id).distinct()
    if q:
        followed = followed.filter(
            Q(username__icontains=q) | Q(first_name__icontains=q) | Q(last_name__icontains=q)
        )

    conv_data = build_user_conversation_data(request.user)
    existing_direct = set()
    for item in conv_data:
        conv = item['conversation']
        if conv.type == Conversation.DIRECT:
            for m in conv.members.all():
                if m.user_id != request.user.id:
                    existing_direct.add(m.user_id)

    suggested = list(get_friend_suggestions_for_user(request.user, limit=10))
    if existing_direct:
        suggested = [u for u in suggested if getattr(u, 'id', None) not in existing_direct]

    user_cache = {}
    return _json({
        'users': [_chat_user_payload(u, user_cache) for u in followed[:50]],
        'unmessaged': [
            _chat_user_payload(u, user_cache)
            for u in followed.exclude(id__in=existing_direct)[:50]
        ],
        'suggested': [_chat_user_payload(u, user_cache) for u in suggested],
        'existing_direct_user_ids': sorted(existing_direct),
        'following_ids': sorted(
            Follow.objects.filter(follower=request.user).values_list('followed_id', flat=True)
        ),
    })


def _relationship_ids(request_user):
    """Follow/conversation relationship sets for discovery ranking (VCHAT-05B).

    Returns (mutual_ids, following_ids, conversed_ids). Bounded by the
    requester's own social graph — never the whole user table.
    """
    from users.models import Follow
    following_ids = set(
        Follow.objects.filter(follower=request_user)
        .values_list('followed_id', flat=True)
    )
    followed_by_ids = set(
        Follow.objects.filter(followed=request_user)
        .values_list('follower_id', flat=True)
    )
    mutual_ids = following_ids & followed_by_ids

    conversed_ids = set()
    for item in build_user_conversation_data(request_user):
        conv = item['conversation']
        if conv.type == Conversation.DIRECT:
            for m in conv.members.all():
                if m.user_id != request_user.id:
                    conversed_ids.add(m.user_id)
    return mutual_ids, following_ids, conversed_ids


def _relationship_for(user_id, mutual_ids, following_ids, conversed_ids):
    if user_id in mutual_ids:
        return 'friend'
    if user_id in following_ids:
        return 'following'
    if user_id in conversed_ids:
        return 'contact'
    return 'user'


@login_required
@require_GET
def react_contact_discovery(request):
    """VCHAT-05B (WP18): discoverable-user search for the new-chat modal.

    Searches all privacy-discoverable accounts — not only followed users —
    using the authoritative ``apply_user_discovery_exclusions`` filter
    (active accounts, self, bidirectional blocks, hidden authors, author
    preferences, profile_privacy levels). Results are ranked friends →
    following → existing contacts → other users, with stable offset
    pagination and a per-user rate limit.

    Discovery never grants permission to start a conversation; the existing
    conversation-creation endpoint remains the authorization boundary.
    """
    from users.models import User
    from users.services.privacy import apply_user_discovery_exclusions
    from messaging.throttling import UserDiscoveryThrottle

    throttle = UserDiscoveryThrottle()
    if not throttle.allow_request(request, None):
        return _json({'error': 'rate_limited', 'detail': 'Too many discovery requests.'}, status=429)

    q = (request.GET.get('q') or '').strip()
    try:
        page = max(1, int(request.GET.get('page', 1)))
    except (ValueError, TypeError):
        page = 1
    try:
        page_size = min(50, max(1, int(request.GET.get('page_size', 20))))
    except (ValueError, TypeError):
        page_size = 20

    mutual_ids, following_ids, conversed_ids = _relationship_ids(request.user)

    qs = apply_user_discovery_exclusions(User.objects.all(), viewer=request.user)
    if q:
        qs = qs.filter(
            Q(username__icontains=q)
            | Q(first_name__icontains=q)
            | Q(second_name__icontains=q)
            | Q(last_name__icontains=q)
        )

    # Rank: friends, then users the requester follows, then existing direct
    # contacts, then everyone else. Stable tiebreak on username/id.
    qs = qs.annotate(
        rel_rank=Case(
            When(id__in=mutual_ids, then=0),
            When(id__in=following_ids, then=1),
            When(id__in=conversed_ids, then=2),
            default=3,
            output_field=IntegerField(),
        )
    ).order_by('rel_rank', 'username', 'id')

    total = qs.count()
    offset = (page - 1) * page_size
    page_users = list(qs[offset:offset + page_size])

    user_cache = {}
    results = []
    for u in page_users:
        payload = _chat_user_payload(u, user_cache)
        payload['relationship'] = _relationship_for(u.id, mutual_ids, following_ids, conversed_ids)
        payload['has_conversation'] = u.id in conversed_ids
        results.append(payload)

    has_next = offset + page_size < total
    return _json({
        'results': results,
        'count': total,
        'page': page,
        'page_size': page_size,
        'has_next': has_next,
        'next_page': page + 1 if has_next else None,
    })


@login_required
@require_GET
def react_presence_snapshot(request):
    """VCHAT-05B: authorized initial presence snapshot for avatar surfaces.

    ``GET /messaging/v1/react/presence/?ids=1,2,3`` returns online state only
    for users the requester has a relationship with (shared direct/group
    conversation or follow in either direction). Blocked, deactivated and
    unrelated accounts are omitted — absent ids mean "unknown", never
    "offline". Presence itself is Redis heartbeat state, never the stale
    ``user.is_online`` DB flag.
    """
    from users.models import Follow
    from messaging.presence import PresenceService

    raw = request.GET.get('ids', '')
    ids = []
    for part in raw.split(',')[:100]:
        part = part.strip()
        if part.isdigit():
            ids.append(int(part))
    ids = [i for i in dict.fromkeys(ids) if i != request.user.id]
    if not ids:
        return _json({'presence': {}})

    _, following_ids, conversed_ids = _relationship_ids(request.user)
    followed_by_ids = set(
        Follow.objects.filter(followed=request.user)
        .values_list('follower_id', flat=True)
    )
    allowed = following_ids | followed_by_ids | conversed_ids

    from users.models import Block
    blocked = set(
        Block.objects.filter(blocker=request.user).values_list('blocked_id', flat=True)
    ) | set(
        Block.objects.filter(blocked=request.user).values_list('blocker_id', flat=True)
    )

    presence = {}
    for uid in ids:
        if uid not in allowed or uid in blocked:
            continue
        info = PresenceService.get_presence_info(uid)
        last_seen = info.get('last_seen')
        presence[str(uid)] = {
            'online': bool(info.get('is_online')),
            'last_seen': last_seen.isoformat() if hasattr(last_seen, 'isoformat') else last_seen,
        }
    return _json({'presence': presence})


@login_required
@require_GET
def react_conversation_detail(request, conversation_id):
    """Header/detail payload for one conversation (partner, members, state)."""
    conv = get_object_or_404(
        accessible_conversations(request.user).prefetch_related(
            models.Prefetch('members', queryset=ConversationMember.objects.select_related('user'))
        ),
        id=conversation_id,
        members__user=request.user,
    )
    member = _member_state(conv, request.user)
    partner = _partner_for(conv, request.user)
    return _json({
        'conversation': _conversation_payload({
            'conversation': conv,
            'unread_count': 0,
            'is_pinned': bool(member and member.is_pinned),
            'read_status': None,
            'preview': None,
        }, request.user),
        'partner_online': False,
    })


@login_required
@require_GET
def react_conversation_media(request, conversation_id):
    """JSON variant of the media/docs/audio/links right rail."""
    conv = get_object_or_404(
        accessible_conversations(request.user),
        id=conversation_id,
        members__user=request.user,
    )
    media_type = request.GET.get('type', 'media')
    if media_type not in ('media', 'docs', 'audio', 'links'):
        media_type = 'media'
    try:
        page = max(1, int(request.GET.get('page', 1)))
    except (ValueError, TypeError):
        page = 1
    items, has_next = get_conversation_media_items(conv, media_type, page=page, page_size=24)
    return _json({'items': items, 'has_next': has_next, 'next_page': page + 1 if has_next else None})


@login_required
@require_GET
def react_unread_count(request):
    """Total unread message count for badges."""
    from django.db.models import Count
    from django.db.models.functions import Coalesce
    total = Message.objects.filter(
        conversation__in=accessible_conversations(request.user),
        conversation__members__user=request.user,
        is_deleted=False,
    ).exclude(sender=request.user).filter(
        Q(conversation__members__user=request.user,
          conversation__members__last_read_message__isnull=True)
        | Q(id__gt=Coalesce('conversation__members__last_read_message_id', models.Value(0)))
    ).distinct().count()
    return _json({'count': total})


@login_required
@require_GET
def react_message_search(request):
    """In-conversation message search (text content)."""
    conv_id = request.GET.get('conversation')
    q = (request.GET.get('q') or '').strip()
    if not conv_id or not q:
        return _json({'results': []})
    conv = get_object_or_404(
        accessible_conversations(request.user), id=int(conv_id), members__user=request.user,
    )
    msgs = (
        Message.objects.filter(conversation=conv, is_deleted=False, content__icontains=q)
        .exclude(content='')
        .select_related('sender')
        .prefetch_related('attachments', 'reactions__user', 'link_preview')
        .order_by('-created_at')[:50]
    )
    for m in msgs:
        m.conversation = conv
    return _json({'results': MessageSerializer(msgs, many=True, context={'request': request}).data})
