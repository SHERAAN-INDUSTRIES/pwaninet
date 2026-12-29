# VVL WP-C — Structure-Aware Document Chunking

**Status:** implemented, unit-tested, NOT wired into the consumer ack path, NOT deployed.
**Date:** 2026-12-29
**Repo:** `Spark-main` — new module inside `@spark/vvl-ingest` (`src/chunk/`).
**Scope honored:** chunking only — no embeddings, no vector persistence, no VVL changes, WP-B ack boundary untouched, `VVL_SPARK_ENABLED` still `false`, nothing committed or pushed.

---

## 1. What was built

`chunkCanonicalDocument(doc, options)` — a deterministic, pure-function chunking engine that converts a validated `vvl-canonical/1.0` document into typed `VvlChunk[]` records. Same canonical input + same options ⇒ byte-identical chunks (deterministic IDs, ordering, content hashes) — the property idempotent reprocessing requires.

### Files added (Spark-main)

| File | Purpose |
|---|---|
| `packages/vvl-ingest/src/chunk/types.ts` | `VvlChunk` contract, `CanonicalDocumentInput` minimal shapes, `CHUNK_DEFAULTS` sizing baseline |
| `packages/vvl-ingest/src/chunk/render.ts` | element → searchable text (equations latex+fallback, tables→rows, lists→items, code, figure description) |
| `packages/vvl-ingest/src/chunk/dedupe.ts` | provenance-aware native/OCR duplicate collapse |
| `packages/vvl-ingest/src/chunk/chunker.ts` | main engine: dedupe → unitize → budget packing → oversized splits → min-fragment merge → overlap + identity |
| `tests/vvl-chunker.test.ts` | 17 tests covering all required edge cases |
| `packages/vvl-ingest/src/index.ts` | exports chunk modules |
| `packages/vvl-ingest/package.json` | `+ @spark/context` (TokenCounter/estimateTokens convention) |

## 2. Chunking pipeline

```
canonical.elements[] ──▶ dedupeElements ──▶ reading_order walk
   (same content_hash + page + section + type + rendered text
    → keep best provenance: quality rank → confidence → native_text)
        │
        ▼ greedy pack to targetTokens (350), hard own-budget 438
   oversized element (>508)? ──▶ split path:
     table → row groups ≤25 rows & ≤budget, header repeated, split_index
     paragraph/text-like → token-budget text split (~70-tok overlap)
     equation/code/figure → single chunk flagged oversized:true
        │
        ▼ min-fragment merge (<80 tok tail into previous, ≤ownHard)
   overlap pass: ~70-token tail of previous chunk's own text
   prepended as overlap_prefix (element-boundary seed)
        │
        ▼ finalize: chk:vvl.<pk>.<idx>, section path resolution,
   page spans, quality_mix, provenance, content_hash, warnings
```

### Structure rules implemented

- **Sections:** deepest common ancestor `section_id` chain across a chunk's elements → `section_path_wire` (SARA format) + ordered `section_ids`. Elements spanning sections resolve to the shared ancestor; missing metadata → `null` fields, chunking unaffected.
- **Headings:** a heading landing at a chunk boundary is popped forward to lead the next chunk (with a hard-budget guard — degenerate case emits a lone heading chunk rather than exceeding budget).
- **Figure+caption:** bound into one chunk when the caption references the figure (`caption_for`/`caption_ref`) or is the adjacent orphan caption; captions pointing elsewhere are never stolen.
- **Equations:** `text_fallback` primary + `latex` in `$$` fence — never LaTeX-only.
- **Tables:** `rows[]` → `| cell | cell |` lines; oversized tables split on row boundaries with the header row repeated per split chunk.
- **Page furniture:** isolated into own chunks, `embedding_eligible=false` (persisted for audit, excluded from embedding — mirrors legacy gap-flagging).
- **Overlap:** uniform ~70-token tail prefix on every non-first chunk (`overlap_prefix`, `overlap_tokens`, `overlap_from_chunk_id` recorded; source `element_refs` stay honest — overlap text is not attributed to foreign elements).

### Budget invariant

`ownHard = hardBudget − overlap` (438 with defaults) bounds every chunk's *own* text, so `overlap_prefix + ownText ≤ 508` always holds for non-atomic chunks. Atomic oversized elements (giant equation/code/figure) emit a single `oversized:true` chunk that may exceed — flagged honestly rather than silently truncated; the embedding layer's existing 413-split path handles those later.

## 3. Dedupe evidence

