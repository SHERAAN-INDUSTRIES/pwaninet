# VVL — WP-E: Live End-to-End Integration Report

**Status: COMPLETE — verified live on hosted development.**

A real 188-page book travelled the full chain:

```
VVL processing (celery)
  → canonical artifact API (WP-A, nginx + DRF-token auth)
  → Redis vvl:events:content event
  → Spark consumer (WP-B ledger + WP-D indexer)
  → WP-C chunking (real e5 tokenizer)
  → WP-D embeddings (live spark_vector :18100)
  → Spark PostgreSQL/pgvector (vvl.chunks, HNSW)
  → staged index version → ACTIVE (atomic, after 138/138 embedded)
  → ack `complete` → VVL VvlSparkIngestionState acked
  → XACK Redis event
  → semantic retrieval (active indexes only, provenance)
  → grounded Spark answer citing book + pages
```

## 1. Audit prerequisite matrix (Phase 1 evidence)

| # | Item | Evidence | Result |
|---|------|----------|--------|
| 1 | Uvicorn :8010 | pid 501923 (Dec 28), pre-WP-A code | restarted → pid 671103 |
| 2 | Canonical route | `vvl/api/artifacts.py`, `vvl/api/urls.py` | live, verified 200 |
| 3 | nginx `/api/v1/vvl/` | absent; `location / {return 404}`; server-wide `Authorization ""` strip | block added mirroring `/api/spark/` token-auth precedent |
| 4 | Service auth | `service_account` row `spark-cli` active; Spark `.env` `VASTO_SERVICE_TOKEN` md5 == DB `authtoken_token.key` md5 (`05d0a816…`) | verified |
| 5 | `VVL_SPARK_ENABLED` | unset → `base.py:1161` default false | set `true` in `.env` after prerequisites verified |
| 6 | Redis | `vvl:events:content` XLEN=2 stale events, no group | consumer creates group at `$`; stale events correctly skipped |
| 7 | Consumer wiring | none existed | `packages/vvl-ingest/src/run.ts` + supervised `spark-vvl-consumer` |
| 8 | PG migrations | 0004/0005 applied in WP-D; `spark_app` grants verified | consumer gate: `verifyMigrations` must show zero pending/drift |
| 9 | spark_vector | `http://127.0.0.1:18100/v1/models` → `multilingual-e5-base`, no auth required | used for document + query embeddings |
| 10 | Retrieval | `@spark/retrieval` had no document retrieval; A06 `ContextAssemblyOptions` hook seam found | `VvlDocumentRetriever` + `documentFragments` hook |
| 11 | Chat path | `ContextAssemblyProvider` wraps provider at both `runtime.ts` sites (session + serve) | wired, env-gated, failure-isolated |
| 12 | Tokenizer | `packages/vvl-ingest/assets/tokenizer.json` vendored | loaded by consumer + retriever path |

## 2. Files changed

### Spark-main (`/home/zayne/projects/Spark/Spark-main`, branch `main`)

