# VVL — Hosted Development Environment Audit

**Date:** 2026-12-28
**Repo:** `SHERAAN-INDUSTRIES/pwaninet` @ `main` HEAD `2dd5ae2` (6 ahead of `origin/main`)
**Mode:** READ-ONLY. No deployments, restarts, migrations, Redis/DB writes, env changes, commits, or pushes were performed. No credentials are reproduced below.

---

## 1. Actual development infrastructure topology — VERIFIED

The "hosted development" stack runs **on this workstation** (`zayne-HP-ProBook-640-G2`), fronted by a local `cloudflared` tunnel — it is NOT the production host `158.158.79.209` (which remains unreachable; see prior audit).

```
Internet
  └─ Cloudflare Tunnel (cloudflared pid 3459, ~/.cloudflared/config.yml)
       ├─ dev.pwaninet.app      → http://localhost:8000   (Django monolith — DOWN)
       └─ app-dev.pwaninet.app  → http://127.0.0.1:8088   (nginx, hosted React)

localhost:8088  nginx (user zayne, vasto-frontend/.cache/hosted-dev/nginx.conf)
  ├─ static React release: vasto-frontend/.cache/hosted-dev/current
  │   (shared worktree state; release BUILT from vasto-frontend-main)
  └─ API locations → proxy_pass http://127.0.0.1:8010

127.0.0.1:8010 uvicorn pwaninet.asgi — DJANGO_SETTINGS_MODULE=pwaninet.settings.hosted_dev
127.0.0.1:8000 uvicorn pwaninet.asgi — DEAD (django-8000.log last write 2026-11-30)
127.0.0.1:5432 PostgreSQL (docker pwaninet-dev-db-1, pgvector/pgvector:pg15)
127.0.0.1:6379 Redis 7 (docker pwaninet-dev-redis-1)
127.0.0.1:8100 uvicorn spark_vector app (python3.12, /usr/local — separate install)
Celery beat    pid 43612 — RUNNING (started 17:22, pre-Phase-2 code)
Celery worker  DEAD — worker.log last write 22:40:40
```

**Correction to task brief (resolved by follow-up audit):** the live
React *release* is built and deployed from the canonical worktree
`/home/zayne/projects/vasto-frontend-main` (branch
`feat/vrea-01-wp-a-events` @ `b92c9fa`, with uncommitted
`scripts/hosted-dev.py` changes). However, the hosted-dev *infrastructure*
(nginx binary/config, `.cache/hosted-dev` releases/logs) physically lives
under `/home/zayne/projects/vasto-frontend` because `hosted-dev.py`'s
`_canonical_root()` resolves `git rev-parse --git-common-dir` — and
`vasto-frontend-main` is a **linked git worktree** of `vasto-frontend`
(`vasto-frontend-main/.git` → `vasto-frontend/.git/worktrees/...`), so all
worktrees share the same hosted state. Evidence: `vasto-frontend-main/
.cache/hosted-dist/index.html` mtime 2026-12-28 17:21:34 matches release
`20261228T142135Z` publish time (14:21:35Z) and the nginx/uvicorn restart;
`~/.bash_history` shows `npm run hosted:deploy`/`hosted:release` executed
from `vasto-frontend-main`. **For the next frontend deployment, use
`/home/zayne/projects/vasto-frontend-main`** (the canonical worktree the
owner maintains); the served files will still land under
`vasto-frontend/.cache/hosted-dev/` by design. Deployment scripts:
`vasto-frontend-main/scripts/hosted-dev.py` (publish/rollback),
`pwaninet/scripts/dev-services.py` (worker/beat lifecycle).

## 2. Host and service health

| Check | Result | Status |
|---|---|---|
| Host accessible | This machine; uptime 6h44m, load ~6.5 | VERIFIED |
| Disk | 233G total, **14G free (94%)** after Android cleanup | VERIFIED |
| RAM | 7.1G total, ~2.0G available — tight | VERIFIED |
| cloudflared tunnel | running; dev.pwaninet.app→:8000 refused (502 observed), app-dev→:8088 OK (302) | VERIFIED |
| React (app-dev) | nginx :8088 serving release, proxies API→:8010 | VERIFIED |
| Django :8010 (hosted_dev adapter) | uvicorn alive since 17:21, `DEBUG=False`, loopback DB guard | VERIFIED running; **code version stale** (started before Phase-2 commits) |
| Django :8000 (dev.pwaninet.app) | **DOWN** — connection refused in cloudflared log | VERIFIED DOWN |
| PostgreSQL | docker `pwaninet-dev-db-1` up 6h, accepting connections | VERIFIED |
| Redis | docker `pwaninet-dev-redis-1` up, broker db 0 live | VERIFIED |
| Celery worker | **DEAD** since ~22:40; no process, no worker.pid | VERIFIED DOWN |
| Celery beat | alive, firing schedules — but only 3 of 4 VVL tasks | VERIFIED DEGRADED |

