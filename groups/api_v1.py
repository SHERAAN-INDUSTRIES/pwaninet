"""Additive JSON API for the React Groups experience (VGR-01).

Serves the read/create/update contracts the Django Groups templates render
server-side today. All endpoints are additive — existing HTML/HTMX routes
and the ``/groups/api/groups/...`` action endpoints are unchanged.

Authorization mirrors the web views: group payloads respect join policies
through membership state, posts reuse ``visible_posts_for`` privacy, and
management fields require the same role checks as the settings views.
"""
import logging

from django.contrib.auth import get_user_model
from django.core.paginator import Paginator
from django.db.models import Case, Count, IntegerField, Q, Value, When
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods

from pwaninet.api_bootstrap import _auth_gate
from users.api_auth import _body, _error, _json
from users.models import Follow

from .models import (
    EditPermission,
    Group,
    GroupInvitation,
    GroupJoinRequest,
    GroupPhotoLike,
    InvitationStatus,
    JoinPolicy,
    JoinRequestStatus,
    Membership,
    MembershipRole,
    MembershipStatus,
    PostVisibility,
)
from .models import Announcement
from .serializers import AnnouncementSerializer
from notifications.queries.notification_queries import (
    get_unread_announcement_ids_for_user)

logger = logging.getLogger('groups.api_v1')

User = get_user_model()

DETAIL_FIELDS = {'name', 'description', 'group_pic', 'cover_photo', 'join_policy'}
ALL_EDITABLE = DETAIL_FIELDS | {'post_visibility', 'edit_permission', 'invite_permission'}


# ---------------------------------------------------------------------------
# Serialization helpers
# ---------------------------------------------------------------------------

def _iso(dt):
    return dt.isoformat() if dt else None


def _user_avatar_url(user):
    from pwaninet.default_assets import resolve_avatar
    return resolve_avatar(user)['url']


def _group_images(user, group):
    """VPERF-01: resolved photo/cover URLs + persisted default cover ID."""
    from pwaninet.default_assets import resolve_cover, resolve_group_avatar
    avatar = resolve_group_avatar(group)
    cover = resolve_cover(group.cover_photo, group, 'group-cover')
    return {
        'photo_url': avatar['url'],
        'cover_photo_url': cover['url'],
        'cover_default_id': cover['default_id'],
    }


def _user_brief(user):
    if user is None:
        return None
    name = user.get_full_name() or user.username
    course = getattr(user, 'course', None)
    year = getattr(user, 'year', None)
    return {
        'id': user.pk,
        'username': user.username,
        'name': name,
        'first_name': user.first_name or '',
        'second_name': getattr(user, 'second_name', '') or '',
        'last_name': getattr(user, 'last_name', '') or '',
        # VPERF-01: bundled default asset or versioned avatar transport —
        # profile_pic.url could point at objects missing from the new bucket.
        'avatar': _user_avatar_url(user),
        'global_role': getattr(user, 'global_role', '') or '',
        'course': {'id': course.pk, 'name': course.name} if course else None,
        'year': {'id': year.pk, 'level': getattr(year, 'level', None)} if year else None,
    }


def _academic_ref(obj):
    if obj is None:
        return None
    return {'id': obj.pk, 'name': getattr(obj, 'name', None) or str(obj)}


def _membership_state(user, group):
    membership = Membership.objects.filter(user=user, group=group).first()
    if membership is None:
        return None, {
            'is_member': False,
            'is_admin': False,
            'is_moderator': False,
            'is_pending': False,
            'is_rejected': False,
        }
    approved = membership.status == MembershipStatus.APPROVED
    return membership, {
        'is_member': approved,
        'is_admin': approved and membership.role == MembershipRole.ADMIN,
        'is_moderator': approved and membership.role in (
            MembershipRole.ADMIN, MembershipRole.MODERATOR),
        'is_pending': membership.status == MembershipStatus.PENDING,
        'is_rejected': membership.status == MembershipStatus.REJECTED,
        'role': membership.role,
        'status': membership.status,
        'joined_at': _iso(membership.joined_at),
    }


def _can_edit_details(user, group, state):
    """Mirror the settings/details view: edit_permission decides who edits."""
    if not state['is_member']:
        return False
    if group.edit_permission == EditPermission.ADMINS_MODERATORS:
        return state['is_moderator']
    return state['is_admin']


def _group_payload(user, group, *, membership=None, state=None,
                   unread=None, activity=None, member_count=None):
    if state is None:
        _, state = _membership_state(user, group)
    if member_count is None:
        member_count = group.memberships.filter(
            status=MembershipStatus.APPROVED).count()
    images = _group_images(user, group)
    return {
        'id': str(group.id),
        'name': group.name,
        'description': group.description or '',
        'photo_url': images['photo_url'],
        'cover_photo_url': images['cover_photo_url'],
        'cover_default_id': images['cover_default_id'],
        'is_official': bool(group.is_official),
        'auto_join_on_signup': bool(group.auto_join_on_signup),
        'join_policy': group.join_policy,
        'join_policy_display': group.get_join_policy_display(),
        'post_visibility': group.post_visibility,
        'post_visibility_display': group.get_post_visibility_display(),
        'edit_permission': group.edit_permission,
        'edit_permission_display': group.get_edit_permission_display(),
        'invite_permission': group.invite_permission,
        'invite_permission_display': group.get_invite_permission_display(),
        'member_count': member_count,
        'created_at': _iso(group.created_at),
        'created_by': _user_brief(group.created_by),
        'course': _academic_ref(group.course),
        'year': _academic_ref(group.year),
        'programme': _academic_ref(group.programme),
        'academic_level': _academic_ref(group.academic_level),
        'membership': membership or state,
        'unread_count': (unread or {}).get(group.id, 0),
        'activity': (activity or {}).get(group.id, {'announcement': 0, 'post': 0, 'total': 0}),
    }


