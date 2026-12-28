# VVL Phase 2 — Architecture

**Status:** WP-A deliverable, approved direction for implementation.
Companion to `VVL-PHASE-2-RESEARCH-REPORT.md`. Normative base:
`$HOME/VVL research/VVL Documentation/05-Foundation-and-Contracts/processing/01-processing-pipeline-specification.md`.

---

## 1. Pipeline overview

```
upload bytes
  │
  ▼
services.create_version()          (Phase-1, unchanged: checksum + store originals)
  │
  ▼
services.start_processing(version) (NEW: run + stage rows + enqueue S0)
  │
  ▼  vvl_queue, one Celery task per stage, idempotent, checkpointed
S0 identify → S1 validate → S2 ingest → S3 preprocess → S4 extract
  → S5 ocr → S6 structure → S7 canonicalize → S8 metadata → S9 classify
  → S10 finalize → version READY + document.version.ready (outbox) → Spark
```

Stage keys (persisted in `VvlProcessingStageRun.stage`, ≤32 chars):

| Key | Spec stage | Responsibility |
|---|---|---|
| `identify` | S0 | magic-byte MIME detection per original file; route decision |
| `validate` | S1 | size/extension/MIME policy, corruption/encryption checks, page-count caps |
| `ingest` | S2 | confirm originals persisted + checksums; record detected MIME on `VvlOriginalFile` |
| `preprocess` | S3 | PDF repair/normalize if needed; page-count enforcement; produce working copy artifact only when required |
| `extract` | S4 | adapter-based text+layout+reading-order extraction → per-page extraction JSON artifact |
| `ocr` | S5 | OCR for pages lacking usable text layer (skipped when none needed) |
| `structure` | S6 | element stream: headings/sections/paragraphs/tables/lists/figures → structure artifact |
| `canonicalize` | S7 | merge → `vvl-canonical/1.0` → `services.store_canonical` |
| `metadata` | S8 | document metadata extraction (title/author/date/language…) → assertions |
| `classify` | S9 | deterministic metadata candidates → `VvlMetadataAssertion` rows (never auto-verified) |
| `finalize` | S10 | quality report, `page_outcomes`, processing stats, `mark_ready` or `emit_failed` |

`skipped` is first-class: `ocr` is `skipped` for born-digital documents;
`preprocess` is `skipped` when no repair is needed.

## 2. Module layout (new code)

```
vvl/
  pipeline/
    __init__.py
    stages.py          # STAGES ordered list, stage keys, pipeline_version
    runner.py          # run_stage dispatch, checkpoint load/store, transitions
    detect.py          # Stage A: intake validation + MIME detection (pre-storage + in-pipeline)
    ir.py              # normalized intermediate representation (dataclasses → dict)
    normalize.py      # extraction results → IR (Stage E)
    canonicalize.py    # IR → vvl-canonical/1.0 document dict
    metadata.py        # S8 metadata extraction helpers
    classify.py        # S9 deterministic candidate extraction → assertions
    adapters/
      __init__.py      # registry: (mime_family, stage) → adapter + fallback chain
      base.py          # DocumentAdapter protocol + result types + errors
      pdf.py           # PyMuPDF adapter (primary working)
      office.py        # DOCX (python-docx), PPTX (python-pptx), XLSX (openpyxl)
      text.py          # TXT / HTML (bs4) / CSV
      image.py         # raster images → OCR-only documents
      ocr.py           # OCR providers: rapidocr (default), tesseract (gated)
  processing.py        # services-level entry: start_processing, retry_processing,
                       # processing_status (kept out of services.py to limit churn;
                       # may be merged later)
```

Flat-file convention is preserved at the app level (`vvl/processing.py` mirrors
`vvl/services.py` style); the pipeline itself is a package because of adapter
count. Adapters **never import Django models** and never write storage directly —
they return result objects; `runner.py`/`normalize.py` persist.

## 3. Adapter contract

```python
class DocumentAdapter(Protocol):
    name: str                 # e.g. 'pymupdf', 'python-docx', 'rapidocr'
    version: str              # adapter/engine version string → provenance
    supported_mime: frozenset[str]
    covered_stages: frozenset[str]

    def identify(self, header: bytes, mime: str) -> IdentifyResult
    def extract(self, ctx: AdapterContext) -> ExtractionResult   # per-page blocks
    def ocr_pages(self, ctx, page_refs) -> OCRResult              # optional
    def structure(self, ctx, extraction) -> StructureResult       # optional
```

- `AdapterContext` carries: storage backend, original-file rows, working
  directory (tempfile-managed, always cleaned), limits, logger.