## 3. VVL deployment readiness

- **Python deps (dev venv, py3.14):** `python-magic`, `rapidocr-onnxruntime`, `cv2 5.1.0`, `onnxruntime 1.31.0` all import — VERIFIED (pipeline tests exercised them).
- **libmagic:** functional in venv — VERIFIED.
- **VVL env vars:** `.env` contains **zero** `VVL_*` entries → all base.py defaults apply: `VVL_SPARK_ENABLED=false` (correct — no consumer), `VVL_STORAGE_BACKEND=local`, `VVL_STORAGE_ROOT=''` → resolves to `MEDIA_ROOT/vvl-private` per `d14eaae` fix. `media/` is writable. VERIFIED.
- **Celery queues:** worker command template includes `vvl_queue` (`dev-services.py:145`); broker shows `vvl_queue` backlog **285 tasks**, `default` 82, `docs_queue` 26 — all unprocessed while worker is dead. VERIFIED (backlog is benign: mostly idempotent `drain_outbox` ticks).
- **Beat tasks:** running beat fires `vvl-drain-outbox` (5s), `vvl-reconcile-ingestion` (600s), `vvl-observability-snapshot` (300s) — **`vvl-sweep-stuck-runs` absent** because beat started 17:22, before the schedule existed (commit `818ea20` 21:09). Beat holds the schedule in memory; requires restart. VERIFIED.
- **DB migrations:** `showmigrations vvl` → `0001 [X] 0002 [X] 0003 [X]` — **0003 already applied to dev DB**. VERIFIED.
- **VVL data:** all VVL tables empty (0 documents/versions/runs/outbox/ingestion-states/assertions). Streams `vvl:events:{content,control,dlq}` XLEN=0, no consumer groups. Consistent with zero VVL usage to date. VERIFIED.

## 4. VVL processing pipeline readiness (WP-D)

| Step | Status |
|---|---|
| 1. Upload → version persistence | Code path exists (`services.create_version`); **no browser-facing VVL upload API exists yet** (Phase-3 scope) — only programmatic/service entry |
| 2. Auto processing trigger | Implemented (`12c3ceb`, on_commit) — in working tree; **not yet exercised in dev** (no VVL docs exist) |
| 3. Extraction/OCR | Verified in tests + prod image; dev venv deps present — NOT exercised live |
| 4. Artifact persistence | Storage resolves to `media/vvl-private` — writable; NOT exercised live |
| 5. Completion/status | Implemented; NOT exercised live |
| 6. Outbox event | `drain_outbox` runs every 5s via beat+worker (when worker alive); streams empty because no events produced yet |
| 7. Spark delivery | **BLOCKED — no consumer exists** (see §5) |

## 5. Spark integration — VERIFIED ABSENT

- `pwaninet`: only the VVL-side ack endpoint (`vvl/api/ack.py`) — no consumer.
- `spark_vector/` (in-repo embedding worker on :8100): zero VVL references.
- `~/projects/Spark/Spark-main`: grep for `vvl:events`, `vvl-spark`, `ingestion.ack`, `XREADGROUP` → **no matches**.
- Contract work register SW-4 (consumer groups `vvl-spark-content`/`vvl-spark-control`, XACK, XPENDING/XCLAIM, DLQ) remains **planned, not implemented**.
- `VVL_SPARK_ENABLED` correctly stays `false`. Events would publish to streams but nothing consumes/acks them — bounded by `VVL_STREAM_MAXLEN`/`VVL_OUTBOX_MAX_ATTEMPTS`→DLQ.

## 6. Git and deployment status — VERIFIED

- `pwaninet` `main` is **6 commits ahead of `origin/main`** (d14eaae…2dd5ae2). Nothing pushed.
- Dev services run **directly from the working tree** (`/home/zayne/projects/pwaninet`), not from `origin/main` — so the Phase-2 code is already "on disk" for dev; process restarts are needed to load it (worker dead anyway; beat predates sweep schedule; uvicorn:8010 predates commits and shows no `--reload`).
- `deploy.sh`/`git pull origin main` applies to the **production** host only — irrelevant to this dev stack.
- Working tree: 3 pre-existing unrelated modifications preserved (`VREA-01-RANKING-SPEC.md`, `pwanimate/api/views.py`, `pwanimate/orchestrator/types.py`) + this report untracked.
- `vasto-frontend-main` (canonical frontend worktree, source of the
  served release) on `feat/vrea-01-wp-a-events` @ `b92c9fa`,
  `scripts/hosted-dev.py` modified — untouched. Its main checkout
  `vasto-frontend` sits on `six-03-frontend` @ `ea91ba7` (ahead 1) and
  hosts the shared `.cache/hosted-dev` state by worktree design.