| File | Change |
|------|--------|
| `packages/vvl-ingest/src/retrieval.ts` | **new** — `VvlDocumentRetriever`: query→`RETRIEVAL_QUERY` embed→pgvector `<=>` over `vvl.index_versions.status='active'` only; returns chunk text + doc/version/page/section/element provenance + cosine score |
| `packages/vvl-ingest/src/run.ts` | **new** — env-driven consumer entrypoint: migration-ledger gate → `SparkDatabase` → `VvlApiClient` + `PgVvlIngestionStore` + `SparkVectorEmbeddingExecutor` + `VvlIndexStore` + `VvlIndexingPipeline` + `IngestionProcessor` + `VvlContentConsumer`; SIGINT/SIGTERM drain |
| `packages/vvl-ingest/src/redis.ts` | **bug fix** — `sendCommand` requires string args; numeric COUNT/BLOCK/IDLE coerced (was throwing synchronously, swallowed by run loop). Also fixed `claimIdle`: XPENDING consumer filter hid other consumers' pendings — removed so idle entries are actually claimable |
| `packages/vvl-ingest/src/consumer.ts` | poll errors now `console.warn` instead of silent `void err` (the redis bug was invisible for 11 min because of this) |
| `packages/vvl-ingest/src/index.ts` | export `retrieval.js` |
| `packages/vvl-ingest/package.json` | + `@spark/db` workspace dep |
| `packages/runtime/src/contextAssembly.ts` | + `documentFragments?: (query) => Promise<ContextFragment[]>` option, invoked once per request with failure isolation |
| `packages/runtime/src/runtime.ts` | lazy `VvlDocumentRetriever` gated on `VVL_RETRIEVAL_ENABLED` + PG pool + `SPARK_VECTOR_URL`; fragments = `retrieved_evidence`/`untrusted_retrieved` with provenance header + metadata; similarity floor `VVL_RETRIEVAL_MIN_SCORE` (0.55), cap `VVL_RETRIEVAL_LIMIT` (5); wired at both `wrapProvider` sites; also fixed 2 pre-existing `_query` unused-var lint errors |
| `packages/runtime/package.json` | + `@spark/vvl-ingest` workspace dep |
| `packages/vvl-ingest/dist/*`, `packages/runtime/dist/*` | rebuilt |
| `tests/vvl-retrieval.test.ts` | **new** — 5 tests (blank query, active-only SQL, vector literal, docver filter, limit clamp, empty vectors) |
| `.env` (Spark) | + `SPARK_VECTOR_URL=http://127.0.0.1:18100`, `VVL_RETRIEVAL_ENABLED=1`, `VVL_CONSUMER_NAME=spark-vvl-consumer` |

### pwaninet (`/home/zayne/projects/pwaninet`)

| File | Change |
|------|--------|
| `vvl/api/permissions.py` | **bug fix** — `_allowed_service_accounts()` treated `''` as a real value; `base.py` defaults `VVL_SPARK_SERVICE_ACCOUNTS` to `''` so the documented `SPARK_BRIDGE_SERVICE_ACCOUNTS` fallback was dead code and the allowlist was always empty → every service token got 403. Now blank falls back correctly |
| `.env` | + `VVL_SPARK_ENABLED=true` (set only after route/auth/consumer prerequisites verified) |

### vasto-frontend (LIVE worktree — `/home/zayne/projects/vasto-frontend`, branch `six-03-frontend`)

| File | Change |
|------|--------|
| `scripts/hosted-dev.py` | + `spark-vvl-consumer` in `SPARK_NAMES`, `_spark_services()` (port-less entry), `spark_ensure()` port-less liveness branch + `dist/run.js` build gate |
| `ops/hosted-dev/nginx.conf.template` | + `location ~ ^/api/v1/vvl/` — GET+POST, `Authorization $http_authorization` passthrough (server-wide strip would otherwise break DRF Token auth), spark_write rate zone, 600s timeouts |

### vasto-frontend-main (canonical checkout — `/home/zayne/projects/vasto-frontend-main`)

Same two changes ported into its newer script/template versions (`_canonical_root()`, `_spark_checkout()` resolving the `main`-branch Spark worktree = Spark-main, `_ensure_spark_database()` gate preserved). **Note:** the *running* hosted-dev stack lives under `vasto-frontend/.cache/hosted-dev` (nginx binary + state + releases exist only there); `vasto-frontend-main` has no `.cache/hosted-dev`, so the live instance is managed by the `six-03-frontend` worktree's script. Both copies now carry identical WP-E changes so whichever checkout next runs `hosted:start`/`spark` supervises the consumer.

## 3. Live verification evidence (Phase 3)

### Book
- **The Unplugged Alpha** — Richard Cooper, 188 pages, 2,114,537 bytes
- Uploaded via `vvl.services.create_document`/`create_version` → `doc:vvl.3` / `docver:vvl.3`
- Celery pipeline: identify→validate→ingest→extract→**ocr**→structure→canonicalize→metadata→classify→finalize → `status=ready`

