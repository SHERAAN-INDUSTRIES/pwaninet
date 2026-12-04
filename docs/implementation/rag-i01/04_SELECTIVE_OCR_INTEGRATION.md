# 04 — Selective OCR Integration

## Design

Native extraction first, always. OCR is a **fallback for pages that need it**,
never a replacement for the text layer.

## Page classification (`pwanimate/ingestion/ocr.py`)

`is_scan_candidate(page_stats)` flags a page when native extraction yields
insufficient text AND the page shows image/drawing content — i.e. a scanned or
image-only page. Distinctions preserved:

- **Confirmed blank page** — no text, no meaningful images/drawings → recorded
  as `blank`, never sent to OCR.
- **Scanned / low-text page** — little/no extractable text but image content
  present → OCR candidate.
- **Extraction failure** — extractor raised/returned nothing for the page →
  recorded in `failed_pages`, OCR attempted if enabled.

## Engine detection & invocation

- `PWANIMATE_DOCUMENT_OCR_ENABLED` (settings, default `'1'`) gates the whole
  path — set `'0'` to disable.
- Engines probed in order: configured Ollama vision provider
  (`OllamaOCRProvider`, model `PWANIMATE_OLLAMA_OCR_MODEL`, default
  `deepseek-ocr:pwanimate-q4_K_M`), then tesseract/pytesseract if installed.
- OCR output is wrapped as `ExtractedElement` with `source_kind=OCR`,
  `quality=SCANNED`→`GOOD` on success, `confidence` where the engine reports
  it, page number and bbox provenance, and `metadata.ocr_engine`.
- **No heavyweight visual models added** — reuses the existing Ollama provider.
- No external OCR/vision submissions beyond the already-configured local
  Ollama endpoint; nothing leaves the deployment boundary.

## Failure handling — explicit gaps, never silent skips

If OCR is disabled, no engine is reachable, or OCR returns empty/low-quality
output, the page is recorded on the manifest:

- `scanned_pages` — page needs OCR
- `ocr_pages` — `[{page, engine, confidence, provenance}]` on success
- `failed_pages` / `uncertain_regions` — `[{page, error|reason}]` on failure

The chunker marks affected elements `embedding_eligible=False` with gap
metadata so downstream consumers see the hole instead of a silent absence.

## Tests

`SelectiveOcrTestCase` — scan-candidate heuristics, blank vs scanned
distinction, engine-missing → explicit gap, fake-engine success path with
provenance fields, disabled-flag behavior.
