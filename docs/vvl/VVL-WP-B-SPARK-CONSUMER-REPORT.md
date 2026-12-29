# VVL WP-B — Spark Ingestion Consumer (Skeleton)

**Status:** implemented, unit-tested, NOT deployed, NOT enabled.
**Date:** 2026-12-29
**Repos touched:** `Spark-main` (new package + migration + tests), this repo (report only).
**Scope honored:** consumer skeleton only — no chunker, no embeddings, no vector store, no frontend, `VVL_SPARK_ENABLED` remains `false`, nothing committed or pushed.

---

## 1. What was built

New workspace package **`@spark/vvl-ingest`** in `Spark-main/packages/vvl-ingest/` — the Spark-side consumer for VVL `vvl-events/1.0` content-lane events, implementing work-register items **SW-4** (consumer group, XREADGROUP/XACK, XPENDING/XCLAIM recovery, DLQ) and **SW-5** (ack client) at skeleton depth.

### Ingestion boundary (honest semantics)

A `document.version.ready` event is "ingested" in this generation when:

1. the canonical artifact is fetched from the WP-A endpoint,
2. `vvl-canonical/1.0` schema + three-way `canonical_document_hash` agreement pass (event payload ⇄ `X-VVL-Canonical-Hash` header ⇄ body),
3. the ingestion ledger row is durable.

The consumer then reports **`status: "partial"`** to `/api/v1/vvl/spark/ingestion/ack/` — fetch/validate succeeded, chunk/embed/index are still pending (SW-7+). `complete` is never claimed without real index diagnostics; chunk/embedding counters are honestly `0`.

### Files added (Spark-main)

| File | Purpose |
|---|---|
| `packages/vvl-ingest/package.json`, `tsconfig.json` | workspace package, NodeNext ESM, strict TS |
| `src/errors.ts` | failure taxonomy → consumer action (`retry`/`dlq`) |
| `src/envelope.ts` | `vvl-events/1.0` zod validation; ID contract regexes |
| `src/canonical.ts` | canonical artifact validation (schema, docver match, 3-way hash) |
| `src/client.ts` | `VvlApiClient` — authenticated fetch + ack POST, timeouts, status mapping |
| `src/idxver.ts` | deterministic skeleton `idxver:vvl-ingest.skeleton.<pk>.<hash16>` minting |
| `src/store.ts` | `VvlIngestionStore` iface + `PgVvlIngestionStore` + `MemoryVvlIngestionStore` |
| `src/ingest.ts` | `IngestionProcessor` — dedupe, fetch, validate, ack, resume |
| `src/redis.ts` | `StreamTransport` iface, `RedisStreamTransport` (node-redis), `MemoryStreamTransport` (tests) |
| `src/consumer.ts` | `VvlContentConsumer` — poll loop, XACK discipline, DLQ routing, max-attempts escalation |
| `src/index.ts` | barrel exports |
| `infra/migrations/0004_vvl_ingest.sql` | `vvl.ingestions` ledger table + `spark_app` grants |
| `tests/vvl-ingest.test.ts` | 13 tests, all 8 required scenarios |
| `package.json` (root) | `+ "@spark/vvl-ingest": "workspace:*"` devDep |
| `pnpm-lock.yaml` | updated by `pnpm install` (new deps `redis@5.12.5`, `zod@4.6.7`) |

### Files added (this repo)

- `docs/vvl/VVL-WP-B-SPARK-CONSUMER-REPORT.md` (this file)

## 2. Architecture

```
vvl:events:content ──XREADGROUP──▶ VvlContentConsumer
   group vvl-spark-content          │  parse vvl-events/1.0 envelope
                                    ▼
                          IngestionProcessor
                            │ dedupe via vvl.ingestions (PG)
                            │ GET /api/v1/vvl/spark/documents/<docver>/canonical/
                            │   auth: Token + X-Spark-App: spark + X-VVL-Indexer: service
                            │   validate: schema + 3-way canonical_document_hash
                            │ mint idxver:vvl-ingest.skeleton.* (deterministic)
                            │ POST /api/v1/vvl/spark/ingestion/ack/  status=partial
                            ▼
              XACK only after durable boundary (ledger + accepted ack)
              failures → pending (retry) or vvl:events:dlq (poison/permanent)
```

**XACK discipline:** an entry is acknowledged only after (a) VVL ack accepted, (b) terminal DLQ hand-off recorded, or (c) benign skip/duplicate. Transient failures leave the entry pending; `claimIdle` (XPENDING+XCLAIM, 30 s idle) recovers crashed-consumer deliveries.

**Resume semantics:** if the ledger shows `ingested` for the same `(docver, hash)`, redelivery skips the fetch entirely and retries only the ack boundary — verified by test (GET count stays 1 across an ack failure + redelivery).

**Idempotency:** dedupe key is `(document_version_id, canonical_document_hash)`; ack idempotency is server-side on `(docver, idxver)`; the deterministic skeleton idxver makes retries collapse to the same ack identity.

## 3. Failure handling

