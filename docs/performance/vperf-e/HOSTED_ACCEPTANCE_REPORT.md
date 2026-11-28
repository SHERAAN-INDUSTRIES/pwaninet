# VPERF-E — Hosted Acceptance Report

Status: **PENDING** — no backend changes implemented or deployed yet.

## Pre-implementation hosted state (verified 2026-11-28)

- `https://app-dev.pwaninet.app` serving React build via nginx :8088 →
  uvicorn :8010 (`pwaninet.settings.hosted_dev`), single worker.
- API endpoints respond 200 for authenticated session cookie
  (session/bootstrap/unread/feed verified end-to-end).
- Edge TTFB warm: session ~0.49–0.83 s, bootstrap ~0.48–0.60 s,
  unread ~0.50–0.54 s, feed ~1.09–1.56 s.
- Direct uvicorn warm: session ~0.05–0.08 s, bootstrap ~0.05–0.07 s,
  unread ~0.05–0.07 s, feed ~0.82–0.97 s.

## Acceptance checklist (to run post-implementation)

- [ ] Feed query-count regression tests pass (`assertNumQueries` bounds).
- [ ] Feed ordering/visibility/reposts/reactions unchanged — contract tests.
- [ ] Bootstrap `/`, `/unread/`, any new section endpoints return identical
      shapes for authenticated users; 401 for anonymous/2FA-pending.
- [ ] Session endpoint returns identical payload; branding cached correctly.
- [ ] Groups dashboard, messaging conversations, documents listings, spark
      endpoints: response shapes unchanged; query counts reduced where
      approved.
- [ ] `npm run hosted:backend` restart procedure used for any backend
      deploy; full hosted stack never independently stopped.
- [ ] Before/after table populated with ≥3 measurements per endpoint on
      identical data.
- [ ] Hosted smoke: login → session → bootstrap → feed → one messaging +
      one documents + one spark endpoint via https://app-dev.pwaninet.app.

## Deployment notes

- Backend deploy = `npm run hosted:backend` (from vasto-frontend ops
  scripts) — coordinates restart of uvicorn only; never stop the full
  stack independently.
- Branch: `perf/backend-api` in `/home/zayne/projects/pwaninet`.
- Reports live in `pwaninet/docs/performance/vperf-e/`.
