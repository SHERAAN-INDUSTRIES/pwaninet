# VVL WP-D — Embeddings, Tokenization & Vector Persistence

**Status:** COMPLETE (implementation + verification)
**Date:** 2026-12-29
**Repo:** `/home/zayne/projects/Spark/Spark-main` (branch `main`, uncommitted)
**Scope:** WP-C chunker → real embedding path → durable pgvector storage → staged index lifecycle → ingestion integration. No VVL changes, no `VVL_SPARK_ENABLED`, no deploy/commit/push.

---

## 1. Phase-1 infrastructure audit — evidence

| Question | Finding | Evidence |
|---|---|---|
| Embedding provider | `spark_vector` service, live at `127.0.0.1:18100` (`spark_vector_e2e` container) | `docker ps`, live `/v1/embeddings` calls during this WP |
| Model | `multilingual-e5-base`, ONNX int8 | service `/v1/models`; pwaninet `spark_vector` assets |
| Dimensions | **768** | live response `len(embedding)=768`; pgvector `vector(768)` precedent in `packages/memory/migrations/0001` |
| Max input | **512 tokens incl. `<s>`/`</s>` specials AND the service-applied `passage: ` document prefix** | service `max_length=512`; `usage.prompt_tokens` verified live |
| Deployed-build behavior | **Silently truncates** oversized inputs (STRICT_INPUT guard predates this container build) | RAG-I01 audit notes; therefore client MUST guarantee fit — estimates unacceptable |
| Request budget | ≤64 inputs, ≤4096 est tokens/request | service constants |
| Tokenizer assets | `tokenizer.json` (Unigram, 250002 vocab) + `tokenizer_config.json` in pwaninet `spark_vector/assets/` | copied verbatim into `packages/vvl-ingest/assets/` |
| PG/pgvector | PG 18.7, pgvector 0.8.7, `spark-engine-db-1` @127.0.0.1:55432; HNSW cosine precedent exists | `packages/memory` migration, `docker exec … \dx` |
| Migration convention | `infra/migrations/*.sql` auto-collected by `sparkMigrations()` (`@spark/runtime`), applied via `SparkDatabase.migrate()`; **admin role applies, `spark_app` is DML-only** | `packages/runtime/src/db.ts`, `packages/db/src/index.ts`, migration headers |
| Prior WP state | `vvl.ingestions` ledger (0004) existed but **was never applied** to the dev DB | `spark_migrations` table inspection — applied by this WP's test setup |

**Architecture decision:** reuse `spark_vector` + e5-base + pgvector(768) + staged `index_version_id` lifecycle. No new paid services, no new infra. `@spark/retrieval`'s `EmbeddingExecutor`/`RetrievalInfraError`/`retryGuidance` contracts reused rather than reinvented.

## 2. Tokenization — exact, not estimated

- `packages/vvl-ingest/src/embed/e5-tokenizer.ts` — `E5DocumentTokenizer` loads the service's own `tokenizer.json` via `@huggingface/tokenizers@0.3.0` (pure-JS port of HF tokenizers; published 2026-12-22, exact pin).
- `countDocumentTokens(text)` = `encode("passage: " + text).ids.length` — reproduces specials + document-lane prefix, i.e. **exactly what the server will count**.
- Implemented the WP-C `TokenCounter` seam via `asTokenCounter()`; injected into `chunkCanonicalDocument`, so every chunk's `token_count` is now `token_basis: "provider"` and ≤508 by construction (4-token margin under 512).

**Parity evidence (live, this session):**

| Input | JS counter | Service `usage.prompt_tokens` |
|---|---|---|
| `The quick brown fox jumps over the lazy dog near the riverbank.` | 21 | 21 |
| `Second test sentence for token accounting.` | 13 | 13 |
| `passage: Hello world, this is a test.` (Phase-1) | 12 | 12 (Python binding parity) |

Earlier Phase-1 verification additionally confirmed identical counts on CJK/math/unicode samples vs the Python `tokenizers` binding.

## 3. Database schema — `infra/migrations/0005_vvl_index.sql`

