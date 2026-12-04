# 05 — Coverage Manifests

## Model

`documents.intelligence.models.DocumentCoverageManifest` (app_label
`documents`, table `documents_documentcoveragemanifest`) — one row per
`(document_version, index_version)`, unique-constrained.

Key fields (per RAG-R03 doc 05):

- **Accounting:** `expected_pages`, `expected_elements`, `extracted_pages`,
  `extracted_elements`, `expected_chunks`, `persisted_chunks`,
  `embedded_chunks`, `chunks_pending`, `chunks_failed`.
- **Per-page outcomes (mutually exclusive):** `blank_pages`,
  `scanned_pages`, `ocr_pages` (`[{page, engine, confidence, provenance}]`),
  `failed_pages` (`[{page, error}]`), `uncertain_regions`
  (`[{page, bbox?, reason}]`).
- **Lifecycle:** `state` —
  `pending → staging → extracting → chunking → embedding → reconciling →
  validating → published | complete_with_gaps | failed | superseded`.
- **Provenance:** `pipeline_version` (`rag-i01-v1`),
  `chunking_config_version` (`tokenizer-aware-v1`), `embedding_model`,
  `tokenizer_revision`, `previous_index_version`, `activated_at`.

## Semantics

- **Extraction completeness ≠ indexing completeness.** The manifest tracks
  both separately: extraction fields describe what was pulled from the source;
  chunk/embed/index fields describe what was persisted and embedded.
- **A `complete`/`published` manifest does NOT prove semantic extraction
  accuracy** — it proves every expected page has a recorded, mutually
  exclusive outcome and counts reconcile. `complete_with_gaps` is a first-class
  terminal state for documents with explicit OCR/unsupported gaps.
- `reconcile(manifest)` cross-checks extracted vs chunked vs persisted counts
  and source-span coverage before a manifest may reach `published`.

## Service (`pwanimate/services/coverage.py`)

- `get_or_create_manifest(version, index_version, …)` — idempotent.
- `live_index_version(version)` / `next_index_version(version)` — derive the
  active generation and the next staging slot.
- `record_extraction` / `record_chunking` / `record_embedding_progress` —
  stage counters as the pipeline advances.
- `mark_superseded` — retire a replaced manifest.
- `reconcile` — returns a dict of count/span checks used by validation.

## Read models for SARA-C01

The manifest is deliberately a plain Django model with JSON outcome lists —
serializes directly to the contract shapes described in
`12_CONTRACT_HANDOVER.md`. No Spark contract was modified.
