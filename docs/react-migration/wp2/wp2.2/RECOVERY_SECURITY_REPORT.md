# WP2.2 — Recovery Security Report

Engineering approved remediation of the WP2.1-deferred recovery
enumeration issue. Implemented via `users/services/recovery_flow.py`
(shared by HTML views and JSON API — one state machine, no drift).

## Enumeration resistance design

`begin_recovery(username)` resolves the account internally but produces
**identical public outcomes** for every non-empty username:

- Existing + 2FA → real pending challenge (`_pw_recovery_user_id = pk`).
- Existing without 2FA / nonexistent → **sentinel** challenge
  (`_pw_recovery_user_id = -1`, `_pw_recovery_ineligible = True`).

At verify time the sentinel burns the same attempt budget with a
constant-work dummy `hmac.compare_digest` and returns the same
`invalid_code`/`remaining_attempts` shape as a real wrong code — until
lockout. A sentinel can **never** produce a reset grant
(`verify_code` has a defensive unreachable-branch guard).

Public surface therefore reveals nothing about: account existence, 2FA
enrollment, or configured recovery methods — at start, verify, or reset
stages. HTML flow changed accordingly: `password_recovery_identify_view`
no longer renders "No account found"/"2FA not enabled" errors; it issues
the same challenge + redirect for everyone (legacy tests updated to the
approved contract).

## Rate limiting

`identify_rate_limited`: atomic fixed-window 10 attempts/300s per IP via
`cache.add`+`incr` (WP2.1 remediation retained; locmem fallback is
non-atomic get/set — documented limitation, production cache backend
provides atomicity). Applies identically to HTML and JSON `start`.
`429` + `Retry-After: 300`.

## Grant security

- `_pw_reset_grant_token` = `secrets.token_urlsafe(32)`, session-bound,
  900s expiry, single-use (cleared only on successful reset).
- `complete_password_reset` runs Django `validate_password`, then
  `set_password`, clears the grant, and revokes **all** prior sessions +
  devices (`revoke_session_keys` → `revoke_all_user_sessions` →
  `dispatch_force_logout`) — a stolen session cannot survive recovery.
- Grant survives password-validation errors so users can retry
  (verified: mismatch → 400, retry → 200).
- Verified: replay after consumption → `invalid_grant`; expired grant →
  `invalid_grant`; cross-session grant use impossible (session-bound).

## Timing note (honest assessment)

Real path does a TOTP verify + possible recovery-code DB lookup; sentinel
path does one `hmac.compare_digest`. Difference is microseconds-scale DB/
crypto work — documented, not claimed constant-time. No artificial delay
was added (would itself be a signal and hurt UX).

## Legacy compatibility

HTML `/users/password_reset/*` flow preserved end-to-end (uniform
redirect → verify → set-password → login). `?fresh=1` still clears state;
GET auto-resume still works via `grant_state`/`pending_state`.

## Test evidence (WP2.2 suite)

Uniform start/verify bodies across eligible/ineligible/ghost accounts;
ineligible never obtains grant; rate limit at 11th start; verify lockout
after 5; grant single-use/expiry; reset revokes live sessions; recovery
code consumed during recovery; weak/mismatch password handling; HTML
parity tests in `test_auth_compat.py`.
