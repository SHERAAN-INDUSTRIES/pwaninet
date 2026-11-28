# WP2.3 — Acceptance Report

## Implemented endpoint

| Route | Handler | Auth |
|---|---|---|
| `GET /api/v1/bootstrap/` | `pwaninet.api_bootstrap.bootstrap` | Authenticated session required; pending-2FA → 401 `challenge_pending`; anonymous → 401 `authentication_required` |
| `GET /api/v1/bootstrap/unread/` | `pwaninet.api_bootstrap.unread` | Same gate; volatile counters only |

Registered in `pwaninet/urls.py` adjacent to `api/v1/auth/`. Contract
version `1`, typed JSON envelope, `Cache-Control: private, no-store`,
`Vary: Cookie` on every response.

## Actual response structure

`{version, generated_at, account{id,username,display_name,email_verified,
global_role,is_staff,has_completed_onboarding}, capabilities{sections{14
nav keys incl. staff-gated admin_panel/django_admin}, features{voice_calling,
resumable_uploads}}, unread{notifications,messages,group_activity,
workspace_sync}, preferences{7 user pref fields}, release{15 safe scalars},
invites{app_url,platform_url}}` — full schema in
`BOOTSTRAP_API_CONTRACT.md`. `/unread/` returns `{version, generated_at,
unread{…}}` only.

## Files changed

- `pwaninet/api_bootstrap.py` — **new** endpoint module
- `pwaninet/urls.py` — route registration (1 line)
- `pwaninet/context_processors.py` — extracted `invite_tokens_and_urls()`
  from `release_metadata()` (behavior-identical refactor for reuse)
- `tests/wp2_3/` — **new** isolated suite: `settings.py`, `isolation.py`,
  `run.py`, `helpers.py`, `test_bootstrap_api.py` (22 tests)
- `docs/react-migration/wp2/wp2.3/` — 7 reports

No React repository changes. No migrations. No Spark/SALS changes. No
commits/pushes.

## Performance measurements (isolated harness)

| Scenario | Queries | Latency |
|---|---|---|
| Cold bootstrap | 33 | ~189 ms |
| Warm bootstrap | **3** | ~29 ms |
| `/unread/` warm | 3 | ~16 ms |

Key work: release scalars cached globally per native signature (60s)
because `release_metadata()`/`ReleaseService` otherwise costs ~18–26
queries/request (sync write churn); invites cached per user (300s);
unread counters reuse existing 15–30s cached services. Enforced bound:
warm ≤ 15 queries.

## Authorization results

22/22 tests pass covering: anonymous/disabled/expired → 401;
pending-2FA → 401 `challenge_pending` with zero data; staff vs regular
capability split; cross-account isolation (B's notification never appears
in A's payload); account switching reflects new identity; no-store/CSRF/
method enforcement; service-failure degradation; safe-release key set
(payload scanned for session keys, ORM objects, LiveKit credentials).

## Regression results

- WP2.3 bootstrap suite: **22/22 PASS** (58.4s)
- WP2.2 auth contracts: **58/58 PASS** (624.9s)
- WP2.1 security suite: **42/42 PASS** (204.0s)

## Outstanding limitations

1. `uploads/context_processors.py` hardcodes `USE_RESUMABLE_UPLOADS: True`
   for templates vs. the real env-driven setting bootstrap exposes —
   divergence documented; processor fix deferred (changes legacy behavior).
2. Session key excluded from bootstrap — React force-logout matching needs
   a WP2.5+ design decision.
3. Unread freshness bounded by existing 15–30s caches until WP2.5 realtime.
4. Bootstrap does not cover route-specific context (reel data, page
   blocks) — by design; those belong to future per-route contracts (WP2.4+).
5. Release-metadata staleness ≤ 60s (cache TTL) — acceptable for update
   banners; cleared on deploy/restart.

## Verification commands (owner-side)

```bash
cd /home/zayne/projects/pwaninet
.venv/bin/python -m tests.wp2_3.run     # WP2.3 isolated suite (disposable PG)
.venv/bin/python -m tests.wp2_2.run     # WP2.2 auth regression
.venv/bin/python -m tests.wp2_1.run     # WP2.1 security regression
```

## Readiness

**CONDITIONALLY READY** — the bootstrap contract is implemented, tested,
and regression-clean. Conditions (documented, non-blocking for WP2.4
planning): session-key/force-logout decision and realtime counter
invalidation are owned by WP2.5; the uploads-flag processor divergence
should be aligned before React relies on `resumable_uploads` in
production; route-specific context contracts remain future work packages.

Stopping after WP2.3 — awaiting engineering acceptance.
