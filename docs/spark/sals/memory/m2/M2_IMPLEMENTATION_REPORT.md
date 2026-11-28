# Spark SALS Memory M2 — Implementation Report

## Scope

M2 implements semantic personal memory retrieval for Spark SALS (MF-04, MF-09) inside the existing Vasto/PwaniNet application. It covers the embedding lifecycle, pgvector indexing, hybrid retrieval, fallback behavior, privacy/consent preservation, deterministic benchmarking, and isolated verification.

Out of scope and not implemented: M3 episodic continuity, M4 academic attribution/consent lifecycle, M5 proposal UX, M6 durable runtime semantics, Vasto Workspaces/Zane features, orchestration redesign, or automatic enablement/import of historical conversations.

## Changes

### Model / schema

- `pwanimate/models.py` (`SparkPersonalMemory`):
  - Added `embedding_dimensions` (`PositiveSmallIntegerField`, default 0).
  - Added `embedding_source_version` (`PositiveIntegerField`, default 0) — revision that produced the stored vector.
  - Added `embedding_updated_at` (`DateTimeField`, null/blank).
- `pwanimate/migrations/0041_spark_memory_embedding_lifecycle.py`: adds the three fields.
- `pwanimate/migrations/0042_spark_memory_embedding_hnsw.py`: vendor-guarded PostgreSQL pgvector HNSW index `spark_memory_embedding_hnsw` on `embedding vector_cosine_ops`, partial `WHERE status='approved' AND embedding IS NOT NULL`; skips on non-Postgres or pgvector < 0.5.0; `atomic=False`, `CREATE INDEX CONCURRENTLY`.

### Embedding lifecycle

- `pwanimate/services/memory_embeddings.py`:
  - `queue_embedding(fact, source_version)` queues after commit only for approved, consenting, eligible facts; resolves provider; no queue when embeddings disabled/unconfigured.
  - `MemoryEmbeddingService.embed_fact(...)` revalidates fact existence/status/text, owner consent, source version, provider config, 768-dim support, and current-vector idempotency. Writes vector only with `SELECT FOR UPDATE` and conditional update on `status='approved', version=loaded_version`. Stores model, dimensions, source version, timestamp.
  - Stale/revoked/deleted/ineligible/consent-revoked tasks are no-ops; provider failures leave fact approved and lexically retrievable.
  - `backfill(...)` is batched, resumable (`next_start_after`), idempotent, dry-run capable, force-capable, limit/batch-size bounded, and revalidates consent before sending content. Never enables memory/imports history.
- `pwanimate/tasks/memory_embeddings.py`: Celery task `embed_personal_memory` on `docs_queue`, retries transient provider failures with backoff.
- `pwanimate/tasks/__init__.py`: exports `embed_personal_memory`.

### Memory mutation hooks

- `pwanimate/services/personal_memory.py`:
  - Approve queues embedding after commit.
  - Edit clears embedding fields and resets to proposed/needs review.
  - Revoke/reject/supersede clear embedding fields.
  - Superseded old facts clear embedding fields and version/update metadata.
- `pwanimate/services/persistent_memory.py` extraction:
  - Superseded automatic facts clear embedding fields.
  - Newly approved automatic facts queue embedding after commit.

### Retrieval

- `pwanimate/services/persistent_memory.py`:
  - `retrieve(..., mode='hybrid'|'lexical'|'semantic')` preserves existing signature with optional mode.
  - Hybrid is default. Lexical remains available. Semantic-only is supported for evaluation and strict semantic cases.
  - Owner/status/consent isolation always enforced; revoked/deleted/superseded/ineligible facts never returned.
  - Query handling: exact identifiers (course codes/IDs/emails/quoted phrases), bounded synonym/variant expansion, explicit memory recall, preference queries, recent-learning recall, missing-embedding lexical fallback, provider-failure fallback.
  - Semantic scoring uses cosine similarity over 768-dim vectors stamped with matching model/dimensions/source version. Unsupported dimensions are rejected, not mixed.
  - Small per-owner corpora use exact cosine scan (`SPARK_MEMORY_EXACT_MAX_FACTS`, default 500) to avoid ANN post-filter recall loss. Larger corpora use pgvector ANN with `hnsw.ef_search` and exact fallback while bounded by `SPARK_MEMORY_EXACT_HARD_MAX_FACTS`.
  - Hybrid pure-semantic candidates require `SPARK_MEMORY_VECTOR_SEMANTIC_ONLY_MIN_SIMILARITY` (default 0.82 after real-model calibration); lexical-supported hybrid candidates may use `SPARK_MEMORY_VECTOR_MIN_SIMILARITY` (default 0.76). Semantic-only mode uses the stricter threshold.
  - Provider/DB failures do not block chat; hybrid falls back to lexical, semantic returns empty.

### Settings / ops

- `pwaninet/settings/base.py`: added M2 settings for embedding enablement, vector retrieval mode (`auto` default; local/selfhosted only unless explicitly enabled), thresholds, exact/ANN limits, timeouts, and backfill batch size.
- `tests/spark_memory/settings.py`: M2 settings default off for existing tests; tests opt in explicitly.
- `pwanimate/management/commands/spark_memory_embeddings.py`: resumable/idempotent backfill command with dry-run/limit/batch-size/start-after/provider/force.

## Threshold calibration (transparent)

Initial real-model benchmark on `multilingual-e5-base` (self-hosted) showed semantic nearest-neighbor noise above the 0.76 hybrid threshold for no-match queries. The benchmark cases/labels were not changed to fit the model; hybrid scoring was adjusted so pure-semantic candidates must meet the stricter semantic-only threshold, while lexical-supported candidates can use the lower hybrid threshold. This removed false positives and preserved paraphrase recall. The calibration is documented in `M2_RETRIEVAL_BENCHMARK.md`.

## Files added/changed

Changed:
- `pwanimate/models.py`
- `pwanimate/services/personal_memory.py`
- `pwanimate/services/persistent_memory.py`
- `pwanimate/tasks/__init__.py`
- `pwaninet/settings/base.py`
- `tests/spark_memory/settings.py`
- `tests/spark_memory/test_migration.py` (compatibility updates for schema evolution)

Added:
- `pwanimate/migrations/0041_spark_memory_embedding_lifecycle.py`
- `pwanimate/migrations/0042_spark_memory_embedding_hnsw.py`
- `pwanimate/services/memory_embeddings.py`
- `pwanimate/tasks/memory_embeddings.py`
- `pwanimate/management/commands/spark_memory_embeddings.py`
- `tests/spark_memory/semantic_provider.py`
- `tests/spark_memory/test_embeddings.py`
- `tests/spark_memory/test_retrieval.py`
- `tests/spark_memory/test_postgres_memory.py`
- `tests/spark_memory/benchmark_m2.py`
- `docs/spark/sals/memory/m2/*` reports

## Non-goals / guardrails preserved

- No auto-enable of memory; no historical conversation import.
- No raw transcript/vector fallback search outside approved owner-scoped facts.
- No ineligible/revoked/deleted/superseded/other-user facts returned.
- No embedding write on stale revision; no silent model/dimension mixing.
- No M3/M4/M5/M6 implementation.
- No migrations/backfills applied to configured dev/prod DB by this agent.