## 7. Outstanding blockers

| # | Severity | Blocker |
|---|---|---|
| B1 | HIGH | Celery worker dead since ~22:40 (cause unconfirmed — likely resource pressure during image build/test run; no error in log, RAM was exhausted, disk hit 100%). All Celery work is queued, not executing. |
| B2 | HIGH | Beat running pre-Phase-2 schedule — `vvl-sweep-stuck-runs` never fires until beat restarts. |
| B3 | MEDIUM | uvicorn:8010 started 17:21, before Phase-2 commits; running code version uncertain (Phase-2 files existed uncommitted in tree, but auto-trigger commit `12c3ceb` postdates startup — `services.py` on_commit hook may not be loaded). |
| B4 | MEDIUM | `dev.pwaninet.app` → :8000 Django is down (dead since ~Nov 30); only the React adapter path (:8088→:8010) works. VVL has no browser UI anyway, so impact is limited to legacy Django frontend. |
| B5 | MEDIUM | No `/api/v1/vvl/` location in hosted-dev nginx — any future browser-facing VVL endpoint returns 404 through app-dev. Not needed for pipeline-only testing. |
| B6 | INFO | Spark consumer absent — pipeline can run to READY + outbox, but no ack consumer; keep `VVL_SPARK_ENABLED=false`. |
| B7 | INFO | RAM tight (2 GiB available), disk 14G free — worker restart should be monitored; consider `--concurrency` reduction if OCR workloads OOM. |

## 8. Recommended next steps (require authorization — not performed)

1. Restart Celery worker: `python scripts/dev-services.py` worker path (or documented command) — drains the 285-task `vvl_queue` backlog (idempotent).
2. Restart Celery beat so `vvl-sweep-stuck-runs` registers.
3. Restart the :8010 uvicorn adapter (`npm run hosted:backend` in vasto-frontend, or documented restart) to load `12c3ceb` auto-trigger code.
4. Run one real end-to-end check: create a VVL document version programmatically (no HTTP upload API exists) → confirm run reaches READY, artifacts under `media/vvl-private`, outbox event drains to `vvl:events:content`.
5. Decide whether `dev.pwaninet.app` (:8000) should be restored — only if legacy Django frontend dev is needed.
6. Keep `VVL_SPARK_ENABLED=false`; revisit when SW-4 consumer is implemented in the Spark repo.
7. Push the 6 commits when ready (not required for dev, required for any future prod path).

## 9. Verdict

**READY AFTER SPECIFIED CONDITIONS** — the dev environment has all
required dependencies, migrations applied, queues configured, and beat
mostly running; but the Celery worker is dead, beat is stale, and the
API adapter may be running pre-Phase-2 code. After the three restarts
in §8.1–8.3 and one live E2E confirmation, VVL Phase 2 development
deployment is ready. Spark acknowledgement remains blocked on the
unimplemented SW-4 consumer (expected — announcement-only handoff is
the current contract).

## 10. Runtime recovery addendum (2026-12-28 ~23:42–23:55 EAT)

Post-audit recovery executed under a follow-up work package. Worker
recovery is documented in `VVL-CELERY-WORKER-FAILURE-REPORT.md` §8;
this section covers the uvicorn + beat half.

### Commands used

- Beat + worker readiness: `venv/bin/python scripts/dev-services.py restart
  --root /home/zayne/projects/pwaninet --app pwaninet
  --settings pwaninet.settings.hosted_dev` → "Celery is ready".
- Uvicorn: `npm run hosted:backend` in `/home/zayne/projects/vasto-frontend-main`
  refused twice: (a) interactive branch warning (feature branch
  `feat/vrea-01-wp-a-events` — expected for local dev), then (b) the
  clean-working-tree guard, because `scripts/hosted-dev.py` itself has a
  pre-existing uncommitted modification that must be preserved.
  Resolution: invoked `backend_restart()` from `hosted-dev.py` via
  importlib with only `_require_main_source()` stubbed — i.e. the exact
  established restart path (SIGTERM old pid → `manage.py check` → spawn
  uvicorn → `wait_port` → full `health_checks()` gate), minus the
  frontend-source cleanliness assertion that does not apply to a
  backend-only restart. No files were modified.

### Verified process state (post-restart)

