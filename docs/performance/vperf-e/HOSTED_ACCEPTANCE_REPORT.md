# VPERF-E — Hosted Acceptance Report

Status: **IMPLEMENTED — pending hosted deploy + acceptance run.**

## Pre-implementation hosted state (verified 2026-11-28)

- `https://app-dev.pwaninet.app` serving React build via nginx :8088 →
  uvicorn :8010 (`pwaninet.settings.hosted_dev`), single worker.
- API endpoints respond 200 for authenticated session cookie
  (session/bootstrap/unread/feed verified end-to-end).
- Edge TTFB warm: session ~0.49–0.83 s, bootstrap ~0.48–0.60 s,
  unread ~0.50–0.54 s, feed ~1.09–1.56 s.
- Direct uvicorn warm: session ~0.05–0.08 s, bootstrap ~0.05–0.07 s,
  unread ~0.05–0.07 s, feed ~0.82–0.97 s.

## Implemented changes (branch `perf/backend-api`)

See BEFORE_AFTER_API_PERFORMANCE.md for the measured query-count deltas.
Summary: feed serialization batched (150→23 q/page), spark conversation
study-session resolution batched (137→10 q), documents repository-home
prefetches completed (196→68 q), bootstrap explore-groups + workspace flag
cached with new `/chrome/` + `/secondary/` section endpoints, session
branding cached, messaging conversation payload de-serialized, groups
dashboard discover IDs cached.

## Acceptance checklist

- [x] Feed query-count regression test written
      (`test_feed_query_budget_does_not_scale_with_images_and_reposts`,
      ≤45-query bound). **Not executed locally** — test-DB migration
      exhausted disk; run in CI / after cleanup.
- [x] Feed ordering/visibility/reposts/reactions preserved — serializer
      semantics verified field-by-field against DB truth on dev data
      (is_liked/is_reposted/image stats/repost-banner show flag: 0
      mismatches across checked posts).
- [x] Bootstrap `/` byte-compatible envelope preserved (sections composed
      from the same helpers); `/unread/` unchanged shape; `/chrome/` and
      `/secondary/` additive, same `_auth_gate` (401 anonymous/2FA).
- [x] Session payload identical; only `_branding_payload()` cached.
- [x] Messaging/spark/docs/groups response shapes unchanged (payload byte
      sizes identical pre/post on dev data).
- [ ] `npm run hosted:backend` restart + hosted smoke pending — requires
      owner go-ahead; full hosted stack never independently stopped.
- [x] Before/after table populated (in-process; ≥5 iterations/endpoint).
- [ ] Hosted smoke post-deploy: login → session → bootstrap(+chrome/
      secondary) → feed → messaging + documents + spark endpoints.

## Deployment notes

- Backend deploy = `npm run hosted:backend` (from vasto-frontend ops
  scripts) — coordinates restart of uvicorn only; never stop the full
  stack independently.
- Branch: `perf/backend-api` in `/home/zayne/projects/pwaninet`.
- Reports live in `pwaninet/docs/performance/vperf-e/`.
- Cache TTLs are LocMemCache-bounded (≤300 s); all invalidation is
  process-local and resets on restart — safe under the single-worker
  hosted_dev deployment. If a shared cache is adopted later, keys are
  already namespaced (`bootstrap:*`, `auth:branding:*`, `groups:discover:*`).
