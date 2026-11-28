# WP2.2 — Google & OAuth Compatibility

## Decision: no new JSON endpoint

Google sign-in remains the existing provider-controlled browser flow.
WP2.2 adds **compatibility**, not a second OAuth architecture:

- `POST /users/google/complete/` — GIS ID-token (`credential`) JSON POST,
  CSRF-protected, rate-limited (`GOOGLE_COMPLETE_RATELIMIT_*`).
- `POST /users/google/redirect/` — redirect-mode flow with the Google
  double-submit `g_csrf_token` cookie mechanism (provider-specific CSRF
  exception — deliberately preserved, not weakened).
- `POST /users/google/link/` — explicit account linking.

## What changed (minimal, shared-state only)

`users/views.py` Google paths now call
`auth_challenge.stash_pending(..., google_link=link_record)` instead of
inline session writes — **same session keys, same semantics**. The
deferred-link contract (`_google_pending_link{,_sub}`) is completed by
`auth_challenge.complete_login` only **after** 2FA succeeds, for both
HTML and JSON challenge surfaces.

`email_verification_service.send_verification_email(user, request=None)`
gained an optional request for correct absolute URLs — backward
compatible (all existing callers unchanged).

## Verified behaviors

- Disabled provider (`GOOGLE_LOGIN_ENABLED=False`): `/google/complete/`
  → 403 JSON `{"message": "...unavailable..."}` — WP2.2 compat test.
- `/google/redirect/` endpoint reachable (not 404); `g_csrf` enforcement
  untouched.
- 2FA-enrolled Google user → `challenge_pending` session state →
  JSON `/2fa/verify/` can complete it (shared state machine).
- Safe continuation: `_google_safe_next` same-host sanitization
  unchanged; OAuth/invitation `next` continuation preserved.
- `tests_google.py` legacy suite exercises token verification, audience/
  issuer checks, email-collision link-not-merge, races, redirect flow —
  re-run under the WP2.2 harness (results in
  AUTHENTICATION_REGRESSION_TEST_REPORT.md).

## Explicit non-goals

- No JWT, no token issuance, no native credential store.
- No Vasto Workspaces OAuth redesign.
- No real Google credentials/network in tests — JWKS fetch is mocked;
  tests sign real RSA JWTs locally.
- Provider browser redirects remain HTML/302 flows, separate from the
  JSON API by design.
