# Spark SALS Memory M2 — Migration Impact

## Migrations

1. `pwanimate/migrations/0041_spark_memory_embedding_lifecycle.py`
   - Adds `embedding_dimensions`, `embedding_source_version`, `embedding_updated_at` to `SparkPersonalMemory`.
   - Standard Django schema migration; safe additive columns with defaults/null.

2. `pwanimate/migrations/0042_spark_memory_embedding_hnsw.py`
   - Creates partial HNSW index `spark_memory_embedding_hnsw` on `pwanimate_sparkpersonalmemory(embedding vector_cosine_ops)` where `status='approved' AND embedding IS NOT NULL`.
   - PostgreSQL + pgvector >= 0.5.0 only; no-op on SQLite or older pgvector.
   - `atomic = False` and uses `CREATE INDEX CONCURRENTLY IF NOT EXISTS`.

## Risk assessment

| Risk | Impact | Mitigation |
|---|---|---|
| Additive columns on personal memory table | Low | Defaults/null; no data rewrite required. |
| HNSW index build on large table | Medium on production-sized tables | `CONCURRENTLY`, partial index, pgvector version guard; run during low traffic. |
| pgvector < 0.5.0 | Low | Migration no-ops; semantic retrieval continues with exact scan/fallback behavior where possible. |
| Embedding backfill cost | Medium | Bounded batched command, resumable, idempotent, dry-run, explicit provider, no auto-run. |
| Wrong embedding dimensions/model mixing | High if unguarded | 768-dim enforcement, model/dimensions/source-version stamping, stale-write guard. |
| Consent/privacy regression | High if unguarded | Revalidation before embed/backfill send; revoked/deleted/ineligible no-op; owner isolation in retrieval. |

## Rollback / reversibility

- Code rollback: revert M2 code changes and leave additive columns unused; they are harmless.
- Schema rollback: `0042` drops index with `DROP INDEX CONCURRENTLY IF EXISTS` (non-atomic). `0041` can be reversed by dropping additive columns if no longer needed.
- Data rollback: no destructive data migration; embeddings can be cleared by setting embedding fields to null/default for affected rows.
- Do **not** roll back by re-enabling unsafe defaults or removing consent checks.

## Operational guidance

- Do not apply migrations to configured dev/prod DB without owner approval.
- Run `spark_memory_embeddings --dry-run` before backfill. Use bounded `--limit` and `--batch-size` in production.
- Keep `SPARK_MEMORY_VECTOR_RETRIEVAL=auto` unless explicitly opting into external provider query-time embedding calls.
- Monitor embedding task failures, backfill resume cursor, and retrieval latency/false-positive audits.

## Verification performed

- `makemigrations --check --dry-run --noinput`: pass.
- SQLite suite with sync schema: pass.
- WP0 disposable PostgreSQL/pgvector suite including migrations: pass.
- No migration applied to configured dev/prod DB by this agent.
