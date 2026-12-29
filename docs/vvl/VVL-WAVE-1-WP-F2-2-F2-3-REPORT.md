# VVL Wave 1 — WP-F2.2 Control-Lane Consumer + WP-F2.3 Ingestion Visibility Gate

**Status:** implemented, tested (unit + real PostgreSQL), and live-verified on hosted dev.
**Date:** 2026-12-29
**Repos:** `pwaninet` (Django/VVL), `Spark-main` (`packages/vvl-ingest`)
**Constraint compliance:** no commits, no pushes, no production changes, all prior uncommitted WP-F5/vvl-ingest work preserved, WP-F2.1 guarantees intact (verified below).

---

## 1. Audit findings (shared architecture)

### Event contracts (Django `vvl/events.py`, schema `vvl/schemas/vvl-events-1.0.schema.json`)

- Two lanes: `vvl:events:content` (ready/reprocessed/metadata_changed/failed) and `vvl:events:control` (access_changed/unpublished/deleted/restored). `emit()` writes `VvlOutboxEvent` rows inside the domain transaction; `outbox.drain_outbox` (Celery beat ~5s, `vvl_queue`) publishes to Redis Streams. Transactional-outbox ⇒ at-least-once delivery; consumers must be idempotent.
- Control payloads already carried what the consumer needs: `access_changed_payload` → `visibility`, `moderation_state`, `metadata_revision`, `canonical_document_hash`; `unpublished` → `reason` + hash; `deleted` → tombstone (IDs/hashes only).
- **Gap found:** `ready_payload` did NOT carry visibility/moderation — WP-F2.3 required adding `visibility`, `moderation_state`, `document_lifecycle` (schema updated, fields optional for backward compatibility).
- `document.restored` is declared in `EVENT_LANES` but no producer emits it yet; restore flows re-announce via `mark_ready` → `document.version.ready`.

### Spark consumer architecture (pre-change)

- `VvlContentConsumer` (`consumer.ts`): generic Redis-Streams consumer-group machine — `ensureGroup`, XREADGROUP loop, XPENDING/XCLAIM recovery, `maxAttempts` → DLQ (`vvl:events:dlq`). Only instantiated for the content lane; `redis.ts` already defined `VVL_CONTROL_STREAM`/`VVL_CONTROL_GROUP` as "reserved".
- `VvlIndexStore`/`vvl.index_versions`: status machine `building→active|superseded|failed`, partial unique index `vvl_one_active_index` (one active per docver), non-destructive supersede semantics already established.
- `VvlIndexingPipeline`: chunk→embed→`activateIndexVersion` atomically; ledger dedupe in `IngestionProcessor` skipped `acknowledged`+same-hash events unconditionally.

## 2. Architecture and data-flow changes

```
Django domain tx ──outbox──► Redis vvl:events:control ──► ControlLaneProcessor
                                                            │ PgDocverControlStore.apply()
                                                            │  (advisory-lock + occurred_at
                                                            │   watermark, one tx)
                                                            ▼
                                              vvl.docver_control (suppressed?)
                                              + supersede active index_versions
Content lane: ready ──► IngestionProcessor ──► payload eligibility gate (WP-F2.3)
                                │                    │
                                │            suppression.isSuppressed? ──skip / unsuppress-on-fresh-ready
                                ▼
                          VvlIndexingPipeline ──► suppression gate before activate
                                │
                                ▼ ack complete|partial|gone ──► Django VvlSparkIngestionState
```

**Django remains the only authorization authority.** Spark never re-derives per-user access; the WP-F2.1 allowlist (`documents.authorized_versions` → SQL `ANY($n)` pre-ranking) is untouched and remains the retrieval boundary. The control lane is *index hygiene* — it guarantees revoked/unpublished/deleted/quarantined content does not stay `active` unnecessarily; it can only ever over-suppress (fail closed), never grant access.

### WP-F2.2 — control lane

