# WP2.3 — Bootstrap Security Test Report

Suite: `tests/wp2_3/` — disposable PostgreSQL container (`wp2-3-*`,
`test_wp2_3` DB, destroyed after run), locmem cache, no external services.
Runner: `.venv/bin/python -m tests.wp2_3.run` (mirrors WP2.1/WP2.2 harness:
socket guards, migration-conflict check, DB isolation probe).

## Results

**22/22 tests PASS** (58.4s) — `tests/wp2_3/test_bootstrap_api.py`.

## Coverage vs. mission requirements

| Requirement | Test(s) | Result |
|---|---|---|
| Anonymous request | `test_anonymous_gets_401_json`, `test_anonymous_unread_gets_401` | 401 `authentication_required`, JSON error, `private, no-store`, `Vary: Cookie` |
| Authenticated user | `BootstrapSchemaTests` (schema, account, caps, unread, prefs, release, invites, unread endpoint, headers) | 200, stable v1 schema |
| Staff user | `test_staff_capabilities` | `admin_panel`/`django_admin`/`is_staff` true; regular user false (`test_capabilities_sections`) |
| Regular student | all schema tests run as `global_role=NORMAL`, `is_staff=False` | PASS |
| Different accounts / object ownership | `test_bootstrap_never_contains_other_account_data` — user B's `NotificationObject` does not appear in A's payload or unread count | PASS |
| Disabled account | `test_disabled_account_cannot_login_or_bootstrap` — backend rejects login (`is_active=False`), bootstrap 401 | PASS |
| Session expiration | `test_session_expiry_returns_401`, `test_logout_then_bootstrap_401` | 401 after logout/expiry |
| Account switching | `test_account_switch_reflects_new_identity` — real device-login + `/accounts/switch/`; bootstrap returns new account id/username | PASS |
| 2FA challenge pending | `test_pending_2fa_gets_no_bootstrap_data` — real login → `challenge_pending`; bootstrap AND unread return 401 `challenge_pending` with no `account`/`unread` keys | PASS |
| Unauthorized group/document access | Bootstrap exposes no group/document objects at all — only the `group_activity` boolean for the *requesting* user via `check_any_unread_group_activity(user)`; cross-account test above proves no leakage | PASS (by construction + isolation test) |
| No-store headers | asserted on 200 and 401 responses | PASS |
| Query bounds | `test_query_count_bounded` — warm bootstrap ≤ 15 queries (actual: 3) | PASS |
| Error responses | structured `{"error":{"code","message"}}` on all denials; 405 on POST | PASS |
| Stable field types | `test_unread_section_types`, `test_preferences_section`, schema key-set assertions | PASS |
| Safe release configuration | `test_release_section_safe_scalars` — exact key set; payload scan asserts absence of `current_release`, `latest_release`, `session_key`, `sessionid`, `livekit`, `api_secret`, `api_key` | PASS |
| Account switching | see above | PASS |
| Backend service failure | `test_release_metadata_failure_degrades` (200 + version fallback), `test_unread_service_failure_returns_nulls` (per-counter null, no 500) | PASS |
| Context-processor compatibility | release scalars/invites reuse `release_metadata()`/`invite_tokens_and_urls()`; counters reuse the same cached services as nav context; WP2.1+WP2.2 regressions re-run green | PASS |

## Authorization design notes

- `_auth_gate()` checks `auth_challenge.pending_state(request)` **before**
  `is_authenticated` — pending-2FA sessions get `401 challenge_pending`
  even if they somehow also look authenticated (defense in depth).
- Every payload field derives from `request.user` or request headers —
  no client-supplied identifiers are trusted.
- `is_staff` gates only the two admin *hints*; Django admin and
  `admin_dashboard` enforce their own permissions (boundary preserved).
- `session_identity` (`current_session_key`) deliberately excluded —
  session keys are credentials; WP2.5+ owns the force-logout matching
  decision for React.

## Regression results (same session, disposable harnesses)

| Suite | Result |
|---|---|
| WP2.3 bootstrap | **22/22 PASS** (58.4s) |
| WP2.2 auth contracts | **58/58 PASS** (624.9s) |
| WP2.1 security | **42/42 PASS** (204.0s) |

Expected harness noise only: axes middleware warnings, Redis/socket-guard
warnings in WS tests, auth-backend INFO logs. No failures suppressed.

## Known limitations (documented, not suppressed)

- `uploads/context_processors.py` hardcodes `USE_RESUMABLE_UPLOADS: True`
  for templates while bootstrap exposes the real env-driven setting —
  divergence documented in the audit; processor alignment deferred.
- Session-key exclusion means React cannot do session-key-matched
  force-logout the way `session_guard.js` does — tracked for WP2.5.
- Unread counter freshness bounded by existing 15–30s service caches;
  realtime invalidation is WP2.5.