def _group_queryset():
    return Group.objects.select_related(
        'created_by', 'course', 'year', 'programme', 'academic_level',
    )


def _batch_states(user, groups):
    ids = [g.id for g in groups]
    rows = Membership.objects.filter(user=user, group_id__in=ids).values(
        'group_id', 'role', 'status', 'joined_at')
    by_group = {r['group_id']: r for r in rows}
    states = {}
    for gid, r in by_group.items():
        approved = r['status'] == MembershipStatus.APPROVED
        states[gid] = {
            'is_member': approved,
            'is_admin': approved and r['role'] == MembershipRole.ADMIN,
            'is_moderator': approved and r['role'] in (
                MembershipRole.ADMIN, MembershipRole.MODERATOR),
            'is_pending': r['status'] == MembershipStatus.PENDING,
            'is_rejected': r['status'] == MembershipStatus.REJECTED,
            'role': r['role'],
            'status': r['status'],
            'joined_at': _iso(r['joined_at']),
        }
    return states, by_group


def _counts_for(groups):
    ids = [g.id for g in groups]
    rows = Membership.objects.filter(
        group_id__in=ids, status=MembershipStatus.APPROVED,
    ).values('group_id').annotate(n=Count('id'))
    return {r['group_id']: r['n'] for r in rows}


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------

@require_GET
def groups_dashboard_api(request):
    """JSON equivalent of groups_dashboard: your groups + discover feed."""
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    user = request.user
    query = (request.GET.get('q') or '').strip()

    if query:
        recent = request.session.get('recent_group_searches', [])
        if query not in recent:
            recent = [query] + recent[:4]
            request.session['recent_group_searches'] = recent
    else:
        recent = request.session.get('recent_group_searches', [])

    user_groups = list(_group_queryset().filter(
        memberships__user=user,
        memberships__status=MembershipStatus.APPROVED,
    ).distinct())
    pending_groups = list(_group_queryset().filter(
        memberships__user=user,
        memberships__status=MembershipStatus.PENDING,
    ).distinct())

    if query:
        from search.services.unified_search_service import UnifiedSearchService
        discover, _total = UnifiedSearchService().search_groups_models(
            query=query, user=user, limit=20, offset=0)
        discover = list(discover)
    else:
        # VPERF-E: the recommendation engine is expensive and its output is
        # semi-static — cache the ordered group ids per user (90 s) and
        # re-fetch through _group_queryset so select_related fields and
        # ordering are preserved without re-running the engine per call.
        from pwaninet.api_bootstrap import _cache_get, _cache_set
        cache_key = f'groups:discover:v1:{user.pk}'
        discover_ids = _cache_get(cache_key)
        if discover_ids is None:
            from recommendations.services.engine import UnifiedRecommendationEngine
            discover_ids = [
                g.id for g in UnifiedRecommendationEngine.get_recommended_groups(
                    user, limit=20, context='dashboard')
            ]
            _cache_set(cache_key, discover_ids, 90)
        by_id = {
            g.id: g for g in _group_queryset().filter(pk__in=discover_ids)
        }
        discover = [by_id[i] for i in discover_ids if i in by_id]

    all_groups = user_groups + [g for g in discover
                                if g.id not in {u.id for u in user_groups}]
    counts = _counts_for(all_groups)
    states, _ = _batch_states(user, all_groups)

    from notifications.services.notification_service import (
        get_group_activity_by_type, get_group_unread_counts)
    ids = [g.id for g in all_groups]
    unread = get_group_unread_counts(user, ids)
    activity = get_group_activity_by_type(user, ids)

    def card(g):
        return _group_payload(
            user, g, state=states.get(g.id, {
                'is_member': False, 'is_admin': False, 'is_moderator': False,
                'is_pending': False, 'is_rejected': False}),
            unread=unread, activity=activity,
            member_count=counts.get(g.id, 0))

    return _json({
        'version': 1,
        'account_id': str(user.pk),
        'query': query,
        'recent_searches': recent,
        'your_groups': [card(g) for g in user_groups],
        'pending_group_ids': [g.id for g in pending_groups],
        'discover_groups': [card(g) for g in discover],
    })


@require_http_methods(['POST'])
def clear_recent_searches_api(request):
    """JSON equivalent of clear_recent_group_searches (session-backed)."""
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    request.session['recent_group_searches'] = []
    return _json({'version': 1, 'recent_searches': []})


# ---------------------------------------------------------------------------
# Group list / search
# ---------------------------------------------------------------------------