| Failure | Classification | Consumer action |
|---|---|---|
| Malformed envelope / missing `event` field / bad JSON | `MalformedEventError` → `dlq` | XADD `vvl:events:dlq` + XACK; no fetch attempted |
| Unsupported `schema_version`, non-`docver:vvl.N` IDs | same | same |
| Unknown event type (e.g. `document.version.deleted`) | `skipped` | XACK, no fetch (later WPs own other lanes/types) |
| `ready` payload missing `canonical_document_hash` | `MalformedEventError` | DLQ |
| VVL API unreachable / timeout (fetch or ack) | `retry` | entry stays pending; redelivery resumes at last durable boundary |
| HTTP 401/403 on canonical fetch | `dlq` | credential/config fault — never retried silently |
| HTTP 404 on canonical fetch | `ack_failed`→ DLQ path | version unknown/not-ready — cannot ack what VVL can't resolve |
| HTTP 409 (version not ready) | `retry` | transient ordering — redelivery later |
| HTTP 500 `integrity_error` from WP-A | `dlq` | VVL-side hash recompute failed — poison |
| Canonical hash mismatch (event⇄header⇄body) | `dlq` | integrity violation — never ingested |
| Ack endpoint 5xx/429 | `retry` | resume at ack boundary only |
| Ack endpoint 4xx | `dlq` | contract violation |
| Ledger attempts ≥ `maxAttempts` (default 8) on retryable failure | escalation | DLQ `max_attempts_exceeded` + XACK |
| Unknown exception (store down, bug) | `retry` | entry stays pending — never ack on uncertainty |

**Integrity note:** Spark-side hash *recomputation* is not performed — Python `json.dumps` float formatting differs from JS `JSON.stringify`, so a byte-identical recompute isn't feasible cheaply. Integrity is enforced as three-way agreement (event ⇄ header ⇄ body) plus WP-A's server-side recompute-before-serve (fails closed with 500). Documented follow-up if byte-level verification is required.

## 4. Test results

`tests/vvl-ingest.test.ts` — **13/13 pass** (`vitest run`, Node 26):

- ✅ valid event → fetch → validate → ledger `acknowledged` → ack POST (`partial`, zero counters) → XACK
- ✅ malformed event → DLQ + XACK, zero fetch calls
- ✅ duplicate redelivery → `duplicate`, no refetch, single ack identity
- ✅ artifact endpoint unreachable → `retry`, entry stays pending, ledger `ingesting`
- ✅ transient failure → recovery on redelivery → `acknowledged`
- ✅ auth rejection (403) → DLQ
- ✅ hash mismatch → DLQ
- ✅ transient ack failure → resume at ack boundary, **no refetch** (GET=1, POST=2)
- ✅ unsupported event type → `skipped`, zero HTTP calls
- ✅ max-attempts escalation → DLQ `max_attempts_exceeded`
- ✅ envelope unit tests: valid parse, wrong `schema_version`, non-JSON, missing aggregate fields

Also verified: `tsc --noEmit` clean, `eslint` clean on all new files, `prettier` applied, package `dist/` builds.

**Pre-existing repo issue (not mine):** `scripts/boundaries.mjs` fails on `apps/api → @spark/providers` undeclared dep — exists on the untouched tree; unrelated to this package. `Spark-main/node_modules` is a symlink into `../Spark/` (pre-existing quirk; `pnpm --filter` task runner refuses it — built via `tsc` directly).

## 5. Required VVL deployment configuration (NOT yet applied)

To take the consumer live later, in order:

1. **Uvicorn restart** — WP-A route (`/api/v1/vvl/spark/documents/<docver>/canonical/`) is committed-code-only until `:8010` reloads. Use the established `hosted:backend` path (with the clean-tree caveat from the runtime-recovery work).
2. **Nginx API route** — `app-dev.pwaninet.app` nginx has no `/api/v1/vvl/` location (known gap B5); Spark must reach the API — either via the tunnel hostname or direct `127.0.0.1:8010`.
3. **Service identity** — a `ServiceAccount` DRF token for an allowlisted Spark identity + `VVL_SPARK_TOKEN`-style env on the Spark side; env names to be fixed at integration time.
4. **`VVL_SPARK_ENABLED=true`** — gates the WP-A endpoint AND outbox publish; **deliberately still `false`**. Enable only when the consumer is deployed and monitored.
5. **Spark runtime wiring** — instantiate `RedisStreamTransport` (`VVL_REDIS_URL`), `PgVvlIngestionStore` over the shared `@spark/db` pool, `VvlApiClient` (base URL + service token), `IngestionProcessor`, `VvlContentConsumer.run()`; apply migration `infra/migrations/0004_vvl_ingest.sql` via the existing `sparkMigrations()` ledger (auto-collected — no code change needed).
6. **Redis** — content stream already exists with `MAXLEN ~`; group `vvl-spark-content` is created idempotently by `ensureGroup()` (`$` = new entries only; pre-existing backlog stays pending for explicit catch-up decision).

## 6. Remaining blockers / next work packages

- **SW-7 chunker** — not implemented (explicitly out of scope); `partial` acks will accumulate until it lands.
- **SW-6 index versions** — skeleton idxver is deterministic but not a real index generation; staged-swap lifecycle comes with the chunk/vector store.
- **Control lane** (`vvl-spark-control` group) — reserved, not consumed.
- **Live E2E** — blocked on items §5.1–5.4; the consumer has only been exercised against fakes/memory transport.
- **`VvlApiClient` timeout/abort** uses `AbortController`; the `sendCommand` RESP2 parsing in `RedisStreamTransport` is unit-untested against a real Redis (no live Redis in this environment's test path).
- **`gone`/deletion events** — `document.version.deleted` is skipped; purge semantics belong to a later WP.

## 7. Evidence

- `git status` (Spark-main): `?? packages/vvl-ingest/`, `?? tests/vvl-ingest.test.ts`, `?? infra/migrations/0004_vvl_ingest.sql`, `M package.json`, `M pnpm-lock.yaml` — plus pre-existing unrelated modifications preserved untouched.
- Test run: `vitest run tests/vvl-ingest.test.ts` → 13 passed.
- Typecheck: `tsc -p packages/vvl-ingest/tsconfig.json --noEmit` → clean.
- Lint: `eslint packages/vvl-ingest tests/vvl-ingest.test.ts` → clean.
- Nothing committed, pushed, deployed, or enabled.
