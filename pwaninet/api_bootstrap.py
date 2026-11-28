"""pwaninet/api_bootstrap.py — additive application bootstrap API.

Exposes the authenticated application context that the Django templates
currently assemble through context processors (release metadata, unread
counters, navigation flags, user preferences, feature availability) as a
typed, versioned JSON contract for the React frontend under
/api/v1/bootstrap/.

Design rules (see docs/react-migration/wp2/wp2.3/BOOTSTRAP_API_CONTRACT.md):
  * /api/v1/auth/session/ remains authoritative for authentication state.
    Bootstrap NEVER reports auth state; it only serves authenticated users.
  * Pending-2FA sessions and anonymous sessions receive 401 — no bootstrap
    data is ever assembled for them.
  * Every section is built from existing services/context-processor
    functions; no template rendering is performed for JSON.
  * Release objects, session keys, provider credentials and raw internal
    objects are never serialized — only audited scalar fields.
  * All responses are Cache-Control: private, no-store; Vary: Cookie.
"""
import logging

from django.conf import settings
from django.urls import path
from django.utils import timezone
from django.views.decorators.http import require_GET

from users.api_auth import _error, _json
from users.services import auth_challenge

logger = logging.getLogger('pwaninet.bootstrap')

BOOTSTRAP_CONTRACT_VERSION = 1

# Scalar fields selected from pwaninet.context_processors.release_metadata().
# Release model objects (current_release/latest_release) are deliberately
# excluded — only safe, stable scalars cross the API boundary.
_SAFE_RELEASE_KEYS = (
    'app_version',
    'app_build',
    'latest_app_version',
    'latest_app_build',
    'latest_apk_version',
    'is_native_app',
    'client_installed_version',
    'is_native_update_available',
    'app_environment',
    'app_release_date',
    'app_git_commit',
    'app_git_branch',
    'app_release_channel',
    'app_mandatory_update',
    'static_fingerprint',
)

# Navigation sections React may render. Booleans are presentation hints only;
# backend endpoints remain responsible for authorization. Staff-gated
# sections preserve the existing Django admin boundary (is_staff only).
_STAFF_SECTIONS = ('admin_panel', 'django_admin')
_BASE_SECTIONS = (
    'home', 'groups', 'messaging', 'documents', 'academic', 'spark',
    'notifications', 'profile', 'settings', 'downloads', 'uploads',
    'workspace_sync',
)

_PREFERENCE_FIELDS = (
    'theme_preference',
    'chat_theme_preference',
    'font_size_preference',
    'font_family_preference',
    'font_style_preference',
    'language_preference',
    'audio_preference',
)


def _auth_gate(request):
    """Return a denial response, or None when bootstrap may be served.

    A pending mandatory-2FA challenge is checked BEFORE the authenticated
    check so a session carrying pending challenge state can never receive
    application data even if it somehow also looks authenticated.
    """
    state = auth_challenge.pending_state(request)
    if isinstance(state, dict):
        return _error(
            'challenge_pending',
            'Two-factor verification is required before application access.',
            status=401,
        )
    if not request.user.is_authenticated:
        return _error(
            'authentication_required',
            'Authentication is required for application bootstrap.',
            status=401,
        )
    return None


def _account_section(user):
    from users.api_auth import _account_payload
    from pwaninet.default_assets import resolve_avatar
    account = _account_payload(user)
    # VPERF-01: stable, content-versioned avatar URL (bundled default asset
    # or authorized transport) instead of the unversioned bootstrap stream.
    account['avatar'] = resolve_avatar(user)['url']
    account.update({
        'global_role': getattr(user, 'global_role', ''),
        'is_staff': bool(getattr(user, 'is_staff', False)),
        'has_completed_onboarding': bool(
            getattr(user, 'has_completed_onboarding', False)),
        'two_factor_enabled': bool(
            getattr(user, 'is_two_factor_enabled', False)),
    })
    return account


def _capabilities(request, user):
    from calling.context_processors import calling_configuration
    is_staff = bool(getattr(user, 'is_staff', False))
    sections = {name: True for name in _BASE_SECTIONS}
    sections.update({name: is_staff for name in _STAFF_SECTIONS})
    return {
        'sections': sections,
        'features': {
            # Boolean derived from configuration; LiveKit credentials never
            # cross the API boundary (same rule as the template processor).
            'voice_calling': bool(
                calling_configuration(request).get('voice_calling_available')),
            # Real setting — NOTE: uploads/context_processors.py currently
            # hardcodes True for templates; bootstrap exposes the actual
            # USE_RESUMABLE_UPLOADS setting (env-driven, default enabled).
            'resumable_uploads': bool(
                getattr(settings, 'USE_RESUMABLE_UPLOADS', False)),
        },
    }


def _unread_value(fn, *args):
    """Optional-subsystem degradation: a failing counter service yields
    null rather than failing the whole bootstrap or fabricating a zero."""
    try:
        return fn(*args)
    except Exception:
        logger.exception('bootstrap: unread counter service failed')
        return None


