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

## Security notes

- Uploaded bytes are never executed; OOXML is parsed as zip with member/
  size caps; images go through PIL `MAX_IMAGE_PIXELS`; PDFs through
  pymupdf page cap.
- Originals are immutable; all derived artifacts are namespaced under
  the version and checksum-recorded.
- Private storage keys never appear in API payloads (artifact access is
  deferred to a Phase-3 authorized endpoint).
