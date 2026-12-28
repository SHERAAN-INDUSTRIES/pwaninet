# VVL Phase 2 — Research Report

**Status:** WP-A deliverable. Date: 2026-12-28. Branch: `main` @ `eae4a67`.
**Scope:** Document ingestion & processing pipeline for Vasto Virtual Library (VVL).
**Method:** Inspection of `$HOME/VVL research/` workspace, audit of `vvl/` on `main`,
and verification of the actual development/runtime environment (installed packages,
system libraries, binaries). Claims below distinguish *verified on this machine*
from *documented in research*.

---

## 1. Executive summary

The research workspace already contains a complete comparative analysis and a
final technology recommendation (`02-Comparative-Analysis/FINAL-TECHNOLOGY-RECOMMENDATION.md`),
a stage model (`05-Foundation-and-Contracts/processing/01-processing-pipeline-specification.md`),
and an adapter contract (`DocumentAdapter` protocol). Phase 1 code implements the
domain/storage/outbox foundation but **no extraction code exists** — `vvl/tasks.py::run_stage`
is an honest stub that fails every stage.

Environment verification changed the practical picture versus the research
recommendation:

| Research recommendation | Environment reality (verified) | Phase-2 consequence |
|---|---|---|
| Marker (`fast`/`no_ocr`, CPU ONNX) as primary structure engine | `marker` **not installed**; ONNX weights not present; UQ-1 model-license audit unresolved; parser bake-off (D-PROC-1) never executed | PyMuPDF-based extraction adapter becomes the **implemented primary**; Marker/Docling remain registered fallback candidates pending bake-off |
| OCRmyPDF + Tesseract for OCR | No `tesseract` CLI, no `*.traineddata`, no `ocrmypdf`; only `libtesseract.so.5` + `libleptonica` present | OCR provider abstraction ships with **RapidOCR (ONNX, pip-installable, verified working deps)** as the executable provider; Tesseract provider implemented but capability-gated |
| libmagic identification | `libmagic.so.1` present; `python-magic` installed into `venv` during this work | Adopted as designed |
| Docling/Unstructured/Tika | Not installed; heavy (torch/JVM) | Not adopted; remain documented fallbacks |
| Haystack | Wrong layer (Spark's domain) | Rejected, per research |

**Bottom line:** implement the full S0–S10 stage pipeline and adapter registry now,
with PyMuPDF/python-docx/python-pptx/openpyxl/bs4 adapters as the working extraction
surface and RapidOCR as the working OCR engine, behind the research-mandated
`DocumentAdapter` protocol so Marker/Docling/Tesseract can be added without
architectural change.

---

## 2. Research workspace audit

### 2.1 Documents reviewed

| Document | Relevance | Key takeaways used |
|---|---|---|
| `01-Repository-Analysis/{docling,haystack,marker,ocrmypdf,tika,unstructured}.md` | Per-tool analysis | Format coverage, resource profiles, licensing flags |
| `02-Comparative-Analysis/01-comparative-matrix.md` | 12-criterion tool matrix | Informed stage→backend mapping |
| `02-Comparative-Analysis/02-adapter-architecture.md` | Proposed adapter design | Adopted nearly verbatim: one adapter per backend family, mode pinning, lazy imports, provenance mapping at boundary, per-page granularity, mandatory timeouts, no SaaS paths |
| `02-Comparative-Analysis/03-resource-and-deployment.md` | VPS constraints (1 vCPU / 8 GB / 20 GB) | Drove rejection of VLM/Docling-primary and concurrency=1 on `vvl_queue` |
| `02-Comparative-Analysis/04-licensing-and-compliance.md` | License audit | MIT/Apache/MPL-2.0 stack is commercially clean; SaaS paths must be config-disabled |
| `02-Comparative-Analysis/FINAL-TECHNOLOGY-RECOMMENDATION.md` | Decision record | Stage/backend table + "what happens next" (bake-off gating) |
| `05-Foundation-and-Contracts/processing/01-processing-pipeline-specification.md` | **Normative stage model** | S0–S10 stages, checkpoint payloads, state machine, reuse register, failure/recovery semantics — implemented as specified |
| `05-Foundation-and-Contracts/processing/02-parser-bakeoff.md` | D-PROC-1 instrument | Corpus + sandbox prerequisites were never met; bake-off remains open — recorded as deferred work, not fabricated |
| `05-Foundation-and-Contracts/decisions/02-d-arch-1-extraction-ownership.md` | ADR-011 | VVL owns extraction end-to-end; Spark owns embeddings/vectors/retrieval; `vvl.*` must not import `pwanimate.*`/`documents.*`/`search.*` |
| `05-Foundation-and-Contracts/document-schema/01` + packaged `vvl/schemas/vvl-canonical-1.0.schema.json` | Canonical target | Implemented schema is the normalization target; `services.store_canonical` enforces schema + normative rules |
| `05-Foundation-and-Contracts/security/01-security-model.md` | Security model | Informed untrusted-input handling (see §6) |
| `08-Phase1-Acceptance-Review/*` | Phase-1 verdict | Confirmed Phase-1 contracts are frozen; Phase-2 must not break them |

### 2.2 Tool evaluation against the 12 required criteria

 condensed from the research matrix, re-verified where the environment allowed:

| Tool | Formats | PDF quality | Scans/OCR | Tables | Structure | Structured out | CPU/RAM | Speed | Deps | License | Integration |
|---|---|---|---|---|---|---|---|---|---|---|---|
| **PyMuPDF** (installed, v2.x) | PDF, images, ePub, XPS, CBZ | Good text layer + `find_tables`, dict blocks | No OCR itself | Good (auto table detection) | Blocks/lines/spans; heuristics needed for headings | JSON-able dicts | Very light | Fast | Single wheel | AGPL/commercial dual — **flag: verify redistribution terms for SaaS use** | Trivial (already proven in pwanimate) |
| **Marker** | PDF, images, DOCX/PPTX/XLSX/HTML/EPUB | Best-in-class layout | Via Surya VLM or no_ocr | Good | Excellent block schema | Markdown + JSON | Medium (ONNX ~29 MB) | Medium | torch-free in `fast` mode but model weights required | Code Apache-2.0; **weight licenses UQ-1 unresolved** | Medium; not installed |
| **Docling** | PDF, DOCX, PPTX, HTML, XLSX, images | Excellent | Optional OCR backend | Excellent | Excellent (DoclingDocument) | JSON/Markdown | Heavy (torch/transformers, HF downloads) | Slow on 1 vCPU | Very heavy | MIT code; model licenses per-model | Heavy; not installed |
| **Unstructured** | Very broad | Good partition, weak multi-column order | Via integrations | Moderate | Element model ≠ canonical | Element JSON | Medium | Medium | Many extras | Apache-2.0 OSS; paid-API paths must be disabled | Medium |
| **Apache Tika** | Extremely broad | Detection/metadata only | Via Tesseract integration | Weak | None (no structure) | Metadata + text | JVM sidecar | Slow startup | JVM + server | Apache-2.0 | High ops cost for marginal gain |
| **OCRmyPDF** | PDF in/out | N/A (repair+OCR wrapper) | Excellent selective per-page OCR via Tesseract | N/A | N/A | Searchable PDF + hOCR/TSV sidecars | Light | Medium | Needs tesseract binary | MPL-2.0 | Good, but binary absent here |
| **Tesseract** | Images/PDF renders | OCR engine | Core OCR | None | None | TSV/hOCR with confidences | Light | Medium | Binary + traineddata | Apache-2.0 | Needs CLI+data (absent) |
| **RapidOCR (ONNX)** | Images | OCR engine | Core OCR | None | Line/box level | Boxes + scores JSON | Light (~15 MB models, onnxruntime already present) | Fast on CPU | pip-only | Apache-2.0 (code); PP-OCR models PaddlePaddle license — verify | Trivial; verified installable |
| **Haystack** | N/A | N/A | N/A | N/A | N/A | N/A | N/A | N/A | N/A | Apache-2.0 | **Rejected — Spark's layer** |

### 2.3 Unresolved research items carried forward

- **D-PROC-1** parser bake-off: instrument exists, corpus + sandbox never
  assembled → remains **open/deferred**. Phase 2 ships the working PyMuPDF
  stack; bake-off can later promote Marker/Docling behind the same registry.
- **UQ-1/2/3** license audits for Marker weights, Docling models, Tesseract
  traineddata → still blocking *those* adoptions, not the Phase-2 stack.
- **D-PROC-5** equation depth → v1 degrades equations to `text_fallback` +
  `uncertain` quality, per research §3.

---

## 3. Phase-1 implementation audit (`vvl/` on `main`)

### 3.1 What exists (verified by reading source)

| Module | Role | Phase-2 relevance |
|---|---|---|
| `models.py` | `VvlDocument`, `VvlDocumentVersion`, `VvlOriginalFile`, `VvlDerivedArtifact`, `VvlProcessingRun`, `VvlProcessingStageRun`, `VvlProcessingCheckpoint`, `VvlCanonicalDocument`, `VvlAccessGrant`, `VvlAliasMapping`, `VvlOutboxEvent`, `VvlSparkIngestionState`, `VvlModerationRecord` | All processing state machines **already exist** — no schema needed except metadata assertions (§4.4) |
| `services.py` | `create_document`, `create_version` (buffers files, checksums, stores originals under `vvl/<doc>/<ver>/original/`, sets doc `processing`), `store_canonical` (schema + normative validation + hash), `mark_ready` (READY + `VvlSparkIngestionState` ANNOUNCED + `document.version.ready` outbox, one transaction), `emit_failed`, etc. | Reused unchanged; pipeline calls `store_canonical`/`mark_ready`/`emit_failed` |
| `tasks.py` | `drain_outbox`, `reconcile_spark_ingestion`, `emit_observability_snapshot` (real); `run_stage` (**stub — always fails**) | `run_stage` replaced by real dispatcher; beat schedule already wires `vvl_queue` |
| `storage.py` | `VvlStorageBackend` protocol, `LocalVvlStorage` (traversal-safe), `DjangoStorageVvlBackend`, `storage_key()`, `checksum_fileobj()` | Reused for all artifacts; keys `vvl/<doc>/<ver>/<kind>/<name>` |
| `outbox.py`/`events.py` | Transactional outbox → Redis Streams `vvl:events:content|control`, DLQ, lanes, `MAXLEN ~` | Reused; `ready`/`failed` events already defined in `vvl-events/1.0` schema |
| `reconcile.py` | Re-announces ingestion drift (~10 min beat) | Unchanged; becomes meaningful once versions reach READY |
| `canonical.py` + `schemas/vvl-canonical-1.0.schema.json` | Schema validation + normative rules (unique reading_order, page_end rule, equation uncertainty_note, content_hash check, section_id referential integrity) | The normalization target; builders must satisfy it |
| `ids.py` | Deterministic ID minting (`doc:`, `docver:`, `pg:`, `el:`, `sec:`, `src:`, `ast:`, `evt:`) | Reused for all canonical IDs |
| `access.py`, `api/` | Access policy + SARA capabilities (`documents.resolve`, `documents.list`) + ingestion ack endpoint | Unchanged; artifact access rides existing private storage (no public URLs) |
| `tests/` | 88 tests, all passing (~189 s) — lifecycle, canonical, hashing, outbox, reconcile, API contract | Baseline green; new tests added alongside |

### 3.2 Gaps Phase 2 must fill

1. `run_stage` is a stub — no stage implementations exist.
2. Nothing creates `VvlProcessingRun`/`VvlProcessingStageRun` rows or enqueues
   the pipeline — there is **no processing entry point**.
3. `VvlOriginalFile.mime_type` is hardcoded `application/octet-stream`;
   detected MIME is never recorded.
4. No format detection, validation policy, OCR, extraction, normalization,
   classification, or artifact production exists.
5. No retry/resume orchestration beyond the stub.
6. Celery infra is ready: `vvl_queue` routed (`vvl.tasks.*`), `CELERY_IMPORTS`
   includes `vvl.tasks`, beat schedule drains outbox every 5 s.

### 3.3 Phase-1 contracts that must not break

- `services.create_version` signature/behavior (buffers, hashes, stores
  originals, sets document `processing`).
- `services.store_canonical` validation strictness and hash semantics
  (`hashing.canonical_document_hash`, volatile-field exclusion).
- `mark_ready` transaction shape (version READY + doc READY +
  `VvlSparkIngestionState` ANNOUNCED + outbox event, atomic).
- Event envelope schema `vvl-events/1.0`; lanes; `event_id` idempotency.
- `VvlDocumentVersion` immutability of canonical content; `source_files_hash`.
- Spark ack contract (`/api/v1/vvl/spark/ingestion/ack`).
- `vvl.*` must not import `pwanimate.*`, `documents.*`, `search.*`
  (ADR-011 / processing spec §3 import rule).

### 3.4 Notable observations / risks

- `create_version` buffers entire uploads in memory — acceptable for Phase-1
  sizes; flagged as a scaling risk (streaming ingest deferred, documented).
- ~59 tracked files under `vvl/<digits>/…` are committed storage artifacts
  (test/dev leftovers). Not touched; flagged for cleanup decision.
- `VvlProcessingStageRun.stage` is a free-form `CharField(32)` — stage names
  are a code-level contract, not schema.
- No VVL HTTP upload endpoint exists yet; `create_version` is service-level.
  Phase 2 provides `start_processing(version)` as the pipeline entry point;
  wiring a future upload API to `create_version` + `start_processing` is the
  documented integration seam (no endpoint invented here — out of scope).

---

## 4. Environment verification (this machine)

Python 3.14.4 (`venv/`) / 3.14.8 (`.venv/`); Django 6.1.2; Celery + Redis
(`redis://127.0.0.1:6379/0`, dev Redis container running); PostgreSQL via
docker (`pwaninet-dev-db-1`, pgvector/pg15 on 127.0.0.1:5432) — `manage.py test`
verified working (88 tests, OK, ~189 s).

### 4.1 Installed and verified

| Package/system | Version | Used for |
|---|---|---|
| PyMuPDF (`pymupdf`) | 2.0/2.1 | PDF text/blocks/tables/pages, renders, repair |
| `pymupdf_layout`, `pymupdf4llm` | 2.x | Available; layout/markdown assists (evaluate during impl) |
| python-docx | 1.2.0 | DOCX extraction |
| python-pptx | 1.0.2 | PPTX extraction |
| **openpyxl** | 3.1.5 | *installed this session* — XLSX read |
| beautifulsoup4 + lxml + soupsieve | 4.15/6.1/3.0 | HTML extraction |
| Pillow | 13.0.0 | Image handling/preprocessing |
| **python-magic** | 0.4.27 | *installed this session* — libmagic MIME detection (`libmagic.so.1` present) |
| **rapidocr-onnxruntime** | 1.2.3 | *installed this session* — OCR (ONNX, CPU) |
| onnxruntime | 1.31.0 | RapidOCR runtime |
| numpy, opencv-python, pyclipper, Shapely | — | RapidOCR deps (installed transitively) |
| reportlab | 5.1.0 | Test-fixture PDF generation |
| xlsxwriter | 3.3.0 | Fixture XLSX generation (write-only) |
| jsonschema | present | Canonical validation (existing) |
| defusedxml | 0.7.1 | Safe XML parsing for OOXML |

### 4.2 Absent (verified)

- `tesseract` CLI, `ocrmypdf`, `pytesseract`, `marker`, `docling`,
  `unstructured`, `tika`, `pypdf`, `pandas`, `olefile`, JDK.
- No `*.traineddata` language files anywhere on the system.
- `libtesseract.so.5` + `libleptonica.so.6` exist, but without the CLI or
  traineddata Tesseract cannot run — the Tesseract OCR provider is therefore
  implemented as **capability-gated** (activates when binary+data exist).
- No sudo access → no apt installs possible in this environment.

### 4.3 New dependencies added to `venv` this session

`openpyxl`, `rapidocr-onnxruntime` (+ `opencv-python`, `pyclipper`, `Shapely`,
`et_xmlfile`), `python-magic`. These must be added to `requirements.txt` if the
pipeline is to run outside this dev venv (see implementation report).

---

## 5. Architecture decisions (WP-A output — see ARCHITECTURE doc for detail)

| # | Decision | Basis |
|---|---|---|
| AD-1 | Keep S0–S10 stage model from processing spec §2, mapped to existing `VvlProcessingRun`/`StageRun`/`Checkpoint` | Phase-1 schema already models it; no migration needed for stages |
| AD-2 | `vvl/pipeline/` subpackage: `detect.py`, `adapters/` (base + pdf/docx/pptx/xlsx/text/html/csv/image + ocr providers), `ir.py`, `normalize.py`, `canonicalize.py`, `metadata.py`, `runner.py` | Modularity per engineering rules; adapters return result objects, never touch models |
| AD-3 | Working extraction stack = PyMuPDF (+python-docx/pptx/openpyxl/bs4) behind `DocumentAdapter` protocol; Marker/Docling/Tika/Unstructured remain registry fallbacks, not installed | Only stack verifiable in this environment; honors "minimal modular stack" + adapter replaceability |
| AD-4 | OCR provider abstraction; `rapidocr` default (verified), `tesseract` gated on binary+traineddata | Research prefers Tesseract/OCRmyPDF; environment cannot run them — abstraction preserves the upgrade path without blocking Phase 2 |
| AD-5 | Canonical output built to `vvl-canonical/1.0` and persisted via existing `services.store_canonical`; normalized IR + per-stage artifacts stored via `VvlDerivedArtifact` + storage keys (not DB JSON) | Honors "don't bloat DB JSON" while keeping Phase-1 canonical contract |
| AD-6 | One new model `VvlMetadataAssertion` for S9 classification/metadata candidates (value/source/confidence/verification status) | Spec F requires durable provenance for inferred metadata; taxonomy integration deferred to Phase 5 but representation must exist |
| AD-7 | Orchestration: `services.start_processing(version)` creates run + stage rows and enqueues `vvl.tasks.run_stage`; each stage task marks success and enqueues the next; bounded Celery retries; `retry_processing(version, from_stage=…)` clones checkpoints | Idempotent, checkpointed, recoverable without re-upload |
| AD-8 | Intake validation (size/extension/MIME-vs-content/allowlist) runs both pre-storage (new `validate_upload`, for future API) and inside pipeline S0/S1 | Defense in depth; originals immutable once stored |
| AD-9 | `.doc` (OLE) is detected but routed to explicit `unsupported_format` failure — no safe lightweight reader exists in env | Honest machine-readable failure beats silent bad extraction; flagged deferred |
| AD-10 | Security limits via `VVL_*` settings: max file bytes, max pages, OCR page cap, per-stage timeouts | Resource-exhaustion controls per security requirements |

No conflict with Phase-1 contracts was found; §12's stop-condition is not triggered.

---

## 6. Security posture carried into implementation

- Untrusted input: magic-byte detection (not extension trust), allowlist of
  supported MIME families, reject executables/scripts/archive formats.
- OOXML parsed with `defusedxml`/zip-bomb-aware readers; XML entity expansion
  disabled by defusedxml; zip member count/size caps for OOXML.
- Resource caps: file size, page count, OCR pages, per-stage wall-clock
  timeouts, Celery `CELERY_TASK_TIME_LIMIT` (30 min) as outer bound.
- Originals immutable; artifacts under same private storage namespace —
  no public URLs; `storage_key` sanitization already prevents traversal.
- Never execute uploaded content; no macro/OLE paths.
- Extracted text stored as artifacts; canonical JSON in DB per Phase-1
  contract (size risk noted, mitigated by element/page caps).
