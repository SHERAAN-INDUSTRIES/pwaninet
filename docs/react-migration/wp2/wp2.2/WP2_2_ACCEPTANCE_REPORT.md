# WP2.2 — Acceptance Report

## Verdict

**CONDITIONALLY READY** — all mandatory authentication contracts are
implemented and verified on the disposable harness; rollout of the React
auth surface is conditioned on the documented limitations below (none
block the contracts themselves; they bound realtime/session-edge cases
owned by WP2.5+).

## Authentication APIs implemented

Additive, versioned, JSON-only — `users/api_auth.py` at `/api/v1/auth/`:

`GET csrf/` · `GET session/` · `POST login/` · `POST register/` ·
`POST logout/` · `POST 2fa/verify/` · `POST 2fa/cancel/` ·
`POST recovery/start|verify|reset/` · `POST email/resend/` ·
`GET email/verify/<uidb64>/<token>/` · `GET accounts/` ·
`POST accounts/switch/`

Google/OAuth intentionally remains on the existing provider-controlled
routes (compatibility preserved; deferred-2FA link contract shared).

## Existing services reused (no competing auth logic)

`CaseInsensitiveAuthBackend`, `PwaniAuthenticationForm`,
`PwaniSignupForm`, `two_factor_service.verify_totp`,
`recovery_code_service.consume_recovery_code`,
`email_verification_service`, `google_auth_service`,
`session_service` (`create_or_update_session`, `revoke_*`,
`perform_device_account_switch`, `set_session_cookie`,
`list_device_accounts`), `device_service`, invite service, login/logout
signals, `_safe_login_next`/`url_has_allowed_host_and_scheme`.

New shared modules (extractions, not duplicates):
`users/services/auth_challenge.py` (pending-2FA machine),
`users/services/recovery_flow.py` (recovery machine, uniform sentinel),
`pwaninet/api_errors.py` (JSON CSRF failure for `/api/`).

## Authentication states supported

`anonymous`, `authentication-pending` (client-side in-flight),
`challenge-pending` (+`challenge_id`), `authenticated` (+minimal
`account`), `session-expired` (client mapping), `signing-out`, plus
recovery sub-states `challenge_issued`/`reset_granted`/`password_reset`
and `registered`. Full mapping in AUTHENTICATION_STATE_MACHINE.md and
REACT_AUTH_INTEGRATION_GUIDE.md.

## Security remediation completed

- **Recovery enumeration (approved WP2.1 deferral):** uniform public
  responses across start/verify/reset; sentinel challenges burn the same
  attempt budget and can never yield grants; HTML + JSON share one
  implementation. Legacy tests updated to the stronger contract.
- **Google redirect continuation defect (pre-existing):** signed GIS
  `state` continuation was consumed then dropped; now threaded through
  `_google_complete_login_redirect` with re-validation.
- **Logout realtime gap:** `user_logged_out` now broadcasts
  `force_logout` for the revoked session key (parity with reset/revoke
  flows).
- **CSRF:** all unsafe endpoints middleware-protected; `/api/` failures
  return structured JSON; anonymous login/register/recovery covered.
- **Session:** rotation on every auth transition; fixation-safe;
  `no-store`/`Vary: Cookie` on all responses; minimal account payload.
- **Rate limits:** login 30/5min, recovery identify 10/5min (atomic,
  shared), 2FA/recovery 5 attempts/challenge, email resend 120s/user,
  Google limits preserved. `Retry-After` on 429s.

## Verification evidence

| Check | Result |
|---|---|
| WP2.2 isolated suite | **58/58 PASS** (492.6s, disposable PG, destroyed) |
| WP2.1 security suite re-run | **42/42 PASS** (149.3s) |
| Legacy `users.tests` + `users.tests_google` | **148/148 PASS** (2 pre-existing skips) |
| WP2.1 Node offline suite | **4/4 PASS** |
| `manage.py check` | clean |
| Database isolation | `wp2-2-*` container, `test_wp2_2`, socket guard, locmem cache — no prod DB/Redis/email/OAuth/AI |

## Legacy compatibility

HTML login/register/logout/2FA/recovery/Google/switch flows preserved —
verified by 148 legacy tests + dedicated compat tests. Registration,
invite handling, onboarding markers, and non-blocking email verification
semantics unchanged. No migrations added.

## Modified/created files (WP2.2)

- `users/api_auth.py` (new), `pwaninet/api_errors.py` (new),
  `users/services/auth_challenge.py` (new),
  `users/services/recovery_flow.py` (new)
- `users/views.py` (shared-service delegation; Google continuation fix)
- `users/signals.py` (logout force_logout broadcast)
- `users/services/session_service.py` (`perform_device_account_switch`,
  `set_session_cookie`, `list_device_accounts` extracted)
- `users/services/email_verification_service.py` (optional request URL)
- `pwaninet/urls.py` (`/api/v1/auth/` include),
  `pwaninet/settings/base.py` (`CSRF_FAILURE_VIEW`)
- `users/tests.py` (drift corrections to actual product behavior)
- `tests/wp2_2/` (harness, settings, helpers, 4 test modules),
  `tests/wp2_1/isolation.py` (parameterized)

## Remaining limitations (explicitly documented)

1. **Realtime authz is connect-time only.** Consumers don't revalidate
   per message; `force_logout` now covers every revocation path, but a
   modified client could hold a socket — full fix is WP2.5 transport
   work. Affected rollout: realtime features only, not auth contracts.
2. **Recovery timing** is same-class, not provably constant-time
   (documented; sentinel uses constant-work compare).
3. **Rate-limit backend:** locmem in tests; production Redis provides
   atomic `incr` — sequential/concurrency behavior source-verified, not
   load-tested.
4. **Browser verification:** cookie/CSRF verified via Django test client
   with `enforce_csrf_checks=True`; no real-browser run executed.
5. **`session-expired`** is a client-side distinction (dead cookie ⇒
   `anonymous` on `/session/`); transport 401s map to it.
6. Google tests mock JWKS; live Google endpoints untested by design.

## Owner-side verification commands

```bash
cd /home/zayne/projects/pwaninet
.venv/bin/python -m tests.wp2_2.run          # 58 auth-contract tests
.venv/bin/python -m tests.wp2_2.run users.tests users.tests_google
.venv/bin/python -m tests.wp2_1.run          # security regression
node tests/wp2_1/offline_library.test.mjs
.venv/bin/python manage.py check
```

## Readiness for WP2.3

Auth contracts are stable, versioned, documented, and regression-covered.
WP2.3 (typed resource APIs) can build on `/api/v1/` conventions, the
structured error shape, `no-store` policy, and the CSRF bootstrap
endpoint. React integration remains read-only until WP2.6/WP4 per plan.

**Stopping here — awaiting engineering acceptance before WP2.3.**
