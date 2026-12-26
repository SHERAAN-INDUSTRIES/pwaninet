"""Read/write JSON API for the React Profile experience.

Mirrors the authorization and privacy rules of ``users.views.profile_view``
while returning typed JSON instead of rendered templates. Post payloads reuse
``posts.api_home.serialize_post`` so the React feed cards render identically.

Mounted under ``/api/v1/social/users/`` from ``posts/urls.py``.
"""
import json
import logging

from django.contrib.auth import get_user_model
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.utils.timesince import timesince
from django.views.decorators.http import require_GET, require_http_methods

from pwaninet.api_bootstrap import _auth_gate
from users.api_auth import _error, _json
from users.models import Block, Follow, Pinch, PrivacyLevel
from users.services.privacy import can_view_profile, visible_posts_for
from posts.api_home import serialize_post, _feed_context
from posts.models import Like, Post, Repost, SharedPost
from posts.services.share_service import get_user_received_shares

logger = logging.getLogger('posts.api_profile')

User = get_user_model()

PAGE_SIZE = 10
CONNECTION_PAGE_SIZE = 20

_ROLE_BADGES = {
    'PRESIDENT': {'class': 'bg-danger', 'label': 'President'},
    'DELEGATE': {'class': 'bg-warning', 'label': 'Delegate'},
    'VERIFIED': {'class': 'bg-primary', 'label': 'Verified'},
}

_COLLABORATION_LABELS = {
    'open_to_projects': ('users', 'Open to Projects'),
    'open_to_study_groups': ('library-big', 'Open to Study Groups'),
    'open_to_networking': ('globe', 'Open to Networking'),
    'not_looking': ('user-round-x', 'Not Looking'),
}


def _avatar_url(user):
    """VPERF-01: bundled silver default asset or the authorized,
    content-versioned avatar transport (works for default and uploads)."""
    from pwaninet.default_assets import resolve_avatar
    return resolve_avatar(user)['url']


def _cover_url(user):
    """VPERF-01: custom cover wins; otherwise the persisted bundled default."""
    from pwaninet.default_assets import resolve_cover
    return resolve_cover(user.cover_photo, user, 'profile-cover')


def _person(user, viewer=None, is_following=None):
    """Compact public user card used by connection lists."""
    return {
        'id': str(user.pk),
        'username': user.username,
        'name': user.get_full_name() or user.username,
        'avatar_url': _avatar_url(user),
        'course': getattr(getattr(user, 'course', None), 'name', None),
        'year_level': getattr(getattr(user, 'year', None), 'level', None),
        'global_role': getattr(user, 'global_role', '') or '',
        'is_self': bool(viewer is not None and viewer.pk == user.pk),
        'is_following': bool(is_following) if is_following is not None else False,
    }


def _academic_info(user):
    """Academic details mirroring profile_context_rail.html conditionals."""
    programme = getattr(user, 'programme', None)
    department = getattr(programme, 'department', None) if programme else None
    school = getattr(department, 'school', None) if department else None
    level = getattr(user, 'academic_level', None)
    year = getattr(user, 'academic_year', None)
    legacy_year = getattr(user, 'year', None)
    semester = getattr(user, 'semester', None)
    course = getattr(user, 'course', None)
    institution = getattr(user, 'institution', None)
    return {
        'institution': getattr(institution, 'name', None),
        'programme': getattr(programme, 'name', None) or getattr(programme, 'code', None),
        'department': getattr(department, 'name', None),
        'school': getattr(school, 'name', None),
        'academic_level': getattr(level, 'name', None),
        'academic_level_number': getattr(level, 'number', None),
        'academic_year': getattr(year, 'code', None) or getattr(year, 'name', None),
        'year_level': getattr(legacy_year, 'level', None),
        'semester_number': getattr(semester, 'number', None),
        'course': getattr(course, 'name', None) or (str(course) if course else None),
        'joined': user.date_joined.date().isoformat() if user.date_joined else None,
    }


def _about_info(user):
    links = {
        'github': user.github_url or None,
        'linkedin': user.linkedin_url or None,
        'portfolio': user.portfolio_url or None,
        'twitter': user.twitter_url or None,
    }
    collab = user.collaboration_status or ''
    collab_icon, collab_label = _COLLABORATION_LABELS.get(collab, ('', ''))
    return {
        'headline': user.headline or None,
        'interests': user.interests or None,
        'skills': list(user.skills or []),
        'projects': [
            {
                'title': p.get('title', ''),
                'description': p.get('description', ''),
                'link': p.get('link') or None,
            }
            for p in (user.projects or [])
            if isinstance(p, dict)
        ],
        'links': links,
        'collaboration_status': collab or None,
        'collaboration_label': collab_label or None,
        'collaboration_icon': collab_icon or None,
    }


