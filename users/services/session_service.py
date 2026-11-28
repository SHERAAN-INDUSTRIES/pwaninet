import logging
from django.conf import settings
from django.contrib.sessions.models import Session
from django.utils import timezone
from user_agents import parse

from users.models import UserSession, DeviceAccount
from users.services.device_service import get_or_create_device_id, hash_device_id

logger = logging.getLogger('users.auth')


def parse_device_metadata(user_agent_string):
    """
    Extract structured device, browser, and OS metadata from User-Agent string.
    """
    if not user_agent_string:
        return {
            'device_name': 'Unknown Device',
            'device_type': 'desktop',
            'browser': 'Unknown Browser',
            'operating_system': 'Unknown OS',
        }

    try:
        user_agent = parse(user_agent_string)

        device_type = 'desktop'
        if user_agent.is_mobile:
            device_type = 'mobile'
        elif user_agent.is_tablet:
            device_type = 'tablet'

        browser_family = user_agent.browser.family or 'Unknown'
        browser_version = user_agent.browser.version_string or ''
        browser = f"{browser_family} {browser_version}".strip()

        os_family = user_agent.os.family or 'Unknown'
        os_version = user_agent.os.version_string or ''
        operating_system = f"{os_family} {os_version}".strip()

        device_model = user_agent.device.family or 'Unknown Device'
        if device_model == 'Other':
            device_model = f"{operating_system} {device_type.capitalize()}"

        return {
            'device_name': device_model,
            'device_type': device_type,
            'browser': browser,
            'operating_system': operating_system,
        }
    except Exception as e:
        logger.debug(f"[SECURITY-SESSION] Error parsing user agent: {e}")
        return {
            'device_name': 'Unknown Device',
            'device_type': 'desktop',
            'browser': 'Unknown Browser',
            'operating_system': 'Unknown OS',
        }


def get_client_ip(request):
    """
    Resolve client IP address from request headers.
    """
    if not request:
        return None
    x_forwarded_for = request.META.get('HTTP_X_FORWARDED_FOR')
    if x_forwarded_for:
        return x_forwarded_for.split(',')[0].strip()
    return request.META.get('REMOTE_ADDR')


def create_or_update_session(user, request):
    """
    Create or update UserSession and DeviceAccount upon successful authentication.
    Prevents duplicates and guarantees accurate metadata.
    """
    if not request or not user or not user.is_authenticated:
        return None

    if not hasattr(request, 'session'):
        return None

    session_key = request.session.session_key
    if not session_key:
        request.session.save()
        session_key = request.session.session_key

    if not session_key:
        logger.warning(f"[SECURITY-SESSION] Unable to obtain session_key for user '{user.username}'")
        return None

    ip_address = get_client_ip(request)
    user_agent_string = request.META.get('HTTP_USER_AGENT', '')
    meta = parse_device_metadata(user_agent_string)

    user_session, created = UserSession.objects.update_or_create(
        session_key=session_key,
        defaults={
            'user': user,
            'ip_address': ip_address,
            'user_agent': user_agent_string,
            'device_name': meta['device_name'],
            'device_type': meta['device_type'],
            'browser': meta['browser'],
            'operating_system': meta['operating_system'],
            'last_activity': timezone.now(),
            'is_current': True,
        }
    )

    masked_key = f"{session_key[:8]}..." if len(session_key) > 8 else "***"
    action = "CREATED" if created else "UPDATED"
    logger.info(
        f"[SECURITY-SESSION] {action}: session_key={masked_key} for user '{user.username}' (id={user.id}) "
        f"from IP={ip_address}, device={meta['device_name']}"
    )

    # Maintain DeviceAccount tracking
    device_id = get_or_create_device_id(request)
    if device_id:
        hashed_device_id = hash_device_id(device_id)
        DeviceAccount.objects.update_or_create(
            user=user,
            device_id=hashed_device_id,
            defaults={
                'session_key': session_key,
                'last_used': timezone.now(),
            }
        )

        # Phase 1: new-device sign-in detection (trust / challenge / block).
        # Best-effort; never allowed to break the login path.
        try:
            from users.services.device_alert_service import evaluate_device_login
            evaluate_device_login(user, request, user_session)
        except Exception:
            pass

    return user_session


