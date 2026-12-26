"""
users/api_settings.py — additive JSON contracts for the settings experience
under /api/v1/settings/.

These endpoints expose the EXISTING Django settings operations (the same
forms, services and models used by the HTMX settings pages in
users/views.py) to the React frontend. They do not replace or bypass the
legacy HTML views; both surfaces share the same services, validation and
database fields.

Response conventions (same as users/api_auth.py and pwaninet/api_bootstrap.py):
  * Success → 200 + JSON payloads; no redirects, no HTML.
  * Failure → 4xx/5xx + {"error": {"code": ..., "message": ...}} JSON.
  * Every response is Cache-Control: private, no-store; Vary: Cookie.
  * Unsafe methods require the Django CSRF token exactly like the rest of
    the site; anonymous callers obtain one from /api/v1/auth/csrf/.
  * Authentication mirrors the HTML settings pages: pending-2FA challenge
    sessions and anonymous sessions receive 401 and no settings data.
"""
import datetime
import json
import logging

from django.contrib.auth import get_user_model
from django.contrib.auth import update_session_auth_hash
from django.http import HttpResponse
from django.urls import path
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from users.api_auth import _body, _error, _json
from users.models import (
    Block, BlockedDevice, DeviceAccount, Follow, HiddenAuthor, InviteType,
    PRIVACY_CHOICES, PrivacyLevel, TrustedDevice, UserSession,
)
from users.services.session_service import (
    create_or_update_session, revoke_other_user_sessions, revoke_session,
)

logger = logging.getLogger('users.settings')
User = get_user_model()


def _auth_gate(request):
    """Same gate as /api/v1/bootstrap/: pending-2FA and anonymous → 401.

    The shared gate's 'authentication_required' message mentions bootstrap;
    rewrite it for the settings context while preserving codes/status."""
    from pwaninet.api_bootstrap import _auth_gate as gate
    denied = gate(request)
    if denied is None:
        return None
    try:
        payload = json.loads(denied.content)
        err = payload.get('error') or {}
        if err.get('code') == 'authentication_required':
            return _error('authentication_required',
                          'Authentication is required for settings.',
                          status=denied.status_code)
        if err.get('code') == 'challenge_pending':
            return _error('challenge_pending',
                          'Two-factor verification is required before settings access.',
                          status=denied.status_code)
    except Exception:
        pass
    return denied


def _fields_error(form):
    return _error('validation_failed', 'Please correct the errors below.',
                  status=400, fields=form.errors.get_json_data())


# ──────────────────────────────────────────────────────────────────────────────
# Profile settings
# ──────────────────────────────────────────────────────────────────────────────

def _media_url(field_file):
    try:
        return field_file.url if field_file else None
    except Exception:
        return None


def _unwrap_user(user):
    wrapped = getattr(user, '_wrapped', None)
    if wrapped is not None:
        return wrapped
    return user


def _avatar_url(user):
    from pwaninet.default_assets import resolve_avatar
    return resolve_avatar(_unwrap_user(user))['url']


def _cover_url(user):
    from pwaninet.default_assets import resolve_cover
    user = _unwrap_user(user)
    return resolve_cover(user.cover_photo, user, 'profile-cover')


def _profile_payload(user):
    """Profile form state — mirrors ProfileUpdateForm fields plus read-only
    identity/academic display values shown on the Django settings page."""
    user = _unwrap_user(user)
    programme = getattr(user, 'programme', None)
    department = getattr(programme, 'department', None) if programme else None
    school = getattr(department, 'school', None) if department else None
    academic_level = getattr(user, 'academic_level', None)
    academic_year = getattr(user, 'academic_year', None)
    semester = getattr(user, 'semester', None)
    return {
        'username': user.username,
        'display_name': user.get_full_name() or user.username,
        'email': user.email or '',
        'bio': user.bio or '',
        'headline': user.headline or '',
        'interests': user.interests or '',
        'collaboration_status': user.collaboration_status or '',
        'skills': list(user.skills or []),
        'projects': list(user.projects or []),
        'github_url': user.github_url or '',
        'linkedin_url': user.linkedin_url or '',
        'portfolio_url': user.portfolio_url or '',
        'twitter_url': user.twitter_url or '',
        # VPERF-01: bundled default asset / versioned avatar transport and
        # resolved cover (custom wins, else persisted bundled default).
        'profile_pic_url': _avatar_url(user),
        'cover_photo_url': _cover_url(user)['url'],
        'cover_default_id': _cover_url(user)['default_id'],
        'academic': {
            'programme': programme.name if programme else None,
            'department': department.name if department else None,
            'school': school.name if school else None,
            'academic_level': academic_level.name if academic_level else None,
            'academic_year': academic_year.code if academic_year else None,
            'semester': f"Semester {semester.get_number_display()}" if semester else None,
        },
    }


def _coerce_profile_json_value(value, is_projects=False):
    """Normalize a skills/projects payload into the Python object the form's
    JSONField + clean_* methods accept (list/dict pass through untouched).

    - list/dict → returned as-is (JSONField.to_python accepts them).
    - str → json.loads when possible; otherwise parsed with the same
      newline/pipe rules the HTML textarea intends, then returned as objects.
    """
    if value is None or isinstance(value, (list, dict)):
        return value
    if not isinstance(value, str):
        return value
    text = value.strip()
    if not text:
        return []
    if text.startswith('['):
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            pass
    if is_projects:
        projects = []
        for line in text.split('\n'):
            line = line.strip()
            if not line:
                continue
            parts = line.split('|')
            if len(parts) >= 2:
                projects.append({
                    'title': parts[0].strip(),
                    'description': parts[1].strip(),
                    'link': parts[2].strip() if len(parts) > 2 else '',
                })
        return projects
    return [s.strip() for s in text.split('\n') if s.strip()]


def _prepare_profile_data(data):
    """Normalize JSON payloads into values ProfileUpdateForm accepts.

    skills/projects are model JSONFields; the form fields parse JSON, and the
    clean_* hooks also accept Python lists, so we hand them real objects.
    """
    prepared = dict(data)
    if 'skills' in prepared:
        prepared['skills'] = _coerce_profile_json_value(prepared['skills'])
    if 'projects' in prepared:
        prepared['projects'] = _coerce_profile_json_value(prepared['projects'], is_projects=True)
    for key in ('profile_pic', 'cover_photo'):
        if prepared.get(key) in (None, ''):
            prepared.pop(key, None)
    return prepared


