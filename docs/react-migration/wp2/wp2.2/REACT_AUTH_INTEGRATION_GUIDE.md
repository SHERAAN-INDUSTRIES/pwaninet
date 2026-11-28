# WP2.2 — React Auth Integration Guide

**No React changes were made in WP2.2** (repo read-only). This documents
the mapping the WP2.6/WP4 integration must implement against the existing
WP1 foundation (`/home/zayne/projects/vasto-frontend`).

## Transport fit (already compatible)

WP1 `src/api/client.ts` requires: same-origin relative paths,
`credentials` mode, `redirect: 'manual'`, `cache: 'no-store'`, explicit
`Accept`, `X-Request-ID`, a `CsrfProvider` for unsafe methods, no unsafe
retries, and HTML/redirect = protocol failure. Every `/api/v1/auth/`
endpoint satisfies this: JSON-only, no redirects, `no-store`, stable
errors. **No client changes needed for transport.**

## CSRF provider implementation (required addition)

```ts
// pseudo — maps to existing CsrfProvider port
csrf = {
  async getToken() {
    const res = await api.get('/api/v1/auth/csrf/'); // GET, safe
    return res.csrfToken; // send as X-CSRFToken on unsafe calls
  }
}
```
Cache the token in memory only; re-bootstrap on `csrf_failed` (403) or
after login/logout transitions. Never persist it.

## AuthState mapping

| Call | Result → `AuthState` |
|---|---|
| bootstrap | `GET /session/` → `anonymous`/`authenticated`/`challenge_pending` |
| `POST /login/` | `challenge_pending` → `challenge-pending{challengeId: challenge.challenge_id}`; `authenticated` → `authenticated{accountId: account.id}` |
| `POST /2fa/verify/` | `authenticated` → `authenticated`; `invalid_code` → stay `challenge-pending` (surface `remaining_attempts`); `too_many_attempts`/`challenge_expired`/`no_challenge` → `anonymous` |
| `POST /2fa/cancel/` | → `anonymous` |
| `POST /logout/` | → `signing-out` then `anonymous` |
| any `401` on authed call | → `session-expired` (distinguishable from `anonymous` only client-side) |
| `POST /register/` | `registered` → `anonymous` + route to login (`next` hints target) |
| recovery flow | sub-state machine, stays `anonymous`; `password_reset` → route to login |

`accountId` must be `account.id` (string pk) wrapped by the existing
`accountId()` validator — it accepts `^[A-Za-z0-9_-]{1,128}$`; Django
integer pks pass.

## Account generation / isolation (WP1 rules apply)

- `authenticated` → create/enter `AccountBoundary{environment, accountId,
  generation}`; `accounts/switch` = **new boundary** (new accountId +
  generation bump): abort in-flight requests, advance generation, clear
  account-scoped TanStack keys, purge Dexex/IDB via `StorageScope`, drop
  realtime subscriptions, then re-bootstrap `/session/`.
- `challenge-pending` carries **no** account identity — do not create an
  `AccountBoundary` until `authenticated`.
- Recovery/reset revokes other sessions server-side; other tabs learn via
  `force_logout` WS event — client must handle it as forced
  `session-expired` → re-login (WP2.5 hardens transport).

## Error mapping (`ApiError.kind` via `statusKind`)

| Backend | HTTP | `kind` | Client action |
|---|---|---|---|
| `invalid_credentials` | 401 | `authentication` | stay `anonymous`, show generic error |
| `csrf_failed` | 403 | `authorization`→ treat as `csrf` | re-bootstrap token, single manual retry allowed (never auto-retry unsafe) |
| `validation_failed` | 400 | `validation` | surface `error.fields` |
| `invalid_code` | 400 | `validation` | stay `challenge-pending`, show `remaining_attempts` |
| `no_challenge`/`challenge_expired`/`invalid_grant`/`invalid_token` | 400 | `validation`/`protocol` | reset to `anonymous`, restart flow |
| `authentication_required` | 401 | `authentication` | → `anonymous`/`session-expired` |
| `too_many_attempts`/`rate_limited` | 429 | `rate-limit` | honor `Retry-After`, no retry |
| `account_not_available` | 404 | `protocol` | surface "not on this device" |
| 5xx | 500 | `server` | no unsafe retry |

`error.code` is the stable machine id; `error.message` is human text —
localize client-side if needed, never parse `message`.

## Headers/cookies summary

- Send: `X-CSRFToken` (unsafe), `X-Device-ID` (accounts endpoints),
  `X-Request-ID` (client already does), `Accept: application/json`.
- Receive: `Set-Cookie: sessionid` (HttpOnly), `csrftoken`, JSON body.
- `Cache-Control: private, no-store` on everything — do not cache auth
  responses in TanStack Query persisters.

## Synthetic payloads (tested shapes)

```jsonc
// POST /login/ → 2FA user
{"state":"challenge_pending","challenge":{"type":"two_factor",
 "methods":["totp","recovery_code"],"challenge_id":"aB3x..."}}

// POST /2fa/verify/ → success
{"state":"authenticated","account":{"id":"7","username":"jane",
 "display_name":"Jane","email_verified":true},"next":"/","warnings":[]}

// POST /recovery/start/ (any username — uniform)
{"state":"challenge_issued","challenge":{"type":"recovery_2fa"}}
```

## Required frontend work (future WPs, not done here)

1. `CsrfProvider` backed by `GET /api/v1/auth/csrf/` (memory-cached).
2. Auth adapter mapping the table above onto `AuthState`.
3. `force_logout` WS message handler → `session-expired` (WP2.5+).
4. Recovery sub-flow screens consuming start/verify/reset.
5. Account-switch UI → boundary rotation per WP1 isolation rules.
