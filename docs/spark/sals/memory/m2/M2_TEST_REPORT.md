# Spark SALS Memory M2 — Test Report

## Commands run

### Existing SQLite regression suite

```bash
SPARK_MEMORY_SYNC_SCHEMA=1 DJANGO_SETTINGS_MODULE=tests.spark_memory.settings \
  .venv/bin/python manage.py test tests.spark_memory --noinput
```

Result: **128 tests, OK, 11 skipped**.

Skipped categories:
- 6 pre-existing skips in spark_memory suite.
- 3 Postgres-only concurrency/race tests in `test_embeddings.py` (`EmbeddingConcurrencyTests`) — SQLite cannot provide row-lock concurrency guarantees.
- 2 Postgres-only pgvector tests in `test_postgres_memory.py` — HNSW/ANN/EXPLAIN checks require PostgreSQL + pgvector.

### New M2-focused SQLite tests

Covered by the same full suite run above. New tests include:

- `tests/spark_memory/test_embeddings.py`
  - embedding write includes model/dimensions/source version
  - idempotent up-to-date skip
  - stale task cannot overwrite newer revision
  - revoked consent blocks embedding
  - revoked/deleted facts ineligible
  - provider failure leaves fact approved and lexically retrievable
  - unsupported dimensions never mixed
  - edit/revoke/supersede clear embedding fields
  - approval queues embedding after commit only
  - automatic extraction queues embedding after commit
  - backfill batched/idempotent/resumable/dry-run/limit
  - backfill skips disabled users/unapproved facts
  - backfill reruns when model/source version changes
  - backfill provider failure resumes before failed batch
  - task retries transient provider failure
- `tests/spark_memory/test_retrieval.py`
  - lexical exact/synonym recall
  - semantic paraphrase recall
  - hybrid dedup and match type
  - unrelated query returns no filler
  - semantic threshold excludes weak matches
  - missing embeddings fall back to lexical
  - provider failure falls back to lexical / semantic empty
  - strict user isolation
  - revoked/deleted/superseded never returned
  - disabled consent returns nothing
  - explicit recall and preference queries structured
  - exact identifier recall
  - wrong model/stale source version not mixed
  - limit/token budget bounded
  - user without memory gets empty result
  - small owner corpus uses exact search path

### Migration/schema check

```bash
DJANGO_SETTINGS_MODULE=tests.spark_memory.settings \
  .venv/bin/python manage.py makemigrations --check --dry-run --noinput
```

Result: **No changes detected**.

### Disposable PostgreSQL/pgvector verification

```bash
.venv/bin/python -m tests.sals_wp0.run tests.spark_memory
```

Result: **128 tests, OK** (no skips in the Postgres run; the two pgvector-specific tests executed/passed where applicable). Final WP0 output included:

- `PASS independent connections, conflicting row lock, commit visibility, rollback`
- `Migration conflicts: {}`
- `Ran 128 tests in 27.282s` / `OK`

Notes:
- WP0 isolation guards printed expected "WP0 blocked task dispatch" tracebacks when code attempted real task dispatch; tests still passed because queueing is guarded/fails safely.
- This run used a fresh disposable `pgvector/pgvector:pg15` container and did not touch configured dev/prod DB.

### Real embedding service smoke

```bash
curl -s http://127.0.0.1:18100/v1/embeddings \
  -H 'Content-Type: application/json' \
  -d '{"model":"multilingual-e5-base","input":["hello"],"task_type":"RETRIEVAL_QUERY"}'
```

Result: returned 768-dim embedding vector from `multilingual-e5-base`.

## Deterministic benchmark

Commands:

```bash
SPARK_MEMORY_SYNC_SCHEMA=1 DJANGO_SETTINGS_MODULE=tests.spark_memory.settings \
  .venv/bin/python -m tests.spark_memory.benchmark_m2 --provider concept --output /tmp/opencode/m2_bench_concept.json

SPARK_MEMORY_SYNC_SCHEMA=1 DJANGO_SETTINGS_MODULE=tests.spark_memory.settings \
  PWANIMATE_SELFHOSTED_EMBEDDINGS_URL=http://127.0.0.1:18100/v1/embeddings \
  PWANIMATE_SELFHOSTED_EMBEDDINGS_MODEL=multilingual-e5-base \
  .venv/bin/python -m tests.spark_memory.benchmark_m2 --provider selfhosted --output /tmp/opencode/m2_bench_selfhosted.json
```

See `M2_RETRIEVAL_BENCHMARK.md` for metrics and case details.

## Pass/fail summary

| Area | Result |
|---|---|
| SQLite spark_memory suite | PASS (128 OK, 11 skipped) |
| makemigrations check | PASS |
| WP0 disposable PostgreSQL/pgvector suite | PASS (128 OK) |
| Concept/plumbing benchmark | PASS (plumbing-only; not semantic quality evidence) |
| Real self-hosted semantic benchmark | PASS on targets (Recall@5 1.0, FP 0.0, zero unauthorized/revoked/deleted retrievals) |
| Migration applied to dev/prod DB | NOT RUN (owner approval required) |
| Live UI/browser smoke | NOT RUN |
| Paid/external embedding providers | NOT RUN (local self-hosted used for real benchmark) |

## Unverified / risks

- Real semantic quality is verified only on the local self-hosted `multilingual-e5-base` endpoint and the deterministic benchmark dataset; broader production query distribution may need threshold tuning.
- WP0 proves migrations/index lifecycle in a disposable pgvector DB; it does not apply migrations to the configured dev/prod DB.
- HNSW `EXPLAIN` plan shape can vary by data size/planner settings; test asserts explainability/bounded query, and index existence is checked separately.
- SQLite concurrency tests are skipped; Postgres concurrency coverage exists for embedding races and WP0 integrity checks.
