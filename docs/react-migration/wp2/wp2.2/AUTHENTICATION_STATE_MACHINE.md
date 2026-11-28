# WP2.2 — Authentication State Machine

Maps backend outcomes onto the WP1 React `AuthState` union
(`vasto-frontend/src/domain/account.ts`):

```
unknown | initializing | anonymous | authentication-pending |
session-expired | signing-out          (no payload)
challenge-pending { challengeId }      (payload)
authenticated { accountId }            (payload)
```

## Backend → frontend mapping

| Backend signal | React `AuthState` |
|---|---|
| `GET /session/` → `{"state":"anonymous"}` | `anonymous` |
| `POST /login/` accepted, awaiting factor → `challenge_pending` | `challenge-pending` (`challenge_id` → `challengeId`) |
| `POST /login/` or `/2fa/verify/` → `authenticated` + `account.id` | `authenticated` (`accountId = account.id`) |
| `POST /register/` → `registered` (no session) | `anonymous` (client routes to login) |
| `POST /logout/` → `anonymous` | `signing-out` → `anonymous` after ack |
| `GET /session/` with dead/expired cookie | `anonymous`; transport-level 401 → `session-expired` |
| Any `401 invalid_credentials` on login | stays `anonymous` (uniform error, no state change) |
| Recovery `challenge_issued`/`reset_granted`/`password_reset` | not an `AuthState` — recovery is a pre-auth sub-flow; client keeps `anonymous` and routes internally |

`authentication-pending` is used by the client while a login/2FA request
is in flight (before the response arrives); the backend has no distinct
wire state for it.

## Transitions

```
anonymous
  │ POST /login/ (valid creds, no 2FA)
  ▼
authenticated ──POST /logout/──► anonymous
  │                                ▲
  │ POST /login/ (2FA enrolled)    │ POST /2fa/cancel/
  ▼                                │
challenge-pending ──verify ok──► authenticated
  │ verify fail (<5) ──► challenge-pending (remaining_attempts-1)
  │ verify fail (≥5) ──► anonymous (too_many_attempts)
  │ timeout (>900s)  ──► anonymous (challenge_expired)
  │
  └── session-bound: other clients see anonymous/no_challenge

authenticated ──recovery/reset (other session)──► session revoked
  (victim's next /session/ → anonymous → client maps session-expired)

authenticated ──accounts/switch──► authenticated (new accountId,
                                   same device; generation bump required)
```

## Server-owned vs client-owned state

- **Server-owned:** pending 2FA (`_2fa_*`), recovery (`_pw_*`), reset grant,
  authenticated session, device-account bindings. All survive reloads
  within their timeouts; none are forgeable client-side.
- **Client-owned:** `AuthState` display state, `challengeId` echo (server
  verifies the real pending record by session, not by the id alone),
  navigation/`next` handling.
- `challenge_id` is opaque (`secrets.token_urlsafe(16)`); it is a
  correlation handle for the client, **not** an authorization token — the
  session keys are the authority.

## Session fixation / rotation

- `auth_login` cycles the session key on every successful authentication
  (password, 2FA-complete, Google, account-switch cookie swap writes a
  server-minted `SessionStore` key).
- WP2.2 test `test_session_cookie_rotates_on_login` proves the
  pre-auth → post-auth `sessionid` differs.
- Account switch replaces the cookie outright; the client MUST treat it
  as an account-generation change (new `accountId`, purge account state).

## Expiry semantics

| State | Timeout | On expiry |
|---|---|---|
| 2FA challenge | 900s (`CHALLENGE_TIMEOUT`) | cleared; `challenge_expired` |
| Recovery challenge | 900s (`RECOVERY_TIMEOUT`) | cleared; `challenge_expired` |
| Reset grant | 900s (`GRANT_TIMEOUT`) | cleared; `invalid_grant` |
| Django session | `SESSION_COOKIE_AGE` | cookie dead → `anonymous` |