- Result objects are plain dataclasses/dicts → serialized to JSON artifacts.
- Provenance mapping at the boundary: adapter vocab → SARA enums
  (`source_kind`, `extraction_method`, `extraction_quality`). Unknown →
  `uncertain`, never fabricated `verified`.
- Registry in `adapters/__init__.py`: ordered fallback chains keyed by MIME
  family; selection recorded in `processing_version` + stage-run `adapter`
  field + checkpoint payload.

### 3.1 Initial adapter set

| Adapter | MIME families | Stages | Notes |
|---|---|---|---|
| `pymupdf` | `application/pdf` | extract, structure, preprocess | text layer, `page.find_tables()`, block dicts; encryption/corruption detection |
| `python-docx` | `…wordprocessingml.document` | extract, structure | paragraphs, tables, heading styles |
| `python-pptx` | `…presentationml.presentation` | extract, structure | slides = pages; shapes/text frames/tables |
| `openpyxl` | `…spreadsheetml.sheet` | extract, structure | sheets = sections; rows → table elements (capped) |
| `text` | `text/plain`, `text/html`, `text/csv`, `application/json`? (no — reject) | extract, structure | HTML via bs4; CSV → table elements |
| `image` | `image/png|jpeg|tiff|bmp|webp`? (webp read ok via Pillow) | extract(none), ocr | raster → single/multi-page OCR document |
| `rapidocr` | (OCR provider) | ocr | default OCR engine |
| `tesseract` | (OCR provider) | ocr | enabled only if `tesseract` binary + traineddata found |

`.doc` (OLE), `.xls`, `.ppt`, archives, executables, scripts → detected then
failed explicitly with `unsupported_format` (machine-readable `error_code`).

## 4. Data flow per stage

- **S0 identify:** for each `VvlOriginalFile`, read head bytes → `python-magic`
  → detected MIME + mime family. Extension mismatch → warning (recorded), not
  rejection (content wins). Result → checkpoint payload + later written to
  `VvlOriginalFile.mime_type` at S2.
- **S1 validate:** allowlist check, size caps (`VVL_MAX_FILE_BYTES`),
  page-count probe (PyMuPDF `page_count` for PDF; slide/sheet counts for
  office), encryption detection (`needs_pass`), corrupt-file probe.
  Verdict → checkpoint; failures raise `StageError(code=…)` → run FAILED +
  `document.version.failed` event.
- **S2 ingest:** verify storage objects exist + checksums match
  `source_files_hash`; update `mime_type` on original rows; record intake
  metadata in checkpoint.
- **S3 preprocess:** PDF only when needed — `garbage`/`deflate` cleanup via
  PyMuPDF into a working artifact (`kind=other`, `produced_by_stage='preprocess'`);
  page-cap enforcement. Mostly `skipped`.
- **S4 extract:** adapter `extract()` → per-page extraction JSON artifact
  (`kind=extracted_text`, storage key, checksum recorded). Pages carry:
  number, size/rotation, ordered blocks (type hint, text, bbox_pt, font
  size for heading heuristics, table refs, image refs, native vs ocr flag).
- **S5 ocr:** pages whose text-layer yield is below threshold
  (`VVL_OCR_MIN_CHARS_PER_PAGE`, default ~20 meaningful chars) or flagged
  image-only → render at `VVL_OCR_DPI` (default 200) → OCR provider →
  per-page OCR JSON artifact with word/line boxes + confidence. Provider
  recorded (`extractor`, `adapter_detail`). Per-page checkpoint cursor so a
  crash resumes mid-document. `skipped` when no pages need OCR.
- **S6 structure:** extraction + OCR results → element stream: heading
  detection (font-size/style heuristics for PDF; style names for OOXML),
  section tree, paragraphs, lists, tables (cells), figures/captions,
  footnotes, page_furniture. Reading order preserved. → structure artifact.
- **S7 canonicalize:** IR → canonical dict: `document` block (IDs via
  `ids.py`, `processing_version`, hashes), `source_files`, `pages`
  (`pg:vvl.*`, element_refs, size), `elements` (`el:vvl.*`, reading_order,
  provenance with `source_kind`/`extraction_method`/`extraction_quality`/
  `extractor`/`confidence`/`char_span` where computable), `sections`
  (`sec:vvl.*` path-derived), `assets` (page renders only if produced),
  `extraction_quality` (page_outcomes, confidence buckets, warnings,
  adapter + fallback stages). Persist canonical JSON also as a
  `canonical_json` artifact for durability; DB row via
  `services.store_canonical` (schema + normative rules enforced — failure
  here is a hard stage failure, never silent).
- **S8 metadata:** extract candidate metadata (PDF info dict via PyMuPDF;
  DOCX core properties; PPTX core properties; XMP where cheap). → assertions.