- `vvl.index_versions` — one row per `(document_version_id, index_version_id)`; status machine `building → active | failed`, `superseded` on replacement; model/revision/dimensions recorded; diagnostics jsonb.
- Partial unique index `vvl_one_active_index` → **exactly one active index per document version**, DB-enforced.
- `vvl.chunks` — PK `(index_version_id, chunk_index)`, `UNIQUE (index_version_id, chunk_id)`; all WP-C contract fields persisted (text, token_count/basis, overlap_*, section_path_wire/ids, page_numbers/refs, element_refs, content_hash, provenance, quality_mix, split/oversized flags, embedding_eligible, warnings); `embedding vector(768)` + `embedding_model`/`embedding_version`; HNSW `vector_cosine_ops` index `WHERE embedding IS NOT NULL`.
- `page_furniture` chunks persist with `embedding NULL` (audit trail, never embedded).
- Grants for `spark_app` (DML only) per repo convention. **Applied to dev DB** via `SparkDatabase.migrate()` (which also applied the previously-pending `0004_vvl_ingest.sql`).

## 4. Index lifecycle

`VvlIndexStore` (`src/embed/index-store.ts`):

- `ensureIndexVersion` — idempotent insert; `failed → building` on retry; returns status so the pipeline can refuse `superseded` versions (stale canonical hash → DLQ, never reactivates).
- `upsertChunk` — ON CONFLICT updates metadata/text but **never clears an existing embedding**.
- `chunksMissingEmbeddings` — `embedding_eligible AND embedding IS NULL` → resume set.
- `setChunkEmbedding` — guarded `WHERE embedding IS NULL` → no double-writes.
- `activateIndexVersion` — **single transaction**: `FOR UPDATE` lock, refuses unless `status='building'`, recomputes `embedded >= eligible` inside the tx (partial index can never activate), supersedes prior active, writes final tallies (`chunk_count`, `embedded_chunk_count`, `indexed_element_count` via `jsonb_array_elements_text(element_refs)`, `failed_embedding_count`, `activated_at`). Already-active → no-op `false`.

`VvlIndexingPipeline` (`src/embed/pipeline.ts`):

