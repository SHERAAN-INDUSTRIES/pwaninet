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

- [x] Feed query-count regression test written AND executed:
      `tests.wp2_3.test_home_feed` — 9 tests, all PASS in 67.8 s against
      the disposable pgvector container (incl.
      `test_feed_query_budget_does_not_scale_with_images_and_reposts`,
      ≤45-query bound).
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
- [x] `npm run hosted:backend` restart executed; post-restart health suite
      all PASS (root_redirect, spa_shell, django_health, api_session 200,
      api_no_store, ws_route, backend/proxy processes).
- [x] Before/after table populated (in-process; ≥5 iterations/endpoint).
- [x] Hosted smoke post-deploy (app-dev.pwaninet.app, president account,
      warm, incl. ~450 ms edge constant):
      session 0.37–0.63 s; bootstrap 0.34 s warm (2.8 s first cold hit);
      unread 0.29 s; chrome 0.31–0.40 s; secondary 0.34–0.36 s;
      feed 0.53–0.85 s; messaging conversations 1.1–1.6 s;
      documents repository-home 1.1–1.9 s;
      spark conversations 0.45–0.68 s; groups dashboard 0.74–0.93 s.
      All 200; feed/bootstrap payload contracts verified (expected keys,
      pagination fields, no shape drift).

## Deployment notes

- Backend deploy = `npm run hosted:backend` (from vasto-frontend ops
  scripts) — coordinates restart of uvicorn only; never stop the full
  stack independently.
- Branch: `perf/backend-api` in `/home/zayne/projects/pwaninet`.
- Deploy commit: `d980ae8` on `perf/backend-api`.
- Incident note: root filesystem hit 100% during the session; ~4 GB was
  later freed (pip cache + agent temp files) which allowed the WP2.3
  disposable-DB suite to run. Full WP2.3 suite subsequently executed:
  52 tests, OK (2 skipped) in 273.6 s — includes the feed budget test
  and all bootstrap/header/feed/media contract tests. One stale
  assertion in `test_header_api` (pre-VPERF-01 avatar URL contract)
  was updated to the versioned authorized-transport contract.
  The hosted backend was observed stopped
  once mid-session and is currently served by pid 606551 (another
  agent's restart). Disk remains ~99% full — owner should free space
  (e.g. Steam library 42 GB, ~/.cache 5 GB) for reliability.
- Reports live in `pwaninet/docs/performance/vperf-e/`.
- Cache TTLs are LocMemCache-bounded (≤300 s); all invalidation is
  process-local and resets on restart — safe under the single-worker
  hosted_dev deployment. If a shared cache is adopted later, keys are
  already namespaced (`bootstrap:*`, `auth:branding:*`, `groups:discover:*`).
