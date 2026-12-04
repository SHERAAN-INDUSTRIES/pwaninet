# 10 — Security Regression

## Authorization preserved

- **No alternate access path introduced.** All new models
  (`DocumentCoverageManifest`, staged `DocumentChunk` rows) are internal
  pipeline state — they are not exposed via any new API/view and carry no
  independent read path.
- **Staged indexes cannot bypass authorization.** New-generation chunks are
  `is_active=False` until atomic publish, and retrieval
  (`document_retrieval.py`) is unchanged — it filters on `is_active` +
  `embedding_model`. A staged index is invisible to retrieval by construction,
  so it cannot leak content that the live index wouldn't also expose.
- **Manifests/source regions/retained versions** contain only metadata
  (counts, page numbers, engine names, hashes) — no document text — and are
  subject to the same `DocumentVersion` cascade on deletion.

## Untrusted content

- Extracted text (including OCR output and any embedded instructions in
  documents) is treated as data throughout: it is stored, chunked, and
  embedded as opaque strings. No extracted content is executed, interpolated
  into queries unsanitized, or fed to an instruction-following component
  without the existing pipeline's handling.
- OCR provenance is recorded so downstream consumers can distinguish
  native-text from OCR-derived content.

## External submissions

- OCR uses only the already-configured local Ollama endpoint
  (`PWANIMATE_OLLAMA_OCR_MODEL`) — **no new external OCR/vision calls**, no
  document bytes leave the deployment boundary.
- `spark_vector` remains the only embedding endpoint; strict-input mode
  reduces (does not expand) the attack surface — oversized inputs are rejected
  rather than processed.

## Test data hygiene

- All fixtures in `test_rag_i01.py` are synthetic (generated PDFs via PyMuPDF,
  lorem-ipsum/math text). **No private student records.**
- Test artifacts write under `media/documents/` inside the worktree only.

## Regression checks

- `manage.py check` clean (0 issues) under `pwaninet.settings.local`.
- Legacy `documents/` search index and access policies untouched — only an
  additive re-export added to `documents/models.py`.
