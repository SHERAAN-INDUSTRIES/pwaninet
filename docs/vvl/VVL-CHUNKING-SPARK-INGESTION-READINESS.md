# VVL — Chunking and Spark Ingestion Readiness Audit

**Mode:** READ-ONLY. No code changes, migrations, deployments, commits or
pushes were performed. All findings below are from source inspection and
live dev-runtime evidence gathered 2026-12-28.

**Verdict up front:** VVL Phase 2 produces a complete, well-formed
canonical artifact (`vvl-canonical/1.0`) that is *sufficient* input for
structure-aware chunking — but **nothing downstream exists**: no chunk
models in VVL, no Spark consumer, no artifact-retrieval API, no Spark-side
document/vector store. The legacy `documents`/`pwanimate` stack already
contains a production-grade chunk→embed→pgvector pipeline that proves the
pattern but is bound to a different domain (`documents.Document`) and
cannot be reused without schema work.

---

## 1. VVL extraction output — actual evidence

Processed artifacts live under the VVL storage root
(`VVL_STORAGE_BACKEND=local` → `.cache/hosted-dev/media/vvl-private/` in
dev; `private` Django storage in prod). Per version, `S2 ingest`→`S10`
persists `VvlDerivedArtifact` rows + files:

```
vvl/<doc_id>/<version_id>/original/0-<filename>
vvl/<doc_id>/<version_id>/artifact/extract-<n>.json   (per-source adapter output)
vvl/<doc_id>/<version_id>/artifact/ocr-page-<n>.json  (OCR lines/bboxes/confidence)
vvl/<doc_id>/<version_id>/artifact/ir.json            (intermediate representation)
vvl/<doc_id>/<version_id>/artifact/structure.json     (element stream + sections)
vvl/<doc_id>/<version_id>/artifact/canonical.json     (vvl-canonical/1.0)
vvl/<doc_id>/<version_id>/artifact/metadata.json      (VvlMetadataAssertion source)
```

Verified on live dev data (`vvl/2/2/artifact/canonical.json`, produced by
the recovered worker on 2026-12-28):

- **`document` block:** `document_id` (`doc:vvl.2`),
  `document_version_id` (`docver:vvl.2`), `canonical_document_hash`
  (`sha256:…`), `source_files_hash`, `processing_version`, timestamps.
- **`source_files[]`:** ordinal, filename, mime, size, checksum — stable
  source identifiers (`src:vvl.2.0`).
- **`pages[]`:** `page_id` (`pg:vvl.2.1`), number, dimensions, and
  `element_refs` — explicit page→element linkage.
- **`elements[]`:** typed elements with `element_id` (`el:vvl.2.000001`),
  `reading_order`, `page_ref`/`page_number`/`page_end`, `bbox_norm`,
  `section_path`/`section_id`, `content_hash`, `confidence`,
  `provenance` (extractor, method, quality), and type-specific payloads:
  `text`, `level`+`numbering` (headings), `items` (lists),
  `rows`+`header_row` (tables), `latex`+`text_fallback` (equations /
  `formula_inline`), `code_text`, `asset_ref`+`caption_for` (figures).
- **`sections[]`:** `section_id`, `title`, `level`,
  `section_path_wire` (`/`-joined, SARA wire format), `parent_section_id`,
  `page_range`, `element_range` — a real hierarchy, not a flat list.
- **`extraction_quality`:** per-page outcomes, confidence buckets,
  adapter/fallback provenance — chunking can weight or exclude
  `uncertain`/`ocr_low` elements deliberately.

**Element-type vocabulary** (`vvl-canonical-1.0.schema.json` `$defs.element`):
`heading, paragraph, list, table, equation, figure, caption, code, quote,
footnote, endnote, reference_entry, page_furniture, formula_inline`.
This covers every structure type the chunking contract needs.

**Evidence caveat:** the only two processed documents on the dev stack are
1-page smoke-test PDFs (1 and 2 elements, 0 sections). No multi-page,
headed, tabular or equation-bearing canonical document has been processed
yet, so *sizing recommendations below are derived from the proven legacy
chunker parameters, not from observed VVL corpus statistics* — see §4.

