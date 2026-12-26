# VREA-01 WP-A — Implementation Report

Date: 2026-12-26

## 1. Scope

Implemented VREA-01 WP-A (event instrumentation) only across the Django backend
(``pwaninet``) and React frontend (``vasto-frontend-main``).

- Added durable engagement event storage, consent-gated batch ingest, playback
  validation, dedupe, rate limiting and server-authoritative mutation events.
- Added the fail-closed client emitter, outbox retry, impression/playback
  tracking and feed/reels hook points.
- Preserved WP-0 consent defaults and purge integration
  (``RECS_CONSENT_DEFAULT_TELEMETRY=0``; ``purge_user_telemetry`` deletes
  ``PostEngagementEvent`` rows).
- No WP-B ranking, reels engine, session personalisation, feedback endpoints,
  experiments, ML, infrastructure, or ``save`` event emission (D12 inactive).

## 2. Branches and commits

- Backend branch: ``feat/vrea-01-wp-a-events``
  - Code commit: ``5b8c2b1`` — Add VREA-01 WP-A engagement event ingest and server event hooks
  - PR: https://github.com/SHERAAN-INDUSTRIES/pwaninet/pull/new/feat/vrea-01-wp-a-events
- Frontend branch: ``feat/vrea-01-wp-a-events``
  - Code commit: ``50414fd`` — Instrument feed and reels with VREA-01 WP-A recommendation events
  - Deploy routing commit: ``b92c9fa`` — Allow VREA-01 event ingest route through hosted-dev proxy
  - PR: https://github.com/SHERAAN-INDUSTRIES/vasto-frontend/pull/new/feat/vrea-01-wp-a-events

Both branches were pushed to ``origin`` without force-push. Pull requests were
not opened because the GitHub CLI in this environment is not authenticated;
the PR creation links above are ready for the user.

Unrelated pre-existing dirty files were preserved and excluded from commits:
``pwanimate/api/views.py`` and ``pwanimate/orchestrator/types.py`` in the
backend, and ``scripts/hosted-dev.py`` in the frontend.

## 3. Backend implementation

### Data model and migration

- ``recommendations/models.py``: added ``PostEngagementEvent`` with canonical
  event taxonomy, source/consent metadata, per-user/post/playback indexes and a
  non-negative value constraint.
- ``recommendations/migrations/0002_postengagementevent.py``: additive
  ``CreateModel`` migration depending on ``posts.0041`` and
  ``recommendations.0001``.

### Ingest and validation

- ``recommendations/services/events.py``:
  - Envelope and per-event validation; batches of 1–50 events.
  - Consent checked against persisted WP-0 consent, with Redis cache and
    database fallback; unconsented/withdrawn accounts are rejected.
  - Playback ID validation, cross-post playback ID drop, and suspicious
    playback marking (sequence, duration, replay cap).
  - Visibility resolution via ``visible_posts_for``; invalid/invisible events
    are dropped without persistence.
  - Dedupe/insert through parameterised multi-row
    ``INSERT ... ON CONFLICT (event_id) DO NOTHING RETURNING event_id`` inside
    ``transaction.atomic()`` (no ``bulk_create(ignore_conflicts=True)``).
  - Redis batch/event rate limits (60 batches/min and 600 events/min per
    user); Redis unavailability returns retryable 503/degraded metadata.
  - Server event recording with persisted-consent checks and best-effort
    failure isolation.
- ``posts/api_feed_events.py`` and ``posts/urls.py``:
  - ``POST /api/v1/social/feed/events/`` (name ``react_feed_events``) with
    202/400/401/403/429/503 handling and beacon ``FormData`` payload support.
  - Client-submitted authoritative event types are stored as
    ``source='client'`` with ``metadata.derived_candidate=true``.

### Server-authoritative hooks

Best-effort server events were wired into existing mutation paths:

- Like: ``posts/services/post_service.py`` (``toggle_post_like_for_user``)
- Hide: ``posts/services/hide_service.py`` (``hide_post``)
- Comment, repost and shares: ``posts/signals.py`` (Comment, Repost,
  Post.repost_of, SharedPost share_dm/share_external)
- Follow from post: ``posts/api_profile.py`` and ``users/views.py`` when post
  context is provided

### Backend tests

``recommendations/test_events.py`` covers consent/auth, dedupe, invisible
posts, invalid payloads, value clamping, derived-candidate/self flags, rate
limits, Redis failures, playback validation, server events, failure isolation,
feed compatibility and purge deletion.

Command:

```bash
cd pwaninet
../.venv/bin/python manage.py test recommendations \
  --settings=calling.test_settings --noinput --verbosity=1
```

Result: **Ran 50 tests in 18.342s — OK** (includes WP-0 and WP-A tests).
A pre-existing notification serialization warning for a UUID
``post_share_id`` is printed during a share test but does not fail tests.

Migration check:

```bash
../.venv/bin/python manage.py makemigrations --check --dry-run \
  --settings=pwaninet.settings.local
```

Result: **No changes detected**.

## 4. Frontend implementation

### Transport, outbox and emitter

- ``src/api/recommendation-events.ts``: same-origin consent GET, CSRF token
  lookup, batch POST with keepalive, and ``sendBeacon`` FormData transport.
- ``src/storage/recommendation-outbox.ts``: account-scoped IndexedDB outbox,
  maximum 500 records, FIFO ordering, add/remove/clear/delete operations.
