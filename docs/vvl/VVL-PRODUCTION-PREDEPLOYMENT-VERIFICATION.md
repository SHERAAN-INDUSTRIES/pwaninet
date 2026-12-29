# VVL Phase 2 — Production Pre-Deployment Verification

**Date:** 2026-12-28
**Repo:** `SHERAAN-INDUSTRIES/pwaninet` @ `main` (HEAD `2dd5ae2`, 6 commits ahead of `origin/main`)
**Mode:** READ-ONLY. No production state was inspected mutably, changed, or repaired.

---

## 1. Executive summary

**Verdict: NOT READY** — two independent blockers:

1. **CRITICAL — Production host is unreachable.** SSH to `pwaninet`
   (azureuser@158.158.79.209) times out, ICMP ping shows 100% packet
   loss, all tested TCP ports (22/80/443/2222) are filtered, and
   `https://pwaninet.app` returns Cloudflare **530** (origin
   down/unreachable). Every production-runtime check in this audit is
   therefore **NOT VERIFIED**.
2. **HIGH — No Spark-side VVL consumer exists.** The consumer required
   by contract §5.1 (`vvl-spark-content` / `vvl-spark-control` consumer
   groups, XACK, XPENDING/XCLAIM recovery, DLQ) is work-register item
   **SW-4, status: planned, not implemented**. It is absent from both
   `pwaninet` and the Spark repo (`~/projects/Spark/Spark`, branch
   `tools-v2`). `VVL_SPARK_ENABLED` must remain `false`; enabling it
   opens an authenticated API surface with no consumer and causes
   unbounded `ANNOUNCED` ingestion-state/event accumulation (bounded
   only by stream `MAXLEN` and outbox DLQ thresholds).

Additionally, **nothing has been pushed**: local `main` is 6 commits
ahead of `origin/main`, and `deploy.sh` deploys via `git pull origin
main` on the prod host — the Phase-2 code is not yet deployable even if
the host were reachable.

---

## 2. Production environment inventory

| Item | Evidence | Status |
|---|---|---|
| Prod host | `~/.ssh/config`: `Host pwaninet → azureuser@158.158.79.209` | **Unreachable** |
| Prod app dir | `deploy.sh`: `/srv/prod-app/src`, `docker-compose.prod.yml` | Config-only |
| Prod stack | compose services: `web`, `celery_worker`, `celery_beat` (new), `spark_vector`, `db`, `redis` | Committed config verified; running state NOT VERIFIED |
| Edge | `pwaninet.app` behind Cloudflare; local tunnel only serves `dev.pwaninet.app` + `app-dev.pwaninet.app` (`~/.cloudflared/config.yml`) | Prod origin 530 |
| Git state | `git status -sb`: `main...origin/main [ahead 6]` | Phase-2 commits unpushed |

---

## 3. Findings by investigation area

### 3.1 Redis and historical events — **NOT VERIFIED**

- Prod Redis (`pwaninet-dev-redis-1` equivalent on host, `/data` volume)
  is unreachable with the host.
- What could not be checked: `vvl:events:content` / `vvl:events:control`
  stream lengths, consumer groups (`vvl-spark-content`,
  `vvl-spark-control`), `XPENDING`/`XCLAIM` state, `vvl:events:dlq`,
  `VvlOutboxEvent` table depth, `VvlSparkIngestionState` rows.
- **Impact assessment (inferred, not verified):** if prod ran without
  beat, `drain_outbox` never fired → outbox rows accumulated in
  Postgres (durable, not lost) and Redis streams stayed empty. Events
  are recoverable: once beat runs, `drain_outbox` publishes pending rows
  in order. The risk is a thundering-herd replay of the backlog —
  bounded by `VVL_OUTBOX_MAX_ATTEMPTS` → DLQ. Whether any Phase-1
  ready/failed events were already lost depends on whether anything
  else drained the outbox (e.g. a manual worker invocation) —
  **requires host access to determine**.
- Recovery path once reachable: inspect `VvlOutboxEvent` pending count,
  stream `XLEN`, `XPENDING` per group, DLQ length; then let beat drain
  naturally or replay explicitly. Do **not** bulk-ack without review.

### 3.2 Redis credentials — **NOT VERIFIED (prod); config verified**

- `docker-compose.prod.yml` passes `env_file: .env`; prod `.env` lives
  on the host (`/srv/prod-app/src/.env`) — unreadable.
- Verified fact: Celery gets **no** `REDIS_PASSWORD` injection
  (`pwaninet/settings/base.py:484` uses `CELERY_BROKER_URL` verbatim);
  prod Redis runs `--requirepass`. If the prod `.env` broker URL lacks
  `redis://:PASSWORD@...`, the worker/beat will fail auth on deploy.