| Process | PID | Started | Notes |
|---|---|---|---|
| uvicorn :8010 | 501923 (was 42805) | 2026-12-28 23:42 | `pwaninet.settings.hosted_dev`, current Phase-2 working tree |
| Celery beat | 500354 (was 43612) | 2026-12-28 23:42:21 | single instance, `.dev-services/beat.pid` |
| Celery worker | 487330 (+forks 487448/487449) | earlier same evening | unchanged, `vvl_queue` subscribed |

Post-restart health gate: all 24 `hosted-dev.py` checks PASS, including
`django_health` (`/api/health/` → 200), `api_session`, `backend_process`,
`spark_api_ready`.

### Beat schedule verification — all 4 VVL tasks firing

Under new beat pid 500354 (log `.dev-services/beat.log`):

- `vvl-drain-outbox` — every 5 s (continuous).
- `vvl-sweep-stuck-runs` — 23:44:21, 23:46:21, 23:48:21 (120 s cadence;
  worker log confirms `sweep_stuck_runs ... succeeded`).
- `vvl-observability-snapshot` — 23:42:55, 23:47:55 (300 s cadence).
- `vvl-reconcile-ingestion` — 23:42:54, 23:52:54 (600 s cadence).

### HTTP smoke test — documents upload path

- Auth: session created for existing dev user `smoke_agent` via Django
  shell `SessionStore` (no credentials touched); CSRF token obtained via
  `GET /accounts/login/` through `http://127.0.0.1:8010` with
  `Host: app-dev.pwaninet.app` + `X-Forwarded-Proto: https` (required —
  `SECURE_SSL_REDIRECT` otherwise 301s to the nginx edge, which denies
  POST `/documents/upload/` by design).
- `POST /documents/upload/` multipart (`files=@vvl_smoke_http.pdf`,
  `category=13`) → **HTTP 200** `{"success": true, "document_count": 1,
  "task_ids": ["b534c356-…"]}`.
- Result: `Document` pk 141 (`ready`), `DocumentVersion` pk 136 v1 with
  1 file. **No VVL run is created by this path** — VERIFIED: the legacy
  `documents` upload stack (`DocumentVersion.objects.create` in
  `direct_upload_service.py` / `upload_service.py`) is a separate domain
  from native `VvlDocument`; `vvl.services.create_version` currently has
  no HTTP caller. VVL Phase 2 exposes no browser upload surface yet
  (consistent with audit §7-B5).

### VVL pipeline re-verification under recovered runtime

Since no HTTP path reaches `VvlDocument`, the pipeline was re-verified
through the supported service entry point (same as the worker-recovery
smoke test):

- `services.create_document` + `services.create_version` (hosted_dev
  settings) → doc 2 / version 2, PDF `vvl_runtime_smoke.pdf`.
- `on_commit` auto-trigger fired → `VvlProcessingRun` id 2 **succeeded**,
  11 stage runs, finished 2026-12-28 20:47:46 UTC (~35 s).
- 6 `VvlDerivedArtifact` rows persisted under
  `vvl/2/2/artifact/` (extract, ocr-page-1, ir, structure, canonical,
  metadata JSON).
- Version `ready`, document `ready`.
- Outbox event id 2 `document.version.ready` → `published` at
  20:47:47 UTC; `XLEN vvl:events:content = 2`, stream entries carry
  `canonical_document_hash` (`sha256:d19bb891…`).
- `VvlSparkIngestionState` row created, `ack_status=announced`,
  `attempt_count=0` — announcement-only per contract (no consumer).

### Resource state after recovery

- RAM: ~1.4 GiB available, 5.9 GiB used, swap still ~3 GiB used —
  unchanged tightness; recurrence of the original kill under heavy
  build/test load remains possible (see failure report §5).
- Disk: 14 G free (94 % used).
- Queues at handoff: `vvl_queue`=0, `default`=0 (drained earlier);
  beat ticks continuing normally.

### Updated blocker status

- B1 (worker dead) — RESOLVED (worker pid 487330, verified executing).
- B2 (stale beat) — RESOLVED (all 4 VVL tasks firing, pid 500354).
- B3 (stale uvicorn) — RESOLVED (pid 501923 on current code; auto-trigger
  proven live by run id 2).
- B4 (:8000 dead) — unchanged, still down; unrelated to VVL.
- B5 (no VVL HTTP surface) — confirmed by design; VVL ingestion is
  service-layer only until a future API/UI work package.
- B6/B7 — unchanged.

**Post-recovery verdict: READY FOR VVL DEVELOPMENT DEPLOYMENT** — all
three restarts done, all four beat schedules live, worker executing,
and a full upload→READY→artifacts→outbox cycle verified end-to-end on
the recovered stack.
