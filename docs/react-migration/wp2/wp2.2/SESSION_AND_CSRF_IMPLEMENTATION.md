# WP2.2 — Session & CSRF Implementation

## Cookie policy (verified)

| Cookie | HttpOnly | Secure | SameSite | Readable by JS |
|---|---|---|---|---|
| `sessionid` | True (`SESSION_COOKIE_HTTPONLY`) | prod-only (`SESSION_COOKIE_SECURE`) | `Lax` | No — browser credential only |
| `csrftoken` | False (`CSRF_COOKIE_HTTPONLY=False`, base.py:219) | prod-only | `Lax` | Yes (legacy AJAX parity) |

The session credential is **never** exposed to JavaScript and never stored
in `localStorage`/`sessionStorage` by any WP2.2 code path. React must keep
it that way: cookie auth + `credentials: 'include'`/`same-origin` only.

## CSRF bootstrap

`GET /api/v1/auth/csrf/` → `get_token(request)` sets/refreshes the
`csrftoken` cookie and returns a **masked** token (64 chars) in
`{"csrfToken": ...}`. Clients send it as `X-CSRFToken` (or
`csrfmiddlewaretoken`); Django accepts masked or unmasked forms.

- Works for anonymous callers (login/register/recovery are unsafe POSTs
  before any session exists).
- `CSRF_COOKIE_SAMESITE=Lax` + same-origin deployment → cookie rides
  same-origin POSTs; cross-site POSTs cannot carry it usefully.
- No production `CSRF_TRUSTED_ORIGINS`/CORS broadening was made; WP2.1's
  explicit production origin policy is unchanged.
- `CSRF_FAILURE_VIEW` returns `{"error":{"code":"csrf_failed"}}` 403 JSON
  **only** for `/api/` paths; all legacy pages keep Django's default
  failure view.

## Unsafe-request coverage

Every `@require_POST` endpoint relies on `CsrfViewMiddleware` — there are
no `csrf_exempt` decorators in `api_auth.py`. Verified by tests:
missing token → 403 `csrf_failed`, wrong token → 403 `csrf_failed`,
valid token → proceeds (anonymous login included).

## Session rotation & fixation

- `django_auth_login` inside `auth_challenge.complete_login` /
  `api_auth.auth_login` cycles the session key (Django default
  `cycle_key`).
- `perform_device_account_switch` mints/reuses a server-side
  `SessionStore` and `set_session_cookie` writes it with the configured
  cookie policy — identical to the legacy switcher.
- Pre-auth sessions (recovery/2FA pending) are cycled on completion, so a
  fixation-planted key cannot survive authentication.

## Revocation paths

| Event | Mechanism |
|---|---|
| Logout (HTML + JSON) | `auth_logout` → `user_logged_out` → `revoke_session` + `UserSession`/`DeviceAccount` cleanup + `force_logout` WS broadcast (added WP2.2) |
| Password reset | `complete_password_reset` → `revoke_session_keys` + `revoke_all_user_sessions` + `dispatch_force_logout` |
| Sign-out-one / sign-out-all (existing settings APIs) | `session_service.revoke_*` (pre-existing) |
| Account switch | prior user's `DeviceAccount.session_key` persisted; target session swapped |

## Realtime post-logout note (investigation result)

Consumers authorize at `connect()` only (`scope['user']`); an open socket
is not revalidated per message. Mitigations in place: `force_logout`
broadcasts now fire on **every** revocation path including plain logout
(WP2.2 signal change), so compliant clients drop immediately. Residual:
a hostile/modified client could keep a socket open — full per-message
revalidation is realtime-transport work deferred to WP2.5 (documented in
WP2_2_ACCEPTANCE_REPORT).

## `no-store` enforcement

`_json()` sets `Cache-Control: private, no-store` + `Vary: Cookie` on
every auth response including errors. Verified by tests on csrf/session/
login paths.