- **S9 classify:** deterministic candidates only — title heuristics,
  language guess (char-range heuristics, no ML), kind mapping from MIME
  family. Every candidate → `VvlMetadataAssertion` with
  `verification_status='unverified'`. **No AI-inferred value is ever written
  as verified.** Taxonomy fields (`unit`/`org`/`subj`) left null pending
  Phase 5 but representable.
- **S10 finalize:** assemble run summary (durations per stage, adapter
  versions, page_outcomes), set `version.processing_version`,
  `version.schema_version`; `services.mark_ready(version)` — which
  atomically sets READY + SparkIngestionState + outbox event. On any prior
  stage failure the runner instead calls `services.emit_failed` and sets
  `version.status=FAILED`, `document.status=DRAFT` (recoverable).

## 5. Orchestration & failure semantics

- `VvlProcessingRun.idempotency_key = f'proc:{version.pk}:{attempt}'`;
  `pipeline_version = 'vvl-pipeline/1.0'` (bump on contract changes).
- `services.start_processing(version)`: atomic — version must be
  PENDING/FAILED-with-no-active-run; creates run + all stage rows PENDING;
  version→PROCESSING, document→PROCESSING; enqueues `run_stage(run_id,
  'identify')`. Returns run. Duplicate calls while a run is active →
  return existing run (idempotent).
- `vvl.tasks.run_stage(run_id, stage)`: loads stage_run; if already
  SUCCEEDED/SKIPPED → no-op (idempotent re-delivery). Marks RUNNING,
  executes `runner.execute_stage`, on success marks SUCCEEDED and enqueues
  next stage (or finalizes run SUCCEEDED after `finalize`).
- Retries: `StageError(retryable=True)` → Celery `self.retry` with
  exponential backoff (`VVL_STAGE_RETRY_BASE_SECONDS`, max
  `VVL_STAGE_MAX_ATTEMPTS`, default 3). `attempt_count` incremented per
  try. Non-retryable (unsupported format, validation, canonical-invalid,
  encrypted) → immediate FAILED.
- Terminal failure: run FAILED + error; version FAILED; document DRAFT;
  `document.version.failed` outbox event via `services.emit_failed`
  (stage + error_code + retryable flag). Original files untouched.
- `services.retry_processing(version, from_stage=None)`: new run; when
  `from_stage` given, prior successful stage_runs' checkpoints are cloned
  into the new run's stage rows marked SUCCEEDED so execution resumes at
  `from_stage` ("retry from stage X" per spec §4).
- Checkpoints: `VvlProcessingCheckpoint` per stage stores cursor
  (e.g., OCR page range), `artifact_refs` (storage keys), `payload`
  (JSON: detected MIME, adapter choice, per-page outcomes). Next attempt
  loads latest checkpoint to resume.
- Correlation: `run_id` + `idempotency_key` + Celery `task_id` in
  structured logs (`vvl.pipeline` logger, extra fields).
- Concurrency: rely on `vvl_queue` worker concurrency=1 for heavy stages
  (ops setting); document in ops doc.

## 6. Persistence & storage

- Originals: unchanged (immutable, `original/` keys).
- Artifacts: `VvlDerivedArtifact` rows with `kind` ∈
  `extracted_text` (per-stage extraction/structure JSON), `canonical_json`
  (canonical export copy), `other` (preprocess working copy, OCR sidecars).
  `produced_by_stage` set; `metadata` carries adapter/engine versions,
  page counts, checksums verified at write.
- Normalized IR is **not** a DB JSON blob — stored as artifact; canonical
  JSON DB row retained per Phase-1 contract (it is the hash source of
  truth). Large-document DB-JSON risk documented; mitigations: page caps,
  element caps (`VVL_MAX_ELEMENTS`), and artifact copy for recovery.
- Storage failures propagate as retryable `StageError` — a version can
  never reach READY without its canonical row committed in the same
  transaction as `mark_ready` (existing `store_canonical`/`mark_ready`
  atomicity preserved).

## 7. Security design

- Detection by content (`python-magic` on head bytes), never extension.
- Allowlist MIME families; deny-by-default everything else including
  archives (`application/zip`, `x-tar`, `gzip`), executables
  (`application/x-executable`, `x-msdownload`, scripts), and OLE `.doc/.xls/.ppt`
  (explicit unsupported — no safe lightweight parser in env).
- OOXML: opened via `zipfile` with member-count (`VVL_MAX_ZIP_MEMBERS`) and
  uncompressed-size caps; XML through `defusedxml` (already a dependency).
- PDF: encryption probe, page cap (`VVL_MAX_PAGES`, default 1000),
  linearization not required; malformed xref handled by PyMuPDF repair path
  or clean failure.