- ``src/features/social-home/recommendation-events.ts``:
  - Session UUID in ``sessionStorage``; playback ID per media mount.
  - 20-event/10-second batching; retry with stable event IDs; outbox
    hydration with event-ID dedupe.
  - ``pagehide`` sendBeacon with keepalive fallback.
  - Consent check before first emit; immediate withdrawal handling; total
    try/catch fault isolation.
  - Account switch reset and outbox cleanup; Strict Mode-safe impression
    observer; playback tracker for watch milestones, replay cap 2 and
    ``skip_fast``.

### Hook points

- ``post-card.tsx``: feed/profile impressions, VideoPlayer playback tracking,
  native share/share-chip external share events, follow-from-post context,
  ShareTargets surface.
- ``video-player.tsx``: playback tracker lifecycle and media event hooks.
- ``fullscreen-reel.tsx``: active reel impression, playback milestones/skip,
  ShareTargets surface and external share events.
- ``reels-carousel.tsx``: carousel preview impressions.
- ``profile-tabs.tsx``: profile surface propagation.
- ``share-targets.tsx`` / ``share-ui.tsx``: corroborating ``share_dm`` on
  success and href chip click support.
- ``pages-security.tsx``: consent toggle notifies the emitter immediately.
- ``src/app/providers/runtime.ts``: resets telemetry state on account switch.
- ``ops/hosted-dev/nginx.conf.template``: allows the new events endpoint
  through the hosted-dev proxy.

Authoritative mutations (like/comment/repost/hide/follow) remain server
sourced; the client does not send counted duplicates.

### Frontend checks

- ``npx vitest run tests/unit/recommendation-events.test.tsx``: **10 tests
  passed** (consent gate, batching, stable IDs on retry, outbox replay dedupe,
  withdrawal, reset, milestones/replay, skip, Strict Mode impressions).
- ``npm run typecheck``: **passed**.
- ``npm run build:hosted``: **passed**.
- ``npx eslint`` on all changed frontend files: **0 problems**.
- ``npx prettier --check`` on changed frontend source/tests: **all matched
  files use Prettier code style**.
- ``npm run build``: Vite build passed, then the pre-existing
  ``scripts/analyze-build.mjs`` failed with
  ``Large feature dependencies are outside WP1`` because existing dynamic
  chunks contain ``katex``/``livekit``; this is unrelated to WP-A.
- Full-repository ``npm run lint`` still reports pre-existing unused-variable
  errors in ``src/features/spark/api.ts`` and
  ``tests/unit/spark-voice-composer.test.tsx``; changed files have no lint
  errors.

## 5. Deployment evidence

Deployment was performed from a temporary detached frontend worktree at the
frontend branch commit so the dirty pre-existing ``scripts/hosted-dev.py`` was
not committed or modified. The backend working tree supplied the new backend
commit; unrelated dirty files were preserved.

Command:

```bash
cd /home/zayne/projects/vasto-frontend-vrea-wt
npm run hosted:release
```

Result: **Full-stack release complete**, release **20261226T155716Z**.

- Backend ``check`` passed.
- ``makemigrations --check --dry-run`` reported no changes.
- Migration applied: ``Applying recommendations.0002_postengagementevent... OK``.
- Celery worker/Beat restarted; backend restarted.
- Proxy reloaded once for config drift to include the new events route.
- All post-deploy health checks passed (25 checks: root redirect, SPA shell,
  manifest, service worker, assets, Django health, session, WebSocket route,
  backend/proxy/Spark processes, Spark API and DB).
- ``https://app-dev.pwaninet.app/release.json`` reports
  ``{"release": "20261226T155716Z"}``.
- ``/api/version/`` reports backend commit ``5b8c2b1`` on branch
  ``feat/vrea-01-wp-a-events``.

## 6. Live verification on app-dev

Verified through ``https://app-dev.pwaninet.app`` using the approved dev test
account ``president`` (account id 43) with a DB-issued session (no password
recorded):

| Step | Request | Observed result |
| --- | --- | --- |
| Read original consent | GET privacy recommendations | ``telemetry=false`` (preserved as original posture; original state was opt-out) |
| Enable consent | PUT privacy recommendations ``telemetry=true`` | HTTP 200, ``telemetry=true`` |
| Public ingest | POST events, one impression for visible post | HTTP 202, ``accepted=1, deduped=0`` |
| Replay duplicate | POST same batch/event ID | HTTP 202, ``accepted=0, deduped=1`` |
| Withdraw consent | PUT privacy recommendations ``telemetry=false`` | HTTP 200, ``telemetry=false`` with ``withdrawn_at`` set |
| Emit after withdrawal | POST events with a new event ID | HTTP 403, ``error.code=telemetry_not_consented`` |
| Purge verification | Query ``PostEngagementEvent`` rows for user 43 after withdrawal | **0 rows**; total table rows **0** |

The temporary verification session was revoked/removed after testing. The
test account remains opted out (matching its original telemetry setting), with
the withdrawal timestamp recorded by the API.

## 7. Residual notes

- Pull requests remain to be opened manually because GitHub CLI authentication
  is unavailable here; branches and PR creation URLs are listed in section 2.
- Full ``npm run build`` analyzer and full-repository ``npm run lint`` failures
  are pre-existing and unrelated to WP-A (see section 4).
- No production deployment or merges to ``main`` were performed.