def revoke_session(session_identifier, user=None):
    """
    Revoke a specific session by UserSession ID or session_key.
    Deletes the Django Session and UserSession, and clears DeviceAccount session_key.
    Returns True if found and revoked, False otherwise.
    """
    try:
        if isinstance(session_identifier, int) or (isinstance(session_identifier, str) and session_identifier.isdigit()):
            qs = UserSession.objects.filter(id=int(session_identifier))
        else:
            qs = UserSession.objects.filter(session_key=str(session_identifier))

        if user:
            qs = qs.filter(user=user)

        user_session = qs.first()
        if not user_session:
            return False

        target_key = user_session.session_key
        target_user = user_session.user

        # Delete Django Session
        Session.objects.filter(session_key=target_key).delete()

        # Delete UserSession record
        user_session.delete()

        # Clear session_key on DeviceAccount
        DeviceAccount.objects.filter(session_key=target_key).update(session_key=None)

        masked_key = f"{target_key[:8]}..." if len(target_key) > 8 else "***"
        logger.info(f"[SECURITY-SESSION] REVOKED: session_key={masked_key} for user '{target_user.username}'")
        return True
    except Exception as e:
        logger.error(f"[SECURITY-SESSION] Failed to revoke session {session_identifier}: {e}")
        return False


def revoke_all_user_sessions(user, keep_session_key=None):
    """
    Revoke all sessions for a user, optionally preserving keep_session_key.
    Returns count of revoked sessions.
    """
    if not user:
        return 0

    try:
        qs = UserSession.objects.filter(user=user)
        if keep_session_key:
            qs = qs.exclude(session_key=keep_session_key)

        session_keys_to_delete = list(qs.values_list('session_key', flat=True))
        count = len(session_keys_to_delete)

        if session_keys_to_delete:
            # 1. Delete from Django Session table
            Session.objects.filter(session_key__in=session_keys_to_delete).delete()

            # 2. Delete from UserSession table
            qs.delete()

            # 3. Clear session_key in DeviceAccount
            DeviceAccount.objects.filter(
                user=user,
                session_key__in=session_keys_to_delete
            ).update(session_key=None)

        logger.info(
            f"[SECURITY-SESSION] REVOKED_ALL: {count} sessions revoked for user '{user.username}' "
            f"(keep_current={'yes' if keep_session_key else 'no'})"
        )
        return count
    except Exception as e:
        logger.error(f"[SECURITY-SESSION] Failed to revoke all sessions for user {user.username}: {e}")
        return 0


def revoke_other_user_sessions(user, current_session_key):
    """
    Revoke all sessions for a user except the current one.
    """
    return revoke_all_user_sessions(user, keep_session_key=current_session_key)


class DeviceSwitchError(Exception):
    """Raised when a device-bound account switch cannot be completed."""
    def __init__(self, code):
        super().__init__(code)
        self.code = code  # 'no_device' | 'not_found'