@require_GET
def settings_profile(request):
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    from users.models import CollaborationStatus
    return _json({
        'profile': _profile_payload(request.user),
        'choices': {
            'collaboration_status': [
                {'value': value, 'label': str(label)}
                for value, label in CollaborationStatus.choices
            ],
        },
    })


@require_http_methods(['POST', 'PATCH', 'PUT'])
def settings_profile_update(request):
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    from users.forms import ProfileUpdateForm

    is_multipart = 'multipart/form-data' in (request.content_type or '')
    if is_multipart:
        # Access POST/FILES first (parses the multipart stream) before any
        # raw body access, otherwise Django raises RawPostDataException.
        post_data = dict(request.POST.items())
        form = ProfileUpdateForm(request.POST, request.FILES, instance=request.user)
    else:
        post_data = _body(request)
        data = _prepare_profile_data(post_data)
        form = ProfileUpdateForm(data, {}, instance=request.user)
    cover_default_sent = 'cover_default_id' in post_data
    cover_default_value = post_data.get('cover_default_id')

    if not form.is_valid():
        return _fields_error(form)
    try:
        form.save()
    except Exception:
        logger.exception('settings profile save failed for user %s', request.user.pk)
        return _error('server_error', 'Error saving profile.', status=500)

    # VPERF-01: bundled cover selection persists only the logical ID (no
    # bytes uploaded); choosing a default clears the custom cover so the
    # selection takes effect. The stored object is never deleted.
    if cover_default_sent:
        from pwaninet.default_assets import collection_ids
        value = (cover_default_value or '').strip() or None
        if value is not None and value not in collection_ids('profile-cover'):
            return _error('validation_failed', 'Unknown default cover.', status=400,
                          fields={'cover_default_id': ['Unknown default cover.']})
        request.user.default_cover_id = value
        if value is not None:
            request.user.cover_photo = None
        request.user.save(update_fields=['default_cover_id', 'cover_photo'])
    return _json({'profile': _profile_payload(request.user)})


# ──────────────────────────────────────────────────────────────────────────────
# Academic settings
# ──────────────────────────────────────────────────────────────────────────────

def _academic_payload(user):
    from documents.academic.models import Institution, Programme
    institution = getattr(user, 'institution', None)
    programme = getattr(user, 'programme', None)
    level = getattr(user, 'academic_level', None)
    return {
        'institution': {'id': institution.pk, 'name': institution.name,
                        'short_name': institution.short_name, 'slug': institution.slug} if institution else None,
        'programme': {'id': programme.pk, 'name': programme.name,
                      'code': getattr(programme, 'code', '')} if programme else None,
        'academic_level': {'id': level.pk, 'level': level.level, 'name': level.name} if level else None,
        'bio': user.bio or '',
        'display_bio': user.get_display_bio(),
    }


def _academic_options(user=None):
    from documents.academic.models import AcademicLevel, Institution, Programme
    from django.db.models import Q
    institutions = Institution.objects.filter(is_active=True).order_by('name')
    programmes = Programme.objects.none()
    scope_id = user.institution_id if user else None
    if scope_id:
        programmes = Programme.objects.filter(is_active=True).filter(
            Q(department__school__institution_id=scope_id) |
            Q(department__school__faculty__institution_id=scope_id)
        ).distinct().order_by('name')
    return {
        'institutions': [
            {'id': i.pk, 'name': i.name, 'short_name': i.short_name, 'slug': i.slug}
            for i in institutions
        ],
        'programmes': [
            {'id': p.pk, 'name': p.name, 'code': getattr(p, 'code', '')}
            for p in programmes
        ],
        'academic_levels': [
            {'id': l.pk, 'level': l.level, 'name': l.name}
            for l in AcademicLevel.objects.filter(is_active=True).order_by('level')
        ],
    }


@require_GET
def settings_academic(request):
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    return _json({
        'academic': _academic_payload(request.user),
        'options': _academic_options(request.user),
    })


@require_GET
def settings_academic_programmes(request):
    """Programmes scoped to an institution — same scope rule as the HTMX
    load_programmes_by_institution endpoint (never unscoped data)."""
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    from documents.academic.models import Institution, Programme
    from django.db.models import Q
    institution_id = request.GET.get('institution_id') or request.GET.get('institution')
    institution = None
    programmes = Programme.objects.none()
    if institution_id:
        try:
            institution = Institution.objects.filter(pk=institution_id, is_active=True).first()
        except (ValueError, TypeError):
            institution = None
        if institution is not None:
            programmes = Programme.objects.filter(is_active=True).filter(
                Q(department__school__institution=institution) |
                Q(department__school__faculty__institution=institution)
            ).distinct().order_by('name')
    return _json({
        'institution': {'id': institution.pk, 'name': institution.name} if institution else None,
        'programmes': [
            {'id': p.pk, 'name': p.name, 'code': getattr(p, 'code', '')}
            for p in programmes
        ],
    })


def _empty_to_none(value):
    return None if value in (None, '') else value


@require_http_methods(['POST', 'PATCH', 'PUT'])
def settings_academic_update(request):
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    from users.forms import AcademicProfileUpdateForm
    data = _body(request)
    form = AcademicProfileUpdateForm({
        'institution': _empty_to_none(data.get('institution')),
        'programme': _empty_to_none(data.get('programme')),
        'academic_level': _empty_to_none(data.get('academic_level')),
        'bio': data.get('bio') or '',
    }, user=request.user)
    if not form.is_valid():
        return _fields_error(form)
    try:
        form.save()
    except Exception:
        logger.exception('settings academic save failed for user %s', request.user.pk)
        return _error('server_error', 'Error saving academic details.', status=500)
    return _json({'academic': _academic_payload(request.user)})


# ──────────────────────────────────────────────────────────────────────────────
# Account deletion + password change
# ──────────────────────────────────────────────────────────────────────────────