@require_GET
def groups_list_api(request):
    """GET /groups/api/v1/groups/?q= — searchable group directory."""
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    user = request.user
    query = (request.GET.get('q') or '').strip()

    if query:
        from search.services.unified_search_service import UnifiedSearchService
        groups, total = UnifiedSearchService().search_groups_models(
            query=query, user=user, limit=50, offset=0)
        groups = list(groups)
    else:
        groups = list(_group_queryset().filter(
            Q(join_policy=JoinPolicy.OPEN) |
            Q(memberships__user=user, memberships__status=MembershipStatus.APPROVED) |
            Q(created_by=user),
        ).distinct().order_by('-created_at')[:100])
        total = len(groups)

    counts = _counts_for(groups)
    states, _ = _batch_states(user, groups)
    return _json({
        'version': 1,
        'account_id': str(user.pk),
        'query': query,
        'total': total,
        'results': [_group_payload(
            user, g, state=states.get(g.id), member_count=counts.get(g.id, 0))
            for g in groups],
    })


# ---------------------------------------------------------------------------
# Group create / detail / update
# ---------------------------------------------------------------------------

def _apply_cover_default(group, data):
    """VPERF-01: persist a bundled cover selection (logical ID only — no
    bytes are uploaded). Selecting a default clears the custom cover so the
    choice actually takes effect; the stored object is never deleted."""
    if 'cover_default_id' not in data:
        return None
    from pwaninet.default_assets import collection_ids
    value = data.get('cover_default_id')
    if value in (None, ''):
        group.default_cover_id = None
        return None
    if value not in collection_ids('group-cover'):
        return _error('validation_error', 'Unknown default cover.', status=400,
                      fields={'cover_default_id': 'Unknown default cover.'})
    group.default_cover_id = value
    group.cover_photo = None
    return None


def _validate_group_fields(data):
    """Shared validation for create/update. Returns (clean, errors)."""
    clean, errors = {}, {}
    if 'name' in data:
        name = str(data.get('name') or '').strip()
        if not name:
            errors['name'] = 'Group name is required.'
        elif len(name) > 200:
            errors['name'] = 'Group name must be 200 characters or fewer.'
        else:
            clean['name'] = name
    if 'description' in data:
        desc = str(data.get('description') or '').strip()
        if len(desc) > 500:
            errors['description'] = 'Description must be 500 characters or fewer.'
        clean['description'] = desc
    if 'join_policy' in data:
        value = str(data.get('join_policy') or '')
        if value not in JoinPolicy.values:
            errors['join_policy'] = 'Invalid join policy.'
        else:
            clean['join_policy'] = value
    for field, allowed in (
        ('post_visibility', PostVisibility.values),
        ('edit_permission', EditPermission.values),
        ('invite_permission', ('admins_only', 'all_members')),
    ):
        if field in data:
            value = str(data.get(field) or '')
            if value not in allowed:
                errors[field] = f'Invalid {field}.'
            else:
                clean[field] = value
    return clean, errors


@require_http_methods(['GET', 'POST'])
def groups_collection_api(request):
    """GET list (see groups_list_api) / POST create group."""
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    user = request.user

    if request.method == 'GET':
        return groups_list_api(request)

    data = _body(request)
    if not isinstance(data, dict):
        data = {}
    clean, errors = _validate_group_fields(data)
    if errors:
        return _error('validation_error', 'Invalid group data.', status=400,
                      fields=errors)
    if 'name' not in clean:
        return _error('validation_error', 'Group name is required.', status=400,
                      fields={'name': 'Group name is required.'})
    if Group.objects.filter(name__iexact=clean['name']).exists():
        return _error('validation_error', 'A group with this name already exists.',
                      status=400, fields={'name': 'A group with this name already exists.'})

    group = Group(created_by=user, **clean)
    group.group_pic = request.FILES.get('group_pic') or None
    group.cover_photo = request.FILES.get('cover_photo') or None
    cover_error = _apply_cover_default(group, data)
    if cover_error is not None:
        return cover_error
    group.save()
    mem = Membership(group=group, user=user, role=MembershipRole.ADMIN,
                     status=MembershipStatus.APPROVED)
    mem._skip_signal_notification = True
    mem.save()
    return _json({'version': 1, 'group': _group_payload(user, group)}, status=201)


