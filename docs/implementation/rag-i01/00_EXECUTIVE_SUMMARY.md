# RAG-I01 — Executive Summary

**Branch:** `feat/sara-document-intelligence` (worktree `/home/zayne/projects/pwaninet-rag-i01`)
**Scope:** Upgrade the existing PwaniNet/Vasto document ingestion and indexing pipeline to provide reliable, lossless, versioned academic evidence for SARA — without rebuilding storage, adding infrastructure, or changing retrieval ranking.

## What was delivered

| Area | Deliverable | Key files |
|---|---|---|
| Tokenizer-aware chunking | Real-tokenizer budget accounting (multilingual-e5-base, 512 max, 508 content budget measured, not hardcoded); lossless oversized splitting; explicit overlap metadata; oversized-element gap flagging | `pwanimate/ai/embeddings/token_budget.py`, `pwanimate/ingestion/chunker_v2.py` |
| Structured academic extraction | Typed elements (headings, lists, equations, derivations, figures, captions, footnotes, definitions, theorems, proofs, examples, exercises, questions, unknown); page/bbox provenance; uncertainty flags | `pwanimate/ingestion/types.py`, `pwanimate/ingestion/classify.py`, `pwanimate/ingestion/extractors/*` |
| Selective OCR | Per-page text-yield/scan heuristics → engine detection (Ollama vision provider, tesseract if present) → OCR only for scanned/low-text/failed pages; explicit gap records when no engine available | `pwanimate/ingestion/ocr.py`, `pwanimate/ingestion/extractors/pdf.py` |
| Coverage manifests | `DocumentCoverageManifest` — per `(document_version, index_version)`; every expected page gets a mutually exclusive outcome; extraction vs indexing completeness separated | `documents/intelligence/models.py`, `pwanimate/services/coverage.py` |
| Versioned index lifecycle | staging → extracting → chunking → embedding → reconciling → validating → published; idempotent, resumable, row-locked, atomic activation; bounded retention + rollback | `pwanimate/services/index_lifecycle.py`, `pwanimate/tasks/intelligence.py` |
| Lexical indexing | DB-generated `tsvector` (`english` config, matching existing `documents` search convention) + GIN index, additive migration | `pwanimate/models.py` (`DocumentChunk.search_vector`), migration `0043` |
| Embedding integrity | spark_vector now **rejects** oversized inputs (HTTP 400) instead of silently truncating; strict mode default-on with `SPARK_VECTOR_STRICT_INPUT=0` escape hatch; model/tokenizer revisions recorded on manifests | `spark_vector/model.py`, `spark_vector/app.py` |
| Controlled re-indexing | `rag_i01_reindex` management command + Celery tasks; **no corpus-wide re-embed was run** | `pwanimate/management/commands/rag_i01_reindex.py`, `pwanimate/tasks/intelligence.py` |

## Headline results

- **Zero silent embedding truncation** in the new pipeline — oversized inputs are split losslessly before embedding or explicitly rejected by the embedding service.
- **Every expected page is accounted for** in a versioned manifest with mutually exclusive outcomes (extracted / blank / scanned→OCR / failed / uncertain).
- **Atomic, resumable index activation** with rollback; legacy `index_version=0` chunks remain untouched and retrievable.
- Existing authorization, storage, Celery, and legacy `documents/` functionality preserved; all changes additive/reversible.

## Not done (by design / blocked)

- No merge, push, deploy, or corpus re-index — requires founder approval.
- OCR engine availability on this machine is limited to the configured Ollama provider; when absent, pages are recorded as explicit gaps (never silently skipped).
- SARA-C01 interface snapshot was not present in the repo; internal types are designed to be adaptable — see `12_CONTRACT_HANDOVER.md`.