@require_POST
def settings_account_delete(request):
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    from django.contrib.auth import logout as django_auth_logout
    data = _body(request)
    choice = data.get('content_action')
    password = data.get('password', '') or ''
    confirmed = data.get('confirm_delete') in ('yes', True, 'true', 'on', '1')
    if choice not in {'erase', 'anonymize'} or not confirmed or not request.user.check_password(password):
        return _error('validation_failed',
                      'Confirm account deletion and enter your password to continue.',
                      status=400)
    from users.services.account_deletion import (
        anonymize_account_keep_content, erase_account_and_content,
    )
    user = request.user
    try:
        if choice == 'erase':
            erase_account_and_content(user)
        else:
            anonymize_account_keep_content(user)
    except Exception:
        logger.exception('account deletion failed for user %s', user.pk)
        return _error('server_error', 'Account deletion failed. Please try again.', status=500)
    # VREA-01 WP-0: purge recommendation telemetry artefacts (DATA-MODEL §4.2).
    # Inert until WP-A/WP-B telemetry tables exist; Redis keys are purged now.
    try:
        from recommendations.tasks import purge_user_telemetry
        purge_user_telemetry.delay(user.pk)
    except Exception:
        logger.exception(
            'recommendations: failed to enqueue purge_user_telemetry on account deletion for user %s',
            user.pk,
        )
    django_auth_logout(request)
    return _json({'state': 'deleted'})


@require_POST
def settings_password_change(request):
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    from users.services.session_service import revoke_other_user_sessions
    data = _body(request)
    current_password = data.get('current_password') or ''
    new_password = data.get('new_password') or ''
    confirm_password = data.get('confirm_password')

    if not request.user.check_password(current_password):
        return _error('validation_failed', 'Current password is incorrect.', status=400,
                      fields={'current_password': ['Current password is incorrect.']})
    if confirm_password is not None and new_password != confirm_password:
        return _error('validation_failed', 'New passwords do not match.', status=400,
                      fields={'confirm_password': ['New passwords do not match.']})
    if len(new_password) < 8:
        return _error('validation_failed', 'Password must be at least 8 characters long.', status=400,
                      fields={'new_password': ['Password must be at least 8 characters long.']})

    request.user.set_password(new_password)
    request.user.save()
    update_session_auth_hash(request, request.user)
    revoked_count = revoke_other_user_sessions(request.user, request.session.session_key)
    logger.info(
        f"[SECURITY-PASSWORD] CHANGED: Password updated for user '{request.user.username}' "
        f"(id={request.user.id}) via API; revoked {revoked_count} other sessions"
    )
    return _json({'state': 'changed'})


# ──────────────────────────────────────────────────────────────────────────────
# Privacy settings (profile/post visibility)
# ──────────────────────────────────────────────────────────────────────────────

def _privacy_payload(user):
    return {
        'profile_privacy': user.profile_privacy,
        'post_privacy': user.post_privacy,
        'profile_privacy_choices': [
            {'value': v, 'label': str(l)} for v, l in PRIVACY_CHOICES
        ],
        # Mirrors the Django quirk: the post-privacy page offers every
        # PrivacyLevel (incl. PUBLIC) while the POST handler validates
        # against PRIVACY_CHOICES only.
        'post_privacy_choices': [
            {'value': v, 'label': str(l)} for v, l in PrivacyLevel.choices
        ],
    }


_VALID_PRIVACY = {value for value, _label in PRIVACY_CHOICES}


@require_GET
def settings_privacy(request):
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    return _json(_privacy_payload(request.user))


@require_http_methods(['POST', 'PATCH', 'PUT'])
def settings_privacy_update(request):
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    data = _body(request)
    user = request.user
    updated = {}
    for field in ('profile_privacy', 'post_privacy'):
        if field not in data:
            continue
        value = data.get(field)
        if value not in _VALID_PRIVACY:
            return _error('validation_failed', 'Invalid privacy level.', status=400,
                          fields={field: ['Invalid privacy level.']})
        setattr(user, field, value)
        updated[field] = value
    if not updated:
        return _error('validation_failed', 'No privacy setting provided.', status=400)
    user.save()
    payload = _privacy_payload(user)
    payload.update(updated)
    return _json(payload)


# ──────────────────────────────────────────────────────────────────────────────
# Notification preferences
# ──────────────────────────────────────────────────────────────────────────────

# Event types rendered by the Django notification settings template, grouped
# exactly as users/settings/partials/notification_preferences.html.
NOTIFICATION_EVENT_GROUPS = [
    {'key': 'social', 'label': 'Social', 'icon': 'users', 'filled': False, 'types': [
        {'key': 'POSTS_POST_LIKED', 'label': 'Post Likes'},
        {'key': 'POSTS_COMMENT_CREATED', 'label': 'Comments'},
        {'key': 'USERS_USER_FOLLOWED', 'label': 'Follows'},
        {'key': 'POSTS_COMMENT_REPLY_CREATED', 'label': 'Comment Replies'},
        {'key': 'POSTS_POST_SHARED', 'label': 'Post Shares'},
    ]},
    {'key': 'groups', 'label': 'Groups', 'icon': 'users', 'filled': True, 'types': [
        {'key': 'GROUPS_MEMBER_INVITED', 'label': 'Group Invites'},
        {'key': 'GROUPS_MEMBER_REQUESTED', 'label': 'Group Requests'},
        {'key': 'GROUPS_MEMBER_APPROVED', 'label': 'Group Approvals'},
        {'key': 'GROUPS_MEMBER_REJECTED', 'label': 'Group Rejections'},
        {'key': 'POSTS_POST_SHARED_TO_GROUP', 'label': 'Post Shared to Group'},
    ]},
    {'key': 'documents', 'label': 'Documents', 'icon': 'file-text', 'filled': False, 'types': [
        {'key': 'DOCUMENTS_DOCUMENT_UPLOADED', 'label': 'Document Uploads'},
        {'key': 'DOCUMENTS_DOCUMENT_DOWNLOADED', 'label': 'Document Downloads'},
    ]},
    {'key': 'messaging', 'label': 'Messaging', 'icon': 'message-circle', 'filled': False, 'types': [
        {'key': 'MESSAGING_MESSAGE_SENT', 'label': 'New Messages'},
        {'key': 'MESSAGING_CONVERSATION_CREATED', 'label': 'Conversation Created'},
    ]},
]

