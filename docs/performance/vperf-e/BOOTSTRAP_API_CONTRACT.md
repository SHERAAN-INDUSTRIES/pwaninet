# VPERF-E3 — Bootstrap API Contract & Optimization Plan

Status: **analysis complete; sectioned contract proposal for VPERF-B
coordination; implementation pending approval.**

Existing endpoints (all under `/api/v1/bootstrap/`, all `_auth_gate`d —
401 for anonymous and pending-2FA, `private, no-store`, `Vary: Cookie`):

- `GET /` — full envelope v1
- `GET /unread/` — volatile counters only (already the cheap path)
- `GET /avatar/` — authorized avatar transport

## Measured behavior

| State | Wall | Queries | Notes |
|---|---|---|---|
| Warm (LocMemCache hot) | ~21 ms in-process / ~135 ms nginx / ~0.5 s edge | 5 | session, user, deviceaccount, usertwofactor, workspacesyncstate |
| Cold (post-restart / TTL expiry) | ~2.9 s TTFB observed | — | release_metadata + recommendation engine + unread misses |

Envelope sections and their cost drivers (`pwaninet/api_bootstrap.py`):

| Section | Cost driver | Current caching |
|---|---|---|
| `account` | `_account_payload` + `resolve_avatar` (pure Python) | none needed — cheap |
| `capabilities` | `calling_configuration(request)` + settings reads | none |
| `unread` | 4 services: `check_any_unread_group_activity` (15 s cache), `workspace_notification` (**uncached DB read**), `get_cached_unread_count` (30 s), `get_cached_unread_message_count` (30 s) | partial |
| `preferences` | 7 user fields | none — free (user already loaded) |
| `release` | `release_metadata()` — ReleaseService, expensive | 60 s per native-signature |
| `invites` | `invite_tokens_and_urls()` | 300 s per user |
| `explore_groups` | `UnifiedRecommendationEngine.get_recommended_groups(limit=8)` | **none — runs every call** |

## Proposed sectioned contract (for VPERF-B)

Keep `GET /api/v1/bootstrap/` byte-compatible for Django templates and
legacy consumers. Additive-only section endpoints:

- `GET /api/v1/bootstrap/chrome/` — `version`, `account`, `capabilities`,
  `preferences`. Target: essential shell data, no counters, no
  recommendations, no release/invite computation. Expected warm ~10–15 ms
  in-process.
- `GET /api/v1/bootstrap/unread/` — **exists**; extend payload optionally
  with `group_activity`/`workspace_sync` if VPERF-B wants one call
  (additive fields, same version).
- `GET /api/v1/bootstrap/secondary/` (name TBD with VPERF-B) — `release`,
  `invites`, `explore_groups`. Long staleTime on the client; fetched after
  shell interactive.

Contract rules: same `_auth_gate`, same envelope `version` field, sections
independently cacheable, no section may leak data another section withholds
(all require the same authentication level today — no new exposure).

## Optimization list (independent of contract split)

1. **`explore_groups` caching.** Recommendation results are expensive and
   semi-static. Cache per user with short TTL (60–120 s) under key
   `bootstrap:explore:v{ver}:{user.pk}`; invalidate on follow/group-
   membership mutations if a cheap hook exists, otherwise rely on TTL.
   Must keep the try/except degradation to `[]`.
2. **`workspace_notification` uncached read** — `WorkspaceSyncState` lookup
   per bootstrap+unread call. Add a short cache (15–30 s) with
   invalidation on sync-state writes, or fold into the unread section's
   existing pattern.
3. **`calling_configuration(request)`** — verify it isn't re-reading
   settings/DB per call; cache the user-independent portion.
4. **Repeated settings reads** — audit `_capabilities` for per-request
   `getattr(settings, ...)` (cheap) vs DB-backed config (check
   `calling_configuration` and feature flags).
5. **Account serialization** — already minimal; `resolve_avatar` is pure
   Python. No change needed.
6. **Do not cache authorization decisions.** `_auth_gate` result stays
   per-request; cached sections are post-gate data only.

## Invalidation strategy

- LocMemCache today → keys are process-local, wiped on restart (safe).
- If a shared cache is adopted (WP-E5), keys must include user pk where
  data is account-scoped; release scalars stay global per native signature.
- TTLs bounded (≤300 s); mutation-driven invalidation only where a clear
  write path exists (e.g., unread counters already invalidate via
  `invalidate_unread_count_cache`).

## Coordination notes

- VPERF-B owns frontend consumption (`useIntegratedShell`); this contract
  is additive so no breaking change is required on either side.
- VPERF-D owns media serializers — `account.avatar` resolution
  (`resolve_avatar`) is shared; any change there must keep the `?v=`
  versioning contract.