def _pinch_state(viewer, profile_user):
    """Pinch availability mirroring Pinch.can_pinch plus count payload."""
    if viewer.pk == profile_user.pk:
        return {'can_pinch': False, 'reason': 'self'}
    can, reason = Pinch.can_pinch(viewer, profile_user)
    return {'can_pinch': bool(can), 'reason': None if can else (reason or 'unavailable')}


def _profile_payload(request, profile_user):
    viewer = request.user
    is_own = viewer.pk == profile_user.pk
    blocked = Block.objects.filter(
        Q(blocker_id=viewer.pk, blocked_id=profile_user.pk)
        | Q(blocker_id=profile_user.pk, blocked_id=viewer.pk)
    ).exists()
    is_limited = (
        not is_own
        and profile_user.profile_privacy == PrivacyLevel.PRIVATE
        and not blocked
    )
    can_view = can_view_profile(viewer, profile_user)

    if not can_view and not is_limited:
        # users/private_profile.html equivalent — minimal identity surface.
        return {
            'version': 1,
            'account_id': str(viewer.pk),
            'access': 'private',
            'profile': {
                'id': str(profile_user.pk),
                'username': profile_user.username,
                'name': profile_user.get_full_name() or profile_user.username,
                'avatar_url': _avatar_url(profile_user),
                'profile_privacy': profile_user.profile_privacy,
            },
            'is_following': Follow.objects.filter(
                follower=viewer, followed=profile_user
            ).exists(),
        }

    is_following = Follow.objects.filter(
        follower=viewer, followed=profile_user
    ).exists()
    followers_count = profile_user.follower_relationships.count()
    following_count = profile_user.following_relationships.count()
    total_likes = Like.objects.filter(post__author=profile_user).count()
    repost_count = (
        0
        if is_limited
        else Repost.objects.filter(reposter=profile_user).count()
    )

    pinches_sent = pinches_received = None
    unseen_shared = 0
    if is_own:
        pinches_sent = profile_user.pinches_sent.count()
        pinches_received = profile_user.pinches_received.count()
        unseen_shared = (
            get_user_received_shares(profile_user)
            .filter(is_viewed=False)
            .count()
        )

    existing_conversation_id = None
    if not is_own:
        try:
            from messaging.models import Conversation

            conv = Conversation.get_direct_conversation_between(viewer, profile_user)
            existing_conversation_id = conv.id if conv else None
        except Exception:
            existing_conversation_id = None

    badge = _ROLE_BADGES.get(getattr(profile_user, 'global_role', '') or '')
    cover = _cover_url(profile_user)

    return {
        'version': 1,
        'account_id': str(viewer.pk),
        'access': 'limited' if is_limited else 'full',
        'profile': {
            'id': str(profile_user.pk),
            'username': profile_user.username,
            'name': profile_user.get_full_name() or profile_user.username,
            'first_name': profile_user.first_name or '',
            'avatar_url': _avatar_url(profile_user),
            'cover_url': cover['url'],
            'cover_default_id': cover['default_id'],
            'bio': profile_user.get_display_bio() if not is_limited else None,
            'bio_raw': (profile_user.bio or '') if is_own else None,
            'role_badge': badge,
            'global_role': getattr(profile_user, 'global_role', '') or '',
            'is_own': is_own,
            'is_following': is_following,
            'is_staff': bool(getattr(profile_user, 'is_staff', False)),
            'followers_count': followers_count,
            'following_count': following_count,
            'total_likes': total_likes,
            'repost_count': repost_count,
            'pinches_sent': pinches_sent,
            'pinches_received': pinches_received,
            'unseen_shared_count': unseen_shared,
            'profile_completion': (
                profile_user.profile_completion_percentage if is_own else None
            ),
            'academic': _academic_info(profile_user) if not is_limited else None,
            'about': _about_info(profile_user) if not is_limited else None,
            'pinch': _pinch_state(viewer, profile_user) if not is_own else None,
            'existing_conversation_id': existing_conversation_id,
            'profile_privacy': profile_user.profile_privacy,
        },
    }