_KNOWN_TYPE_KEYS = {t['key'] for g in NOTIFICATION_EVENT_GROUPS for t in g['types']}
_CHANNELS = ('email', 'push', 'in_app')


def _time_str(value):
    return value.strftime('%H:%M') if value else None


def _notification_payload(user):
    from notifications.services.preference_service import (
        NotificationPreferenceService,
    )
    preferences = NotificationPreferenceService.get_or_create_preferences(user)
    if not isinstance(preferences.type_preferences, dict):
        preferences.type_preferences = {}
    defaults = NotificationPreferenceService.get_default_type_preferences()
    merged = {}
    for key in _KNOWN_TYPE_KEYS | set(defaults):
        stored = preferences.type_preferences.get(key)
        if isinstance(stored, dict):
            merged[key] = {c: bool(stored.get(c, defaults.get(key, {}).get(c, True)))
                           for c in _CHANNELS}
        else:
            merged[key] = dict(defaults.get(key, {'email': True, 'push': True, 'in_app': True}))
    return {
        'email_enabled': bool(preferences.email_enabled),
        'email_digest': bool(preferences.email_digest),
        'push_enabled': bool(preferences.push_enabled),
        'push_sound': bool(preferences.push_sound),
        'in_app_enabled': bool(preferences.in_app_enabled),
        'in_app_toast_enabled': bool(preferences.in_app_toast_enabled),
        'quiet_hours_enabled': bool(preferences.quiet_hours_enabled),
        'quiet_hours_start': _time_str(preferences.quiet_hours_start),
        'quiet_hours_end': _time_str(preferences.quiet_hours_end),
        'do_not_disturb_until': preferences.do_not_disturb_until.isoformat()
            if preferences.do_not_disturb_until else None,
        'type_preferences': merged,
        'event_groups': NOTIFICATION_EVENT_GROUPS,
    }


def _parse_time(value):
    if not value:
        return None
    try:
        return datetime.time.fromisoformat(str(value))
    except (ValueError, TypeError):
        return 'invalid'


@require_GET
def settings_notifications(request):
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    return _json(_notification_payload(request.user))


@require_http_methods(['POST', 'PUT', 'PATCH'])
def settings_notifications_update(request):
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    from notifications.services.preference_service import NotificationPreferenceService
    data = _body(request)

    bool_fields = ('email_enabled', 'email_digest', 'push_enabled', 'push_sound',
                   'in_app_enabled', 'in_app_toast_enabled')
    kwargs = {f: bool(data[f]) for f in bool_fields if f in data}
    if kwargs:
        NotificationPreferenceService.update_global_preferences(request.user, **kwargs)

    if 'type_preferences' in data:
        raw = data.get('type_preferences') or {}
        if not isinstance(raw, dict):
            return _error('validation_failed', 'type_preferences must be an object.', status=400)
        cleaned = {}
        for key, channels in raw.items():
            if key not in _KNOWN_TYPE_KEYS or not isinstance(channels, dict):
                continue
            entry = {c: bool(channels[c]) for c in _CHANNELS if c in channels}
            if entry:
                cleaned[key] = entry
        if cleaned:
            NotificationPreferenceService.update_type_preferences(request.user, cleaned)

    qh = {}
    if 'quiet_hours_enabled' in data:
        qh['enabled'] = bool(data['quiet_hours_enabled'])
    for field in ('quiet_hours_start', 'quiet_hours_end'):
        if field in data:
            parsed = _parse_time(data.get(field))
            if parsed == 'invalid':
                return _error('validation_failed', f'Invalid {field}.', status=400,
                              fields={field: ['Enter a valid time (HH:MM).']})
            qh[field.replace('quiet_hours_', '')] = parsed
    if qh:
        NotificationPreferenceService.update_quiet_hours(request.user, **qh)

    return _json(_notification_payload(request.user))


@require_POST
def settings_notifications_dnd(request):
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    from notifications.services.preference_service import NotificationPreferenceService
    data = _body(request)
    hours = data.get('hours')
    try:
        hours = int(hours)
    except (TypeError, ValueError):
        hours = 1
    hours = max(1, min(hours, 168))
    NotificationPreferenceService.set_do_not_disturb(request.user, duration_hours=hours)
    return _json(_notification_payload(request.user))


@require_http_methods(['POST', 'DELETE'])
def settings_notifications_dnd_clear(request):
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    from notifications.services.preference_service import NotificationPreferenceService
    NotificationPreferenceService.clear_do_not_disturb(request.user)
    return _json(_notification_payload(request.user))


# ──────────────────────────────────────────────────────────────────────────────
# Sessions & devices
# ──────────────────────────────────────────────────────────────────────────────

def _session_payload(user, request):
    current_key = request.session.session_key
    current = UserSession.objects.filter(user=user, session_key=current_key).first()
    if current is None:
        current = create_or_update_session(user, request)
    else:
        current.is_current = True

    other_sessions = UserSession.objects.filter(user=user).exclude(
        session_key=current_key).order_by('-last_activity')

    trusted_devices = TrustedDevice.objects.filter(user=user).order_by('-is_primary', '-trusted_at')
    blocked_devices = BlockedDevice.objects.filter(user=user).order_by('-created_at')
    device_hash_by_session = {
        account.session_key: account.device_id
        for account in DeviceAccount.objects.exclude(session_key='').filter(user=user)
    }
    trusted_hashes = set(trusted_devices.values_list('device_hash', flat=True))

    def serialize_session(session):
        is_current = session.session_key == current_key
        device_hash = device_hash_by_session.get(session.session_key)
        return {
            'id': session.pk,
            'is_current': bool(is_current),
            'device_name': session.device_name or '',
            'device_type': session.device_type or 'desktop',
            'browser': session.browser or '',
            'operating_system': session.operating_system or '',
            'ip_address': session.ip_address or None,
            'location': session.location or '',
            'login_time': session.login_time.isoformat() if session.login_time else None,
            'last_activity': session.last_activity.isoformat() if session.last_activity else None,
            'can_block_device': bool(device_hash),
            'trusted': bool(device_hash and device_hash in trusted_hashes),
        }

    sessions = [serialize_session(s) for s in other_sessions]
    if current is not None:
        sessions.insert(0, serialize_session(current))

    return {
        'sessions': sessions,
        'trusted_devices': [
            {
                'id': d.pk,
                'nickname': d.nickname or '',
                'device_name': d.device_name or '',
                'is_primary': bool(d.is_primary),
                'trusted_at': d.trusted_at.isoformat() if d.trusted_at else None,
                'last_confirmed_at': d.last_confirmed_at.isoformat() if d.last_confirmed_at else None,
            }
            for d in trusted_devices
        ],
        'blocked_devices': [
            {
                'id': b.pk,
                'reason': b.reason,
                'device_name': b.source_event.device_name if b.source_event else '',
                'created_at': b.created_at.isoformat() if b.created_at else None,
            }
            for b in blocked_devices
        ],
    }


