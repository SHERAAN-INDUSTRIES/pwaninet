# VVL Phase 2 — Deployment Readiness Audit

**Scope:** read-only audit of commit `818ea20` (+ `d14eaae`) on `main`.
**Method:** repository inspection + environment verification. No files
modified, no services restarted, no migrations run, nothing pushed.
**Date:** 2026-12-28.

## Verdict: **NOT READY** for production deployment

Three critical blockers (missing system libraries for format detection
and OCR, no Celery beat in the production compose, and no production
trigger for the pipeline) must be resolved first. The code itself is
tested (118/118) but the production runtime environment cannot execute
several pipeline paths correctly.

---

## Findings

### CRITICAL

**C1 — `libmagic` absent from production image → all OOXML formats rejected**

- `Dockerfile:11-19` installs only `postgresql-client build-essential
  libpq-dev ffmpeg curl git`. No `libmagic1`, no `python-magic-bin`.
- `vvl/pipeline/detect.py:131-164` — `_magic_mime()` fails soft, then
  `sniff_mime()` falls back to signatures. `PK\x03\x04` →
  `'application/zip'` → `KNOWN_UNSUPPORTED_MIMES` →
  `unsupported_format` at stage `identify`.
- Impact: **DOCX, PPTX, XLSX always fail in production** (they are zip
  containers; only libmagic distinguishes them). PDF/TXT/HTML/CSV/images
  survive via signature fallback.
- Fix: add `libmagic1` to the Dockerfile apt list (or switch to
  `python-magic-bin`), and consider zip-member sniffing
  (`[Content_Types].xml` + `word/`/`ppt/`/`xl/` prefixes) as a
  libmagic-independent fallback.

**C2 — No Celery beat service in `docker-compose.prod.yml`**

- `docker-compose.prod.yml:33-84` defines `web`, `celery_worker`,
  `spark_vector`, `db`, `redis` — **no beat**. Only
  `docker-compose.dev.yml:69-71` has `celery_beat`.
- `pwaninet/settings/base.py:586-605` schedules `vvl-outbox-drain`,
  `vvl-reconcile-ingestion`, `vvl-observability-snapshot`, and the new
  `vvl-sweep-stuck-runs`.
- Impact if no unmanaged host beat exists: outbox rows never drain →
  `document.version.ready`/`failed` events never reach
  `vvl:events:*` streams → **Spark is never notified**; stuck runs are
  never swept; unacked ingestion is never reconciled. (Phase-1 outbox
  would be equally dead — this may already be broken in prod; verify
  host-level beat before assuming Phase-2-specific.)
- Fix: add a `celery_beat` service to prod compose (same image/command
  as dev) or document/verify the host-managed beat.

**C3 — No production trigger: nothing calls `processing.start_processing`**

- `grep -rn "start_processing\|retry_processing"` outside `vvl/` → zero
  callers. `vvl/api/urls.py` exposes only `spark/capabilities/<cap>/`
  and `spark/ingestion/ack/` — **no upload/document API exists**.
- `documents/` is a separate legacy app with zero `vvl` imports.
- Impact: a `VvlDocumentVersion` can be created via `services.*` (shell/
  tests) but **no production code path ever enqueues the pipeline**.
  The mission's "accept → process → ready" loop is unreachable.
- Fix: wire an upload endpoint or post-upload hook to
  `vvl.processing.start_processing(version)` (documented Phase-3
  deferral, but it is a deployment blocker for the stated objective).

### HIGH

**H1 — `opencv-python` (non-headless) will fail on `python:3.11-slim` → OCR silently disabled**

- `requirements.txt` now includes `opencv-python` (pulled by
  `rapidocr-onnxruntime`, `Requires: …, opencv-python, …`).
- Non-headless opencv needs `libGL.so.1` + `libglib2.0-0`; the Dockerfile
  installs neither.
- `vvl/pipeline/adapters/ocr.py:33-39` — `RapidOCRProvider.available()`
  probes `import rapidocr_onnxruntime`, which transitively imports `cv2`
  → fails → provider unavailable → `select_ocr_provider()` returns
  `None` → `_stage_ocr` marks SKIPPED.
- Impact: scanned PDFs and image uploads complete as `READY` **with no
  text extracted** — silent quality loss, recorded only as a stage
  skip/warning. Born-digital PDFs unaffected.
- Fix: `apt-get install libgl1 libglib2.0-0` **or** prefer
  `opencv-python-headless` (rapidocr accepts either; headless is the
  right choice for a slim worker image).

**H2 — All new heavyweight deps are unpinned in `requirements.txt`**

- `numpy`, `onnxruntime`, `opencv-python`, `openpyxl`,
  `rapidocr-onnxruntime`, `python-magic`, `pyclipper` added without
  versions; the whole file is unpinned and `pip install -r` runs at
  image build (`Dockerfile:24`).