@require_http_methods(['GET', 'PATCH', 'POST', 'DELETE'])
def group_detail_api(request, pk):
    """GET group detail payload / PATCH settings / DELETE (admin only)."""
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    user = request.user
    group = _group_queryset().annotate(
        member_count=Count('memberships',
                           filter=Q(memberships__status=MembershipStatus.APPROVED)),
    ).filter(pk=pk).first()
    if group is None:
        return _error('not_found', 'Group not found.', status=404)

    if request.method == 'GET':
        return _group_detail_payload(request, user, group)

    if request.method == 'DELETE':
        # Django has no group-delete UI; kept admin-only for API completeness
        # only if the model supports it — it does not expose deletion, so deny.
        return _error('method_not_allowed',
                      'Group deletion is not supported.', status=405)

    # PATCH (JSON) / POST (multipart form, mirrors the Django edit_group
    # view) — settings details + privacy fields.
    membership, state = _membership_state(user, group)
    data = _body(request)
    if not isinstance(data, dict):
        data = {}
    requested = {k for k in data if k in ALL_EDITABLE}
    requested |= {'cover_default_id'} & set(data.keys())
    if request.FILES:
        requested |= {'group_pic', 'cover_photo'} & set(request.FILES.keys())
    if not requested:
        return _error('validation_error', 'No editable fields supplied.',
                      status=400)

    # Privacy-only fields are admin-gated (matching the privacy settings view);
    # join_policy stays editable under can_edit like the details form allows.
    privacy_only = requested & {'post_visibility', 'edit_permission',
                                'invite_permission'}
    if privacy_only and not state['is_admin']:
        return _error('permission_denied',
                      'Only admins can change privacy settings.', status=403)
    if not _can_edit_details(user, group, state):
        return _error('permission_denied',
                      'You do not have permission to edit this group.',
                      status=403)

    clean, errors = _validate_group_fields(data)
    if errors:
        return _error('validation_error', 'Invalid group data.', status=400,
                      fields=errors)

    for field in ('name', 'description', 'join_policy', 'post_visibility',
                  'edit_permission', 'invite_permission'):
        if field in clean:
            setattr(group, field, clean[field])
    if 'group_pic' in request.FILES:
        group.group_pic = request.FILES['group_pic']
    if 'cover_photo' in request.FILES:
        group.cover_photo = request.FILES['cover_photo']
    cover_error = _apply_cover_default(group, data)
    if cover_error is not None:
        return cover_error
    if clean.get('name') and Group.objects.filter(
            name__iexact=clean['name']).exclude(pk=group.pk).exists():
        return _error('validation_error',
                      'A group with this name already exists.', status=400,
                      fields={'name': 'A group with this name already exists.'})
    group.save()
    _, new_state = _membership_state(user, group)
    return _json({'version': 1, 'group': _group_payload(
        user, group, state=new_state)})


def _group_detail_payload(request, user, group):
    from groups.services.group_service import build_group_detail_context
    from notifications.services.notification_service import (
        mark_group_notifications_as_read_and_invalidate)
    from posts.models import Like

    mark_group_notifications_as_read_and_invalidate(
        user, group.id, exclude_types=['GROUP_ANNOUNCEMENT'])

    membership, state = _membership_state(user, group)
    page = int(request.GET.get('page', 1) or 1)
    post_query = (request.GET.get('post_query')
                  or request.GET.get('q_post') or request.GET.get('q') or '')

    ctx = build_group_detail_context(user, group, '', page=page,
                                     post_query=post_query)
    posts = ctx['posts']
    liked_ids = set()
    if state['is_member'] and posts:
        for pid, sid in Like.objects.filter(
                user=user, post__in=posts).values_list(
                'post_id', 'post__share_id'):
            liked_ids.add(pid)
            liked_ids.add(sid)

    from posts.api_home import serialize_post
    post_results = []
    for post in posts:
        payload = serialize_post(user, post)
        payload['is_liked'] = post.pk in liked_ids or post.share_id in liked_ids
        post_results.append(payload)

    can_edit = _can_edit_details(user, group, state)
    can_invite = state['is_admin'] or (
        state['is_member'] and
        group.invite_permission == 'all_members')

    payload = _group_payload(user, group, member_count=group.member_count)
    payload.update({
        'can_edit': can_edit,
        'can_invite': can_invite,
        'can_manage_members': state['is_admin'],
        'can_manage_privacy': state['is_admin'],
        'post_count': ctx['total_posts_count'],
        'posts': {
            'version': 1,
            'results': post_results,
            'page': ctx['page'],
            'has_next': ctx['has_next'],
            'has_previous': ctx['has_previous'],
            'next_page': ctx['next_page'],
            'previous_page': ctx['previous_page'],
            'total': ctx['total_posts_count'],
            'post_query': post_query,
        },
        'pending_join_requests': _pending_requests(group) if state['is_admin'] else [],
        'chat_url': f'/groups/{group.id}/chat/' if state['is_member'] else None,
    })
    return _json({'version': 1, 'account_id': str(user.pk), 'group': payload})


def _pending_requests(group):
    rows = GroupJoinRequest.objects.filter(
        group=group, status=JoinRequestStatus.PENDING,
    ).select_related('user').order_by('-created_at')
    return [{
        'id': r.pk,
        'user': _user_brief(r.user),
        'message': r.message or '',
        'created_at': _iso(r.created_at),
    } for r in rows]


# ---------------------------------------------------------------------------
# Posts feed (paginated, searchable) — separate endpoint for infinite scroll
# ---------------------------------------------------------------------------