@require_GET
def settings_sessions(request):
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    return _json(_session_payload(request.user, request))


@require_POST
def settings_session_revoke(request, session_id):
    """Sign out one session; optional {"block": true} also blocks the device
    fingerprint bound to it (kick out + block device)."""
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    from users.services.device_alert_service import (
        _terminate_session_hard, invalidate_blocked_hash_cache,
    )
    try:
        session = UserSession.objects.get(id=session_id, user=request.user)
    except (UserSession.DoesNotExist, ValueError):
        return _error('not_found', 'Session not found.', status=404)
    if session.session_key == request.session.session_key:
        return _error('validation_failed', 'Cannot sign out current session.', status=400)

    data = _body(request)
    want_block = data.get('block') in (True, '1', 'true', 'True', 'on')
    if want_block:
        device_hash = DeviceAccount.objects.filter(
            user=request.user, session_key=session.session_key
        ).values_list('device_id', flat=True).first()
        if device_hash:
            BlockedDevice.objects.get_or_create(
                user=request.user, device_hash=device_hash,
                defaults={'reason': 'user_reported'},
            )
            invalidate_blocked_hash_cache(request.user.pk)

    revoke_session(session.id, user=request.user)
    _terminate_session_hard(request.user, session.session_key)
    return _json({'state': 'revoked'})


@require_POST
def settings_sessions_revoke_others(request):
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    from users.services.device_alert_service import dispatch_force_logout, revoke_session_keys
    current_session_key = request.session.session_key
    revoked_keys = revoke_session_keys(request.user, current_session_key)
    revoke_other_user_sessions(request.user, current_session_key)
    dispatch_force_logout(request.user.pk, revoked_keys)
    return _json({'state': 'revoked', 'sessions': _session_payload(request.user, request)['sessions']})


@require_POST
def settings_trusted_device_primary(request, device_id):
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    try:
        trusted = TrustedDevice.objects.get(pk=device_id, user=request.user)
    except (TrustedDevice.DoesNotExist, ValueError):
        return _error('not_found', 'Device not found.', status=404)
    TrustedDevice.objects.filter(user=request.user, is_primary=True).exclude(pk=trusted.pk).update(is_primary=False)
    trusted.is_primary = True
    trusted.save(update_fields=['is_primary'])
    return _json({'state': 'updated'})


@require_POST
def settings_trusted_device_untrust(request, device_id):
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    try:
        trusted = TrustedDevice.objects.get(pk=device_id, user=request.user)
    except (TrustedDevice.DoesNotExist, ValueError):
        return _error('not_found', 'Device not found.', status=404)
    password = (_body(request).get('password') or '')
    if not request.user.check_password(password):
        return _error('bad_password', 'Password is incorrect.', status=403)
    was_primary = trusted.is_primary
    trusted.delete()
    if was_primary:
        remaining = TrustedDevice.objects.filter(user=request.user).order_by('trusted_at').first()
        if remaining:
            remaining.is_primary = True
            remaining.save(update_fields=['is_primary'])
    return _json({'state': 'untrusted'})


@require_POST
def settings_blocked_device_unblock(request, blocked_id):
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    try:
        blocked = BlockedDevice.objects.get(pk=blocked_id, user=request.user)
    except (BlockedDevice.DoesNotExist, ValueError):
        return _error('not_found', 'Device not found.', status=404)
    password = (_body(request).get('password') or '')
    if not request.user.check_password(password):
        return _error('bad_password', 'Password is incorrect.', status=403)
    blocked.delete()
    from pwaninet.middleware.device_block_middleware import invalidate_blocked_device_cache
    invalidate_blocked_device_cache(request.user.pk)
    return _json({'state': 'unblocked'})


# ──────────────────────────────────────────────────────────────────────────────
# Blocked users & hidden authors
# ──────────────────────────────────────────────────────────────────────────────

def _person_payload(user):
    return {
        'id': str(user.pk),
        'username': user.username,
        'display_name': user.get_full_name() or user.username,
        'profile_pic_url': _avatar_url(user),
    }


@require_GET
def settings_blocked_users(request):
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    blocked = Block.objects.filter(blocker=request.user).select_related('blocked').order_by('-created_at')
    return _json({
        'blocked_users': [
            {**_person_payload(b.blocked), 'blocked_at': b.created_at.isoformat() if b.created_at else None}
            for b in blocked
        ]
    })


@require_POST
def settings_block_user(request, user_id):
    """Same operation as users.api_privacy block endpoint, JSON-shaped."""
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    from django.db.models import Q
    try:
        target = User.objects.get(pk=user_id, is_active=True)
    except (User.DoesNotExist, ValueError):
        return _error('not_found', 'User not found.', status=404)
    if target.pk == request.user.pk:
        return _error('validation_failed', 'You cannot block your own account.', status=400)
    Block.objects.get_or_create(blocker=request.user, blocked=target)
    Follow.objects.filter(
        Q(follower=request.user, followed=target) |
        Q(follower=target, followed=request.user)
    ).delete()
    return _json({'state': 'blocked'})


@require_POST
def settings_unblock_user(request, user_id):
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    try:
        block = Block.objects.get(blocker=request.user, blocked_id=user_id)
    except (Block.DoesNotExist, ValueError):
        return _error('not_found', 'Block not found.', status=404)
    block.delete()
    return _json({'state': 'unblocked'})


@require_GET
def settings_hidden_authors(request):
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    hidden = HiddenAuthor.objects.filter(hider=request.user).select_related('hidden_author').order_by('-created_at')
    return _json({
        'hidden_authors': [
            {**_person_payload(h.hidden_author), 'hidden_at': h.created_at.isoformat() if h.created_at else None}
            for h in hidden
        ]
    })


