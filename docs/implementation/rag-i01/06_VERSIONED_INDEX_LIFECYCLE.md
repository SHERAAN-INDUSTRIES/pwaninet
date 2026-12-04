# 06 — Versioned Index Lifecycle

## Design

`DocumentChunk.index_version` partitions chunks into generations.
`index_version=0` is the **legacy/live index** — existing rows, untouched.
New indexing builds generation N≥1 alongside it; retrieval keeps reading the
live generation until atomic activation flips it.

## Lifecycle (`pwanimate/services/index_lifecycle.py`)

`stage_index(version_id)` → `activate_index(version_id, index_version)` /
`rollback_index(version_id)`:

1. **Staging** — create manifest (`state=staging`), allocate
   `index_version = next_index_version(version)`, stamp
   `pipeline_version`/`chunking_config_version`/`embedding_model`/
   `tokenizer_revision`.
2. **Extraction** — run extractors; `record_extraction` populates page
   outcomes.
3. **Chunking** — `chunk_document_v2`; `record_chunking` persists chunks with
   `is_active=False` (invisible to retrieval).
4. **Embedding** — batched embed task fills `embedding` +
   `embedding_status`; `record_embedding_progress` tracks counts.
5. **Coverage reconciliation** — `coverage.reconcile(manifest)` verifies
   expected vs extracted vs persisted counts and source spans.
6. **Validation** — manifest must reach `published`-eligible state:
   counts reconcile, no unresolved `failed` embedding chunks unless gaps are
   explicitly recorded.
7. **Atomic activation** — single transaction: mark new chunks
   `is_active=True`, deactivate the previous live generation's chunks, flip
   manifest state → `published`, stamp `activated_at`, mark prior manifest
   `superseded`. Retrieval never observes a partially-built index because
   staged chunks are inactive until this commit.

## Safety properties

- **Idempotent:** `stage_index` returns the existing in-flight manifest for
  `(version, index_version)`; `get_or_create_manifest` + unique constraint.
- **Interrupted-job recovery:** `_RESUMABLE_STATES =
  {staging, extracting, chunking, embedding, reconciling, validating}` — a
  re-run resumes from manifest state instead of restarting.
- **Concurrent-job protection:** `_lock_version` takes
  `select_for_update()` on the `DocumentVersion` row for the duration of
  stage/activate; `IndexLifecycleError` on conflicting transitions.
- **Version isolation:** unique `(document_version, index_version,
  chunk_index)`; manifest pins `embedding_model` + `tokenizer_revision`;
  retrieval-side filtering by `index_version`/`embedding_model` prevents mixed
  snapshots (see doc 08).
- **Bounded retention & rollback:** `rollback_index` reactivates the previous
  live generation and supersedes the failed one; old generations are retained
  only as bounded history (manifests record `previous_index_version`).
  Document deletion / authz revocation override retention — cascades apply.

## Celery tasks (`pwanimate/tasks/intelligence.py`)

- `reindex_document_version(version_id, force=False)` — full lifecycle for one
  version (bounded, resumable).
- `backfill_coverage_manifests(limit=200, dry_run=False)` — M1: create
  `index_version=0` manifests describing the **existing** live index (no
  re-embed).
- `drain_reindex_queue(batch_size=5)` — M3: bounded drain of queued re-index
  requests with backpressure.

## Management command

```bash
python manage.py rag_i01_reindex --version-id <id> [--force] [--dry-run]
```

Controlled, per-version re-indexing — never corpus-wide.