@require_GET
def group_posts_api(request, pk):
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    user = request.user
    group = _group_queryset().filter(pk=pk).first()
    if group is None:
        return _error('not_found', 'Group not found.', status=404)
    _, state = _membership_state(user, group)
    if not state['is_member']:
        return _error('permission_denied',
                      'Only group members can view posts.', status=403)

    page = int(request.GET.get('page', 1) or 1)
    post_query = (request.GET.get('q') or request.GET.get('post_query') or '').strip()

    if post_query:
        from search.services.unified_search_service import UnifiedSearchService
        qs = UnifiedSearchService().search_group_posts_queryset(
            group, post_query, user=user)
    else:
        from groups.queries.group_queries import get_group_posts
        qs = get_group_posts(group, user)

    paginator = Paginator(qs, 10)
    posts_page = paginator.get_page(page)

    from posts.models import Like
    from posts.api_home import serialize_post
    liked_ids = set()
    objects = list(posts_page.object_list)
    for pid, sid in Like.objects.filter(user=user, post__in=objects).values_list(
            'post_id', 'post__share_id'):
        liked_ids.add(pid)
        liked_ids.add(sid)
    results = []
    for post in objects:
        payload = serialize_post(user, post)
        payload['is_liked'] = post.pk in liked_ids or post.share_id in liked_ids
        results.append(payload)

    return _json({
        'version': 1,
        'account_id': str(user.pk),
        'group_id': str(group.id),
        'results': results,
        'page': posts_page.number,
        'has_next': posts_page.has_next(),
        'has_previous': posts_page.has_previous(),
        'next_page': posts_page.next_page_number() if posts_page.has_next() else None,
        'previous_page': posts_page.previous_page_number() if posts_page.has_previous() else None,
        'total': paginator.count,
        'post_query': post_query,
    })


# ---------------------------------------------------------------------------
# Members
# ---------------------------------------------------------------------------

@require_GET
def group_members_api(request, pk):
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    user = request.user
    group = _group_queryset().filter(pk=pk).first()
    if group is None:
        return _error('not_found', 'Group not found.', status=404)

    # Django members modal is visible to any approved member; non-members get
    # the public member count only via the detail payload.
    _, state = _membership_state(user, group)
    if not state['is_member']:
        return _error('permission_denied',
                      'Only group members can list members.', status=403)

    q = (request.GET.get('q') or request.GET.get('search') or '').strip()
    page = int(request.GET.get('page', 1) or 1)

    qs = Membership.objects.filter(
        group=group, status=MembershipStatus.APPROVED,
    ).select_related('user').order_by('-joined_at')
    if q:
        qs = qs.filter(
            Q(user__username__icontains=q) |
            Q(user__first_name__icontains=q) |
            Q(user__second_name__icontains=q))

    # Officials first (matching the Django partial's two sections), then recency.
    role_order = Case(
        When(role=MembershipRole.ADMIN, then=Value(0)),
        When(role=MembershipRole.MODERATOR, then=Value(1)),
        When(role=MembershipRole.DELEGATE, then=Value(2)),
        default=Value(3),
        output_field=IntegerField(),
    )
    qs = qs.annotate(_role_order=role_order).order_by('_role_order', '-joined_at')

    paginator = Paginator(qs, 20)
    members_page = paginator.get_page(page)
    users = [m.user for m in members_page.object_list]
    following = set(Follow.objects.filter(
        follower=user, followed_id__in=[u.pk for u in users],
    ).values_list('followed_id', flat=True))

    results = [{
        'membership_id': m.pk,
        'role': m.role,
        'role_display': m.get_role_display(),
        'joined_at': _iso(m.joined_at),
        'is_official': m.role != MembershipRole.MEMBER,
        'is_following': m.user_id in following,
        'user': _user_brief(m.user),
    } for m in members_page.object_list]

    return _json({
        'version': 1,
        'account_id': str(user.pk),
        'group_id': str(group.id),
        'results': results,
        'page': members_page.number,
        'has_next': members_page.has_next(),
        'total': paginator.count,
        'query': q,
    })


# ---------------------------------------------------------------------------
# Join requests (admin) / invitations
# ---------------------------------------------------------------------------

@require_GET
def group_join_requests_api(request, pk):
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    user = request.user
    group = _group_queryset().filter(pk=pk).first()
    if group is None:
        return _error('not_found', 'Group not found.', status=404)
    _, state = _membership_state(user, group)
    if not state['is_admin']:
        return _error('permission_denied',
                      'Only admins can view join requests.', status=403)
    return _json({
        'version': 1,
        'results': _pending_requests(group),
    })


@require_GET
def group_invitations_api(request, pk):
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    user = request.user
    group = _group_queryset().filter(pk=pk).first()
    if group is None:
        return _error('not_found', 'Group not found.', status=404)

    sent_rows = group.invitations.select_related('inviter', 'invitee').order_by('-created_at')[:50]
    received_rows = GroupInvitation.objects.filter(
        invitee=user, status=InvitationStatus.PENDING,
    ).select_related('group', 'inviter').order_by('-created_at')[:50]

    now = timezone.now()
    sent = [{
        'id': i.pk,
        'direction': 'sent',
        'status': i.status,
        'is_expired': i.expires_at < now,
        'created_at': _iso(i.created_at),
        'expires_at': _iso(i.expires_at),
        'user': _user_brief(i.invitee),
        'inviter': _user_brief(i.inviter),
        'group': {'id': str(group.id), 'name': group.name},
    } for i in sent_rows]
    received = [{
        'id': i.pk,
        'direction': 'received',
        'status': i.status,
        'is_expired': i.expires_at < now,
        'created_at': _iso(i.created_at),
        'expires_at': _iso(i.expires_at),
        'user': _user_brief(i.inviter),
        'inviter': _user_brief(i.inviter),
        'group': {'id': str(i.group_id), 'name': i.group.name},
    } for i in received_rows]
    return _json({'version': 1, 'sent': sent, 'received': received})