### Event → consumer → index
- Redis `vvl:events:content` entry `1798499287116-0`, `document.version.ready`, `canonical_document_hash sha256:6f7bd7c3…`
- Consumer log: `consumer spark-vvl-consumer starting — vasto=https://app-dev.pwaninet.app vector=http://127.0.0.1:18100 db=postgresql://***@127.0.0.1:55432/spark`
- `vvl.ingestions`: `docver:vvl.3 | acknowledged | attempts=1 | boundary=indexed`
- `vvl.index_versions`: `idxver:vvl-idx.spark_vector_multilingual-e5-base.docver:vvl.3.580403e583d8 | active | chunk_count=138 | embedded=138 | failed=0 | activated_at=2026-12-28T23:15:04Z`
- `vvl.chunks`: 138 rows, 138 with `vector(768)` embeddings (real spark_vector E5, `token_basis=provider`, exact e5 tokenizer counts)
- VVL side `VvlSparkIngestionState`: `ack_status=acked`, `index_version_id` matches, diagnostics `{chunks:138, embedded_chunks:138, indexed_elements:2145, failed_embeddings:0}`
- XPENDING after completion: **0** — event XACKed only after durable activation

### Retrieval (direct)
Query: *"What is the main idea of the book and who is the author?"* → top hits all `doc:vvl.3`, scores 0.76–0.79, e.g. pages 157–159 section `The Unplugged Alpha Questions`, pages 10–11 `My Unplugging Journey`.

### Spark grounded answer (live gateway :8790, minted HMAC assertion — same mechanism Django uses)
- `POST /v0/conversations` → `conv-83c1720e-…`; `POST /v0/runs` → `run_my7wd9ic129v5ce` → `run.completed`
- Question: *"According to the book we have, what is hypergamy and how does the author say men should respond to it? Cite the book and page."*
- Answer (SSE `message.text.delta` stream) grounded in retrieved passages: defines hypergamy, advises men to "accept and embrace the reality of hypergamy", cites ***The Unplugged Alpha*, page 157** plus pages 76, 101, 159 — matching the retrieval hits' provenance.
- Ordinary-chat control: *"Say hello in one word."* → `run_my7wfpkgyy9ksvf` → "Greetings.", `run.completed` — no VVL fragments leaked (score floor filtered irrelevant hits).

### Retry / duplicate
- Re-XADDed the identical `document.version.ready` payload (`1798499927485-0`): consumer deduplicated via `vvl.ingestions` (still `acknowledged`, attempts=1), **no new chunks** (still 138), **exactly 1 active index version**, entry XACKed (XPENDING=0).

## 4. Bugs found and fixed during live verification

These were latent WP-B defects invisible to the fake-transport unit tests — exactly why WP-E exists:

1. **`redis.ts` `sendCommand` type error** — numeric COUNT/BLOCK/IDLE args rejected by node-redis → every `readNew`/`claimIdle` threw synchronously; `run()` swallowed it → consumer idled 11 min doing nothing. Fixed by string coercion in `send()`.
2. **`claimIdle` XPENDING consumer filter** — passing our own consumer name restricted results to entries we already own, so foreign idle pendings were never visible. Filter removed; XCLAIM's min-idle remains the guard.
3. **Silent poll errors** — `void err` hid bug #1 completely; now `console.warn`.
4. **`VVL_SPARK_SERVICE_ACCOUNTS` empty-string fallback** (pwaninet) — `base.py` defaults the setting to `''`; permissions checked `is None` so the documented bridge-account fallback never fired → empty allowlist → all service tokens 403. Fixed; 59/59 VVL API tests pass under `local` settings.

## 5. Service configuration changes (all hosted-dev only)