@require_POST
def settings_show_hidden_author(request, user_id):
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    try:
        hidden = HiddenAuthor.objects.get(hider=request.user, hidden_author_id=user_id)
    except (HiddenAuthor.DoesNotExist, ValueError):
        return _error('not_found', 'Hidden author not found.', status=404)
    hidden.delete()
    from posts.models import AuthorPreference
    AuthorPreference.objects.filter(user=request.user, author_id=user_id).update(preference='normal')
    return _json({'state': 'shown'})


# ──────────────────────────────────────────────────────────────────────────────
# Two-factor authentication
# ──────────────────────────────────────────────────────────────────────────────

def _two_factor_status(user):
    from users.services.recovery_code_service import get_remaining_recovery_codes_count
    from users.services.two_factor_service import is_two_factor_enabled
    enabled = is_two_factor_enabled(user)
    tf = getattr(user, 'two_factor', None)
    return {
        'is_enabled': bool(enabled),
        'enrolled_at': tf.enrolled_at.isoformat() if enabled and tf and tf.enrolled_at else None,
        'active_codes_count': get_remaining_recovery_codes_count(user) if enabled else 0,
    }


@require_GET
def settings_two_factor(request):
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    return _json(_two_factor_status(request.user))


@require_http_methods(['GET', 'POST'])
def settings_two_factor_setup(request):
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    from users.services.two_factor_service import (
        get_two_factor, is_two_factor_enabled, decrypt_secret,
        generate_qr_svg, get_provisioning_uri, initialize_two_factor,
    )
    if is_two_factor_enabled(request.user):
        return _json({'state': 'enabled', **_two_factor_status(request.user)})

    want_reset = request.method == 'GET' and request.GET.get('reset') == '1'
    if request.method == 'POST':
        want_reset = bool((_body(request).get('reset')))

    pending_tf = get_two_factor(request.user)
    if pending_tf and not pending_tf.is_enabled and not want_reset:
        try:
            secret = decrypt_secret(pending_tf.encrypted_secret)
        except Exception:
            pending_tf, secret = initialize_two_factor(request.user)
    else:
        pending_tf, secret = initialize_two_factor(request.user)

    formatted_secret = ' '.join(secret[i:i + 4] for i in range(0, len(secret), 4))
    provisioning_uri = get_provisioning_uri(request.user)
    return _json({
        'state': 'setup',
        'qr_svg': generate_qr_svg(provisioning_uri),
        'provisioning_uri': provisioning_uri,
        'manual_secret': secret,
        'formatted_secret': formatted_secret,
    })


@require_POST
def settings_two_factor_verify(request):
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    from users.services.two_factor_service import (
        confirm_and_enable_two_factor, is_two_factor_enabled,
    )
    from users.services.recovery_code_service import generate_recovery_codes
    if is_two_factor_enabled(request.user):
        return _json({'state': 'enabled', **_two_factor_status(request.user)})
    code = ((_body(request).get('code') or '')).strip()
    if not code:
        return _error('validation_failed', 'A verification code is required.', status=400,
                      fields={'code': ['This field is required.']})
    if confirm_and_enable_two_factor(request.user, code):
        recovery_codes = generate_recovery_codes(request.user)
        return _json({
            'state': 'recovery_codes_display',
            'recovery_codes': recovery_codes,
            'is_new_enrollment': True,
        })
    return _error('invalid_code',
                  'Invalid verification code. Please check the time on your device '
                  'and authenticator app and try again.', status=400)


@require_POST
def settings_two_factor_disable(request):
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    from users.services.recovery_code_service import consume_recovery_code
    from users.services.two_factor_service import (
        disable_two_factor, is_two_factor_enabled, verify_totp,
    )
    if not is_two_factor_enabled(request.user):
        return _error('validation_failed', 'Two-factor authentication is not enabled.', status=400)
    code = ((_body(request).get('code') or '')).strip()
    if not code:
        return _error('validation_failed',
                      'Please provide your 6-digit authenticator code or a recovery code.', status=400,
                      fields={'code': ['This field is required.']})
    verified = verify_totp(request.user, code) or consume_recovery_code(request.user, code)
    if not verified:
        return _error('invalid_code', 'Invalid authentication code.', status=400)
    disable_two_factor(request.user)
    logger.info(f"[SECURITY-2FA] DISABLED BY USER: 2FA disabled by '{request.user.username}' via API")
    return _json({'state': 'disabled', **_two_factor_status(request.user)})


@require_POST
def settings_two_factor_regenerate_codes(request):
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    from users.services.recovery_code_service import (
        consume_recovery_code, regenerate_recovery_codes,
    )
    from users.services.two_factor_service import is_two_factor_enabled, verify_totp
    if not is_two_factor_enabled(request.user):
        return _error('validation_failed', 'Two-factor authentication is not enabled.', status=400)
    code = ((_body(request).get('code') or '')).strip()
    if not code:
        return _error('validation_failed',
                      'Please provide your 6-digit authenticator code or a recovery code.', status=400,
                      fields={'code': ['This field is required.']})
    if not (verify_totp(request.user, code) or consume_recovery_code(request.user, code)):
        return _error('invalid_code', 'Invalid authentication code.', status=400)
    return _json({
        'state': 'recovery_codes_display',
        'recovery_codes': regenerate_recovery_codes(request.user),
        'is_regenerated': True,
    })


@require_POST
def settings_two_factor_download_codes(request):
    """Streams recovery codes as a downloadable .txt file — same contract as
    the Django endpoint (codes echoed from the client, never persisted)."""
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    raw_codes = request.POST.getlist('codes')
    if not raw_codes:
        data = _body(request)
        codes = data.get('codes')
        if isinstance(codes, list):
            raw_codes = [str(c).strip() for c in codes if str(c).strip()]
        elif isinstance(codes, str):
            raw_codes = [c.strip() for c in codes.split('\n') if c.strip()]
    lines = [
        "==================================================",
        "  vasto Two-Factor Authentication Recovery Codes",
        f"  Account: {request.user.username}",
        f"  Generated: {datetime.datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S UTC')}",
        "==================================================",
        "",
        "Save these codes in a safe, offline place.",
        "Each recovery code can be used ONLY ONCE.",
        "",
        "--------------------------------------------------",
    ]
    for i, c in enumerate(raw_codes, start=1):
        lines.append(f"  {i}. {c.strip()}")
    lines.extend([
        "--------------------------------------------------",
        "",
        "If you lose your authenticator app, use one of",
        "these codes to recover access to your account.",
        "==================================================",
    ])
    response = HttpResponse('\r\n'.join(lines), content_type='text/plain; charset=utf-8')
    response['Content-Disposition'] = (
        f'attachment; filename="vasto-recovery-codes-{request.user.username}.txt"')
    return response