def _profile_or_error(request, username):
    """Shared lookup + auth gate for profile-scoped endpoints."""
    denied = _auth_gate(request)
    if denied is not None:
        return None, denied
    profile_user = get_object_or_404(
        User.objects.select_related(
            'programme__department__school',
            'academic_level',
            'academic_year',
            'semester',
            'course__school',
            'year',
            'institution',
        ),
        username=username,
        is_active=True,
    )
    return profile_user, None


def _is_limited(request, profile_user):
    if request.user.pk == profile_user.pk:
        return False
    if profile_user.profile_privacy != PrivacyLevel.PRIVATE:
        return False
    return not Block.objects.filter(
        Q(blocker_id=request.user.pk, blocked_id=profile_user.pk)
        | Q(blocker_id=profile_user.pk, blocked_id=request.user.pk)
    ).exists()


@require_GET
def profile(request, username):
    profile_user, denied = _profile_or_error(request, username)
    if denied is not None:
        return denied
    return _json(_profile_payload(request, profile_user))


def _posts_queryset(request, profile_user):
    from groups.models import Membership, MembershipStatus

    if _is_limited(request, profile_user):
        return Post.objects.none()
    viewer_group_ids = Membership.objects.filter(
        user=request.user, status=MembershipStatus.APPROVED
    ).values_list('group_id', flat=True)
    return (
        visible_posts_for(
            request.user,
            Post.objects.filter(
                author=profile_user, repost_of__isnull=True
            ).filter(Q(group__isnull=True) | Q(group_id__in=viewer_group_ids)),
        )
        .select_related('author', 'group', 'course', 'unit', 'repost_of')
        .prefetch_related('likes', 'images', 'comments')
        .order_by('-created_at')
    )


def _serialize_shared(request, shared_post):
    sharer = shared_post.sharer
    original = shared_post.original_post
    post_payload = None
    if original is not None and visible_posts_for(request.user).filter(
        pk=original.pk
    ).exists():
        post_payload = serialize_post(request.user, original)
    return {
        'id': str(shared_post.pk),
        'share_type': shared_post.share_type,
        'message': shared_post.message or None,
        'created_label': timesince(shared_post.created_at) + ' ago',
        'is_viewed': shared_post.is_viewed,
        'sharer': _person(sharer),
        'shared_to': (
            {'username': shared_post.shared_to.username}
            if shared_post.shared_to
            else None
        ),
        'shared_to_group': (
            {'name': shared_post.shared_to_group.name}
            if shared_post.shared_to_group
            else None
        ),
        'post': post_payload,
        'shared_link': (
            {
                'url': shared_post.shared_link,
                'title': shared_post.shared_link_title,
                'description': shared_post.shared_link_description,
            }
            if shared_post.shared_link
            else None
        ),
    }


def _page_param(request):
    try:
        return max(1, int(request.GET.get('page', '1')))
    except (TypeError, ValueError):
        return 1