**Duplicate-content note:** the smoke PDF produced two `paragraph`
elements with identical `content_hash` — one `native_text` (verified) and
one `ocr` (ocr_high) of the same visual text. A chunker must dedupe or
prefer `native_text`/higher-quality provenance per page region, or chunks
will contain doubled text.

## 2. Existing database schemas

### VVL (`vvl` app, migrations 0001–0003 — all applied in dev)

| Model | Role for ingestion |
|---|---|
| `VvlDocument` / `VvlDocumentVersion` | Identity. Version carries `status` (`pending→processing→ready`), `canonical_document_hash`, `source_files_hash`. IDs used in events: `doc:vvl.<pk>`, `docver:vvl.<pk>`. |
| `VvlOriginalFile` | Original blob pointers (`storage_key`, checksum, mime, size). |
| `VvlDerivedArtifact` | `kind` + `storage_key` + `produced_by_stage` — the retrieval index a consumer needs (`canonical_json`, `extracted_text`, etc.). |
| `VvlCanonicalDocument` | Immutable `(version, schema_version)` row with `canonical_json` JSONField + hash. **`search_vector` TextField exists but is unpopulated** — reserved, no writer found. |
| `VvlProcessingRun` / `VvlProcessingStageRun` / `VvlProcessingCheckpoint` | Pipeline observability; `run_stage` tasks are idempotent/recoverable. |
| `VvlOutboxEvent` | Durable event rows → drained to Redis streams. |
| `VvlSparkIngestionState` | **Already the ack ledger**: `(version, index_version_id)` unique, `ack_status ∈ announced/acked/failed/partial/gone`, `indexed_diagnostics` JSON (contract fields `indexed_elements`, `chunks`, `embedded_chunks`, `failed_embeddings`, `indexed_at`), `announced_hash`, `attempt_count`, `last_error`. |
| `VvlAccessGrant`, `VvlAliasMapping`, `VvlModerationRecord`, `VvlMetadataAssertion` | Authorization/alias/moderation — relevant to *who may retrieve* chunks later, not to ingestion mechanics. |

**No chunk, embedding, or index models exist in `vvl`.** No pgvector
usage anywhere in `vvl/`.

### Legacy `documents`/`pwanimate` stack (the reusable precedent)

`pwanimate.DocumentChunk` (`pwanimate/models.py`) is a complete chunk
store: FK to `documents.Document` + `documents.DocumentVersion`,
`index_version` (staged-index generations, 0 = live), `chunk_index`,
`chunk_type` (heading/paragraph/table/list/equation/figure/code/…),
`page_number`/`page_end`/`slide_number`/`section_heading`, `content`,
`content_hash`, `metadata` JSON (bbox etc.), `is_active`,
`embedding = VectorField(768)`, `embedding_status`, `embedding_model`,
DB-generated `search_vector` tsvector + GIN, uniqueness on
`(document_version, index_version, chunk_index)`. **FK-bound to
`documents.*` — cannot hold `VvlDocumentVersion` rows.**

Pipeline that fills it (`pwanimate/tasks/ingestion.py` →
`services/index_lifecycle.py` → `ingestion/chunker_v2.py` →
`tasks/embeddings.py`):

- `ingest_document_version` — extract → `chunk_document_v2` → persist
  chunks (staged `index_version`), dispatch embeddings `on_commit`.
- `embed_document_version` — batches chunks → embedding provider →
  `embedding`/`embedding_status`/`embedding_model` stamps; failure →
  `failed` + gap records (never silent).
- `index_lifecycle` — staged build → validate coverage → atomic activate;
  `coverage.py`/`reconciliation.py` track expected vs persisted vs
  embedded counts (`DocumentCoverageManifest`).

Embedding providers (`pwanimate/ai/embeddings/`): `selfhosted.py`
(OpenAI-compatible client → `http://spark_vector:8100/v1/embeddings`,
`task_type=RETRIEVAL_DOCUMENT`, 768-dim, no retries client-side),
`gemini.py`, `voyage.py`, `jina.py`, `token_budget.py` (tokenizer-aware
budget from `spark_vector/assets/tokenizer.json`).