- **New migration `infra/migrations/0007_vvl_control.sql`:** `vvl.docver_control` (PK `document_version_id`, `last_event_id`, `last_occurred_at`, `suppressed`, `suppress_reason`, `updated_at`) + partial index + `spark_app` grants (same convention as 0004/0005).
- **`src/control.ts` (new):**
  - `indexingEligibleFromPayload()` — mirrors Django `access.indexing_eligible`'s index-worthyness rule (quarantined/removed never; public⇒approved).
  - `PgDocverControlStore` — `get`/`isSuppressed`/`apply`/`unsuppress`. `apply()` runs in one transaction: `pg_advisory_xact_lock(hashtextextended(docver))` → `SELECT … FOR UPDATE` watermark check → supersede `active` indexes (when suppressing) → upsert row. Returns `applied|stale`.
  - `ControlLaneProcessor` — `deleted`/`unpublished` → suppress; `access_changed` → recompute from payload (missing fields ⇒ `MalformedEventError` → DLQ, never guess); `document.restored` → acknowledged noop (content lane re-announces); unknown → `skipped`.
- **Ordering/idempotency:** watermark `(occurred_at, event_id)` per docver. Strictly-older or identical-redelivery ⇒ `stale`→`duplicate` (no state change). Equal timestamps with different event_ids both apply (ordering unknowable; both legitimate). Because the lane only suppresses-or-clears via watermark, a stale event can at worst leave content suppressed — never resurrect it. The advisory lock closes the concurrent-first-event race (verified by test).
- **`run.ts`:** second `VvlContentConsumer` on `vvl:events:control`/`vvl-spark-control`, consumer name `<name>-control`, same pending-recovery/DLQ machinery; shared `PgDocverControlStore` instance feeds both lanes.

### WP-F2.3 — ingestion visibility gate

- **Django `vvl/access.py`:** new `indexing_eligible(version)` — READY + `spark_eligible` + not deleted (doc or version) + moderation ∉ {quarantined, removed} + public⇒approved. `can_index`/`can_read` unchanged.
- **`vvl/events.py`:** `ready_payload` now emits `visibility`, `moderation_state`, `document_lifecycle`.
- **`vvl/reconcile.py`:** beat queryset mirrors the predicate via `exclude()`s so ineligible versions are never (re)announced.
- **`vvl/schemas/vvl-events-1.0.schema.json`:** three new optional payload properties (ready/reprocessed/metadata_changed branch).
- **Spark `ingest.ts`:** before any fetch — (a) payload gate: `indexingEligibleFromPayload` + dead-state checks (`document_lifecycle=deleted`, `document_status∈{deleted,unpublished,revoked}`, `eligibility=excluded`) ⇒ `skipped/ineligible_payload`, zero fetches; (b) suppression check ⇒ `skipped/control_suppressed`, or — when the payload proves eligibility — `unsuppress()` through the same watermark (fresh ready = Django re-authorisation, e.g. restore→`mark_ready`); stale ready ⇒ `control_suppressed_stale_ready`.
- **`embed/pipeline.ts`:** suppression re-check immediately before `activateIndexVersion` — mid-index suppression supersedes the staged version and reports ack `status:"gone"` (contract already defined).
- **Restore/re-index path (gap found during live verification):** the ledger dedupe returned `duplicate` for acknowledged+same-hash even when the index had been superseded — restored content could never re-index. Fixed: dedupe now requires `indexer.hasActiveIndex(docver)`; pipeline revives a `superseded` row **only** when `canonical_document_hash` matches AND docver is not currently suppressed (`reviveIndexVersion`, superseded→building, chunks/embeddings retained).

## 3. Files changed

