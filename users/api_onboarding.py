"""
users/api_onboarding.py — additive JSON contracts for the pre-feed onboarding
wizard under /api/v1/onboarding/.

These endpoints expose the EXISTING onboarding behavior (UnifiedRecommendationEngine
data, Follow/Group membership writes, InstitutionSetupForm academic setup,
has_completed_onboarding flag, just_onboarded session marker) to the React
frontend. They share users.services.onboarding_service with the legacy HTML
views; no onboarding rules are duplicated here.

Conventions match users.api_auth: JSON only, Cache-Control private/no-store,
401 for anonymous callers, uniform error envelope.
"""
import json
import logging

from django.http import JsonResponse
from django.views.decorators.http import require_GET, require_POST

from users.services import onboarding_service
from users.api_auth import _body, _error, _json

logger = logging.getLogger('users.onboarding')


def _require_user(request):
    return request.user if request.user.is_authenticated else None


def _user_card(user, following_ids):
    """Serialize a recommended classmate exactly as the wizard template uses it."""
    from pwaninet.default_assets import resolve_avatar
    return {
        'id': user.id,
        'username': user.username,
        'display_name': user.get_full_name() or user.username,
        'first_name': user.first_name or '',
        'avatar_url': resolve_avatar(user, bundled_default=False)['url'],
        'headline': getattr(user, 'headline', '') or '',
        'bio': getattr(user, 'bio', '') or '',
        'academic_level': (
            user.academic_level.name if getattr(user, 'academic_level', None) else ''
        ),
        'recommendation_reason': getattr(user, 'recommendation_reason', '') or '',
        'is_following': user.id in following_ids,
    }


def _group_card(group, joined_ids, official=False):
    from pwaninet.default_assets import resolve_group_avatar
    return {
        'id': group.id,
        'name': group.name,
        'description': getattr(group, 'description', '') or '',
        'photo_url': resolve_group_avatar(group, bundled_default=False)['url'],
        'member_count': getattr(group, 'member_count', None)
        if getattr(group, 'member_count', None) is not None
        else (group.memberships.count() if official else 0),
        'recommendation_reason': getattr(group, 'recommendation_reason', '') or '',
        'is_joined': official or group.id in joined_ids,
    }


def _academic_payload(user):
    """Institution/programme/level options + current values for the setup card."""
    from documents.academic.models import AcademicLevel, Institution, Programme
    from django.db.models import Q

    institutions = list(
        Institution.objects.filter(is_active=True).order_by('name')
        .values('id', 'name')
    )
    levels = list(
        AcademicLevel.objects.filter(is_active=True).order_by('level')
        .values('id', 'name', 'level')
    )
    programmes = []
    if user.institution_id:
        programmes = list(
            Programme.objects.filter(is_active=True).filter(
                Q(department__school__institution=user.institution) |
                Q(department__school__faculty__institution=user.institution)
            ).distinct().order_by('name').values('id', 'name', 'code')
        )
    return {
        'institution_id': user.institution_id,
        'programme_id': user.programme_id,
        'academic_level_id': user.academic_level_id,
        'institutions': institutions,
        'programmes': programmes,
        'academic_levels': levels,
    }


@require_GET
def onboarding_state(request):
    """Full wizard payload: suggestions, membership state and academic options."""
    user = _require_user(request)
    if user is None:
        return _error('authentication_required', 'Authentication is required.', status=401)

    try:
        from groups.models import Membership, MembershipStatus
        data = onboarding_service.onboarding_data(user)
        joined_group_ids = set(
            Membership.objects.filter(
                user=user,
                status__in=[MembershipStatus.APPROVED, MembershipStatus.PENDING],
            ).values_list('group_id', flat=True)
        )
        payload = {
            'completed': bool(getattr(user, 'has_completed_onboarding', False)),
            'user': {
                'username': user.username,
                'first_name': user.first_name or '',
                'display_name': user.get_full_name() or user.username,
            },
            'classmates': [
                _user_card(u, data['following_ids']) for u in data['classmates']
            ],
            'recommended_groups': [
                _group_card(g, joined_group_ids) for g in data['recommended_groups']
            ],
            'official_groups': [
                _group_card(g, joined_group_ids, official=True)
                for g in data['official_groups']
            ],
        }
        try:
            payload['academic'] = _academic_payload(user)
        except Exception:
            payload['academic'] = None
        return _json(payload)
    except Exception:
        logger.exception("[ONBOARDING-API] state payload failed")
        return _error('server_error', 'Could not load onboarding. Please try again.', status=500)