`spark_vector/` (FastAPI in the pwaninet repo): multilingual-e5-base,
768-dim, `POST /v1/embeddings` with `task_type` extension, document/query
lanes, slice-based scheduling, backlog caps, metrics. **Inference only —
stores nothing.**

### Spark (`Spark-main`)

- `packages/retrieval` (`@spark/retrieval`, RAG-I03): cache layers
  L1–L4, cache identity/invalidation, `embedding-client.ts`
  (typed errors: 413→split, 429/503→backpressure, deadline propagation),
  `embedding-scheduler.ts`, `evidence-ledger.ts`, `sara-http.ts` /
  `sara-orchestrator.ts` (capability-bridge transport to Vasto).
- `packages/db` (`@spark/db`): single DSN resolution, bounded `pg` Pool,
  `spark_migrations` ledger.
- `infra/migrations/0001_persistent_memory.sql`: **pgvector is already
  provisioned** — `CREATE EXTENSION vector`, `memory_records.embedding
  vector(768)` + HNSW `vector_cosine_ops`. The extension and the 768-dim
  convention match `spark_vector`/`DocumentChunk` exactly.
- **No document/chunk/vector-store tables, no Redis stream consumer, no
  VVL references anywhere in Spark-main.** `grep -ri vvl` → zero hits.

## 3. Spark audit summary — what exists vs. what's missing

| Capability | Status |
|---|---|
| Embedding inference endpoint | ✅ `spark_vector` :8100 (e5-base, 768-dim, task_type lanes) |
| Embedding client contract + scheduler | ✅ `@spark/retrieval` (document lane slicing, backpressure) |
| pgvector extension + 768-dim precedent | ✅ Spark DB (`memory_records`) |
| Document ingestion consumer (Redis streams `vvl:events:*`) | ❌ none — SW-4 planned only |
| Chunk store / vector index tables | ❌ none |
| Canonical-artifact retrieval client | ❌ no endpoint exists (§6) |
| Ack client → `POST /api/v1/vvl/spark/ingestion/ack` | ❌ endpoint ready, no caller |
| Orchestration/answer integration | ⚠️ retrieval package exists; no document-RAG wiring yet |

## 4. Chunking contract — recommended design

Chunking belongs **Spark-side** (the consumer), operating on the
canonical artifact — this matches Phase-2 architecture ("VVL emits no
chunks/embeddings") and the ack contract (`chunks`,
`embedded_chunks`, `indexed_elements` are Spark-reported diagnostics).

### Input

`canonical.json` (`vvl-canonical/1.0`) — use `elements[]` +
`sections[]` + `pages[]` as the authoritative stream. Do **not** chunk
from `extract-*.json`/`ir.json` (adapter-internal, duplicated OCR/native
content) or re-extract from the original.

### Rules (structure-aware, hierarchical)

1. **Section context prefix:** every chunk carries its
   `section_path_wire` (e.g. `/Chapter 2/§2.3`) + `section_id` chain —
   the parent-child hierarchy is preserved by embedding the path, not by
   nested chunk rows.
2. **Element grouping:** accumulate consecutive elements in
   `reading_order` until budget; never split `table`, `equation`,
   `formula_inline`, `figure`+`caption` pairs, or a `heading` from the
   block it introduces. Oversized single elements (huge table) split on
   `rows[]`/text boundaries with parent linkage, flagged
   `split_from_element_id`.
3. **Provenance dedupe:** prefer `native_text`/`verified` over `ocr`
   duplicates of the same `content_hash`+page region; keep the OCR copy
   only when no native element covers it. Record `extraction_quality`
   mix per chunk.
4. **Page references:** store `page_ref` list / `page_number`+`page_end`
   per chunk (span allowed, mirroring `DocumentChunk.page_number/page_end`).
5. **Equations:** embed `latex` when present with `text_fallback`
   appended — never LaTeX-only (e5 is not math-tuned; fallback keeps it
   retrievable).