- `.env.example` now documents this (commit `2dd5ae2`). **Action
  required on host before deploy: verify `CELERY_BROKER_URL` and
  `CELERY_RESULT_BACKEND` embed credentials.**

### 3.3 Celery and production compose — **config VERIFIED; runtime NOT VERIFIED**

Verified in committed `docker-compose.prod.yml` (commit `e0852c1`):

- `celery_beat` service: same image/env/volumes as worker,
  `command: celery -A pwaninet beat -l info --schedule=/app/celerybeat-schedule`,
  schedule persisted on the `/app` src mount (survives recreation).
- `celery_worker`: `-Q default,media_queue,docs_queue,search_queue,vvl_queue`
  — `vvl_queue` subscribed; `deploy.resources.limits` memory 4g / cpus 2.0.
- `depends_on` db+redis `service_healthy`; `restart: unless-stopped`.
- `docker compose config` validated earlier (warning only: unset
  `REDIS_PASSWORD` interpolation — expected locally).
- Beat schedule (`pwaninet/settings/base.py`): all four VVL entries
  present — `vvl-drain-outbox` (5s), `vvl-reconcile-ingestion` (600s),
  `vvl-observability-snapshot` (300s), `vvl-sweep-stuck-runs` (120s).
- **NOT VERIFIED on host:** whether a host-managed beat already exists
  (would cause duplicate scheduling — beat is not clustered-safe),
  actual container health, whether the running worker image predates
  the new deps.

### 3.4 Spark consumer — **VERIFIED ABSENT (HIGH)**

- Contract §5.1 requires consumer groups `vvl-spark-content` /
  `vvl-spark-control` with XACK-after-durable-write, XPENDING/XCLAIM
  recovery, DLQ + alerting.
- `pwaninet` repo: only the VVL-side ack endpoint
  (`vvl/api/ack.py`, `POST /api/v1/vvl/spark/ingestion/ack`) — no
  producer-side consumer.
- `spark_vector/` (embedding worker in this repo): zero VVL references.
- Spark repo `~/projects/Spark/Spark` @ `tools-v2`: zero matches for
  `vvl:events`, `vvl-spark`, `ingestion.ack`, `XREADGROUP`.
- Work register `04-spark-side-work-register.md` lists consumer
  implementation as **SW-4 P0 — planned**, explicitly "VVL cannot
  implement these".
- **Consequence:** `VVL_SPARK_ENABLED` must stay `false`. With Phase-2
  auto-processing (`12c3ceb`), every uploaded version will reach READY,
  emit `document.version.ready`, and create `ANNOUNCED`
  `VvlSparkIngestionState` rows that reconcile will re-announce
  indefinitely (bounded by outbox DLQ + stream MAXLEN ~10000, but
  perpetual noise + storage growth). The pipeline itself is unaffected.
- **Do not change the flag** (per instructions) — recommendation only.

### 3.5 Database migrations — **prod state NOT VERIFIED; risk LOW**

- Migration `0003_vvlmetadataassertion` creates one new table
  (`vvl_metadataassertion`) — additive, no column changes, no data
  migration. Rollback = drop table.
- Local: all three migrations `[X]` applied; `makemigrations --check`
  clean (model matches migration exactly).
- Prod `django_migrations` state unreadable. `deploy.sh` runs
  `migrate` during deploy; expected sequence `0001→0002→0003` is safe
  and idempotent. **Verify `showmigrations vvl` on host before deploy.**

### 3.6 Production runtime — **NOT VERIFIED (host); image evidence VERIFIED locally**

Verified inside built image `pwaninet:vvl-audit` (commit `af406cc`):

- `libmagic1` present: `python-magic` returns correct MIME for
  pdf/docx/pptx/xlsx/png; `inspect_bytes` routes all families
  correctly; `application/x-dosexec` rejected.
- `RapidOCRProvider.available()=True`; OCR extracted `HELLO VVL OCR`
  (conf 0.80) — `libgl1`/`libglib2.0-0` satisfy opencv-python.
- Pinned deps resolved on cp311: numpy 2.4.6, onnxruntime 1.31.0,
  opencv-python 5.1.0.95, rapidocr-onnxruntime 1.2.3, etc.
- Playwright chromium installed via mirror build-arg.

NOT VERIFIED on prod host: actual RAM/CPU/disk headroom, storage
persistence/permissions for `/srv/prod-app/data/media` (VVL artifacts
resolve under `MEDIA_ROOT/vvl-private` via the `d14eaae` fix), whether
the 4g/2.0cpu worker limit fits alongside media/docs queues on the
prod box (limits were sized from the documented 2-vCPU/8-GB assumption —
**host specs unconfirmed**).

### 3.7 Additional blockers

- **CRITICAL:** prod host unreachable (see §1). Cannot distinguish VM
  stopped vs. network/firewall failure — needs owner/infra check
  (Azure portal, NSG, cloudflared on host).
