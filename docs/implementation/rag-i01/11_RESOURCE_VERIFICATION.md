# 11 — Resource Verification

Constraint: ~8 GB RAM dev machine; bounded concurrency, batched embeddings,
backpressure, resumable jobs. No new infrastructure, paid inference, or large
downloads.

## What was used

- **Tokenizer:** `tokenizers` 0.23.3 (already installed) loading the existing
  `spark_vector/assets/tokenizer.json` — no `transformers`/torch added to the
  Django venv; no model download.
- **Embedding model:** unchanged — `intfloat/multilingual-e5-base` int8 ONNX
  already served by spark_vector. No new model.
- **OCR:** reuses existing `OllamaOCRProvider` — no heavyweight vision model
  installed (per brief: none without demonstrated necessity).
- **DB:** existing Postgres + pgvector; new generated column + GIN index only.

## Bounded behavior

- `drain_reindex_queue(batch_size=5)` — small default batch, explicit
  backpressure; callers control batch size.
- `reindex_document_version` processes one `DocumentVersion` at a time.
- Chunker buffers prose up to the measured token budget — memory bounded by
  one chunk (~508 tokens) plus the current element, not the whole document.
- `split_text_by_token_budget` encodes once per oversized element — O(text).
- Lifecycle holds a row lock only during stage/activate transitions, not
  during the (long) embedding phase.

## Measured

- Test suite `test_rag_i01.py`: 27 tests, ~55 s on the dev DB (fresh test-DB
  migration dominated the wall time; test DB creation is a one-off ~15 min).
- `EmbeddingTokenCounter` startup: single tokenizer.json load, sub-second;
  logs verified budget once (cached at module level).
- Migration `0043` apply on dev-sized table: sub-second; GIN build trivial at
  this scale (see doc 09 for large-table caveat).

## Not done

- No corpus-wide re-embed, no load test against spark_vector, no benchmark of
  the ONNX worker under concurrency — deferred to coordinate with RAG-R04 per
  the brief (resource-heavy embedding tests are theirs to schedule).
