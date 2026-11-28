"""
users/services/onboarding_service.py — shared onboarding domain logic.

Single source of truth for the pre-feed onboarding wizard used by both the
legacy HTML views (users.views) and the additive JSON API
(users.api_onboarding). Keeping the persistence rules here prevents the two
surfaces from drifting apart.
"""
import json
import logging

from django.core.cache import cache
from django.core.exceptions import ValidationError

logger = logging.getLogger('users.onboarding')


def apply_institution_setup(user, form):
    """Persist an already-validated InstitutionSetupForm onto ``user``.

    Returns ``None`` on success or a ``{field: [errors]}`` dict when the
    academic combination fails model-level validation. Mirrors the legacy
    save_institution_setup view: incompatible programmes are cleared by the
    form, stale auto-synced unit enrollments are deactivated, custom
    electives/retakes are preserved, and a smart bio is generated when the
    user has none.
    """
    institution = form.cleaned_data.get('institution')
    programme = form.cleaned_data.get('programme')
    academic_level = form.cleaned_data.get('academic_level')

    institution_changed = user.institution_id != (institution.pk if institution else None)
    programme_changed = user.programme_id != (programme.pk if programme else None)

    user.institution = institution
    user.programme = programme
    user.academic_level = academic_level
    try:
        user.full_clean(exclude=['password'])
    except ValidationError as exc:
        return exc.message_dict

    fields_to_update = ['institution', 'programme', 'academic_level']
    if not user.bio:
        user.bio = user.generate_smart_bio()
        fields_to_update.append('bio')

    if programme:
        try:
            from courses.models import Course, Year
            matching_course = Course.objects.filter(name__iexact=programme.name).first()
            if matching_course:
                user.course = matching_course
                fields_to_update.append('course')
                if academic_level:
                    matching_year = Year.objects.filter(course=matching_course, level=academic_level.level).first()
                    if matching_year:
                        user.year = matching_year
                        fields_to_update.append('year')
        except Exception:
            pass
    elif institution_changed and not programme:
        user.course = None
        user.year = None
        fields_to_update.extend(['course', 'year'])

    user.save(update_fields=list(set(fields_to_update)))

    if programme_changed or (institution_changed and not programme):
        try:
            from documents.academic.models import StudentUnitEnrollment
            from documents.academic.services import StudentAcademicEnrollmentService
            StudentUnitEnrollment.objects.filter(
                user=user, source='auto_programme', is_active=True).update(is_active=False)
            if programme:
                StudentAcademicEnrollmentService.sync_student_units(user, force_resync=True)
        except Exception:
            pass
    return None


def batch_follow_users(user, user_ids):
    """Follow each valid id (excluding self); returns the count of NEW follows."""
    from users.models import Follow
    from notifications.services.notification_service import invalidate_unread_count_cache

    clean_ids = [
        int(uid) for uid in user_ids
        if str(uid).isdigit() and int(uid) != user.id
    ]
    new_follows = 0
    for uid in clean_ids:
        _, created = Follow.objects.get_or_create(follower=user, followed_id=uid)
        if created:
            new_follows += 1
            invalidate_unread_count_cache(uid)

    from recommendations.services.engine import UnifiedRecommendationEngine
    UnifiedRecommendationEngine.invalidate_all_user_caches(user.id)
    return new_follows


def default_batch_follow_ids(user):
    """Top onboarding suggestions used when the client sends no explicit ids."""
    from recommendations.services.engine import UnifiedRecommendationEngine
    suggestions = UnifiedRecommendationEngine.get_recommended_users(
        user, limit=12, use_cache=False, context='onboarding'
    )
    return [u.id for u in suggestions]


def complete_onboarding(user):
    """Mark onboarding complete and invalidate recommendation/feed caches."""
    from recommendations.services.engine import UnifiedRecommendationEngine

    user.has_completed_onboarding = True
    user.save(update_fields=['has_completed_onboarding'])
    UnifiedRecommendationEngine.invalidate_all_user_caches(user.id)
    cache.delete(f'feed:user_suggestions:{user.id}')
    cache.delete(f'feed:following_ids:{user.id}')
    cache.delete(f'feed:suggested_groups:{user.id}')


def onboarding_data(user):
    """Raw wizard payload (model instances) shared by HTML and JSON surfaces."""
    from recommendations.services.engine import UnifiedRecommendationEngine
    from users.models import Follow

    data = UnifiedRecommendationEngine.get_onboarding_data(user)
    following_ids = set(
        Follow.objects.filter(follower=user).values_list('followed_id', flat=True)
    )
    return {
        'classmates': data['classmates'],
        'recommended_groups': data['recommended_groups'],
        'official_groups': data['official_groups'],
        'following_ids': following_ids,
    }