# ──────────────────────────────────────────────────────────────────────────────
# Feedback
# ──────────────────────────────────────────────────────────────────────────────

def _feedback_categories():
    from admin_dashboard.models import FeedbackTicket
    return [
        {'value': value, 'label': str(label)}
        for value, label in FeedbackTicket.Category.choices
    ]


@require_GET
def settings_feedback_categories(request):
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    return _json({'categories': _feedback_categories()})


@require_POST
def settings_feedback_submit(request):
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    from admin_dashboard.models import FeedbackTicket
    from notifications.events import EventTypes
    from notifications.events.publisher import EventPublisher
    from notifications.events.registry import EventSources

    data = _body(request)
    subject = (data.get('subject') or '').strip()
    category = data.get('category') or FeedbackTicket.Category.OTHER
    message = (data.get('message') or '').strip()
    current_url = (data.get('current_url') or '').strip()[:500]

    errors = {}
    if not subject:
        errors['subject'] = ['Add a short subject so we can identify your feedback.']
    elif len(subject) > 255:
        errors['subject'] = ['Keep the subject under 256 characters.']
    if not message:
        errors['message'] = ['Write a message before submitting.']
    elif len(message) > 10000:
        errors['message'] = ['Keep your message under 10,000 characters.']
    if category not in FeedbackTicket.Category.values:
        category = FeedbackTicket.Category.OTHER
    if errors:
        return _error('validation_failed', 'Please correct the errors below.',
                      status=400, fields=errors)

    ticket = FeedbackTicket.objects.create(
        sender=request.user,
        subject=subject,
        category=category,
        message=message,
        current_url=current_url,
        device_info=request.META.get('HTTP_USER_AGENT', ''),
    )
    EventPublisher.publish(
        event_type=EventTypes.ADMIN_FEEDBACK_SUBMITTED.value,
        source=EventSources.ADMIN.value,
        action='submitted',
        target_type='FeedbackTicket',
        target_id=str(ticket.id),
        actor=request.user,
        context_type='FeedbackTicket',
        context_id=str(ticket.id),
        audience='ADMINISTRATORS',
        metadata={'ticket_id': str(ticket.id), 'context_name': ticket.subject},
    )
    return _json({'state': 'submitted', 'ticket_id': str(ticket.id)})


# ──────────────────────────────────────────────────────────────────────────────
# Appearance preferences (theme, chat theme, fonts, language, audio)
# ──────────────────────────────────────────────────────────────────────────────

APPEARANCE_FIELDS = (
    'theme_preference', 'chat_theme_preference', 'font_family_preference',
    'font_size_preference', 'font_style_preference', 'language_preference',
    'audio_preference',
)

_APPEARANCE_CHOICES = {
    'theme_preference': ('light', 'dark', 'system'),
    'chat_theme_preference': (
        'default', 'ocean-wave', 'ocean-breeze', 'classic', 'sand-gradient',
        'swahili-wave', 'midnight-coast', 'forest-glow', 'pwani-neon',
    ),
    'font_size_preference': ('tiny', 'small', 'medium', 'large'),
    'language_preference': ('en', 'sw'),
    'font_family_preference': (
        'default', 'inter', 'roboto', 'ibm_plex_serif', 'manrope',
        'playfair_display', 'romanesco', 'story_script', 'poppins', 'lora',
        'merriweather', 'dancing_script', 'great_vibes', 'parisienne',
        'satisfy', 'cookie', 'italianno', 'tangerine',
    ),
    'font_style_preference': ('normal', 'italic'),
    'audio_preference': ('muted', 'unmuted'),
}


def _appearance_payload(user):
    return {field: getattr(user, field, '') or '' for field in APPEARANCE_FIELDS}


@require_GET
def settings_appearance(request):
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    return _json({
        'preferences': _appearance_payload(request.user),
        'choices': _APPEARANCE_CHOICES,
    })


@require_http_methods(['POST', 'PATCH', 'PUT'])
def settings_appearance_update(request):
    """Same fields/validation as UserViewSet.update_preferences +
    update_audio_preference, consolidated for the settings API."""
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    data = _body(request)
    updated = {}
    for field, valid in _APPEARANCE_CHOICES.items():
        if field not in data:
            continue
        value = data.get(field)
        if value not in valid:
            return _error('validation_failed',
                          f'Invalid {field}.', status=400,
                          fields={field: [f'Must be one of: {", ".join(valid)}.']})
        setattr(request.user, field, value)
        updated[field] = value
    if not updated:
        return _error('validation_failed', 'No appearance preference provided.', status=400)
    request.user.save()
    return _json({'preferences': _appearance_payload(request.user), 'updated': updated})


# ──────────────────────────────────────────────────────────────────────────────
# Public app/download info (anonymous-safe; powers the React downloads page)
# ──────────────────────────────────────────────────────────────────────────────

