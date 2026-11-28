# WP2.2 — Two-Factor Authentication Report

## Architecture (unchanged, now shared)

`users/services/auth_challenge.py` is the single pending-challenge state
machine used by **both** the HTML view (`login_2fa_challenge_view`) and the
JSON API (`api_auth.auth_2fa_verify`). `users/services/two_factor_service.py`
and `recovery_code_service.py` are untouched.

## Contract

1. `POST /login/` with valid credentials for a 2FA user →
   `200 {"state":"challenge_pending","challenge":{"type":"two_factor",
   "methods":["totp","recovery_code"],"challenge_id":"..."}}`.
   `stash_pending` records `_2fa_pending_user_id/ts/next/attempts/
   device_id/backend/challenge_id`. The user is **not** authenticated.
2. `POST /2fa/verify/ {"code"}` → `verify_code` tries `verify_totp` then
   `consume_recovery_code`; success → `complete_login` → `auth_login`
   (session rotation) → `200 authenticated` + `warnings` (e.g. last
   recovery code used).
3. `POST /2fa/cancel/` → clears all `_2fa_*`/`_google_pending_link*` keys.

## Guarantees verified by tests (58-test WP2.2 suite)

- Password alone never authenticates (`test_password_alone_never_authenticates`).
- TOTP success completes login; wrong codes → `invalid_code` with
  `remaining_attempts`; 5 failures → challenge destroyed + `429`.
- Recovery codes are single-use (`test_recovery_code_single_use`).
- Challenge is session-bound: a second client gets `no_challenge`
  (`test_challenge_bound_to_initiating_session`).
- Expiry: >900s → `challenge_expired` (mocked clock test).
- Cancel clears state; subsequent verify → `no_challenge`.
- TOTP replay protection (`last_used_timestep`, atomic
  `select_for_update`) is enforced by the service — observed rejecting
  same-timestep codes in logs.
- `GET /session/` during challenge returns `challenge_pending`, never
  `authenticated`.

## Deferred Google link

`stash_pending(..., google_link=...)` stores `_google_pending_link{,_sub}`;
`complete_login` creates the `GoogleAccount` link **after** 2FA succeeds —
a forged/unsigned Google identity can never link before the second
factor. Verified by source inspection + `tests_google` 2FA-link tests
(running in legacy regression pass).

## Enrollment & management

Unchanged: `initialize_two_factor`, `confirm_and_enable_two_factor`,
`disable_two_factor`, recovery-code regenerate/consume views under
`/users/settings/` and `/users/api/security/` remain HTML/session-scoped.
Full settings UI migration is WP11 — out of scope.

## Secrets exposure

No endpoint returns TOTP secrets, recovery codes, `encrypted_secret`, or
`last_used_timestep`. `_account_payload` is the only identity surface.

## Known residual

- TOTP `valid_window` drift = `settings.TOTP_ALLOWED_DRIFT` (default 1) —
  unchanged.
- Challenge state is session-cookie-bound; a stolen pre-auth session
  cookie could complete a challenge — same exposure as the HTML flow
  (parity, not a regression).