- **HIGH:** commits unpushed — deploy requires push + host pull.
- **MEDIUM:** auto-processing trigger means the first upload after
  deploy immediately exercises the full pipeline incl. OCR — worker
  memory limit (4g) vs. concurrent media/docs workloads unverified.
- **MEDIUM:** no artifact retrieval endpoint (documented as Phase-3
  design requirement) — artifacts are stored but not downloadable via
  API; acceptable for ingestion-only rollout.
- **LOW:** 59 historical tracked artifact files remain in git (documented
  separate decision).
- **LOW:** `VVL_SPARK_ENABLED=false` default is correct for current
  state; `.env.example` ships `false`.

---

## 4. Commands and methods used

| Check | Command / method | Result |
|---|---|---|
| SSH reachability | `ssh -o BatchMode=yes pwaninet 'hostname'` | timeout (port 22 filtered) |
| Host liveness | `ping -c1`, `/dev/tcp` probes 22/80/443/2222 | 100% loss, all filtered |
| Edge status | `curl -sI https://pwaninet.app` | **530**; `dev.pwaninet.app` 502 (local backend down — expected); `app-dev` 302 |
| Tunnel scope | `~/.cloudflared/config.yml` | only dev hostnames routed locally |
| Git sync | `git status -sb`, `git fetch --dry-run`, `git log origin/main` | ahead 6; HEAD `2dd5ae2` |
| Deploy path | `deploy.sh` inspection | prod = `git pull origin main` in `/srv/prod-app/src` |
| Compose audit | `git show e0852c1`, `docker compose config` | beat + limits + queues verified |
| Beat schedule | `pwaninet/settings/base.py` CELERY_BEAT_SCHEDULE | 4 VVL entries confirmed |
| Consumer search | `grep -rln 'vvl:events\|XREADGROUP\|ingestion.ack'` in pwaninet, spark_vector, `~/projects/Spark/Spark` | **no consumer found** |
| Work register | `04-spark-side-work-register.md` | SW-4 consumer = planned, not implemented |
| Image verification | `docker run pwaninet:vvl-audit` + fixture script | detection + OCR verified (prior session) |
| Migration state | `manage.py showmigrations vvl`, `makemigrations --check` | local clean; prod NOT VERIFIED |

## 5. Verified vs. inferred

**Verified (repo/local evidence):** compose config, beat schedule, git
sync state, absence of Spark consumer, image runtime deps, migration
consistency locally, deploy mechanism.

**Inferred (could not verify — host unreachable):** Redis stream/DLQ
state, outbox backlog, broker credential correctness, running container
versions, prod migration state, prod hardware specs, storage permissions,
whether a host-managed beat already exists, actual Phase-1 event-loss
impact.

## 6. Required remediation before deployment

1. **Restore prod host access** — investigate Azure VM state, NSG,
   cloudflared; confirm whether outage is planned maintenance.
2. **Push commits** to `origin/main` (currently 6 ahead).
3. **On host, read-only pre-checks:** `docker compose ps`,
   `showmigrations vvl`, `VvlOutboxEvent` pending count, Redis
   `XLEN vvl:events:content` + `XPENDING`, `vvl:events:dlq` length,
   `.env` broker URL credential check, host-managed beat check
   (`ps aux | grep beat`), disk/RAM headroom.
4. **Keep `VVL_SPARK_ENABLED=false`** until SW-4 consumer ships; or
   accept ANNOUNCED-row accumulation knowingly.
5. **Deploy sequence:** build image → `migrate` (0003) → start
   `celery_beat` → verify beat logs show all 4 VVL schedules firing →
   upload one test document → confirm READY + artifacts + outbox event.
6. **Rollback plan:** migration is additive (drop table to revert);
   compose change is additive service — remove `celery_beat` to revert.

## 7. Outstanding uncertainties

- Why the prod host is down (VM deallocated? NSG? host failure?).
- Whether Phase-1 outbox events were lost or merely backlogged.
- Whether prod `.env` has correct broker credentials and VVL_* vars.
- Prod hardware vs. the 8 GB/2 vCPU assumption behind worker limits.
- Timeline for Spark consumer (SW-4) implementation.

## 8. Final recommendation

**NOT READY.** The production host is unreachable — a precondition for
every remaining verification — and the Spark ingestion consumer does
not exist, so end-to-end Spark acknowledgement cannot occur in
production regardless of VVL readiness. The VVL-side code is verified
locally and the committed configuration is sound, but deployment must
wait until (a) the host is restored and its state inspected, (b) commits
are pushed, and (c) a conscious decision is made on Spark-consumer
absence (deploy pipeline-only with `VVL_SPARK_ENABLED=false`, or hold
until SW-4 lands).
