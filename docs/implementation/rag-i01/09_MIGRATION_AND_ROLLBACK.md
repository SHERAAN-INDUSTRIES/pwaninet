# 09 — Migration & Rollback

## Migrations introduced (all additive)

| Migration | App | Contents |
|---|---|---|
| `documents/migrations/0023_documentcoveragemanifest.py` | documents | `DocumentCoverageManifest` table + indexes/constraints |
| `pwanimate/migrations/0043_...` | pwanimate | `DocumentChunk.index_version`; `search_vector` GeneratedField + GIN; unique constraint re-scoped to `(document_version, index_version, chunk_index)`; new `chunk_type` choices |

No existing columns dropped, no data rewritten destructively, no defaults
that break old rows (`index_version` defaults 0 = legacy live index).

## Locking & storage measurement (isolated `pwaninet_ragi01`)

- `GENERATED ... STORED` requires a table rewrite on apply — cost is
  O(table size) and holds an ACCESS EXCLUSIVE lock for the rewrite duration.
  On the dev-sized `pwanimate_documentchunk` this was sub-second; **on large
  production tables schedule during low traffic or use `lock_timeout` +
  batched alternatives.** Measure `pg_relation_size` before applying.
- GIN index build is `CONCURRENTLY`-eligible only outside a transaction —
  Django's `AddIndex` runs in-transaction; for very large tables consider a
  manual `CREATE INDEX CONCURRENTLY` + `SeparateDatabaseAndState` operation.
  Noted as a runbook step, not changed here (dev scale is small).
- `DocumentCoverageManifest` is a new empty table — negligible.

## Rollback

```bash
python manage.py migrate pwanimate 0042      # drops search_vector, GIN,
                                             # index_version, restores old
                                             # unique constraint
python manage.py migrate documents 0022      # drops manifest table
```

Both verified reversible on the isolated DB. Chunk data itself is untouched by
rollback (only schema); legacy `index_version=0` rows remain valid throughout.

## Tested scenarios (`test_rag_i01.py`)

- Existing documents → new documents (both create paths exercised).
- Interrupted indexing → resume from manifest state (`_RESUMABLE_STATES`).
- Duplicate task delivery → idempotent `stage_index`/`get_or_create_manifest`.
- Concurrent indexing → `select_for_update` on `DocumentVersion`.
- Failed OCR → explicit manifest gap, chunk flagged ineligible.
- Failed embeddings → `embedding_status=failed`, blocks publish.
- Atomic activation → single-transaction flip; staged chunks invisible before.
- Rollback → `rollback_index` reactivates prior generation.
- Document deletion → cascades remove chunks/manifests.
- Legacy retrieval compatibility → `index_version=0` path unchanged.

## Caveats

- Additive ≠ automatically safe at scale — the stored-generated-column rewrite
  is the one operation needing a maintenance window on large installs.
- `documents.intelligence` rides on the `documents` app label; no new
  INSTALLED_APPS entry required (verified `app_label='documents'`).