@require_GET
def profile_posts(request, username):
    """Paginated profile content: tab=posts|reposts|shared."""
    profile_user, denied = _profile_or_error(request, username)
    if denied is not None:
        return denied
    viewer = request.user
    tab = request.GET.get('tab', 'posts')
    if tab not in ('posts', 'reposts', 'shared'):
        return _error('invalid_tab', 'tab must be posts, reposts or shared.', status=400)
    is_own = viewer.pk == profile_user.pk
    if tab == 'shared' and not is_own:
        return _error('forbidden', 'Shared posts are only visible to the profile owner.', status=403)

    unseen_shared = 0
    if is_own:
        unseen_shared = (
            get_user_received_shares(profile_user).filter(is_viewed=False).count()
        )
        if tab == 'shared':
            # Django marks received shares as viewed when the Shared tab opens.
            get_user_received_shares(profile_user).filter(
                is_viewed=False
            ).update(is_viewed=True)
            unseen_shared = 0

    page = _page_param(request)
    if tab == 'posts':
        paginator = Paginator(_posts_queryset(request, profile_user), PAGE_SIZE)
        posts_page = paginator.get_page(page)
        ctx = _feed_context(viewer, list(posts_page.object_list))
        return _json({
            'version': 1,
            'account_id': str(viewer.pk),
            'tab': tab,
            'results': [
                serialize_post(viewer, post, ctx) for post in posts_page.object_list
            ],
            'has_more': posts_page.has_next(),
            'next_page': posts_page.next_page_number() if posts_page.has_next() else None,
            'unseen_shared_count': unseen_shared,
        })

    if tab == 'reposts':
        reposts_qs = Repost.objects.filter(reposter=profile_user).select_related(
            'original_post__author',
            'original_post__group',
            'original_post__course',
            'original_post__unit',
            'original_post__repost_of',
            'reposter',
        ).prefetch_related(
            'original_post__likes',
            'original_post__images',
            'original_post__comments',
        ).order_by('-created_at')
        if _is_limited(request, profile_user):
            reposts_qs = reposts_qs.none()
        paginator = Paginator(reposts_qs, PAGE_SIZE)
        reposts_page = paginator.get_page(page)
        visible_ids = set(
            visible_posts_for(request.user)
            .filter(pk__in=[r.original_post_id for r in reposts_page.object_list if r.original_post_id])
            .values_list('pk', flat=True)
        )
        originals = [r.original_post for r in reposts_page.object_list
                     if r.original_post is not None and r.original_post.pk in visible_ids]
        ctx = _feed_context(request.user, originals)
        results = []
        for repost in reposts_page.object_list:
            original = repost.original_post
            payload = (
                serialize_post(request.user, original, ctx)
                if original is not None and original.pk in visible_ids
                else {'id': str(getattr(original, 'share_id', '')), 'unavailable': True}
            )
            results.append({
                'repost': {
                    'content': repost.content or None,
                    'created_label': timesince(repost.created_at) + ' ago',
                    'reposter': _person(repost.reposter),
                },
                'post': payload,
            })
        return _json({
            'version': 1,
            'account_id': str(viewer.pk),
            'tab': tab,
            'repost_count': reposts_qs.count(),
            'results': results,
            'has_more': reposts_page.has_next(),
            'next_page': reposts_page.next_page_number() if reposts_page.has_next() else None,
            'unseen_shared_count': unseen_shared,
        })

    # tab == 'shared'
    shared = get_user_received_shares(profile_user).select_related(
        'original_post__author',
        'original_post__group',
        'original_post__course',
        'original_post__unit',
        'original_post__repost_of',
        'original_post__link_preview',
        'sharer',
        'shared_to',
        'shared_to_group',
    )
    paginator = Paginator(shared, PAGE_SIZE)
    shared_page = paginator.get_page(page)
    return _json({
        'version': 1,
        'account_id': str(viewer.pk),
        'tab': tab,
        'results': [
            _serialize_shared(request, item) for item in shared_page.object_list
        ],
        'has_more': shared_page.has_next(),
        'next_page': shared_page.next_page_number() if shared_page.has_next() else None,
        'unseen_shared_count': unseen_shared,
    })


def _connections_users(request, profile_user, list_type, query, page):
    """Return (users_page, list_type, empty_message) via the shared search service."""
    from search.services.unified_search_service import UnifiedSearchService

    users_page, resolved_type, empty_message, _icon, _has_more, _next = (
        UnifiedSearchService().search_people_models(
            query=query,
            user=request.user,
            connection_type=list_type,
            profile_username=profile_user.username,
            page=page,
            page_size=CONNECTION_PAGE_SIZE,
        )
    )
    return users_page, resolved_type, empty_message


@require_GET
def profile_connections(request, username, list_type):
    """JSON followers/following/pinches lists with optional ?q= search."""
    profile_user, denied = _profile_or_error(request, username)
    if denied is not None:
        return denied
    if list_type not in ('followers', 'following', 'pinches_sent', 'pinches_received'):
        return _error('not_found', 'Unknown connection list.', status=404)
    if not can_view_profile(request.user, profile_user):
        return _error('not_found', 'Profile is unavailable.', status=404)

    query = (request.GET.get('q') or '').strip()
    page = _page_param(request)
    users_page, resolved_type, empty_message = _connections_users(
        request, profile_user, list_type, query, page
    )

    users = list(users_page.object_list)
    viewer = request.user
    followed_ids = set(
        Follow.objects.filter(
            follower=viewer, followed_id__in=[u.pk for u in users]
        ).values_list('followed_id', flat=True)
    )
    today = timezone.now().date()
    pinched_today_ids = set(
        Pinch.objects.filter(
            pinch_user=viewer,
            pinched_user_id__in=[u.pk for u in users],
            created_at__date=today,
        ).values_list('pinched_user_id', flat=True)
    )
    results = []
    for user in users:
        item = _person(user, viewer=viewer, is_following=user.pk in followed_ids)
        item['can_pinch'] = (
            user.pk != viewer.pk and user.pk not in pinched_today_ids
        )
        results.append(item)

    return _json({
        'version': 1,
        'account_id': str(viewer.pk),
        'list_type': resolved_type,
        'results': results,
        'empty_message': empty_message,
        'has_more': users_page.has_next(),
        'next_page': users_page.next_page_number() if users_page.has_next() else None,
    })