Key = `(content_hash, page_number, section_id, element_type)` + identical rendered-text hash. Winner ranking: `extraction_quality` (verified > ocr_high > reconstructed > ocr_low > uncertain) → `confidence` → `native_text` source_kind → lowest element_id.

**Verified live:** the real smoke artifact (`vvl/2/2/canonical.json`, 2 elements — native `verified` + OCR `ocr_high` of "VVL HTTP SMOKE TEST") chunks to **1 chunk**: `dedupe.dropped=[el:vvl.2.000002 ← winner el:vvl.2.000001]`. Tests additionally prove identical text on different pages or different sections is **never** merged.

## 4. Test results

`vitest run tests/vvl-chunker.test.ts tests/vvl-ingest.test.ts` → **30/30 pass** (17 chunker + 13 WP-B regression).

Coverage vs. requirements:

| Requirement | Test |
|---|---|
| Empty document | → 0 chunks |
| One-page doc | deterministic ids/hashes across two runs |
| Very long paragraph | splits, ≤budget, `split_from_element_id`, first+last words present (no silent loss), overlap>0 |
| Oversized equation | single `oversized:true` chunk, fallback+latex preserved |
| Tables | coherent unit; oversized → row splits, header repeated, all rows covered |
| Repeated text | same page+section deduped; different page/section preserved |
| Duplicate OCR/native | collapsed to `verified` winner (also proven on real artifact) |
| Missing section metadata | chunks emit `section_path_wire=null`, `section_ids=[]` |
| Mixed structures | element_refs, quality_mix, min_extraction_quality, provenance sets |
| Token budget | every chunk ≤508 asserted; `token_basis` labeled |
| Min-fragment merge | <minMerge tail merges into previous |
| Page furniture | isolated, `embedding_eligible=false` |

Bugs found & fixed during testing: dedupe winner never appended to `kept` (groups vanished entirely); `token_basis` misreported `provider` for the built-in estimator; `min_extraction_quality` picked best instead of worst; own-text budget didn't reserve overlap headroom (could have produced 578-token chunks after overlap).

## 5. Token accounting — honest limitation

Default counter is `@spark/context`'s `estimateTokens` = `ceil(chars/4)`, reported as `token_basis:"estimate"` on every chunk and in stats. **This is an approximation**: BERT WordPiece (e5-base) can exceed chars/4 on code/URLs/dense text. The `tokenCounter` injection point exists precisely so the embedding work package (WP-D) can wire the real e5 tokenizer counter before production sizing — until then, treat 508 as *estimated* budget and rely on the embedding client's existing 413-split fallback. Recommend the validation gate from the readiness audit (3–5 heterogeneous real documents) before freezing parameters.

## 6. Performance

Single pass over `elements[]` + `sections[]` map; rendered text cached per element; no duplicate representations loaded (extract/IR artifacts are never touched — canonical `elements[]` is the only input). Splitting is O(pieces) with counter calls per candidate piece — fine at document scale; the char-fallback bounds pathological single blocks. No new heavyweight dependencies (`node:crypto` + `@spark/context` only).

## 7. Remaining integration work

- **WP-B wiring (next):** `IngestionProcessor` currently stops at "canonical validated → ack partial". Chunking slots in after `fetchCanonical` — chunk → persist chunk rows (new migration, staged `index_version_id`) → then ack with real `chunks`/`indexed_elements` diagnostics.
- **Chunk persistence:** no table yet — needs `vvl.chunks` (or `retrieval` schema) migration keyed by `(document_version_id, index_version_id, chunk_index)` with pgvector column deferred to WP-D.
- **Real tokenizer:** inject e5 WordPiece counter when the embedding package lands.
- **Reconstruction guarantee** is test-verified at element level (every `element_id` appears in exactly one chunk's `element_refs`; split coverage asserted) — a byte-level canonical→chunks round-trip property test is a reasonable WP-D addition.
- **Live E2E** still blocked on the WP-B §5 deployment checklist (uvicorn restart, nginx route, service token, `VVL_SPARK_ENABLED`).

## 8. Evidence

- `git status` (Spark-main): `?? packages/vvl-ingest/src/chunk/`, `?? tests/vvl-chunker.test.ts`, modified `src/index.ts`, `package.json`, `pnpm-lock.yaml` — all prior WP-B files and unrelated working-tree changes preserved.
- `tsc -p packages/vvl-ingest/tsconfig.json` clean; `eslint` clean; `prettier` applied.
- Real-artifact run: `node dist` → stats + chunk dump quoted in §3.
- Nothing committed, pushed, deployed, or enabled.
