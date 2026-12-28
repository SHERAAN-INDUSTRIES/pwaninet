# VVL Phase 2 — Processing Adapter Documentation

Pipeline: `vvl/pipeline/` — stages S0–S10 driven by `vvl/pipeline/runner.py`
on Celery `vvl_queue` (task `vvl.tasks.run_stage`, beat task
`vvl.tasks.sweep_stuck_runs`).

## Adapter contract

All adapters implement the same surface (`vvl/pipeline/adapters/base.py`):

- `name`, `version` — recorded on every `PageExtraction`/artifact for
  provenance (`extraction_method`, `extractor`, `processing_version`).
- `extract(AdapterContext) -> ExtractionResult` — returns
  `ExtractionResult{adapter, adapter_version, doc_metadata, pages[]}` where
  each `PageExtraction` carries `number`, `width/height/unit`, `rotation`,
  `text_layer_chars`, `needs_ocr`, `blocks[]`.
- `Block{kind, text, page, bbox, level, table, list, image, source,
  confidence, meta}` — `kind ∈ text|heading|paragraph|table|list|figure|
  equation|ocr_text`; `source ∈ native|ocr|vlm|formula|unknown`.

Adapters never write to the DB or storage directly — the runner persists
`extract-<ordinal>.json` artifacts and `VvlDerivedArtifact` rows.

## Format routing (S0/S1 → S4)

Detection is content-first (`vvl/pipeline/detect.py`): libmagic
(`python-magic`) on the first 8 KiB, signature fallback when libmagic is
absent, extension only as a *warning* signal (never trusted).

| Detected MIME | Family | Adapter chain (S4) |
|---|---|---|
| `application/pdf` | `pdf` | `pymupdf` (PyMuPDF 2.x) |
| `…wordprocessingml.document` | `docx` | `python-docx` |
| `…presentationml.presentation` | `pptx` | `python-pptx` |
| `…spreadsheetml.sheet` | `xlsx` | `openpyxl` |
| `text/plain` | `text` | line/paragraph splitter |
| `text/html` | `html` | stdlib `html.parser` → blocks |
| `text/csv` | `csv` | `csv` module → table blocks |
| `image/png|jpeg|tiff|bmp|webp|gif` | `image` | `pillow` (figure page) → OCR stage |

Explicitly unsupported (machine-readable `error_code`):
`legacy_doc_ole`, `legacy_xls_ole`, `legacy_ppt_ole`, archives
(`archive`, `archive_or_ooxml_unrecognized`), executables
(`executable`), scripts (`script`), macro-enabled OOXML (`macro_enabled`).

## Per-adapter notes

### `pymupdf` — `vvl/pipeline/adapters/pdf.py`

- `probe()` enforces `VVL_MAX_PAGES`, detects `needs_pass` →
  `encrypted_document`, open failure → `corrupt_document`.
- Extraction: `page.get_text('dict')` span→line→block grouping; heading
  heuristic = span size ≥ 1.18× page median (levels by ratio bands);
  `page.find_tables()` reserves table bboxes so inner text isn't
  double-emitted; embedded images → `figure` blocks.
- `text_layer_chars` per page drives the OCR decision
  (`VVL_OCR_MIN_CHARS_PER_PAGE`, default 20).
- S3 repair: on probe failure the runner re-saves via
  `doc.save(garbage=4, deflate=True)` into a `preprocess-<ord>.pdf`
  artifact; extract/OCR prefer the repaired artifact.

### `python-docx` / `python-pptx` / `openpyxl` — `office.py`

- OOXML zip-bomb guard: member count ≤ `VVL_MAX_ZIP_MEMBERS`, per-member
  and total uncompressed size caps before parsing.
- DOCX: paragraphs (style→heading level), tables → `table` blocks with
  `rows`; core properties → `doc_metadata`.
- PPTX: one page per slide; title placeholder → heading, body →
  paragraphs, tables where present.
- XLSX: one page per sheet; each sheet → `table` block(s); header-row
  heuristic on first row.

### `text` / `html` / `csv` — `text.py`

- TXT/MD: blank-line paragraph splitting, single page (or chunked).
- HTML: stdlib parser, block-level tags → paragraphs/headings, `<table>`
  → table blocks. No script execution, no remote fetches.
- CSV: `csv` module, header sniff → table block per file.

### `pillow` + OCR — `image.py`, `ocr.py`

- Images produce one figure page (`needs_ocr=True`); the OCR stage renders
  at `VVL_OCR_DPI` (default 200) and runs the configured provider.
- `select_ocr_provider()` (`VVL_OCR_PROVIDER=auto|rapidocr|tesseract|none`):
  default **RapidOCR** (`rapidocr-onnxruntime`, ONNX CPU — no tesseract
  binary/traineddata required on this host). Tesseract provider exists but
  self-disables when the `tesseract` CLI/`pytesseract` is absent.
- OCR output → `ocr-page-<n>.json` artifacts (per-line text, bbox, mean
  confidence) and `ocr_text` blocks with `source_kind=ocr`,
  `extraction_quality ∈ {ocr_high ≥0.80, ocr_low}`.

## Provenance contract

Every canonical element carries `provenance{source_kind,
extraction_method, extraction_quality, extractor, processing_version,
source_file}` plus optional `adapter_detail`, `char_span`, `page_text_span`.
`source_kind` values map to the SARA provenance enum; OCR text is always
`ocr`, never `native_text`.

## Resource limits (env-configurable, see OPERATIONS doc)

`VVL_MAX_FILE_BYTES` (50 MiB), `VVL_MAX_FILES_PER_VERSION` (20),
`VVL_MAX_PAGES` (1000), `VVL_MAX_ELEMENTS` (20000),
`VVL_MAX_ZIP_MEMBERS` (2048), `VVL_MAX_IMAGE_PIXELS` (40 MP),
`VVL_OCR_MAX_PAGES` (300), `VVL_OCR_MIN_CHARS_PER_PAGE` (20),
`VVL_STAGE_MAX_ATTEMPTS` (3), `VVL_STAGE_RETRY_BASE_SECONDS` (5).