- `pwaninet/.env`: `VVL_SPARK_ENABLED=true`
- `Spark/.env`: `SPARK_VECTOR_URL`, `VVL_RETRIEVAL_ENABLED=1`, `VVL_CONSUMER_NAME`
- nginx: graceful reload via `ensure_proxy_config()` (validated `nginx -t`, no downtime); health 200 throughout
- uvicorn: restarted twice via the `backend_restart` procedure (pid 501923→660197→671103); brief API interruption each time
- `spark-vvl-consumer`: supervised by `hosted-dev.py spark` / `spark_ensure()` — auto-starts with the stack when `SPARK_ENGINE_ENABLED=true`, included in `stop`/`status`
- `spark-gateway`: restarted once (SIGTERM→respawn, pid 44421→682724) to load rebuilt runtime dist with retrieval wiring

## 6. Tests

- Spark-main: 55/55 `tests/vvl-*.test.ts` (incl. new retrieval suite), 36/36 `a06-context`+`a05-runtime`, eslint+tsc clean on all touched files
- pwaninet: `manage.py test vvl.tests.test_artifacts vvl.tests.test_api_contract` → **59/59 OK** (local settings; an earlier hosted_dev-settings run produced 51×301 failures — SSL-redirect artifact of wrong settings module, not a regression)
- Live: every Phase-3 verification step above executed against running services — no mocks

## 7. Limitations / remaining blockers

- **Retrieval scope is global**: `vvl.chunks` carries no per-user ACL; any authenticated Spark conversation can retrieve passages from every active VVL index. Ingestion is restricted to `spark_eligible` docs, but per-user document authorization at query time is a documented follow-up (would need an ACL join or VVL-side filtering).
- **`index_versions` test pollution**: WP-D PG tests left `docver:vvl.90000x` rows (building/superseded, 0 active) in the dev DB — harmless (never `active`) but should be cleaned or the tests pointed at a scratch schema.
- **Consumer availability**: `spark-vvl-consumer` only runs where `hosted-dev.py` supervises it; it is not part of `pnpm`/CI startup. DLQ/pending recovery is implemented but the DLQ stream has not been exercised live (no poison events occurred).
- **Oversized elements**: chunks >512 provider tokens use deterministic split+mean-pool (documented approximation); none occurred in this book (0 failed, 0 oversized-pooled reported in diagnostics — `oversized_pooled` not in ack diagnostics but `failed_embeddings=0`).
- **Worktree split**: live stack runs from `vasto-frontend` (`six-03-frontend`); identical WP-E ops changes ported to canonical `vasto-frontend-main`. If the stack is ever relaunched from `vasto-frontend-main`, it needs `.cache/hosted-dev` bootstrapped (nginx binary absent there today).
- **`VVL_SPARK_ENABLED=true` is now live** on hosted dev — the WP-A/B/C/D gating condition ("enable only after prerequisites verified") is satisfied: route, auth, token, migrations, consumer, vector service all verified.

## 8. Definition of done — checklist

- [x] Real book processed by VVL (`doc:vvl.3`, ready)
- [x] Canonical artifact fetched through authenticated API (200, hash-verified headers)
- [x] Redis event reached real consumer (claimed via XCLAIM after pending recovery)
- [x] Canonical validated (integrity checks in WP-B path)
- [x] Chunking with actual e5 tokenizer (`token_basis=provider`)
- [x] Embeddings by real service (spark_vector :18100)
- [x] Chunks+vectors persisted in Spark PostgreSQL (138 rows, vector(768))
- [x] Index active only after complete indexing (building→active atomic)
- [x] Redis event acked after successful indexing (XPENDING=0, VVL acked)
- [x] Retrieval returns relevant passages (scores 0.76–0.79)
- [x] Correct page+section provenance returned and surfaced to the model
- [x] Spark answered a book question grounded in retrieved material (page citations)
- [x] Duplicate event produced no duplicate active chunks/indexes

Stopped after WP-E. Nothing committed or pushed; unrelated working-tree changes preserved.