@require_GET
def onboarding_programmes(request):
    """Programmes scoped to an institution (mirrors load_programmes_by_institution)."""
    user = _require_user(request)
    if user is None:
        return _error('authentication_required', 'Authentication is required.', status=401)

    from documents.academic.models import Institution, Programme
    from django.db.models import Q

    institution_id = request.GET.get('institution_id') or request.GET.get('institution')
    programmes = Programme.objects.none()
    if institution_id:
        try:
            institution = Institution.objects.filter(
                pk=institution_id, is_active=True).first()
        except (ValueError, TypeError):
            institution = None
        if institution is not None:
            programmes = Programme.objects.filter(
                is_active=True
            ).filter(
                Q(department__school__institution=institution) |
                Q(department__school__faculty__institution=institution)
            ).distinct().order_by('name')
    return _json({
        'programmes': [
            {'id': p.id, 'name': p.name, 'code': getattr(p, 'code', '') or ''}
            for p in programmes
        ],
    })


@require_POST
def onboarding_follow(request):
    """Batch-follow suggested classmates (parity with onboarding/batch-follow/)."""
    user = _require_user(request)
    if user is None:
        return _error('authentication_required', 'Authentication is required.', status=401)

    data = _body(request)
    user_ids = data.get('user_ids')
    if user_ids is None and request.body:
        try:
            parsed = json.loads(request.body)
            if isinstance(parsed, dict):
                user_ids = parsed.get('user_ids')
        except (ValueError, TypeError):
            user_ids = None
    if user_ids is None:
        user_ids = request.POST.getlist('user_ids')
    if not user_ids:
        user_ids = onboarding_service.default_batch_follow_ids(user)

    try:
        followed = onboarding_service.batch_follow_users(user, user_ids)
    except Exception:
        logger.exception("[ONBOARDING-API] batch follow failed")
        return _error('server_error', 'Could not create connections. Please try again.', status=500)
    return _json({'status': 'success', 'followed_count': followed})


@require_POST
def onboarding_institution(request):
    """Save the optional academic setup step (InstitutionSetupForm, server-validated)."""
    user = _require_user(request)
    if user is None:
        return _error('authentication_required', 'Authentication is required.', status=401)

    from users.forms import InstitutionSetupForm
    data = _body(request)
    form = InstitutionSetupForm({
        'institution': data.get('institution') or '',
        'programme': data.get('programme') or '',
        'academic_level': data.get('academic_level') or '',
    })
    if not form.is_valid():
        return _error('validation_failed', 'Please correct the errors below.',
                      status=400, fields=form.errors.get_json_data())

    errors = onboarding_service.apply_institution_setup(user, form)
    if errors:
        return _error('validation_failed', 'Selected academic combination is invalid.',
                      status=400, fields=errors)
    return _json({'state': 'saved', 'bio': user.get_display_bio()})


@require_POST
def onboarding_complete(request):
    """Finish onboarding: set the flag, arm the feed welcome banner, invalidate caches."""
    user = _require_user(request)
    if user is None:
        return _error('authentication_required', 'Authentication is required.', status=401)

    onboarding_service.complete_onboarding(user)
    request.session['just_onboarded'] = True
    return _json({'state': 'completed'})


@require_POST
def onboarding_mark_complete(request):
    """Tour/skip completion marker — flag only, no welcome banner (parity with
    users.mark_onboarding_complete used by the Django tour script)."""
    user = _require_user(request)
    if user is None:
        return _error('authentication_required', 'Authentication is required.', status=401)

    if not user.has_completed_onboarding:
        user.has_completed_onboarding = True
        user.save(update_fields=['has_completed_onboarding'])
    return _json({'status': 'success'})


@require_POST
def onboarding_dismiss_welcome(request):
    """Dismiss the post-onboarding feed welcome banner for this session."""
    user = _require_user(request)
    if user is None:
        return _error('authentication_required', 'Authentication is required.', status=401)

    if 'just_onboarded' in request.session:
        del request.session['just_onboarded']
    return _json({'status': 'dismissed'})


from django.urls import path

urlpatterns = [
    path('', onboarding_state, name='api_onboarding_state'),
    path('programmes/', onboarding_programmes, name='api_onboarding_programmes'),
    path('follow/', onboarding_follow, name='api_onboarding_follow'),
    path('institution/', onboarding_institution, name='api_onboarding_institution'),
    path('complete/', onboarding_complete, name='api_onboarding_complete'),
    path('mark-complete/', onboarding_mark_complete, name='api_onboarding_mark_complete'),
    path('dismiss-welcome/', onboarding_dismiss_welcome, name='api_onboarding_dismiss_welcome'),
]
