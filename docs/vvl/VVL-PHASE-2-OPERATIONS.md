# VVL Phase 2 — Operational Configuration

## Pipeline overview

`services.create_version()` stores originals; `vvl.processing.
start_processing(version)` creates a `VvlProcessingRun` + 11
`VvlProcessingStageRun` rows (S0–S10) and enqueues `identify` on
`vvl_queue`. Each stage is an independent Celery task
(`vvl.tasks.run_stage`, `acks_late`, `reject_on_worker_lost`) that chains
to the next stage on success. A document is `READY` only after `finalize`
runs `services.mark_ready()` — task acceptance never implies success.

Stage keys (order matters; persisted contract):
`identify → validate → ingest → preprocess → extract → ocr → structure →
canonicalize → metadata → classify → finalize`.

## Celery / beat

- Queue: existing `vvl_queue` (route `vvl.tasks.*` already configured).
- `CELERY_TASK_TIME_LIMIT = 30 min` bounds any single stage.
- Beat entry `vvl-sweep-stuck-runs` (interval `VVL_SWEEP_SECONDS`,
default 120 s) calls `runner.sweep_stuck_runs()` — stage runs stuck
`RUNNING` longer than `stale_seconds` (default 2400 s ≈ hard limit) are
reset to `PENDING` and re-enqueued. Worker death therefore self-heals.

## Retry / failure semantics

- `StageError(retryable=False)` or `NON_RETRYABLE_CODES`
  (`unsupported_format`, `validation_failed`, `encrypted_document`,
  `corrupt_document`, `canonical_invalid`, `too_many_pages`,
  `file_too_large`, `no_extractable_content`) → terminal: run `FAILED`,
  version `FAILED`, `document.version.failed` outbox event.
- Other failures → `PENDING` + bounded exponential backoff
  (`VVL_STAGE_MAX_ATTEMPTS`, `VVL_STAGE_RETRY_BASE_SECONDS`); Celery
  `self.retry` re-queues the same stage.
- Idempotency: `execute_stage` no-ops on SUCCEEDED/SKIPPED stage runs;
  `start_processing` returns the active run if one exists;
  `retry_processing(version, from_stage=…)` clones checkpoints of earlier
  stages into a fresh run — recovery never requires re-upload.

## Checkpoints & artifacts

- `VvlProcessingCheckpoint` rows store JSON payloads per stage
  (identification verdicts, extraction file map, per-page OCR `done`
  cursors, canonical hash). Cursor field carries `page:<n>` for OCR.
- Derived content lives in private storage as `VvlDerivedArtifact` rows
  (`vvl/<doc>/<ver>/artifact/<name>`) with SHA-256 checksums — never in
  DB JSON columns beyond small metadata candidates.
- Kinds: `extraction`, `ocr`, `structure`, `ir`, `canonical`, `metadata`,
  `work` (repaired PDFs).

## Environment variables (all optional, defaults shown)

| Var | Default | Purpose |
|---|---|---|
| `VVL_STORAGE_BACKEND` | `local` | `local` private fs or `django` (MEDIA-backed) |
| `VVL_STORAGE_ROOT` | — | override local storage root |
| `VVL_MAX_FILE_BYTES` | 52428800 | per-file intake cap (50 MiB) |
| `VVL_MAX_FILES_PER_VERSION` | 20 | files per document version |
| `VVL_MAX_PAGES` | 1000 | PDF/image page cap |
| `VVL_MAX_ELEMENTS` | 20000 | canonical element cap |
| `VVL_MAX_ZIP_MEMBERS` | 2048 | OOXML zip member cap |
| `VVL_MAX_IMAGE_PIXELS` | 40000000 | decompression-bomb guard (PIL) |
| `VVL_OCR_PROVIDER` | `auto` | `auto`/`rapidocr`/`tesseract`/`none` |
| `VVL_OCR_DPI` | 200 | render DPI for OCR |
| `VVL_OCR_MAX_PAGES` | 300 | per-version OCR page cap |
| `VVL_OCR_MIN_CHARS_PER_PAGE` | 20 | below → page needs OCR |
| `VVL_STAGE_MAX_ATTEMPTS` | 3 | stage retry bound |
| `VVL_STAGE_RETRY_BASE_SECONDS` | 5 | backoff base |
| `VVL_SWEEP_SECONDS` | 120 | stuck-run sweep interval |