# ---------------------------------------------------------------------------
# Photo state
# ---------------------------------------------------------------------------

@require_GET
def group_photo_api(request, pk, photo_type):
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    user = request.user
    group = _group_queryset().filter(pk=pk).first()
    if group is None:
        return _error('not_found', 'Group not found.', status=404)
    if photo_type not in ('group', 'cover'):
        return _error('not_found', 'Photo not found.', status=404)
    _, state = _membership_state(user, group)
    if not state['is_member']:
        return _error('permission_denied',
                      'Only group members can view photos.', status=403)

    if photo_type == 'group':
        from pwaninet.default_assets import resolve_group_avatar
        url = resolve_group_avatar(group)['url']
    else:
        from pwaninet.default_assets import resolve_cover
        url = resolve_cover(group.cover_photo, group, 'group-cover')['url']
    likes = GroupPhotoLike.objects.filter(group=group, photo_type=photo_type)
    return _json({
        'version': 1,
        'group_name': group.name,
        'photo_type': photo_type,
        'url': url,
        'likes_count': likes.count(),
        'is_liked': likes.filter(user=user).exists(),
    })


@require_GET
def group_media_api(request, pk, kind):
    """Authorized group photo/cover transport (VPERF-01C).

    ``kind`` is ``photo`` (group_pic) or ``cover`` (cover_photo). Custom
    images resolve through this versioned endpoint instead of raw
    ``field.url``, matching the user avatar/cover transport contract.
    """
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    if kind not in ('photo', 'cover'):
        return _error('not_found', 'Media is unavailable.', status=404)
    group = Group.objects.filter(pk=pk).first()
    if group is None:
        return _error('not_found', 'Media is unavailable.', status=404)
    field = group.group_pic if kind == 'photo' else group.cover_photo
    if field is None or not getattr(field, 'name', ''):
        return _error('not_found', 'Media is unavailable.', status=404)
    from pwaninet.api_media import protected_file
    return protected_file(
        request, field,
        cache_control='private, max-age=86400',
    )


# ---------------------------------------------------------------------------
# Invitation response (notification deep-link equivalent of respond_to_invite)
# ---------------------------------------------------------------------------

@require_http_methods(['POST'])
def invitation_respond_api(request):
    """Accept/decline a group invitation referenced by a notification."""
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    user = request.user
    data = _body(request)
    if not isinstance(data, dict):
        data = {}
    notif_id = data.get('notification_id')
    action = str(data.get('action') or '').lower()
    if not notif_id or action not in ('accept', 'decline', 'reject'):
        return _error('validation_error',
                      'notification_id and action (accept|decline) are required.',
                      status=400)

    from notifications.models import NotificationObject
    from django.shortcuts import get_object_or_404
    from django.db import transaction
    notif = get_object_or_404(
        NotificationObject, notification_id=notif_id, recipient=user)
    group_id = notif.context_id or (notif.metadata or {}).get('group_id')
    group = Group.objects.filter(pk=group_id).first() if group_id else None
    if group is None:
        return _error('not_found', 'Invitation group not found.', status=404)

    invitation = GroupInvitation.objects.filter(
        group=group, invitee=user, status=InvitationStatus.PENDING,
    ).order_by('-created_at').first()

    result = {'version': 1, 'group_id': str(group.id), 'action': action}
    with transaction.atomic():
        if action == 'accept':
            if invitation and invitation.expires_at and invitation.expires_at < timezone.now():
                invitation.status = 'EXPIRED'
                invitation.save(update_fields=['status'])
                notif.status = 'EXPIRED'
                notif.save(update_fields=['status'])
                return _error('invitation_expired',
                              'This invitation has expired.', status=410)
            if invitation:
                invitation.status = 'ACCEPTED'
                invitation.save(update_fields=['status'])
            membership = Membership.objects.filter(
                group=group, user=user).first()
            if not membership:
                membership = Membership(
                    group=group, user=user, role=MembershipRole.MEMBER,
                    status=MembershipStatus.APPROVED)
                membership._skip_signal_notification = True
                membership.save()
            elif membership.status != MembershipStatus.APPROVED:
                membership.status = MembershipStatus.APPROVED
                membership._skip_signal_notification = True
                membership.save()
            result['joined'] = True
        else:
            if invitation:
                invitation.status = 'DECLINED'
                invitation.save(update_fields=['status'])
            Membership.objects.filter(
                group=group, user=user,
                status=MembershipStatus.PENDING).delete()
            result['joined'] = False
        notif.status = 'ARCHIVED'
        notif.save(update_fields=['status'])

    from notifications.services.notification_service import (
        invalidate_unread_count_cache)
    invalidate_unread_count_cache(user.id)
    return _json(result)


# ---------------------------------------------------------------------------
# Chat handoff — resolves (and reconciles) the shared messaging conversation.
# ---------------------------------------------------------------------------