def _workspace_sync_flag(request, user):
    """Cached ``workspace_show_notification`` flag (VPERF-E).

    The underlying context processor performs one WorkspaceSyncState read
    per call; bootstrap and /unread/ both need it, so it is cached per
    user for _WS_NOTIFY_TTL. Dismissal paths call
    ``invalidate_workspace_sync_flag`` for immediate effect.
    """
    from workspace.context_processors import workspace_notification
    key = f'bootstrap:wsnotify:v{BOOTSTRAP_CONTRACT_VERSION}:{user.pk}'
    cached = _cache_get(key)
    if cached is not None:
        return cached
    value = _unread_value(
        lambda: workspace_notification(request).get(
            'workspace_show_notification'))
    if value is not None:
        _cache_set(key, bool(value), _WS_NOTIFY_TTL)
    return value


def invalidate_workspace_sync_flag(user):
    """Drop the cached workspace-sync flag after a dismiss/sync write."""
    try:
        from django.core.cache import cache
        cache.delete(
            f'bootstrap:wsnotify:v{BOOTSTRAP_CONTRACT_VERSION}:{user.pk}')
    except Exception:
        pass


def _unread_section(request, user):
    from messaging.context_processors import get_cached_unread_message_count
    from notifications.services.notification_service import (
        check_any_unread_group_activity,
        get_cached_unread_count,
    )
    group_activity = _unread_value(check_any_unread_group_activity, user)
    workspace_sync = _workspace_sync_flag(request, user)
    return {
        'notifications': _unread_value(get_cached_unread_count, user),
        'messages': _unread_value(get_cached_unread_message_count, user),
        'group_activity': None if group_activity is None else bool(group_activity),
        'workspace_sync': None if workspace_sync is None else bool(workspace_sync),
    }


def _preferences_section(user):
    return {
        field: getattr(user, field, '') or ''
        for field in _PREFERENCE_FIELDS
    }


# release_metadata() is expensive: ReleaseService may attempt release
# sync writes on every call. Release scalars are user-independent (they
# vary only by native-app signature), so they are cached globally per
# signature; per-user invite URLs get their own longer-lived cache.
# Staleness is bounded by the TTLs and cleared on process restart.
_RELEASE_TTL = 60
_INVITE_TTL = 300
# VPERF-E: explore-group recommendations are expensive and semi-static;
# workspace-sync flag is a single-row read. Both get bounded TTLs matching
# the existing unread-counter caching pattern (LocMemCache is
# process-local, so staleness ends on restart).
_EXPLORE_TTL = 90
_WS_NOTIFY_TTL = 30


def _cache_get(key):
    try:
        from django.core.cache import cache
        return cache.get(key)
    except Exception:
        return None


def _cache_set(key, value, timeout):
    try:
        from django.core.cache import cache
        cache.set(key, value, timeout=timeout)
    except Exception:
        pass


def _native_signature(request):
    user_agent = request.META.get('HTTP_USER_AGENT', '') or ''
    is_native = 'vastoApp/Android' in user_agent or (
        request.headers.get('X-Capacitor-Platform') == 'android')
    client_version = None
    if is_native:
        import re
        match = re.search(r'vastoApp/Android/([0-9\.]+)', user_agent)
        client_version = (
            match.group(1) if match
            else request.COOKIES.get('vasto_native_version'))
    return f'{int(bool(is_native))}:{client_version or ""}'


def _release_and_invites(request):
    """Safe release scalars + invite URLs.

    Release scalars reuse release_metadata() (a pure context-processor
    function — no template rendering) for parity, cached globally per
    native-app signature because the underlying ReleaseService calls are
    too expensive to run per request. Invite URLs reuse the extracted
    invite_tokens_and_urls() helper, cached per user. Only audited scalar
    fields are serialized — never ORM Release objects.
    """
    from django.core.cache import cache

    user = request.user
    native_sig = _native_signature(request)

    # Release scalars: global per native signature (user-independent).
    release = _cache_get(f'bootstrap:rel:v{BOOTSTRAP_CONTRACT_VERSION}:{native_sig}')
    if release is None:
        try:
            from pwaninet.context_processors import release_metadata
            meta = release_metadata(request) or {}
        except Exception:
            logger.exception('bootstrap: release_metadata failed')
            meta = {}
        # Cache only the serialized-safe subset — never ORM Release objects.
        release = {key: meta.get(key) for key in _SAFE_RELEASE_KEYS}
        _cache_set(f'bootstrap:rel:v{BOOTSTRAP_CONTRACT_VERSION}:{native_sig}',
                   release, _RELEASE_TTL)

    release = dict(release)
    if not release.get('app_version'):
        try:
            from pwaninet import version
            release['app_version'] = version.__version__
            release['app_build'] = version.__build_number__
            release['app_environment'] = version.__environment__
        except Exception:
            pass

    # Invite URLs: per-user (tokens are stable per account).
    invites = _cache_get(f'bootstrap:inv:v{BOOTSTRAP_CONTRACT_VERSION}:{user.pk}')
    if invites is None:
        invites = {'app_url': None, 'platform_url': None}
        try:
            from pwaninet.context_processors import invite_tokens_and_urls
            data = invite_tokens_and_urls(request) or {}
            invites = {
                'app_url': data.get('global_app_invite_url'),
                'platform_url': data.get('global_platform_invite_url'),
            }
        except Exception:
            logger.exception('bootstrap: invite resolution failed')
        _cache_set(f'bootstrap:inv:v{BOOTSTRAP_CONTRACT_VERSION}:{user.pk}',
                   invites, _INVITE_TTL)
    return release, dict(invites)