@require_http_methods(['POST'])
@transaction.atomic
def profile_follow(request, username):
    """Toggle follow — same semantics as users.views.toggle_follow AJAX path."""
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    profile_user = get_object_or_404(User, username=username, is_active=True)
    viewer = request.user
    if profile_user.pk == viewer.pk:
        return _error('invalid_target', 'Cannot follow yourself.', status=400)
    if Block.objects.filter(
        Q(blocker=viewer, blocked=profile_user)
        | Q(blocker=profile_user, blocked=viewer)
    ).exists():
        return _error('unavailable', 'This connection is unavailable.', status=403)

    follow_qs = Follow.objects.filter(follower=viewer, followed=profile_user)
    if follow_qs.exists():
        follow_qs.delete()
        is_following = False
    else:
        Follow.objects.get_or_create(follower=viewer, followed=profile_user)
        from notifications.services.notification_service import (
            invalidate_unread_count_cache,
        )

        invalidate_unread_count_cache(profile_user.id)
        is_following = True
        # VREA-01 WP-A: follow-from-post when post context is attributable.
        post_context = request.GET.get('post') or request.POST.get('post')
        if not post_context and request.body:
            try:
                parsed = json.loads(request.body)
                if isinstance(parsed, dict):
                    post_context = parsed.get('post')
            except Exception:
                post_context = None
        if isinstance(post_context, str) and post_context:
            try:
                from recommendations.services.events import record_follow_from_post
                record_follow_from_post(viewer, share_id=post_context)
            except Exception:
                pass

    from users.services.friend_suggestion_service import (
        invalidate_friend_suggestions_cache,
    )

    invalidate_friend_suggestions_cache(viewer.id)

    return _json({
        'version': 1,
        'account_id': str(viewer.pk),
        'is_following': is_following,
        'follower_count': profile_user.follower_relationships.count(),
    })


@require_http_methods(['POST'])
@transaction.atomic
def profile_pinch(request, username):
    """Create a pinch — mirrors users.views.toggle_pinch."""
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    profile_user = get_object_or_404(User, username=username, is_active=True)
    viewer = request.user
    if profile_user.pk == viewer.pk:
        return _error('invalid_target', 'Cannot pinch yourself.', status=400)

    can, reason = Pinch.can_pinch(viewer, profile_user)
    if not can:
        return _error('pinch_unavailable', reason or 'Pinch unavailable.', status=400)

    Pinch.objects.create(pinch_user=viewer, pinched_user=profile_user)
    from notifications.services.notification_service import (
        invalidate_unread_count_cache,
    )

    invalidate_unread_count_cache(profile_user.id)

    return _json({
        'version': 1,
        'account_id': str(viewer.pk),
        'pinches_sent': viewer.pinches_sent.count(),
        'pinches_received': viewer.pinches_received.count(),
    })


@require_http_methods(['POST'])
@transaction.atomic
def profile_block(request, user_id):
    """Block a user — JSON equivalent of users.views.api_block_user."""
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    target = get_object_or_404(User, pk=user_id, is_active=True)
    if target.pk == request.user.pk:
        return _error('invalid_target', 'You cannot block your own account.', status=400)
    Block.objects.get_or_create(blocker=request.user, blocked=target)
    Follow.objects.filter(
        Q(follower=request.user, followed=target)
        | Q(follower=target, followed=request.user)
    ).delete()
    return HttpResponse(status=204)


@require_http_methods(['POST'])
def profile_shared_viewed(request, username):
    """Mark received shared posts as viewed — own profile only."""
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    profile_user = get_object_or_404(User, username=username, is_active=True)
    if request.user.pk != profile_user.pk:
        return _error('forbidden', 'Only the profile owner can mark shares as viewed.', status=403)
    get_user_received_shares(profile_user).filter(is_viewed=False).update(is_viewed=True)
    try:
        from notifications.services.notification_service import (
            invalidate_unread_count_cache,
        )

        invalidate_unread_count_cache(profile_user.id)
    except Exception:
        logger.exception('profile_shared_viewed: cache invalidation failed')
    return _json({
        'version': 1,
        'account_id': str(request.user.pk),
        'unseen_shared_count': 0,
    })