- Impact: non-reproducible images; a future `numpy`/`onnxruntime`
  release can break `rapidocr-onnxruntime 1.2.3` (locally verified on
  numpy 2.5.4 / onnxruntime 1.31.0 / opencv 5.1.0.95 / pymupdf 2.0 /
  pillow 13 — none of which is guaranteed at next build).
- Fix: pin the VVL dependency set (at minimum the OCR stack) to the
  versions verified locally.

### MEDIUM

**M1 — No resource isolation for OCR/extraction workloads**

- `docker-compose.prod.yml:77` — single `celery_worker`,
  `--concurrency=2`, `-Q default,media_queue,docs_queue,search_queue,
  vvl_queue`. VVL OCR stages share worker processes with all other
  queues; no `deploy.resources`, no `--max-memory-per-child` override
  (global `CELERY_WORKER_MAX_TASKS_PER_CHILD=1000`).
- RapidOCR's ONNX engine is cached per worker process
  (`ocr.py:_engine`) and onnxruntime defaults to all CPU threads; on the
  2-vCPU/8 GB host this competes with web, spark_vector and Postgres.
- `CELERY_TASK_TIME_LIMIT=30min` bounds wall time but not memory.
- Fix: consider a dedicated VVL worker service (or queue-dedicated
  concurrency), `OMP_NUM_THREADS`/onnxruntime intra-op caps, and memory
  limits in compose.

**M2 — `VVL_SPARK_ENABLED` is not consulted on the emit path**

- `vvl/services.py:105-139` — `mark_ready()` always creates the
  `ANNOUNCED` `VvlSparkIngestionState` row and emits
  `document.version.ready`, regardless of `VVL_SPARK_ENABLED`
  (`settings/base.py:1161`).
- Impact: with Spark disabled, unacked rows accumulate and
  `reconcile_ingestion` re-announces them indefinitely (bounded by
  stream maxlen, but DB noise grows).
- Fix: gate ANNOUNCED-state creation/event emission on the flag, or
  document that reconcile self-limits.

**M3 — Celery broker password must be embedded in `CELERY_BROKER_URL`**

- `base.py:484` reads `CELERY_BROKER_URL` verbatim; unlike the channels
  layer (`production.py:119-137`), there is no `REDIS_PASSWORD` injection.
- Prod Redis runs `--requirepass` (`docker-compose.prod.yml:23`). If the
  prod `.env` broker URL lacks `:password@`, **all** Celery is dead —
  presumably already working since Phase-1 queues function, but this is
  a deploy-time verification item, not a code change.

**M4 — `.env.example` lacks all `VVL_*` variables**

- Ops doc lists ~18 vars (`docs/vvl/VVL-PHASE-2-OPERATIONS.md`) but
  `.env.example` was not updated; defaults are sane, yet
  `VVL_OCR_PROVIDER`, `VVL_STORAGE_BACKEND/ROOT`, and limit overrides
  are undiscoverable at deploy time.

### LOW

- **L1** — 59 historical tracked artifact files under `vvl/<n>/…`
  remain in git (pre-existing leak, intentionally preserved). Hygiene
  cleanup is a separate decision.
- **L2** — Tesseract provider is dead code in prod (no CLI/traineddata);
  auto-disabled, harmless.
- **L3** — Image is `python:3.11-slim`; dev/CI ran 3.14. No >3.11 syntax
  found in `vvl/pipeline/`, but unpinned deps mean prod resolves a
  different dependency universe than the tested one (compounds H2).
- **L4** — No authorized artifact/original retrieval API exists yet;
  isolation is currently "secure by absence". Phase-3 must add
  authenticated, policy-checked access before any UI consumes artifacts.
- **L5** — `VvlProcessingRun`/stage rows and checkpoint payloads grow
  per attempt; no retention/GC policy defined.

---

## Checks executed (actual outputs)

| Check | Command / evidence | Result |
|---|---|---|
| Test suite | `manage.py test vvl --noinput` (earlier this session) | 118/118 OK |
| Django check | `manage.py check` | 0 issues |
| Migration state | `manage.py showmigrations vvl` | 0001–0003 `[X]` applied (dev DB) |
| Model↔migration parity | `makemigrations vvl --check --dry-run` | "No changes detected" |
| Storage root fix | shell probe with `MEDIA_ROOT` override | root = `<media>/vvl-private` ✓ |
| Compose services | `docker-compose.prod.yml` read | no beat, no resource limits |
| Dockerfile deps | `Dockerfile` read | no libmagic1/libgl/tesseract |
| Task registration | `CELERY_IMPORTS` includes `vvl.tasks` (`base.py:497`) | ✓ |
| Queue routing | `CELERY_TASK_ROUTES['vvl.tasks.*']→vvl_queue`; worker `-Q …,vvl_queue` | ✓ |
| Redis auth | `pwaninet/redis_client.py:35-45` honors `REDIS_PASSWORD` | ✓ (env-dependent) |
| Pipeline callers | repo-wide grep for `start_processing` | none outside vvl/tests |
| VVL API surface | `vvl/api/urls.py` | spark capabilities + ack only |
| OCR provider probe | `ocr.py:available()` + rapidocr `Requires:` metadata | cv2 import chain → fails without libGL |
| requirements diff | `git show 818ea20 -- requirements.txt` | +7 unpinned entries |