def _explore_groups_payload(user):
    """Serialized explore-group recommendations, cached per user (VPERF-E).

    ``UnifiedRecommendationEngine.get_recommended_groups`` is the dominant
    cold cost of bootstrap; results are semi-static, so they are cached for
    _EXPLORE_TTL. Only the audited scalar payload is cached — never ORM
    objects.
    """
    key = f'bootstrap:explore:v{BOOTSTRAP_CONTRACT_VERSION}:{user.pk}'
    cached = _cache_get(key)
    if cached is not None:
        return cached
    groups = []
    try:
        from recommendations.services.engine import UnifiedRecommendationEngine
        groups = UnifiedRecommendationEngine.get_recommended_groups(
            user, limit=8, context='explore')
    except Exception:
        logger.exception('bootstrap: explore groups failed')
        groups = []
    payload = [
        {
            'id': str(g.id),
            'name': g.name,
            'photoUrl': getattr(g, 'get_photo_url', None),
            'member_count': getattr(g, 'member_count', None),
            'recommendation_reason': (
                getattr(g, 'recommendation_reason', None)
                or 'Community group'),
        }
        for g in groups
    ]
    _cache_set(key, payload, _EXPLORE_TTL)
    return payload


def _chrome_payload(request):
    """Essential shell sections: account, capabilities, preferences."""
    user = request.user
    return {
        'version': BOOTSTRAP_CONTRACT_VERSION,
        'generated_at': timezone.now().isoformat(),
        'account': _account_section(user),
        'capabilities': _capabilities(request, user),
        'preferences': _preferences_section(user),
    }


def _secondary_payload(request):
    """Non-essential sections: release, invites, explore groups."""
    user = request.user
    release, invites = _release_and_invites(request)
    return {
        'version': BOOTSTRAP_CONTRACT_VERSION,
        'generated_at': timezone.now().isoformat(),
        'release': release,
        'invites': invites,
        'explore_groups': _explore_groups_payload(user),
    }


def _envelope(request):
    payload = _chrome_payload(request)
    payload['unread'] = _unread_section(request, request.user)
    secondary = _secondary_payload(request)
    for key, value in secondary.items():
        if key not in ('version', 'generated_at'):
            payload[key] = value
    return payload


@require_GET
def bootstrap(request):
    """GET /api/v1/bootstrap/ — authenticated application context."""
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    return _json(_envelope(request))


@require_GET
def chrome(request):
    """GET /api/v1/bootstrap/chrome/ — essential shell data only.

    VPERF-E3 sectioned contract: account + capabilities + preferences,
    with no unread counters, release metadata, invites or recommendations.
    Additive endpoint; ``GET /`` remains the full byte-compatible envelope.
    """
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    return _json(_chrome_payload(request))


@require_GET
def secondary(request):
    """GET /api/v1/bootstrap/secondary/ — release, invites, explore groups.

    VPERF-E3 sectioned contract: non-essential, longer-stale-time data the
    client can fetch after the shell is interactive.
    """
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    return _json(_secondary_payload(request))


@require_GET
def unread(request):
    """GET /api/v1/bootstrap/unread/ — volatile counters only.

    Cheap refresh contract for notification/message badges; clients should
    prefer this over re-fetching the full bootstrap on counter changes.
    """
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    return _json({
        'version': BOOTSTRAP_CONTRACT_VERSION,
        'generated_at': timezone.now().isoformat(),
        'unread': _unread_section(request, request.user),
    })


@require_GET
def avatar(request):
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    from pwaninet.api_media import protected_file
    # Same private-cache contract as the versioned user-avatar endpoint.
    return protected_file(
        request, request.user.profile_pic,
        cache_control='private, max-age=86400',
    )


app_name = 'pwaninet_bootstrap' 
urlpatterns = [
    path('', bootstrap, name='bootstrap'),
    path('chrome/', chrome, name='bootstrap_chrome'),
    path('secondary/', secondary, name='bootstrap_secondary'),
    path('unread/', unread, name='bootstrap_unread'),
    path('avatar/', avatar, name='bootstrap_avatar'),
]