- Deterministic `idxver:vvl-idx.<model>.<docver>.<sha256-12>` via `mintVvlIndexVersionId`.
- Chunk (WP-C, exact counter) → upsert all rows → embed **only missing** in slices of 8 (matches executor's HTTP batch) → oversized chunks (>512 exact tokens or `oversized` flag) take deterministic word-split ≤450-token windows → **mean-pool + L2-normalize** (full text always persisted; documented approximation, counted in `oversized_pooled`).
- Permanent provider rejection (`embedding-rejected` non-split) → `markIndexFailed`; transient (`backpressure`/`timeout`/`unavailable`) → stays `building` for resume.

`SparkVectorEmbeddingExecutor` (`src/embed/executor.ts`) — `EmbeddingExecutor` impl over `POST /v1/embeddings` (`task_type: RETRIEVAL_DOCUMENT`, ≤8 texts/request, 30s timeout, `deadline_ms` passthrough, Bearer optional). Response mapping reuses the repo taxonomy: 400-oversized/413→`split`, 401/403→rejected, 429/503→backpressure+`Retry-After`, 5xx→unavailable, count/dim violations→unavailable.

## 5. Ingestion integration (`src/ingest.ts`)

`IngestionProcessor` gains optional `indexer?: VvlIndexingPipeline`:

- **Without indexer:** byte-identical WP-B behavior (skeleton idxver, `partial` ack, zero counters).
- **With indexer:** fetch+validate (unchanged, artifact retained) → `ingested` ledger → `pipeline.index()` → ack `status:"complete"` with real `chunks`/`embedded_chunks`/`failed_embeddings`/`indexed_elements` and `idxver:vvl-idx.*`. `failed_embeddings>0` → honest `partial`.
- Resume: `ingested` rows re-fetch canonical (chunking needs it; GET is idempotent) and re-run the pipeline — chunk store carries progress, so **zero re-embedding** of persisted vectors.
- Failure mapping: `RetrievalInfraError` → `retryGuidance()`; retryable → `retry` outcome (entry stays pending); permanent → ledger `failed` + `dlq`. Ack/XACK discipline unchanged.

## 6. Test results — all executed, none claimed

**Unit — `tests/vvl-indexing.test.ts`: 20/20 pass**
Tokenizer exactness (12-token parity anchor, unicode determinism, provider basis); executor response mapping (200/count/dims/429/503/400-split/413/401); pipeline happy path, idempotent re-run, mid-embedding resume (verified partial persistence: slice 1 embedded, slice 2 failed → resume embedded only tail — `totalTexts == chunk_count`), transient→`building`, permanent→`failed`→recover, page_furniture exclusion, oversized mean-pool (full 2000+ char text persisted + 768-dim vector), multi-docver isolation; processor integration: `complete` ack with real diagnostics, duplicate redelivery (no refetch/re-embed), index-failure→retry→resume, permanent→dlq.

**Regression — `tests/vvl-ingest.test.ts` + `tests/vvl-chunker.test.ts`: 30/30 pass** (WP-B + WP-C unchanged; fixed one pre-existing TS2783 in chunker test).

**Real PostgreSQL/pgvector — `tests/vvl-indexing.pg.test.ts`: 8/8 pass**
```
SPARK_VVL_PGURL=postgresql://spark_admin:***@127.0.0.1:55432/spark \
  pnpm vitest run tests/vvl-indexing.pg.test.ts
```
Covers: schema/index/extension verification; `SET ROLE spark_app` DML grant check; full pipeline → durable rows (every chunk: text, provider token_basis, ≤512 tokens, element_refs, 768-dim vector, model stamp) → activation → idempotent re-run (zero new embeds, one active); **pgvector `<=>` cosine ordering verified** (orthogonal vectors rank correctly); incomplete→activation refused→complete→activates exactly once; mid-run failure resume (only tail re-embedded); hash-change supersede (one-active-per-docver enforced); **live spark_vector E2E** — real `SparkVectorEmbeddingExecutor` + real E5 tokenizer + real PG → `active` index with all vectors persisted.

**Live service evidence:** `POST /v1/embeddings` → `usage.prompt_tokens` matched JS counter exactly (21, 13); `dims: 768`.

**Static checks:** `tsc -p packages/vvl-ingest` clean; `tsc -p tests` clean for all touched files (pre-existing errors in unrelated `sp-*` tests remain); `eslint` clean on all touched paths; `prettier` applied.

## 7. Files changed

**New:**
- `packages/vvl-ingest/src/embed/e5-tokenizer.ts`, `executor.ts`, `index-store.ts`, `pipeline.ts`
- `packages/vvl-ingest/assets/tokenizer.json`, `tokenizer_config.json` (service-verbatim, ~17MB)
- `infra/migrations/0005_vvl_index.sql`
- `tests/vvl-indexing.test.ts`, `tests/vvl-indexing.pg.test.ts`

**Modified:**
- `packages/vvl-ingest/src/ingest.ts` (indexer integration), `src/index.ts` (exports), `package.json` (+`@huggingface/tokenizers@0.3.0`, +`@spark/retrieval`)
- `pnpm-lock.yaml` (new deps)
- `tests/vvl-chunker.test.ts` (TS2783 fix)

## 8. Limitations & remaining work

- **Oversized atomic chunks** (single equation/code >512 tokens) embed via mean-pooled split windows — approximation, flagged `oversized`, counted in `oversized_pooled`. Full multi-vector storage is future work.
- **Overlap prefix is embedded** (chunk `text` includes it) — intentional: stored text = embedded text.
- **Spark-side hash recompute** still deferred (three-way agreement + server-side recompute stands).
- **`assets/tokenizer.json` is 17MB** — vendored like pwaninet's copy; decide gitignore vs. commit at merge time.
- **No retrieval/query path yet** — chunks+vectors are stored and HNSW-indexed; query lane is WP-E+.
- **Go-live unchanged:** uvicorn restart (WP-A route), nginx `/api/v1/vvl/` route, service token, `VVL_SPARK_ENABLED=true`, consumer process wiring (`VvlContentConsumer` + `SparkVectorEmbeddingExecutor` + `SparkDatabase`) — all deliberately not done.
- `scripts/boundaries.mjs` still fails on the **pre-existing** `apps/api → @spark/providers` undeclared dep (unrelated).

**Stopped after WP-D per instructions. Nothing committed or pushed; all prior working-tree changes preserved.**