6. **Stable IDs:** `chunk_id = "chk:vvl.<version_pk>.<chunk_index>"`
   (deterministic per canonical hash → reprocessing is idempotent);
   store `element_refs[]`, `section_path_wire`, `content_hash`,
   `canonical_document_hash`, `index_version_id`.
7. **Overlap:** trailing ~15% token overlap seeded from the last
   complete element boundary (same approach as `chunker_v2`'s
   `overlap_tokens`, marked intentional in metadata).
8. **Exclusions:** `page_furniture` headers/footers/page-numbers get
   `chunk_type='page_furniture'` and are excluded from embedding
   (still persisted for audit) — matches legacy `embedding_eligible`
   gap-flagging.

### Sizing — evidence-based, not arbitrary

The served model is `multilingual-e5-base` (`max_length=512`; the proven
legacy budget is **508 content tokens** after specials + `passage: `
prefix). `chunker_v2` production defaults: `target_min_tokens=350`,
`overlap_tokens=70`, hard cap = full embedding-input budget via
`token_budget.py` against the real tokenizer.

**Recommended initial VVL parameters (Spark-side, configurable):**

| Parameter | Value | Basis |
|---|---|---|
| Hard budget | ≤508 content tokens/chunk | e5-base 512 − specials − prefix (proven) |
| Target chunk size | ~300–450 tokens | `target_min_tokens=350` legacy default |
| Overlap | ~50–70 tokens at element boundaries | `overlap_tokens=70` legacy default |
| Min chunk | merge trailing fragments <~80 tokens into previous | avoids embedding noise |
| Table rows/chunk | cap ~25 rows or budget, whichever first | keeps tabular context intact |

**Validation gate before production sizing:** process 3–5 real
heterogeneous documents (lecture PDF with headings+tables, scanned doc,
PPTX export, DOCX with equations) through the pipeline, then tune against
measured `indexed_elements`/`chunks`/`failed_embeddings` ack diagnostics.
The current corpus (two 1-page PDFs) cannot support sizing claims.

## 5. Ingestion flow — proposed

```
VvlDocumentVersion → ready
  → VvlOutboxEvent(document.version.ready)          [exists]
  → drain_outbox → XADD vvl:events:content          [exists]
  → Spark consumer group `vvl-spark-content`        [SW-4: TO BUILD]
      XREADGROUP → envelope{document_version_id,
        canonical_document_hash, event_type…}       [vvl-events/1.0 schema exists]
  → fetch canonical artifact                        [API GAP — §6]
  → verify canonical_document_hash == announced     [drift check; ack 409 path exists]
  → chunk (contract §4) → embed (spark_vector
    RETRIEVAL_DOCUMENT, doc lane) → upsert vector
    index rows (pgvector, staged index_version_id)  [TO BUILD]
  → POST /api/v1/vvl/spark/ingestion/ack            [endpoint exists]
      {document_version_id, index_version_id,
       canonical_document_hash, status, chunks,
       embedded_chunks, indexed_elements,…}         [contract implemented]
  → VvlSparkIngestionState.ack_status → acked       [exists]
  → XACK only AFTER durable index write + ack 2xx   [contract §5.1]
```

**Idempotency:** event redelivery and ack retries are safe —
`(version, index_version_id)` is unique on both sides; chunk IDs derive
from `(version_pk, canonical_hash, chunk_index)`; ack is `get_or_create`
+ deterministic `ack_id`. Reprocessing = new `index_version_id`, staged
swap on success (mirrors `index_lifecycle` activate semantics).

**Failure handling:** consumer must XAUTOCLAIM/XPENDING-recover stalled
entries, route poison events to `vvl:events:dlq` after N attempts, and
send `status=failed` acks with `error{class,message,retryable}` — the
endpoint already records these into `last_error`/`indexed_diagnostics`.
`VVL_SPARK_ENABLED` gates only the Spark-facing auth surface; event
emission is unconditional (verified live: `XLEN=2` on dev stream).

**Reprocessing:** `document.version.ready` for a *new* version is a new
`docver:` id — natural re-index. Same-version re-announce (hash change)
is rejected by the ack hash check → forces a fresh `index_version_id`.

