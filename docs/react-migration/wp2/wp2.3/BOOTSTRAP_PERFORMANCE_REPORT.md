# WP2.3 — Bootstrap Performance Report

Measured in the disposable WP2.3 harness (isolated PostgreSQL container,
locmem cache, Django test client, `tests.wp2_3.settings`). Latency numbers
are single-request wall times on a shared dev host — treat as relative
baselines, not production SLAs. Absolute production latency will differ;
the query counts and cache behavior are the durable contract.

## Measured baseline (see verification commands)

| Scenario | Queries | Latency | Notes |
|---|---|---|---|
| Cold bootstrap (all caches empty, first request) | 33 | ~189 ms | Includes one-time ReleaseService sync attempts, invite `get_or_create`, counter aggregation queries |
| Warm bootstrap (steady state) | **3** | ~29 ms | session lookup, user fetch, workspace-sync-state lookup; all counters/release/invites cache-hit |
| `GET /unread/` warm | 3 | ~16 ms | session + user + workspace state (unread counters cache-hit) |
| Payload size | — | — | ~1.6 KB JSON measured on `/unread/`; full bootstrap ≈ 2–3 KB |

An earlier probe run measured cold ≈ 1240 ms under heavier host contention;
the durable contract is the query counts and cache behavior, not absolute
wall time on a shared dev host.

Regression bound enforced by test: warm bootstrap ≤ 15 queries
(`test_query_count_bounded`) — catches N+1 regressions while tolerating
release-service variance.

## Where the queries go (warm path)

1. `django_session` lookup (SessionMiddleware)
2. `users_user` fetch (AuthenticationMiddleware)
3. `workspace_workspacesyncstate` lookup (`unread.workspace_sync`)

Everything else is cache-backed:

- `unread.notifications` → `get_cached_unread_count` (30s TTL,
  single aggregate query on miss)
- `unread.messages` → `get_cached_unread_message_count` (30s TTL,
  single aggregate query on miss)
- `unread.group_activity` → `check_any_unread_group_activity` (15s TTL)
- `release.*` → `bootstrap:rel:v1:{native_sig}` (60s TTL, **global** —
  user-independent)
- `invites.*` → `bootstrap:inv:v1:{user.pk}` (300s TTL, per-user)

## Key optimization finding

The naive approach — calling `release_metadata()` per request — costs
~18–26 queries **per request** because `ReleaseService.get_current_release()`
and `get_latest_release()` each attempt `ensure_git_release_in_db()` sync
transactions (SELECT/INSERT/ROLLBACK churn observed in the isolated DB).
That is what every Django page render pays today via the context processor.

Bootstrap avoids amplifying it:

- Release scalars are user-independent → cached **globally** per native-app
  signature for 60s, so the sync churn runs at most once per minute per
  UA class across ALL users.
- Invite URLs are per-user but stable → cached per user for 300s.
- Only serialized-safe scalars are cached — ORM `Release` objects are
  never written to the cache.
- Cache backend failures degrade gracefully (`_cache_get/_cache_set`
  swallow errors → compute-through), so a Redis outage returns correct
  data at higher query cost rather than failing.

## Cold-path cost & invalidation contract

- First bootstrap per (native signature, 60s window) pays the
  `release_metadata()` cost once globally; first bootstrap per user per
  5min pays invite resolution (~4 queries).
- Unread counters refresh on their existing service TTLs (15–30s) or via
  `GET /unread/`; realtime invalidation lands in WP2.5.
- Release metadata staleness ≤ 60s — acceptable for version/update
  banners; `app_mandatory_update` changes propagate within the TTL or on
  process restart (deploys restart workers anyway).
- No N+1: every section is a fixed set of service calls; user-specific
  loops do not exist in the payload assembly.

## Optional-subsystem degradation

| Subsystem | Failure behavior |
|---|---|
| Release metadata (`release_metadata`) | Falls back to `pwaninet.version` scalars (`app_version`, `app_build`, `app_environment`); other release keys null; invites attempted independently |
| Invite service | `invites.app_url`/`platform_url` = null; bootstrap still 200 |
| Unread counter (any one) | That key = null; others unaffected; documented `int|bool|null` contract |
| Cache backend | Compute-through (slower, correct) |
| Auth/session | Hard 401 — never degraded |

## Payload size

Fixed-schema JSON, no lists of domain objects — predictable ~2–3 KB.
No unbounded fields (no message bodies, group lists, document metadata).

## What was NOT done

- No changes to template context processors' runtime cost for Django pages
  (out of scope; the `release_metadata` sync churn exists there today).
- No CDN/service-worker caching of authenticated bootstrap (forbidden by
  contract; `private, no-store` enforced and tested).