def perform_device_account_switch(request, user_id, device_id):
    """Switch the request's session to another account bound to this device.

    Shared by the legacy HTML switch view and the JSON auth API. The device_id
    acts as the bearer credential for the device's account list — callers must
    have already resolved it from headers/params exactly as the legacy view.

    Returns (target_user, target_session). On success request.user and
    request.session are attached to the target identity; the caller is
    responsible for setting the session cookie on its response.
    """
    import time
    from django.conf import settings
    from django.contrib.sessions.backends.db import SessionStore
    from django.contrib.auth import SESSION_KEY, BACKEND_SESSION_KEY, HASH_SESSION_KEY
    from django.utils import timezone

    if not device_id:
        raise DeviceSwitchError('no_device')

    request.device_id = device_id
    hashed_device_id = hash_device_id(device_id)

    try:
        device_account = DeviceAccount.objects.select_related('user').get(
            user_id=user_id,
            device_id=hashed_device_id,
        )
        target_user = device_account.user
    except DeviceAccount.DoesNotExist:
        raise DeviceSwitchError('not_found')

    # 1. Persist the current user's session on this device so switching back
    #    restores it instead of forcing a fresh login.
    if (request.user.is_authenticated
            and hasattr(request, 'session') and request.session.session_key):
        current_da = DeviceAccount.objects.filter(
            user=request.user,
            device_id=hashed_device_id,
        ).first()
        if current_da:
            current_da.session_key = request.session.session_key
            current_da.last_used = timezone.now()
            current_da.save(update_fields=['session_key', 'last_used'])

    # 2. Reuse the target's existing valid session when one is stored.
    target_session = None
    if device_account.session_key:
        store = SessionStore(session_key=device_account.session_key)
        if store.exists(device_account.session_key):
            session_data = store.load()
            if session_data.get(SESSION_KEY) == str(target_user.pk):
                target_session = store

    # 3. Otherwise mint a fresh session for the target account.
    if not target_session:
        target_session = SessionStore()
        target_session[SESSION_KEY] = target_user._meta.pk.value_to_string(target_user)
        target_session[BACKEND_SESSION_KEY] = 'django.contrib.auth.backends.ModelBackend'
        target_session[HASH_SESSION_KEY] = target_user.get_session_auth_hash()
        target_session.save()

    # 4. Record the persistent session key on the device account.
    target_session.modified = True
    target_session.save()
    device_account.session_key = target_session.session_key
    device_account.last_used = timezone.now()
    device_account.save(update_fields=['session_key', 'last_used'])

    # 5. Attach the switched identity to the request for downstream handlers.
    request.user = target_user
    request.session = target_session

    logger.info(
        f"[SECURITY-SESSION] SWITCH: device account switch to '{target_user.username}' "
        f"(id={target_user.pk})"
    )
    return target_user, target_session


def set_session_cookie(response, session):
    """Write the Django session cookie onto a response using the configured
    cookie policy. Used by account switching where the session object is
    swapped outside the normal login() path."""
    import time
    from django.conf import settings
    from django.utils.http import http_date

    max_age = session.get_expiry_age()
    expires_time = time.time() + max_age
    response.set_cookie(
        settings.SESSION_COOKIE_NAME,
        session.session_key,
        max_age=max_age,
        expires=http_date(expires_time),
        domain=settings.SESSION_COOKIE_DOMAIN,
        path=settings.SESSION_COOKIE_PATH,
        secure=settings.SESSION_COOKIE_SECURE or None,
        httponly=settings.SESSION_COOKIE_HTTPONLY or None,
        samesite=settings.SESSION_COOKIE_SAMESITE,
    )
    return response


def list_device_accounts(device_id, current_user_id=None):
    """Return the serialized account list bound to a device fingerprint.

    Shared by the legacy account-switcher view and the JSON auth API.
    `device_id` is the raw client value; it is hashed before lookup exactly
    as the legacy view does.
    """
    if not device_id:
        return []
    hashed = hash_device_id(device_id)
    accounts = []
    for da in (DeviceAccount.objects
               .filter(device_id=hashed)
               .select_related('user')
               .order_by('-last_used')):
        user = da.user
        try:
            from pwaninet.default_assets import resolve_avatar
            pic_url = resolve_avatar(user, bundled_default=False)['url']
        except Exception:
            pic_url = '/static/images/default_pic1.jpg'
        accounts.append({
            'id': user.id,
            'username': user.username,
            'full_name': user.get_full_name() or str(user),
            'profile_pic': pic_url,
            'last_used': da.last_used.isoformat() if da.last_used else None,
            'is_current': current_user_id is not None and user.id == current_user_id,
        })
    return accounts