**Spark-main** (`packages/vvl-ingest`, all inside the untracked WP-E package plus new files):
- `infra/migrations/0007_vvl_control.sql` — NEW
- `src/control.ts` — NEW (`DocverControlStore`, `PgDocverControlStore`, `ControlLaneProcessor`, `indexingEligibleFromPayload`)
- `src/run.ts` — control consumer wiring, shared suppression store, startup log
- `src/consumer.ts` — `StreamEventProcessor` minimal contract (content+control processors share the consumer machine)
- `src/ingest.ts` — payload eligibility gate, suppression skip/unsuppress, active-index-aware dedupe
- `src/embed/pipeline.ts` — `suppression` option + pre-activation gate + `"suppressed"` result, `hasActiveIndex`, same-hash revive branch
- `src/embed/index-store.ts` — `supersedeIndexVersion`, `getActiveIndexVersionId`, `reviveIndexVersion`
- `src/index.ts` — export `control.js`
- `tests/vvl-control.test.ts` — NEW (25 tests)
- `tests/vvl-control.pg.test.ts` — NEW (9 tests, real PG)

**pwaninet:**
- `vvl/access.py` — `indexing_eligible()`
- `vvl/events.py` — `ready_payload` gate fields
- `vvl/reconcile.py` — eligibility-mirroring queryset
- `vvl/schemas/vvl-events-1.0.schema.json` — payload properties
- `vvl/tests/test_indexing_eligible.py` — NEW (13 tests)
- `vvl/tests/test_reconcile.py` — setUp doc now `approved` (public⇒approved gate)

## 4. Test results (actual output)

**Spark — `vitest run` (8 files, `SPARK_VVL_PGURL` set for pg suites): 123/123 PASS**
- `vvl-control.test.ts` 25/25 — suppress/unsuppress/stale/duplicate/restored-noop/unknown-skip, payload gate matrix (public±approved, quarantined, removed, deleted lifecycle/status, eligibility=excluded, legacy payload), suppression skip + stale-ready + fail-closed-without-unsuppress, in-memory control consumer loop.
- `vvl-control.pg.test.ts` 9/9 — real PG: migration, active→superseded (rows retained), duplicate idempotency, out-of-order stale, eligible-unsuppress (no reactivation), watermark-respecting `unsuppress`, same-hash-only `reviveIndexVersion`, `getActiveIndexVersionId`, concurrent-apply serialization.
- Regression: `vvl-ingest` 33, `vvl-indexing` + `.pg`, `vvl-retrieval` 15, `vvl-retrieval-authz.pg` 10, `vvl-chunker` — all pass; **WP-F2.1 authz suite green**.

**Django — `manage.py test`:**
- `test_indexing_eligible` + `test_reconcile`: 19/19 OK
- `test_services` + `test_outbox` + `test_api` + `test_access`: 34/34 OK
- `test_retrievable_versions` (WP-F2.1): green in earlier run (43-test batch: only the 4 now-fixed failures)

**Typecheck:** `tsc -p packages/vvl-ingest/tsconfig.json --noEmit` clean; `tsc -p tsconfig.json` (build) clean. `tsc -p tests/tsconfig.json` shows only pre-existing WP-F5-era errors in unrelated files (`sp-admin-config`, `sp-plan-01-streaming`, `sp-polish-b`, `vvl-indexing.pg.test.ts` region_key) — none introduced by this wave.

## 5. Real PostgreSQL evidence

- Migration applied via `SparkDatabase.migrate()` (admin DSN): ledger shows `infra/migrations/0007_vvl_control.sql` applied, no drift.
- Concurrent-apply test caught and fixed a real race: two simultaneous first-events for one docver could both pass the watermark check (no row to `FOR UPDATE`) — fixed with `pg_advisory_xact_lock(hashtextextended(docver))`; test now asserts newest-event-wins.

## 6. Hosted-dev verification (live, not mocked)

Path exercised: Django services → outbox → Celery drain → Redis Streams → `spark-vvl-consumer` (new dist, pid tracked by hosted-dev) → Spark PG → retrieval allowlist.

Document `doc:vvl.6` / `docver:vvl.6` (private, owner `f21_verify_a`, real `.txt` through the actual pipeline):