@require_GET
def group_chat_api(request, pk):
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    user = request.user
    group = Group.objects.filter(pk=pk).first()
    if group is None:
        return _error('not_found', 'Group not found.', status=404)
    from groups.services.chat_service import open_group_chat
    from django.urls import reverse
    from django.core.exceptions import PermissionDenied
    try:
        conversation = open_group_chat(group.pk, user)
    except PermissionDenied:
        return _error('permission_denied',
                      'You must be an approved member to access this chat.',
                      status=403)
    return _json({
        'version': 1,
        'conversation_id': conversation.pk,
        'url': reverse('messaging:conversation_detail', args=[conversation.pk]),
    })


# ---------------------------------------------------------------------------
# Membership toggle — JSON equivalent of the toggle_membership web view used
# by the Django detail page for Join Group / Cancel Request / Request Again.
# ---------------------------------------------------------------------------

@require_http_methods(['POST'])
def group_membership_toggle_api(request, pk):
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    from django.db import IntegrityError, transaction
    from .consumers import evict_group_member_socket
    from .services.group_notification_service import (
        send_group_join_request_notification, send_group_welcome_notification)

    user = request.user
    group = _group_queryset().select_for_update().filter(pk=pk).first()
    if group is None:
        return _error('not_found', 'Group not found.', status=404)

    # Official groups are restricted to matching course + academic level.
    grp_prog = group.programme or group.course
    grp_level = group.academic_level or group.year
    if group.is_official and grp_prog and grp_level:
        user_prog = getattr(user, 'programme', None) or getattr(user, 'course', None)
        user_level = getattr(user, 'academic_level', None) or getattr(user, 'year', None)
        if user_prog != grp_prog or user_level != grp_level:
            return _error('permission_denied',
                          'You can only join official groups that match your course and year.',
                          status=403)

    result = {'version': 1, 'group_id': str(group.id)}
    with transaction.atomic():
        existing = Membership.objects.select_for_update().filter(
            group=group, user=user).first()
        if existing:
            if (existing.role == MembershipRole.ADMIN
                    and existing.status == MembershipStatus.APPROVED):
                other_admins = Membership.objects.filter(
                    group=group, role=MembershipRole.ADMIN,
                    status=MembershipStatus.APPROVED,
                ).exclude(id=existing.id).exists()
                if not other_admins:
                    return _error('sole_admin',
                                  'You cannot leave the group as you are the sole administrator. Promote another member to admin first.',
                                  status=400)
            existing.delete()
            evict_group_member_socket(group.id, user.id,
                                      reason='You left the group.')
            result['action'] = 'left'
        elif group.join_policy == JoinPolicy.OPEN:
            membership = Membership.objects.filter(
                group=group, user=user).first()
            if not membership:
                membership = Membership(
                    group=group, user=user, role=MembershipRole.MEMBER,
                    status=MembershipStatus.APPROVED)
                membership._skip_signal_notification = True
                membership.save()
            elif membership.status != MembershipStatus.APPROVED:
                membership.status = MembershipStatus.APPROVED
                membership._skip_signal_notification = True
                membership.save()
            send_group_welcome_notification(user, group)
            result['action'] = 'joined'
        elif group.join_policy == JoinPolicy.APPROVAL:
            join_req, created = GroupJoinRequest.objects.get_or_create(
                group=group, user=user, defaults={'status': 'PENDING'})
            try:
                Membership.objects.get_or_create(
                    group=group, user=user,
                    defaults={'status': MembershipStatus.PENDING,
                              'role': MembershipRole.MEMBER})
            except IntegrityError:
                pass
            if created:
                send_group_join_request_notification(user, group)
            result['action'] = 'requested'
        elif group.join_policy == JoinPolicy.INVITE_ONLY:
            return _error('invite_only', 'This group is invite-only.',
                          status=403)
        else:
            result['action'] = 'requested'

    try:
        from recommendations.services.engine import UnifiedRecommendationEngine
        UnifiedRecommendationEngine.invalidate_all_user_caches(user.id)
    except Exception:
        logger.exception('recommendation cache invalidation failed')

    _, state = _membership_state(user, group)
    result['membership'] = state
    return _json(result)


# ---------------------------------------------------------------------------
# Settings → members management (assign role / remove member)
# ---------------------------------------------------------------------------

def _approved_members_qs(group):
    return Membership.objects.filter(
        group=group, status=MembershipStatus.APPROVED,
    ).select_related('user')


@require_GET
def group_settings_members_api(request, pk):
    """Members list for the settings page — Django ordering + pagination."""
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    user = request.user
    group = _group_queryset().filter(pk=pk).first()
    if group is None:
        return _error('not_found', 'Group not found.', status=404)
    membership, state = _membership_state(user, group)
    if not state['is_member']:
        return _error('permission_denied',
                      'You must be a member to view group settings.', status=403)

    is_admin = membership is not None and membership.role == MembershipRole.ADMIN
    can_invite = is_admin or group.invite_permission == 'all_members'

    members = list(_approved_members_qs(group))
    role_priority = {
        MembershipRole.ADMIN: 0,
        MembershipRole.MODERATOR: 1,
        MembershipRole.DELEGATE: 2,
        MembershipRole.MEMBER: 3,
    }
    members.sort(key=lambda m: (role_priority.get(m.role, 99), m.joined_at))

    paginator = Paginator(members, 20)
    page = paginator.get_page(int(request.GET.get('page', 1) or 1))
    users = [m.user for m in page.object_list]
    following = set(Follow.objects.filter(
        follower=user, followed_id__in=[u.pk for u in users],
    ).values_list('followed_id', flat=True))

    return _json({
        'version': 1,
        'account_id': str(user.pk),
        'group_id': str(group.id),
        'is_admin': is_admin,
        'can_invite': can_invite,
        'results': [{
            'membership_id': m.pk,
            'role': m.role,
            'joined_at': _iso(m.joined_at),
            'user': _user_brief(m.user),
        } for m in page.object_list],
        'page': page.number,
        'has_next': page.has_next(),
        'has_previous': page.has_previous(),
        'next_page': page.next_page_number() if page.has_next() else None,
        'previous_page': page.previous_page_number() if page.has_previous() else None,
        'num_pages': paginator.num_pages,
        'total': paginator.count,
    })