- Images: Pillow `Image.verify()` + decompression-bomb guard
  (`Image.MAX_IMAGE_PIXELS` capped via `VVL_MAX_IMAGE_PIXELS`).
- Temp files: per-run `tempfile.TemporaryDirectory` under system temp,
  always cleaned in `finally`; no path from upload names into filesystem
  paths (storage keys already sanitized).
- No uploaded content is ever executed; no macros/OLE/BAT paths.
- Artifact access: same private-storage posture as originals — no public
  URLs; future artifact-serving API must reuse `access.can_read`.

## 8. Data model changes

One migration:

```python
class VvlMetadataAssertion(models.Model):
    """S9 candidate metadata with provenance — never auto-verified."""
    document = FK(VvlDocument, CASCADE, related_name='metadata_assertions')
    version = FK(VvlDocumentVersion, CASCADE, related_name='metadata_assertions')
    field = CharField(64)          # title|author|published_at|language|kind|institution|faculty|department|course|subject|…
    value = TextField()
    source = CharField(64)         # 'pdf_info'|'docx_core'|'filename'|'heuristic'|'adapter'
    confidence = FloatField(null=True)
    verification_status = CharField(16, default='unverified',
        choices=[unverified, verified, rejected])
    created_at = DateTimeField(auto_now_add=True)
```

Rationale: spec F requires value+source+confidence+verification preserved;
JSONField-on-document was rejected for queryability/audit. Taxonomy IDs
(`unit:`/`org:`/`subj:`) are representable via `field` values later without
schema change.

No other model changes: run/stage/checkpoint/artifact/canonical models
already suffice. `VvlProcessingStageRun.stage` accepts the 11 keys (≤32).

## 9. Settings (all env-overridable, defaults conservative)

```
VVL_MAX_FILE_BYTES=52428800        # 50 MB per original file
VVL_MAX_FILES_PER_VERSION=20
VVL_MAX_PAGES=1000
VVL_MAX_ELEMENTS=20000
VVL_MAX_ZIP_MEMBERS=2048
VVL_MAX_IMAGE_PIXELS=40000000
VVL_OCR_MIN_CHARS_PER_PAGE=20
VVL_OCR_DPI=200
VVL_OCR_MAX_PAGES=300              # per document; beyond → partial + warning
VVL_OCR_PROVIDER=auto              # auto|rapidocr|tesseract|none
VVL_STAGE_MAX_ATTEMPTS=3
VVL_STAGE_RETRY_BASE_SECONDS=5
VVL_PIPELINE_VERSION='vvl-pipeline/1.0'
```

## 10. Spark handoff

Unchanged contract: finalize → `mark_ready` → `document.version.ready`
outbox event (content lane) → Spark fetches canonical via SARA capabilities →
ingestion ack endpoint updates `VvlSparkIngestionState`. Reconciliation job
already covers lost announcements. VVL emits **no chunks/embeddings** —
ADRs respected.

## 11. Testing strategy

- Unit: detection (magic vs extension spoof), validators, IR→canonical
  builder vs schema + normative rules, provenance mapping, assertion writes.
- Adapter: generated fixtures — PDF via reportlab (text + table), image-only
  PDF via PyMuPDF render, DOCX via python-docx, PPTX via python-pptx,
  XLSX via openpyxl, HTML/CSV/TXT inline, corrupt/truncated files,
  MIME-spoofed files (PDF bytes named .png etc.).
- OCR: RapidOCR on a rendered text image (real engine, small fixture);
  tesseract provider test asserts honest `unavailable` when binary absent.
- Pipeline: `start_processing` → synchronous stage execution (Celery eager
  or direct runner calls) → READY + canonical row + outbox event;
  failure injection at each stage; retry idempotency (re-run same stage =
  no-op); `retry_processing(from_stage=…)` checkpoint resume; storage
  failure → retryable, no false READY; outbox/ack contract regression.
- All tests run under `manage.py test vvl` (Postgres test DB via docker).

## 12. Explicit non-goals / deferred

- Marker/Docling adoption → pending bake-off (D-PROC-1) + license audits.
- Tesseract production path → provider implemented, gated on binary+data.
- `.doc/.xls/.ppt` legacy OLE → explicit unsupported failure (deferred).
- VLM equation reconstruction → equations degrade to `text_fallback`+
  `uncertain` (D-PROC-5 open).
- Streaming/incremental upload ingest → `create_version` buffering noted.
- VVL HTTP upload endpoint → service seam documented; API wiring is a
  separate work package.
- Institutional taxonomy resolution → Phase 5; assertion schema ready.
- `documents.structure`/`traverse`/`coverage` SARA capabilities → remain
  `unavailable` (honest) until a later phase wires them to canonical data.