## 6. HTTP integration gap

Two distinct gaps — do not conflate:

**(a) VVL document ingestion has no HTTP surface.** `vvl.services.
create_version` is invoked only in-process (tests, shell). The legacy
`POST /documents/upload/` creates `documents.DocumentVersion` — a
*different domain* that never produces `VvlDocumentVersion` (verified
live: HTTP upload → doc 141/ver 136 → zero VVL rows). To expose VVL
ingestion over HTTP, add a VVL-scoped API, e.g.
`POST /api/v1/vvl/documents/` +
`POST /api/v1/vvl/documents/{id}/versions/` (multipart or
direct-to-storage flow mirroring `uploads/` engine), session-auth +
ownership checks via `VvlAccessGrant`. This is a **product-surface
decision** (who may create VVL docs) — flag for owner approval before
implementation.

**(b) Spark cannot read canonical artifacts.** `VvlDerivedArtifact`
bytes live in private storage (`local` fs / Django private storage) —
no URL, no endpoint. `documents.retrieve` is explicitly *not served* by
the VVL capability endpoint (Spark-owned per `capabilities.py`). The
consumer needs a service-credential artifact read path, e.g.
`GET /api/v1/vvl/spark/documents/{docver}/artifacts/canonical` returning
the canonical JSON (+ `canonical_document_hash` header for drift
checks), or a signed-URL issuance endpoint. Contract work needed —
recommend a narrow `documents.artifact` capability or REST resource
under the existing `IsVvlSparkService` permission.

## 7. Missing components (build list)

**Spark-main (new work package — SW-4 and friends):**
1. Redis stream consumer: groups `vvl-spark-content`/`vvl-spark-control`,
   XREADGROUP/XACK, XPENDING/XAUTOCLAIM, DLQ routing (contract §5.1).
2. Chunking engine implementing §4 over `vvl-canonical/1.0`.
3. Document chunk + vector store schema (pgvector `vector(768)`, HNSW,
   provenance columns, staged `index_version_id`).
4. Embedding dispatch via `@spark/retrieval` embedding-client →
   `spark_vector` (document lane).
5. Ack client → VVL ack endpoint (service credential).
6. Artifact fetch client → new VVL retrieval API (§6b).

**pwaninet/VVL (smaller):**
7. Artifact retrieval endpoint for the Spark service identity (§6b).
8. Optional: VVL document upload API (§6a) — only if browser/service
   ingestion is wanted now.
9. Optional: populate `VvlCanonicalDocument.search_vector` if lexical
   fallback inside VVL is desired (currently dead field).

**Not needed:** new embedding infrastructure, new vector DB, changes to
the pipeline stages, changes to the event/ack contracts (already
sufficient).

## 8. Database changes required

- **Spark DB:** new migration e.g. `infra/migrations/0004_document_index.sql`:
  `spark.documents`/`spark.document_chunks` (or single
  `document_chunks` table) with `embedding vector(768)`, HNSW index,
  `document_version_id`, `index_version_id`, `chunk_index`,
  `chunk_type`, `section_path`, `page_range`, `element_refs` jsonb,
  `content_hash`, `canonical_document_hash`, `content` text,
  `lexical tsvector` (optional), `embedding_model`, `status`.
  Grants to `spark_app` per existing migration pattern.
- **VVL DB:** none required for ingestion. (`VvlSparkIngestionState`
  already models ack lifecycle.) Only if §6a upload API lands: no schema
  change either (existing models suffice).
- **Legacy `pwanimate.DocumentChunk`:** do NOT extend — wrong FK domain;
  duplicating the *pattern* in Spark is cleaner than cross-domain FKs.

## 9. API contracts required

| Contract | Status | Action |
|---|---|---|
| `vvl-events/1.0` envelope (`document.version.ready` payload) | ✅ schema exists, verified on stream | none |
| `POST /api/v1/vvl/spark/ingestion/ack` | ✅ implemented + hash-verified | none |
| `POST /api/v1/vvl/spark/capabilities/<cap>` | ✅ implemented (`documents.resolve`, `documents.list`) | none for ingestion |
| Artifact/canonical retrieval for Spark | ❌ missing | **define + implement** (§6b) |
| VVL document/version create (HTTP) | ❌ missing | decide scope (§6a) |
| `documents.retrieve` capability | deferred/Spark-owned | out of scope for ingestion |

