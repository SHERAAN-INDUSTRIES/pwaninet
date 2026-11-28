# WP2.2 — Authentication Flow Audit

Scope: complete audit of the existing Django authentication architecture that
the new `/api/v1/auth/` JSON contracts must preserve. All findings verified
against source in `/home/zayne/projects/pwaninet` (working tree, uncommitted
WP2.1 + WP2.2 changes included).

## 1. Entry points (authoritative surfaces)

| Flow | Route(s) | Implementation |
|---|---|---|
| HTML login | `/accounts/login/`, `/login/` | `PwaniLoginView` (`users/views.py` ~L200), `users/urls.py` + `pwaninet/urls.py` |
| HTML register | `/users/register/` | `PwaniSignupView`/`PwaniSignupForm` (`users/forms.py:8`) |
| HTML logout | `/users/logout/` | Django `LogoutView`, `users/urls.py` |
| 2FA challenge | `/login/2fa/` | `login_2fa_challenge_view` (`users/views.py:288`) |
| Password recovery | `/users/password_reset/`, `/verify/`, `/set-password/` | `password_recovery_*_view` (`users/views.py` ~L400-530) |
| Email verify | `/users/verify-email/<uidb64>/<token>/` | `users/views.py` + `email_verification_service` |
| Google (GIS JSON) | `/users/google/complete/` | `google_complete_view` (`users/views.py`) |
| Google (redirect) | `/users/google/redirect/` | `google_redirect_view` — `g_csrf_token` double-submit |
| Google link | `/users/google/link/` | `google_link_view` |
| Account switch | `/users/accounts/switch/<id>/` (legacy) | `switch_account_view` (`users/views.py:~3160`) |
| Device/session APIs | `/users/api/security/...`, `/users/api/privacy/session...` | existing JSON endpoints (pre-WP2.2) |

New additive JSON surface (this WP): `users/api_auth.py`, mounted at
`/api/v1/auth/` in `pwaninet/urls.py:324`.

## 2. Credential validation

- `users/backends.py::CaseInsensitiveAuthBackend` — case-insensitive
  username, email fallback, whitespace strip, `@handle` prefix, dummy hash on
  miss (timing resistance).
- `PwaniAuthenticationForm` — wraps the backend; `form.get_user()` carries
  `user.backend` used by `auth_login`.
- `PwaniSignupForm(UserCreationForm)` — single `username` field accepts
  username **or** email (`clean_username`, `users/forms.py:43`); derives a
  unique campus handle from the email local part; names optional; invite
  token via `?ref=`/session `invite_token` → `invite_service.process_invite_conversion`.
- django-axes records login failures (visible in isolated logs); not in
  MIDDLEWARE under test settings (axes.W002/W003 warnings — pre-existing).

## 3. Session keys (contract — shared HTML/JSON)

Login 2FA pending (`users/services/auth_challenge.py`):
`_2fa_pending_user_id`, `_2fa_pending_ts` (900s), `_2fa_next`, `_2fa_attempts`
(max 5), `_2fa_device_id`, `_2fa_backend`, `_2fa_challenge_id` (new opaque id),
`_google_pending_link`, `_google_pending_link_sub` (deferred Google link).

Recovery (`users/services/recovery_flow.py`):
`_pw_recovery_user_id` (real pk or `-1` sentinel), `_pw_recovery_ts` (900s),
`_pw_recovery_attempts` (max 5), `_pw_recovery_ineligible`,
`_pw_recovery_display`, `_pw_reset_grant_user_id`, `_pw_reset_grant_ts`
(900s), `_pw_reset_grant_token` (opaque, session-bound, single-use).

Session establishment: Django `auth_login`/`auth_logout` (session key
rotation on login), `user_logged_in`/`user_logged_out` signals →
`users/signals.py` → `session_service.create_or_update_session` /
`revoke_session`. `SESSION_COOKIE_HTTPONLY=True`, `SameSite=Lax`;
production sets `Secure` + explicit `CSRF_TRUSTED_ORIGINS`.

## 4. Services reused (no competing logic created)

- `two_factor_service.verify_totp` — TOTP w/ drift ±`TOTP_ALLOWED_DRIFT`,
  atomic `select_for_update` replay protection (`last_used_timestep`).
- `recovery_code_service.consume_recovery_code` — single-use codes.
- `recovery_flow` (new shared module) — pending challenge + grant state
  machine, uniform sentinel semantics, atomic identify limiter
  (10/300s, `cache.add`+`incr`).
- `auth_challenge` (new shared module) — pending 2FA challenge, verify,
  `complete_login` (rotation, deferred Google link, warnings).
- `session_service` — `create_or_update_session`, `revoke_session`,
  `revoke_all_user_sessions`, `perform_device_account_switch` (extracted
  from `switch_account_view`), `set_session_cookie`, `list_device_accounts`.
- `device_service.hash_device_id`, `get_or_create_device_id`.
- `email_verification_service.send_verification_email` /
  `verify_email_token` (`default_token_generator`).
- `google_auth_service` — ID-token verification, JWKS cache, rate limits.

## 5. State machine (see AUTHENTICATION_STATE_MACHINE.md)

`anonymous → authentication-pending → challenge-pending → authenticated`,
plus `session-expired`, `signing-out`, `registered` (non-authenticated
outcome), `challenge_issued`/`reset_granted`/`password_reset` (recovery).

## 6. Redirects and continuation

- `_safe_login_next` / `url_has_allowed_host_and_scheme` — same-host `next`
  only; unsafe values fall back to `posts:home`.
- `_login_url_with_next`, `_google_safe_next` — legacy helpers preserved.
- JSON endpoints never redirect; they return `next` in the body for the
  client to navigate.

## 7. Rate limits found

- Login API: 30/300s per IP (`api_auth._fixed_window_limited`, locmem-safe
  atomic add+incr) — additive; HTML login unchanged.
- Recovery identify: 10/300s per IP (`recovery_flow.identify_rate_limited`,
  shared HTML+JSON; WP2.1 atomic fix retained).
- 2FA/recovery challenge: 5 attempts per challenge (session counter).
- Google complete: `GOOGLE_COMPLETE_RATELIMIT_*` (existing).
- Email resend: 120s per user (new, additive).

## 8. Logging audit

All new/changed auth log lines emit identifiers (username, user id, IP) and
outcomes only — never passwords, TOTP/recovery codes, tokens, or session
keys. Pre-existing `[AUTH-BACKEND]` prints in `users/backends.py` log
usernames but no secrets (unchanged). `realtime/consumers.py` user
`print→logger` edits preserved untouched.