## Dependencies

Runtime additions (`requirements.txt`): `PyMuPDF`, `python-docx`,
`python-pptx`, `openpyxl`, `pillow`, `python-magic` (needs system
`libmagic`), `rapidocr-onnxruntime` (+`onnxruntime`, `opencv-python`,
`numpy`, `pyclipper`). Tesseract path additionally needs the `tesseract`
CLI + `pytesseract` + traineddata — not required for the default
RapidOCR provider.

## Observability

- Structured logs: `vvl stage ok|failed run=<id> stage=<name>`.
- `processing_status(version)` (`vvl/processing.py`) exposes run +
  per-stage status/attempts/adapter/error for API/ops surfaces.
- Outbox: `document.version.ready` (content lane, `eligibility=spark`)
  on success; `document.version.failed` on terminal failure. Spark
  ingestion state row created at finalize (`VvlSparkIngestionState`,
  `ack_status=announced`) — handoff is announcement-only; Spark owns
  consumption.

## Spark enablement semantics

`VVL_SPARK_ENABLED` gates the **Spark-facing API surface**
(`vvl/api/permissions.py` → service-account auth on
`spark/capabilities/*` and `spark/ingestion/ack/`). It does **not** gate
ingestion-state creation or `document.version.ready` emission:
`services.mark_ready()` unconditionally records the `ANNOUNCED`
`VvlSparkIngestionState` row and outbox event per contract §5.1.

Consequences:

- With the flag `false`, ready events still publish to
  `vvl:events:content` and ANNOUNCED rows accumulate; reconcile keeps
  re-announcing unacked versions. This is bounded — outbox rows exhaust
  `VVL_OUTBOX_MAX_ATTEMPTS` into the DLQ and stream length is capped by
  `VVL_STREAM_MAXLEN` — but it is noise. Set
  `VVL_SPARK_ENABLED=true` **only** when a Spark consumer is deployed.
- A stricter "fully off" mode (skip state rows + emission) is a
  Phase-3 contract decision, not a config toggle today.

## Broker credentials

`CELERY_BROKER_URL` / `CELERY_RESULT_BACKEND` must embed Redis auth
directly, e.g. `redis://:PASSWORD@redis:6379/0` — unlike the channels
layer, no `REDIS_PASSWORD` injection exists for Celery
(`pwaninet/settings/base.py:484`). Prod Redis runs `--requirepass`;
verify the prod `.env` broker URLs contain credentials before deploy.
The beat and worker share the same broker — a missing beat service
(previously absent from `docker-compose.prod.yml`) meant *no* scheduled
VVL tasks ran; `celery_beat` is now a first-class prod service.

## Historical tracked artifacts (separate decision)

59 files under `vvl/<doc>/<ver>/original|artifact/…` are tracked in git
history — leaked storage output from before the `VVL_STORAGE_ROOT`
fix (`d14eaae`). They are intentionally preserved. Removing them is a
repo-hygiene decision (history rewrite vs. `.gitignore` + delete), to
be handled separately — do **not** fold it into pipeline work.

## Artifact retrieval endpoint — design requirements (Phase 3, not built)

When an authorized download/inspect API is added it must:

- authenticate the caller and evaluate `VvlAccessGrant`/document
  visibility before streaming bytes;
- resolve `VvlDerivedArtifact`/`VvlOriginalFile` rows server-side —
  storage keys must never appear in API payloads;
- stream through the storage backend (no public URLs for `local`
  backend; signed URLs only for `django`/S3 backends);
- record access in `VvlModerationRecord` or an audit log;
- apply the same checks to `canonical.json`, `metadata.json`,
  `extract-*.json`, `ocr-page-*.json`, `ir.json`, `structure.json`.

## Security notes

- Uploaded bytes are never executed; OOXML is parsed as zip with member/
  size caps; images go through PIL `MAX_IMAGE_PIXELS`; PDFs through
  pymupdf page cap.
- Originals are immutable; all derived artifacts are namespaced under
  the version and checksum-recorded.
- Private storage keys never appear in API payloads (artifact access is
  deferred to a Phase-3 authorized endpoint).
