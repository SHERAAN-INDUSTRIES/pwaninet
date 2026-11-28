# WP2.2 — Auth API Contract (`/api/v1/auth/`)

Implementation: `users/api_auth.py` (mounted `pwaninet/urls.py:324`).
All responses: `Content-Type: application/json`,
`Cache-Control: private, no-store`, `Vary: Cookie`.
Unsafe methods require the Django CSRF token (`X-CSRFToken` header or
`csrfmiddlewaretoken` field); anonymous clients obtain one from
`GET /api/v1/auth/csrf/`. CSRF failures on `/api/` paths return structured
JSON via `CSRF_FAILURE_VIEW = pwaninet.api_errors.csrf_failure`
(`pwaninet/settings/base.py:222`).

Requests accept `Content-Type: application/json` bodies **or** form POSTs
(`_body()` merges both). No endpoint ever returns HTML or a redirect.

## Conventions

Success payloads carry `state`; failures carry
`{"error": {"code": <stable-id>, "message": <human text>, ...extras}}`.
`fields` maps field names to message lists for `validation_failed`.
`remaining_attempts` accompanies `invalid_code`/`too_many_attempts`.
Throttled responses include `Retry-After`.

## Endpoints

### GET /api/v1/auth/csrf/
Bootstraps the CSRF cookie + returns a masked token.
```json
200 {"csrfToken": "<64-char masked token>"}
```
Cookie `csrftoken` set per `CSRF_COOKIE_*` settings (HttpOnly=False —
JavaScript must read it for legacy AJAX; the JSON body token is the
primary mechanism for React).

### GET /api/v1/auth/session/
```json
200 {"state": "anonymous"}
200 {"state": "challenge_pending",
     "challenge": {"type": "two_factor", "methods": ["totp","recovery_code"],
                   "challenge_id": "<opaque>"}}
200 {"state": "authenticated",
     "account": {"id": "42", "username": "jane", "display_name": "Jane",
                 "email_verified": true}}
```
`session-expired` is not distinguishable server-side beyond `anonymous`
(expired sessions simply yield no auth state); the client maps transport
401s/expired cookies to that state. Account payload is minimal by design —
no session keys, hashes, roles, or secrets.

### POST /api/v1/auth/login/
Body: `{"username"|"identifier", "password", "next"?, "device_id"?}`
- `200 {"state":"authenticated","account":{...},"next":"/"}` — no 2FA.
- `200 {"state":"challenge_pending","challenge":{...}}` — 2FA required;
  password alone never authenticates.
- `400 validation_failed` — missing fields.
- `401 invalid_credentials` — uniform for unknown/wrong-password/disabled.
- `429 rate_limited` + `Retry-After: 300` (>30 attempts/5min/IP).
- Session key rotates via `auth_login`; `next` sanitized same-host.

### POST /api/v1/auth/register/
Body: `{"username"|"email", "password1", "password2", "first_name"?,
"second_name"?, "last_name"?, "next"?, "ref"?|"invite_token"?}`
- `200 {"state":"registered","next":"/login/?next=..."}` — does **not**
  log the user in (parity with HTML).
- `400 validation_failed` + `fields` — `PwaniSignupForm` errors verbatim.
- Invite conversion identical to HTML (`process_invite_conversion`).

### POST /api/v1/auth/logout/
- `200 {"state":"anonymous"}` always (anonymous callers too).
- `auth_logout` fires `user_logged_out` → session + `UserSession` revoked,
  `force_logout` broadcast to open tabs (WP2.2 addition in signals).

### POST /api/v1/auth/2fa/verify/
Body: `{"code": "<6-digit TOTP or recovery code>"}`
- `200 {"state":"authenticated","account":{...},"next","warnings":[...]}`
- `400 no_challenge` / `challenge_expired` / `invalid_code`
  (+`remaining_attempts`)
- `429 too_many_attempts` (>5 wrong codes; challenge destroyed)
Challenge is session-bound — a second client gets `no_challenge`.

### POST /api/v1/auth/2fa/cancel/
- `200 {"state":"anonymous","cancelled":bool}` — clears pending keys.

### POST /api/v1/auth/recovery/start/
Body: `{"username"}`
- `200 {"state":"challenge_issued","challenge":{"type":"recovery_2fa"}}`
  — **identical** for existing, non-2FA, and nonexistent accounts
  (sentinel session state; see RECOVERY_SECURITY_REPORT).
- `400 validation_failed` — empty username.
- `429 rate_limited` + `Retry-After: 300` (>10/5min/IP).

### POST /api/v1/auth/recovery/verify/
Body: `{"code"}`
- `200 {"state":"reset_granted"}` — single-use grant issued (900s).
- `400 no_challenge` / `challenge_expired` / `invalid_code`
- `429 too_many_attempts`
Ineligible challenges behave identically until lockout; they can never
yield a grant.

### POST /api/v1/auth/recovery/reset/
Body: `{"new_password","confirm_password"}`
- `200 {"state":"password_reset","next":"/login/"}` — grant consumed,
  `validate_password` enforced, **all** prior sessions/devices revoked
  (`revoke_all_user_sessions` + `dispatch_force_logout`).
- `400 invalid_grant` — missing/expired/consumed grant.
- `400 validation_failed` + `fields` — weak/mismatched passwords; grant
  survives validation errors for retry.

### POST /api/v1/auth/email/resend/
Auth required. `200 {"state":"verification_sent"}` — uniform regardless of
verification state or actual send (120s/user limiter suppresses the send,
never the response).

### GET /api/v1/auth/email/verify/<uidb64>/<token>/
- `200 {"state":"verified"}` / `400 invalid_token` — uniform failure,
  never reveals uid-vs-token. Same signed-token contract as the legacy
  `/users/verify-email/` link (emails still point at the HTML page; this
  endpoint exists for API completeness).

### GET /api/v1/auth/accounts/
Auth required + `X-Device-ID` header (or `?device_id=`).
`200 {"accounts":[{"id","username","full_name","profile_pic","last_used",
"is_current"}]}` — parity with legacy switcher; links current user to the
device fingerprint.
`400 no_device`, `401 authentication_required`.

### POST /api/v1/auth/accounts/switch/
Body: `{"account_id": <int>}` + device id (header/body).
`200 {"state":"authenticated","account":{...}}` + `Set-Cookie: sessionid`
(swap via `perform_device_account_switch`/`set_session_cookie`).
`400 no_device`/`validation_failed`, `403` disabled account,
`404 account_not_available` (not bound to this device).
Device id is the bearer credential — identical trust model to the legacy
HTML switcher; it is not an auth factor by itself.

## Google/OAuth

No new JSON endpoint was added: Google sign-in remains the existing
provider-controlled browser flow (`/users/google/complete/` GIS POST +
`/users/google/redirect/` with `g_csrf_token` double-submit). The API layer
shares the same `_2fa_*`/`_google_pending_link` session contract, so a
Google login that requires 2FA lands in the same `challenge_pending`
state the JSON `2fa/verify` endpoint completes. See
GOOGLE_AND_OAUTH_COMPATIBILITY.md.

## Error code → HTTP status map

| code | status |
|---|---|
| validation_failed | 400 |
| invalid_credentials | 401 |
| authentication_required | 401 |
| csrf_failed | 403 |
| invalid_token / invalid_grant / no_challenge / challenge_expired / account_not_available | 400/404 |
| invalid_code | 400 |
| too_many_attempts / rate_limited | 429 (+Retry-After) |
| server_error | 500 |