1. **Ingest:** pipeline READY → `document.version.ready` → consumer fetched canonical (after nginx `/api/v1/vvl/` location was regenerated — see §8), chunked, embedded, acked `complete` → `vvl.index_versions` **active**, 1 chunk/1 embedded.
2 **WP-F2.3 negative:** an earlier ready for a version that went `failed` was rejected 403 by `can_index`; public-unapproved/quarantined payloads skip before fetch (unit+PG proven).
3. **Control lane:** set `moderation_state='quarantined'` + `emit_access_changed` → outbox → control consumer → `vvl.docver_control` row `suppressed=t, reason=quarantined, last_event_id=evt:vvl.F03F…` and the **active index → superseded** (row retained).
4. **Restore:** `moderation_state='approved'` + `access_changed` → `suppressed=f`; `mark_ready` re-announce → dedupe saw missing active index → pipeline revived the identical-hash superseded row → **active** again, same `index_version_id`.
5. **WP-F2.1 intact:** `iter_retrievable_versions` → user A: `[docver:vvl.3, docver:vvl.6]`, user B: `[docver:vvl.3]` — private doc visible only to owner; quarantined period produced zero retrieval surface.

Services: `spark-vvl-consumer` restarted via hosted-dev supervision on the rebuilt dist; both consumer groups (`vvl-spark-content`, `vvl-spark-control`) live in Redis (`XINFO GROUPS` verified). spark-api/gateway processes healthy; ordinary chat path untouched this wave (retrieval code unmodified — WP-F2.1 live evidence stands).

## 7. WP-F2.1 guarantee confirmation

- `VvlAccessPolicy`/`can_read`/`iter_retrievable_versions` — **not modified** this wave.
- Allowlist resolution per retrieval invocation, `AND c.document_version_id = ANY($n)` before ranking in all 3 SQL branches, fail-closed, pin-proof — **not modified**; authz PG suite re-passed (10/10).
- Control lane cannot weaken retrieval: it only supersedes/clears index state; even a fully-unsuppressed index still requires the allowlist for retrieval.

## 8. Issues found & fixed during verification

- **nginx drift:** generated `.cache/hosted-dev/nginx.conf` lacked the `/api/v1/vvl/` location (template has it; an external `hosted-dev.py deploy` rewrote the conf mid-session). Regenerated via `ensure_proxy_config()` + graceful reload — canonical fetches 404→200. Worth noting: any future deploy must render from current template; if the template change is ever lost, VVL ingestion breaks loudly (404), never silently.
- **Migration 0007 grants:** initial file missed `spark_app` grants → added, dev ledger row replaced and re-applied (file is new/uncommitted; checksum now consistent).
- **Pipeline Celery race on manual fixture injection** — test-only artifact, resolved by using the real `.txt` pipeline.

## 9. Remaining limitations & risks

- `document.restored` has no producer yet; restore relies on `mark_ready` re-announce (verified). When a restore flow lands it should emit `ready` (or `access_changed`) — both paths handled.
- Equal-`occurred_at` different-event ordering is applied-in-arrival-order (documented); Django emits distinct timestamps in practice.
- Suppression is per-docver; a document-level event affects only the versions named in the aggregate — matches the event contract.
- `unsuppress` on the content lane trusts the ready payload's eligibility fields; payloads lacking them (pre-gate legacy events still in streams) fail closed (skip).
- `vvl.docver_control` grows one row per ever-seen docver — trivial volume; no GC needed at current scale.
- Re-announce of an unchanged hash now re-checks `hasActiveIndex` — one extra indexed SQL per duplicate ready; negligible.
- Test residue: `doc:vvl.6` (private, owner `f21_verify_a`, approved) remains in hosted dev as lifecycle evidence; `f21_verify_a/b` users remain from WP-F2.1.

## 10. Git status

- Spark-main: `main`, all work uncommitted (WP-E `packages/vvl-ingest/` + migrations 0004–0007 + runtime/bridge WP-F5 changes preserved); new this wave: `0007_vvl_control.sql`, `src/control.ts`, `tests/vvl-control*.test.ts`, modifications listed in §3.
- pwaninet: `main`, uncommitted; new this wave: `vvl/access.py` (`indexing_eligible`), `vvl/events.py`, `vvl/reconcile.py`, schema JSON, `vvl/tests/test_indexing_eligible.py`, `test_reconcile.py` fix.
- **No commits, no pushes.**
