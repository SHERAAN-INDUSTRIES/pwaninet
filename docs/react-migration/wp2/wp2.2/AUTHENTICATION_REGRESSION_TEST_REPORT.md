# WP2.2 — Authentication Regression Test Report

All execution on the disposable PostgreSQL/pgvector harness
(`tests/wp2_2/run.py` — `wp2-2-*` container, db/user `wp2_2`,
`test_wp2_2`, destroyed after run; external sockets blocked; locmem cache;
no real email/OAuth/AI calls). React repo untouched.

## Executed results

| Suite | Command | Result |
|---|---|---|
| WP2.2 auth contracts | `.venv/bin/python -m tests.wp2_2.run` | **58/58 PASS** (492.6s) |
| WP2.1 security regression | `.venv/bin/python -m tests.wp2_1.run` | **42/42 PASS** (149.3s) |
| WP2.1 Node offline | `node tests/wp2_1/offline_library.test.mjs` | **4/4 PASS** |
| Django system check | `.venv/bin/python manage.py check` | clean (0 issues) |
| Legacy auth tests | `.venv/bin/python -m tests.wp2_2.run users.tests users.tests_google` | **148/148 PASS** (2 skipped, pre-existing) — see breakdown |

## WP2.2 suite coverage (58 tests, 4 modules)

- `test_auth_api.py` (20): CSRF bootstrap/session, login success/invalid/
  unknown/disabled/case-insensitive/email-identifier, missing fields,
  unsafe `next`, session-cookie rotation, session reflection, logout +
  invalidation, anonymous logout, missing/invalid CSRF → JSON 403,
  register success/duplicate/mismatch/invalid-username/email-handle,
  no-store headers.
- `test_auth_2fa.py` (9): password-never-authenticates, TOTP complete,
  wrong-code ladder + lockout, recovery-code single use, no-challenge,
  expiry, cancel, cross-session rejection, non-2FA direct login.
- `test_auth_recovery.py` (13): uniform start/verify across
  eligible/ineligible/ghost, ineligible never grants, no-2FA cannot
  recover, happy path + re-login, grant single-use/expiry, session
  revocation on reset, recovery-code consumption, 11th-start 429,
  verify lockout, mismatch/weak password, challenge expiry.
- `test_auth_compat.py` (16): legacy HTML login + 2FA challenge,
  uniform HTML recovery + eligible completion, device accounts list,
  switch round-trip, foreign-account 404, unauthenticated 401, email
  resend uniform/rate-limit/auth-required, verify token/bad token,
  Google-disabled 403, redirect endpoint reachable.

## Legacy `users.tests` + `users.tests_google` (148 tests)

First harness run: 6 failures + 29 errors — triaged as:

1. **Isolated-settings gaps (harness, not product):** missing
   `GOOGLE_COMPLETE_RATELIMIT_*`, `GOOGLE_JWKS_*`, `GOOGLE_ALLOWED_HD`
   attributes → added to `tests/wp2_2/settings.py`.
2. **Pre-existing test drift (asserted outdated behavior):**
   - Login enumeration tests expected the old message text; product
     message is `Invalid username, email, or password.` → assertions
     updated (enumeration property still asserted).
   - Phase4 identify tests asserted the WP2.1-deferred enumeration leak
     ("No account found"/"2FA not enabled" errors). Engineering approved
     uniform responses in WP2.2 → tests rewritten to assert the uniform
     302 + sentinel session state.
   - `test_password_reset_rate_limiting` posted `email` (never a valid
     field — pre-existing failure at HEAD) and expected the old 5-attempt
     limit → updated to `username` + the actual 10/300s WP2.1 limit.
   - Two `render_to_string` tests lacked request context (context
     processors never ran) → now render with `RequestFactory` request +
     `AnonymousUser`, matching real page rendering.
3. **Real pre-existing defect found & fixed (in scope):**
   `google_redirect_view` consumed the signed GIS continuation state but
   `_google_complete_login_redirect` re-derived `next` from POST/GET only,
   silently dropping OAuth continuation after successful login/2FA.
   Fixed by threading the resolved `next_url` through (re-validated by
   `_safe_login_next`). Covered by
   `test_known_google_user_returns_to_safe_oauth_continuation` and
   `test_two_factor_user_goes_through_challenge`.

Failing-subset re-run: **77/77 PASS** (253.5s).
Full 148-test confirmation run: **148/148 PASS** in 974.6s (2 skipped —
pre-existing skips unrelated to WP2.2, e.g.
`test_duplicate_emails_rejected_server_side` schema limitation). All
previously failing/erroring tests now pass.

## Failure classification

- Product defects fixed in WP2.2: Google redirect continuation loss;
  recovery enumeration (approved remediation); logout WS notification gap.
- Harness/settings gaps fixed: wp2_2 settings missing Google attrs and
  `AUTH_PASSWORD_VALIDATORS` (empty validator list would have let weak
  passwords pass — caught by `test_weak_password_rejected`).
- Test drift corrected against actual product behavior — no assertion
  was weakened to hide a defect; enumeration tests now assert the
  *stronger* uniform contract.
- No Spark/SALS files touched; SALS regression unaffected (no shared
  code paths modified).

## Not executed / limitations

- No real browser run: cookie/CSRF semantics verified via Django test
  client with `enforce_csrf_checks=True` (production-equivalent
  middleware), not a real browser.
- Concurrent recovery limiter verified logically + sequentially; locmem
  `incr` is atomic in CPython but the shared-production-backend path is
  source-inspected, not load-tested.
- Google tests mock JWKS; no live Google endpoint contacted.