@require_GET
def settings_app_info(request):
    """Public download/app info — mirrors downloads_page_view context:
    APK URL, per-user (or guest) app invite URL/token and release scalars."""
    from django.conf import settings as dj_settings
    from pwaninet.context_processors import release_metadata

    if request.user.is_authenticated:
        from users.services.invite_service import get_or_create_invite
        invite = get_or_create_invite(request.user, InviteType.APP_DOWNLOAD)
        app_invite_token = invite.token
        app_invite_url = request.build_absolute_uri(f"/i/{app_invite_token}/")
    else:
        from users.services.invite_service import encrypt_invite_token
        app_invite_token = encrypt_invite_token(0, InviteType.APP_DOWNLOAD)
        app_invite_url = request.build_absolute_uri(f"/i/{app_invite_token}/")

    meta = {}
    try:
        meta = release_metadata(request) or {}
    except Exception:
        logger.exception('app-info: release_metadata failed')

    github_url = getattr(
        dj_settings, 'APK_DOWNLOAD_URL',
        'https://github.com/2006-zayne/pwaninet/releases/latest/download/vasto.apk')
    safe_keys = ('app_version', 'app_build', 'latest_app_version', 'latest_app_build',
                 'latest_apk_version', 'is_native_app', 'app_environment',
                 'app_release_channel', 'app_mandatory_update')
    payload = {key: meta.get(key) for key in safe_keys}
    if not payload.get('app_version'):
        try:
            from pwaninet import version
            payload['app_version'] = version.__version__
            payload['app_build'] = version.__build_number__
        except Exception:
            pass
    current_release = meta.get('current_release')
    payload.update({
        'apk_url': github_url,
        'apk_download_path': '/download/app/latest/',
        'app_invite_token': app_invite_token,
        'app_invite_url': app_invite_url,
        'qr_url': f"/apk/qr/?token={app_invite_token}",
        'current_release_id': current_release.id if current_release else None,
    })
    if request.user.is_authenticated:
        try:
            from users.services.invite_service import get_invite_data
            invite_data = get_invite_data(request.user, request)
            payload['invites'] = {
                key: {
                    'url': entry['url'],
                    'text': entry['text'],
                    'clicks': entry['clicks'],
                    'conversions': entry['conversions'],
                }
                for key, entry in invite_data.items()
            }
        except Exception:
            logger.exception('app-info: invite data failed')
    return _json(payload)


@require_GET
def settings_linked_accounts(request):
    """Expose the current user's linked social identities (safe metadata only).

    Never returns access/refresh tokens or other provider credentials.
    Unlinking is not supported here (see docs); introducing unsafe unlink
    behaviour is intentionally avoided.
    """
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    from users.models import SocialAccount

    accounts = SocialAccount.objects.filter(user=request.user).order_by(
        'provider', 'created_at'
    )
    payload = []
    for account in accounts:
        extra = account.extra_data or {}
        payload.append({
            'id': account.id,
            'provider': account.provider,
            'provider_uid': account.provider_uid,
            'email': account.email,
            'email_verified': bool(account.email_verified),
            'display_name': (
                extra.get('name') or extra.get('login') or ''
            ),
            'avatar_url': extra.get('avatar_url') or '',
            'link_method': account.link_method,
            'created_at': (
                account.created_at.isoformat() if account.created_at else None
            ),
            'last_login_at': (
                account.last_login_at.isoformat()
                if account.last_login_at
                else None
            ),
        })
    return _json({'linked_accounts': payload})


app_name = 'vasto_settings_api'
urlpatterns = [
    # Profile
    path('profile/', settings_profile, name='settings_profile'),
    path('linked-accounts/', settings_linked_accounts, name='settings_linked_accounts'),
    path('profile/update/', settings_profile_update, name='settings_profile_update'),
    # Academic
    path('academic/', settings_academic, name='settings_academic'),
    path('academic/update/', settings_academic_update, name='settings_academic_update'),
    path('academic/programmes/', settings_academic_programmes, name='settings_academic_programmes'),
    # Account & password
    path('account/delete/', settings_account_delete, name='settings_account_delete'),
    path('password/', settings_password_change, name='settings_password_change'),
    # Privacy visibility
    path('privacy/', settings_privacy, name='settings_privacy'),
    path('privacy/update/', settings_privacy_update, name='settings_privacy_update'),
    # Notifications
    path('notifications/', settings_notifications, name='settings_notifications'),
    path('notifications/update/', settings_notifications_update, name='settings_notifications_update'),
    path('notifications/dnd/', settings_notifications_dnd, name='settings_notifications_dnd'),
    path('notifications/dnd/clear/', settings_notifications_dnd_clear, name='settings_notifications_dnd_clear'),
    # Sessions & devices
    path('sessions/', settings_sessions, name='settings_sessions'),
    path('sessions/revoke-others/', settings_sessions_revoke_others, name='settings_sessions_revoke_others'),
    path('sessions/<int:session_id>/revoke/', settings_session_revoke, name='settings_session_revoke'),
    path('devices/trusted/<int:device_id>/primary/', settings_trusted_device_primary, name='settings_trusted_primary'),
    path('devices/trusted/<int:device_id>/untrust/', settings_trusted_device_untrust, name='settings_trusted_untrust'),
    path('devices/blocked/<int:blocked_id>/unblock/', settings_blocked_device_unblock, name='settings_blocked_device_unblock'),
    # Blocked users & hidden authors
    path('blocked-users/', settings_blocked_users, name='settings_blocked_users'),
    path('blocked-users/<int:user_id>/block/', settings_block_user, name='settings_block_user'),
    path('blocked-users/<int:user_id>/unblock/', settings_unblock_user, name='settings_unblock_user'),
    path('hidden-authors/', settings_hidden_authors, name='settings_hidden_authors'),
    path('hidden-authors/<int:user_id>/show/', settings_show_hidden_author, name='settings_show_hidden_author'),
    # Two-factor authentication
    path('2fa/', settings_two_factor, name='settings_two_factor'),
    path('2fa/setup/', settings_two_factor_setup, name='settings_two_factor_setup'),
    path('2fa/verify/', settings_two_factor_verify, name='settings_two_factor_verify'),
    path('2fa/disable/', settings_two_factor_disable, name='settings_two_factor_disable'),
    path('2fa/recovery-codes/regenerate/', settings_two_factor_regenerate_codes, name='settings_two_factor_regenerate_codes'),
    path('2fa/recovery-codes/download/', settings_two_factor_download_codes, name='settings_two_factor_download_codes'),
    # Appearance
    path('appearance/', settings_appearance, name='settings_appearance'),
    path('appearance/update/', settings_appearance_update, name='settings_appearance_update'),
    # Feedback
    path('feedback/categories/', settings_feedback_categories, name='settings_feedback_categories'),
    path('feedback/', settings_feedback_submit, name='settings_feedback_submit'),
    # Public app/download info
    path('app-info/', settings_app_info, name='settings_app_info'),
]