## Prioritized remediation plan

1. **C1** — Dockerfile: `apt-get install libmagic1` (+ regression check:
   docx/pptx/xlsx detection inside the image). Optionally add OOXML
   zip-sniffing fallback in `detect.py`.
2. **C2** — Add `celery_beat` to `docker-compose.prod.yml` (or produce
   written evidence of a healthy host-managed beat covering
   `CELERY_BEAT_SCHEDULE`).
3. **C3** — Decide and wire the ingest trigger: minimal viable path is
   an authenticated VVL upload endpoint calling
   `services.create_version` → `processing.start_processing`.
4. **H1** — Switch to `opencv-python-headless` (or install
   `libgl1 libglib2.0-0`); verify `RapidOCRProvider.available()` inside
   the built image.
5. **H2** — Pin the OCR/doc-extraction dependency set to locally
   verified versions.
6. **M1–M4** — Dedicated VVL worker or resource limits; gate Spark
   emission on `VVL_SPARK_ENABLED`; verify broker URL auth on host;
   update `.env.example`.
7. Post-fix: rebuild image, run `manage.py check` + `test vvl` inside
   the container, and execute one real end-to-end upload → READY →
   outbox event → Spark ack cycle before declaring readiness.

*Audit ends here — awaiting authorization before any changes.*

---

## Remediation status (post-audit, authorized)

All critical/high findings remediated and verified; see git history for
SHAs. Verification evidence:

- **C1 libmagic**: `Dockerfile` installs `libmagic1 libgl1 libglib2.0-0`.
  Production image `pwaninet:vvl-audit` built successfully; in-image
  `inspect_bytes` detects pdf/docx/pptx/xlsx/txt/html/csv/png correctly
  and rejects `application/x-dosexec` as `unsupported_format`.
- **C2 beat**: `celery_beat` service added to `docker-compose.prod.yml`
  (`celery -A pwaninet beat --schedule=/app/celerybeat-schedule` on the
  src mount). All four VVL beat entries confirmed in
  `CELERY_BEAT_SCHEDULE` (`vvl-drain-outbox`, `vvl-reconcile-ingestion`,
  `vvl-observability-snapshot`, `vvl-sweep-stuck-runs`). Whether the
  missing beat already affected Phase-1 event delivery in prod requires
  host-side verification (outbox DLQ depth / stream length) — flagged,
  not assumed.
- **C3 trigger**: `services.create_version` enqueues
  `processing.start_processing` via `transaction.on_commit`; enqueue
  failures are logged and recovered by the extended
  `sweep_stuck_runs` (orphaned PENDING runs). Verified by
  `AutoTriggerEndToEndTest` (upload → READY → outbox → Spark ack, plus
  sweep recovery) — 2/2 pass; full suite 120/120.
- **H1 OpenCV**: `libgl1`/`libglib2.0-0` installed; in-image
  `RapidOCRProvider.available() == True` and OCR extracted
  `HELLO VVL OCR` (conf 0.80) from a rendered test image.
- **H2 pins**: numpy 2.4.6, onnxruntime 1.31.0, opencv-python 5.1.0.95,
  openpyxl 3.1.5, pyclipper 1.4.0, python-magic 0.4.27,
  rapidocr-onnxruntime 1.2.3, shapely 2.2.0 — all resolved and installed
  in the built image (cp311 wheels confirmed).
- **M-items**: worker `deploy.resources.limits` (4g/2.0 cpu) added;
  `VVL_SPARK_ENABLED` semantics documented (gates Spark-facing API auth;
  lifecycle `document.version.ready` emission is unconditional per
  Phase-1 contract — stricter gating deferred as a contract decision);
  broker-credential requirement documented in `.env.example` +
  OPERATIONS.md; historical tracked artifacts documented as a separate
  cleanup decision; artifact retrieval endpoint design requirements
  recorded (not implemented, per scope).

**Environment caveat**: `cdn.playwright.dev` is unreachable from the
dev host; image was built with
`--build-arg PLAYWRIGHT_DOWNLOAD_HOST=https://cdn.npmmirror.com/binaries/playwright`.
The Dockerfile now exposes `PLAYWRIGHT_DOWNLOAD_HOST` as a build arg
(default unchanged) so restricted networks can build without editing.

**Verdict update**: READY WITH CONDITIONS — conditions are deploy-time
(host `.env` broker credentials, `VVL_SPARK_ENABLED` only when Spark is
deployed, prod migration `0003` application, and host verification of
prior beat absence impact on Phase-1 event delivery).
