# 08 — Embedding Integrity

## The defect (fixed)

`spark_vector/model.py` previously called the tokenizer with
`truncation=True, max_length=512` — silently dropping the tail of any oversized
input. Combined with the chunker's char-heuristic, real content loss was
possible and invisible.

## Changes

### `spark_vector/model.py`

- `STRICT_INPUT` mode (default **on**): pre-tokenizes each input **without**
  truncation; if `len(ids) > max_length` raises `OversizedInputError`
  instead of embedding a truncated vector.
- `SPARK_VECTOR_STRICT_INPUT=0` restores legacy truncation as an explicit
  emergency escape hatch (documented, not default).
- Prefix accounting preserved: `embedding_logic.py` still applies
  `passage: `/`query: ` prefixes; the strict check measures the **complete**
  input (prefix + specials + content) against `max_length`.

### `spark_vector/app.py`

- Catches `OversizedInputError` → HTTP **400** with an explicit error body.
  Oversized requests are now visible, logged failures — not silent corruption.

### Provenance recording

- `DocumentCoverageManifest` records `embedding_model` and
  `tokenizer_revision` per index generation.
- `EmbeddingTokenCounter` logs the verified budget
  (`max_length`, `prefix_tokens`, `special_tokens`, `content_budget`,
  `tokenizer_revision`) at startup — the "actual" revisions, not assumed ones.

### Failure visibility & recovery

- Chunks carry `embedding_status` (`pending`/`completed`/`failed`) and
  `embedding_error`; failed chunks are counted on the manifest
  (`chunks_failed`) and block `published` unless recorded as explicit gaps.
- The embeddings Celery task is idempotent per chunk and retryable; the
  lifecycle resumes from manifest state after interruption.

## Controlled re-indexing strategy

Which existing vectors need replacement: **any `DocumentChunk` whose stored
embedding was produced from an input that exceeded 512 tokens** — i.e. chunks
that were silently truncated under the old path. These are exactly the rows
the new `index_version≥1` rebuild replaces.

Procedure (runbook — **do not execute corpus-wide on shared DBs**):

```bash
# 1. Backfill manifests describing the CURRENT live index (index_version=0).
#    No re-embedding — read-only accounting.
python manage.py shell -c "from pwanimate.tasks.intelligence import \
  backfill_coverage_manifests; backfill_coverage_manifests.delay(dry_run=True)"

# 2. Per-document-version controlled re-index (bounded, resumable).
python manage.py rag_i01_reindex --version-id <ID> --dry-run   # inspect
python manage.py rag_i01_reindex --version-id <ID>             # execute

# 3. Bounded queue drain for bulk backlog (batch_size default 5).
python manage.py shell -c "from pwanimate.tasks.intelligence import \
  drain_reindex_queue; drain_reindex_queue.delay(batch_size=5)"
```

- Coordinate heavy embedding runs with RAG-R04 (shared ~8 GB machine).
- No corpus-wide re-embed was performed in this assignment.