@require_http_methods(['POST'])
def group_member_manage_api(request, pk):
    """Assign role / remove member — mirrors group_settings_members_view POST."""
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    from django.db import transaction
    from .consumers import evict_group_member_socket

    user = request.user
    group = _group_queryset().select_for_update().filter(pk=pk).first()
    if group is None:
        return _error('not_found', 'Group not found.', status=404)
    membership, state = _membership_state(user, group)
    if not state['is_member']:
        return _error('permission_denied',
                      'You must be a member to view group settings.', status=403)
    if membership is None or membership.role != MembershipRole.ADMIN:
        return _error('permission_denied',
                      'Only group admins can manage members and roles.', status=403)

    data = _body(request)
    if not isinstance(data, dict):
        data = {}
    action = str(data.get('action') or '')
    user_id = data.get('user_id')
    try:
        user_id = int(user_id)
    except (TypeError, ValueError):
        user_id = None
    if user_id is None:
        return _error('validation_error', 'user_id is required.', status=400)

    result = {'version': 1}
    with transaction.atomic():
        locked_group = Group.objects.select_for_update().get(id=group.id)
        try:
            target = Membership.objects.get(
                user_id=user_id, group=locked_group,
                status=MembershipStatus.APPROVED)
        except Membership.DoesNotExist:
            return _error('not_found', 'Member not found.', status=404)

        if action == 'assign_role':
            new_role = str(data.get('role') or '')
            if new_role not in MembershipRole.values:
                return _error('validation_error', 'Invalid role.', status=400)
            if (target.user_id == user.pk
                    and target.role == MembershipRole.ADMIN
                    and new_role != MembershipRole.ADMIN):
                return _error('validation_error',
                              'You cannot change your own admin role.', status=400)
            if (new_role == MembershipRole.ADMIN
                    and target.role != MembershipRole.ADMIN):
                admin_count = Membership.objects.filter(
                    group=locked_group, role=MembershipRole.ADMIN,
                    status=MembershipStatus.APPROVED).count()
                if admin_count >= 5:
                    return _error('validation_error',
                                  'Maximum of 5 admins allowed per group.',
                                  status=400)
            target.role = new_role
            target.save()
            result['action'] = 'assign_role'
            result['role'] = new_role
        elif action == 'remove_member':
            if target.role == MembershipRole.ADMIN:
                admin_count = Membership.objects.filter(
                    group=locked_group, role=MembershipRole.ADMIN,
                    status=MembershipStatus.APPROVED).count()
                if admin_count == 1:
                    return _error('validation_error',
                                  'You cannot leave as the last admin. Assign a successor first.'
                                  if target.user_id == user.pk
                                  else 'Cannot remove the last admin.',
                                  status=400)
            target_user = target.user
            target.delete()
            evict_group_member_socket(
                locked_group.id, target_user.id, reason='Removed from group.')
            result['action'] = 'remove_member'
            result['removed_user_id'] = target_user.pk
            result['removed_self'] = target_user.pk == user.pk
        else:
            return _error('validation_error',
                          'action must be assign_role or remove_member.', status=400)
    return _json(result)


# ---------------------------------------------------------------------------
# Announcements list — JSON equivalent of the announcements page context.
# Mutations stay on the existing /groups/api/groups/<id>/announcements/
# endpoints (they already return JSON for non-HTMX clients).
# ---------------------------------------------------------------------------

@require_GET
def group_announcements_list_api(request, pk):
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    user = request.user
    group = Group.objects.filter(pk=pk).first()
    if group is None:
        return _error('not_found', 'Group not found.', status=404)
    membership, state = _membership_state(user, group)
    if not state['is_member']:
        return _error('permission_denied',
                      'You must be an approved member to view group '
                      'announcements.', status=403)

    rows = (Announcement.objects.filter(group=group)
            .select_related('author', 'group')
            .prefetch_related('attachments')
            .order_by('-is_pinned', '-created_at'))
    payload = [AnnouncementSerializer(a).data for a in rows]
    unread = set(get_unread_announcement_ids_for_user(user, group.pk) or [])
    for item in payload:
        item['is_unread'] = item['id'] in unread
    return _json({
        'version': 1,
        'account_id': str(user.pk),
        'group_id': group.pk,
        'is_admin': state['is_admin'],
        'announcements': payload,
    })
