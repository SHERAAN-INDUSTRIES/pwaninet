# VPERF-E5 — Django Cache Architecture Audit

## Current state

- **hosted_dev**: `LocMemCache`, LOCATION `vasto-hosted-dev`, KEY_PREFIX
  `hosted-dev`. Single uvicorn worker → correct and sufficient; process-local
  is a feature (no cross-worker invalidation needed, restart wipes safely).
- **base/local**: `FallbackRedisCache` → Redis at `127.0.0.1:6379/0`
  (confirmed running: PONG, ~2.6 MB used — shared with Celery broker).
- Session engine: `django.contrib.sessions.backends.db` everywhere (no
  override). See SESSION_PERFORMANCE_REPORT.md for the cached_db analysis.

## Existing cache usage (project code, excl. venv)

| Key pattern | TTL | Owner | Purpose |
|---|---|---|---|
| `bootstrap:rel:v{n}:{native_sig}` | 60 s | api_bootstrap | release scalars |
| `bootstrap:inv:v{n}:{user.pk}` | 300 s | api_bootstrap | invite URLs |
| `feed:reels_carousel:v{n}:{uid}:{offset}` | 120 s | feed_service | reels carousel — **caches Post model instances** |
| `feed:reels_carousel:version` | ∞ | feed_service | cache-busting counter |
| `feed:following_ids:{uid}` | 60 s | feed_service (template path only) | following ids |
| `notif:unread_count:user:{id}` | 30 s | notification_service | unread badge |
| `msg:unread_count:user:{id}` | 30 s | messaging.context_processors | unread badge |
| group-activity key | 15 s | notification_service | nav red dot |
| `devalert:blocked:{uid}` | 60 s | device_block_middleware | blocked-device hashes |
| `admin-dashboard:activity:{uid}:{date}` | 120 s | user_activity mw | analytics throttle |
| maintenance lock key | — | maintenance mw | maintenance mode |
| ratelimit keys (`vasto:ratelimit:*`) | window | api_auth/recovery_flow | fixed-window limits |

~571 `cache.*` call sites project-wide (includes template `{% cache %}` and
service-level usage in releases, notifications, posts, workspace).

## Assessment

**Sound patterns already present:** bounded TTLs everywhere, per-user key
scoping for account data, global-per-signature scoping for user-independent
data, fail-open `_cache_get`/`_cache_set` wrappers in bootstrap, versioned
reels key.

**Gaps / risks:**

1. `get_reels_carousel` caches **evaluated Post model instances** in
   LocMemCache. Works single-process, but: (a) pickled instances bypass
   per-request prefetch — serializer then re-queries relations per reel
   (part of feed N+1); (b) if a shared cache is adopted, stale instances
   could outlive schema changes; (c) instances hold no viewer state, but
   the *queryset* used `visible_posts_for(user)` — **the cache key includes
   user id**, so visibility is per-user. Acceptable, but recommend caching
   ids + refetching with proper prefetch, or accepting current behavior
   documented.
2. `workspace_notification` (`WorkspaceSyncState` read) is **uncached** —
   called by both `/bootstrap/` and `/bootstrap/unread/` per request.
3. `_branding_payload` (session endpoint) uncached — see session report.
4. `UnifiedRecommendationEngine.get_recommended_groups` uncached per
   bootstrap call — see bootstrap contract.
5. **No cache-key registry.** Keys are stringly-typed across modules;
   ownership is implicit. Recommend a small `pwaninet/cache_keys.py`
   constants module *if* new shared caching is approved — not required for
   LocMemCache-local changes.

## Recommendations

- **Keep LocMemCache for hosted_dev.** Redis exists locally for Celery, but
  pointing Django's default cache at Redis db0 couples web latency to the
  broker and adds a failure mode (Redis down → every cache.get raises →
  views must fail open; current code mostly does via wrappers, but not
  uniformly). If a second worker is ever introduced, revisit with
  `FallbackRedisCache` on a **separate logical DB** (e.g. `/2`) and document
  memory estimate then.
- Adopt targeted additions only: branding payload, workspace-sync state,
  explore-groups recommendations — all bounded TTL, all fail-open.
- No per-app caching silos; reuse `django.core.cache.cache` and the
  existing key-prefix convention.