## 10. Ordered implementation work packages

1. **WP-S1 — Artifact retrieval API (pwaninet):** service-credential
   endpoint returning canonical JSON + hash; tests for auth, unknown
   version, hash stability. *Unblocks everything downstream.*
2. **WP-S2 — Consumer skeleton (Spark):** stream client, group
   creation, envelope validation, XACK-only-after-write, DLQ, metrics.
   Fake-fetch canonical; ack `failed` on errors.
3. **WP-S3 — Chunker (Spark):** §4 contract, unit tests on synthetic
   canonical docs (headings/tables/equations/ocr-dupes), determinism
   tests (same input → same chunk IDs).
4. **WP-S4 — Index store + embedder (Spark):** migration, upsert,
   staged `index_version_id`, embedding via retrieval client with
   document-lane backpressure; coverage diagnostics → ack fields.
5. **WP-S5 — E2E:** real VVL doc → READY → consume → index → ack →
   `VvlSparkIngestionState.ack_status=acked`; redelivery/idempotency/
   poison-event tests; then `VVL_SPARK_ENABLED=true` evaluation.
6. **WP-S6 (optional, separate decision) — VVL upload API** for
   non-ORM ingestion.

## 11. Tests and acceptance criteria

- Chunker: hierarchy preserved (`section_path` on every chunk), no
  split tables/equations, page spans correct, dedupe of
  native/OCR-duplicate elements, deterministic IDs, oversized-element
  gap flags, `page_furniture` excluded from embedding.
- Consumer: at-least-once → exactly-once *effect* (duplicate event =
  no duplicate index rows), ack-before-XACK ordering enforced,
  XPENDING recovery, DLQ after threshold, `canonical_document_hash`
  mismatch → `failed` ack + no index write.
- Index: staged `index_version_id` invisible until activate; failed
  embeddings counted in ack `failed_embeddings`; reprocess produces new
  index version without touching live.
- E2E acceptance: dev-stack doc → `ack_status=acked` with
  `chunks>0`, `embedded_chunks==chunks` (minus flagged gaps),
  `indexed_elements` ≈ canonical element count; stream drained; DLQ=0.

## 12. Risks and performance considerations

- **Canonical size:** large documents → multi-MB canonical JSON;
  artifact endpoint must stream/paginate or accept `?parts=` — do not
  buffer unbounded in the consumer.
- **Embedding throughput:** `spark_vector` is single-slot serialized;
  document lane slices at 8 texts/1024 tokens. Bulk indexing must use
  the scheduler/backpressure path — a 500-page book ≈ 700–1000 chunks ≈
  minutes of lane time; concurrent interactive queries must not starve
  (already handled by lane design, verify under load).
- **OCR-doubled text** (observed live): without provenance dedupe,
  retrieval precision degrades ~2× on scanned+text-layer PDFs.
- **768-dim pgvector:** fine to ~100k chunks; beyond that evaluate HNSW
  params/partitioning — not a near-term concern.
- **Access control:** chunks inherit document visibility — the index
  must filter by the same `VvlAccessGrant` rules at query time (Spark
  retrieval path), not just at ingest.
- **`VVL_SPARK_ENABLED`:** keep `false` until WP-S5 E2E passes; enabling
  early only opens auth surface for a nonexistent consumer.
- **Host RAM:** dev box has ~1.4 GiB free; consumer + embedding load
  tests should run against `spark_vector` service, not in-process ONNX.

---

*Evidence base: live dev DB/Redis/stream inspection, processed artifacts
under `.cache/hosted-dev/media/vvl-private/`, `vvl/` models+migrations+
schemas+pipeline source, `pwanimate` chunk/embed/index-lifecycle source,
`spark_vector/` service source, `Spark-main` packages/db/retrieval/
migrations source, and prior audit reports in `docs/vvl/`.*
