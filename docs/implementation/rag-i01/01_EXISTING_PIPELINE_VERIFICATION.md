# 01 — Existing Pipeline Verification

Verified against the working tree on branch `feat/sara-document-intelligence` (base: `main` @ `1bfed97`).

## Ingestion path (pre-change)

```
Celery task: pwanimate/tasks/ingestion.py
  → pwanimate/ingestion/extractors/factory.py   (pdf/docx/pptx/text dispatch)
  → pwanimate/ingestion/extractors/{pdf,docx,pptx,text}.py
       pdf:  PyMuPDF (fitz) page.get_text()
       docx: python-docx paragraphs/tables
       pptx: python-pptx slides/shapes
  → pwanimate/ingestion/chunker.py  StructureAwareChunker
       chunk sizing via estimate_tokens() — a char/word HEURISTIC,
       not the real embedding tokenizer
  → pwanimate/models.py DocumentChunk (chunk_index, content, embedding_status…)
  → pwanimate/tasks/embeddings.py → Celery → spark_vector HTTP → pgvector
```

## Confirmed defects found

1. **Silent embedding truncation (critical).** `spark_vector/model.py` encoded with
   `truncation=True, max_length=512`. Any chunk whose *full embedding input*
   (`"passage: " + [academic prefix] + content + specials`) exceeded 512 tokens was
   silently truncated — content loss with no record. The chunker's heuristic
   (`estimate_tokens`, ~4 chars/token) could not prevent this because it did not
   model the real XLM-R SentencePiece tokenizer, the `passage: `/`query: `
   prefixes (2 tokens), special tokens, or academic context prefixes.

2. **No coverage accounting.** Nothing recorded whether every page of a
   `DocumentVersion` was actually extracted/indexed. Scanned pages, OCR failures,
   and unsupported regions were invisible.

3. **No index versioning.** `DocumentChunk` rows for a version were mutated in
   place; a partially-embedded re-index was indistinguishable from a complete one.
   Retrieval filtered only on `is_active` + `embedding_model` stamp.

4. **No lexical index on chunks.** `DocumentChunk.content` had no FTS
   representation (the legacy `documents` app's `DocumentSearchIndex` is a
   separate, document-level index — preserved untouched).

5. **Element typing was thin.** Extractors emitted generic text blocks; no
   equation/figure/caption/list typing, no per-page quality signals, no
   provenance for OCR-derived text.

## Existing infrastructure confirmed and preserved

- `Document` / `DocumentVersion` / `DocumentFile` ownership, checksums, academic
  associations — untouched (only additive re-export in `documents/models.py`).
- Access policies: retrieval (`pwanimate/retrieval/services/document_retrieval.py`)
  unchanged; staged chunks are `is_active=False` until atomic publish, so they
  cannot leak into retrieval early.
- PostgreSQL 18 + pgvector, Celery (`docs_queue`/`search_queue`), object storage,
  legacy `documents/` search index — all preserved.
- spark_vector: `intfloat/multilingual-e5-base` (XLM-R, int8 ONNX), 768-dim,
  `max_length=512`, tokenizer assets in `spark_vector/assets/` — reused, not
  replaced. Model prefix logic in `embedding_logic.py` (`passage: ` for
  documents, `query: ` for queries) preserved.

## Environment notes

- Dev DB: dedicated `pwaninet_ragi01` on local Postgres 18.6 (extensions:
  plpgsql, pg_trgm, vector, amcheck). RAG-R04's databases were not touched.
- Python venv: `/home/zayne/projects/pwaninet/venv` (Python 3.14, Django 6.1.2).
  `transformers` is NOT installed; `tokenizers` 0.23.3 IS — used to load
  `spark_vector/assets/tokenizer.json` for exact budget accounting.
- No tesseract/pytesseract on this machine; OCR capability = existing
  `OllamaOCRProvider` (`pwanimate/ai/providers/ollama.py`).
