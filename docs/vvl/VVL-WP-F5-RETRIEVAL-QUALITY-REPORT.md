# VVL — WP-F5: Chapter-Aware Chunking & Retrieval Quality Remediation

**Date:** 2026-12-29
**Target document:** The Unplugged Alpha — Richard Cooper (Bookey summary edition)
**Document version:** `docver:vvl.3` (Spark-side doc id `doc:vvl.3`)
**Repos:** `Spark-main` (Spark engine), `pwaninet` (VVL backend)
**Builds on:** WP-F4 audit (`VVL-WP-F4-BOOK-RETRIEVAL-QUALITY-REPORT.md`)

---

## 1. Root causes (from WP-F4, confirmed)

| # | Defect | Layer |
|---|--------|-------|
| 1 | Chapters 9–17 parented under `Disclaimer` in canonical section tree | VVL extraction (`structure.py` heading levels) |
| 2 | Chunker merged/overlapped across chapter boundaries; motorcycle content labelled `Disclaimer` | Spark `chunkCanonicalDocument` |
| 3 | 85/138 chunks (62%) were back matter (Quotes 13, Q&A 59, Quiz 13) | Canonical document composition (inherent to Bookey edition) |
| 4 | Embedded text carried no chapter identity; chapter summaries indistinguishable from Q&A that repeats chapter titles | Spark embedding text |
| 5 | Corrupted OCR text (`LeatettspPorital shappeningaroundme…`, `min_extraction_quality=ocr_low`) scored 84–86% and won top ranks | Retrieval ranking ignored quality |
| 6 | Model received provenance like "Disclaimer, pages 56–58" for Chapter 13 content | `documentFragments` context assembly |

---

## 2. Exact changes

### 2.1 VVL backend (`pwaninet`) — minimal targeted fix

**`vvl/pipeline/structure.py`** — `_CHAPTER_HEADING_RE` forces any heading matching
`^\s*chapter\s+\d+` to section level 1 during `_derive_sections`, regardless of the
PDF-assigned heading level. This repairs the corrupted parent resolution for
chapters 9–17 without touching extraction, OCR, or content. Element-level
section bindings were already correct and are preserved; page/element references
and original source content are unchanged.

- Regression fixtures added for the corrupted hierarchy.
- `test_pipeline.py`: 2 tests pass.

### 2.2 Spark — `packages/vvl-ingest`

**New `src/chunk/regions.ts`** — positional region assignment over the canonical
document stream:

- Region kinds: `frontmatter`, `chapter`, `conclusion`, `backmatter` (with
  sub-region `backmatter:quotes` / `backmatter:qa` / `backmatter:quiz` detected
  from "Best Quotes" / "Questions" / "Quiz and Test" headings).
- Chapter-heading detection parses `Chapter N Summary : <title>` →
  `chapter_number`, `chapter_label`. The conclusion heading
  (`Chapter 17 Summary : In Conclusion…`) is classified `conclusion`, not a
  normal chapter — verified against its actual source heading.
- Edition detection: `bookey_summary_edition` when ≥3 "Bookey" hits in the
  document.
- `buildEmbeddingText` — enriched embedding representation:
  `Source: <title> | Edition: bookey_summary | Section: <region label> | Path: <clean section path>`
  followed by the readable chunk text. Original `text` is preserved separately.
- `detectSuspectText` — heuristic flag for garbled OCR fragments.
- `cleanSectionPathForRegion` — strips corrupted `Disclaimer/` ancestors from
  the wire section path per region.

**`src/chunk/types.ts`** — `VvlChunk` gains `region_key`, `region_kind`,
`chapter_number`, `chapter_label`, `embedding_text`, `text_suspect`; provenance
gains `document_title`, `edition`.

**`src/chunk/chunker.ts`** — hard structural boundaries:

- Greedy packing flushes on region change — **no chunk can span regions**.
- Min-fragment merge is blocked across regions.
- Overlap never crosses a region boundary and never originates from
  `page_furniture`.
- `section_path_wire` is cleaned via region before persistence.
- `embedding_text`, `text_suspect`, and all region fields populated per chunk.
- Chunk IDs remain deterministic (content+structure hash); ordering preserved.

**`infra/migrations/0006_vvl_chunk_structure.sql`** — new columns on
`vvl.chunks`: `region_key`, `region_kind`, `chapter_number`, `chapter_label`,
`embedding_text`, `text_suspect`. Applied to the dev DB.

**`src/embed/index-store.ts`** — `upsertChunk` writes the new columns;
`chunksMissingEmbeddings` returns `COALESCE(embedding_text, text)` so enriched
text is what gets embedded; `mintVvlIndexVersionId` accepts an optional
`formatVersion` (`VVL_INDEX_FORMAT = "chunk-struct-v2"`) that participates in
the index-version hash only when supplied — producing a fresh index version for
the rebuilt index while leaving the old ID scheme intact.

**`src/embed/pipeline.ts`** — `indexFormat` option defaults to
`VVL_INDEX_FORMAT`; activation lifecycle unchanged (building → complete →
atomic activate, old index superseded only after validation).

**`src/retrieval.ts`** — section-aware, quality-aware retrieval:

- `VvlSearchHit` gains `region_key`, `region_kind`, `chapter_number`,
  `chapter_label`, `min_extraction_quality`, `text_suspect`, `edition`,
  `raw_score`.
- Candidate pool = `limit*4` (was `limit`), then deterministic rerank:
  - chapter-ref match boost when the query names chapters;
  - conclusion-region preference for conclusion queries;
  - back-matter demotion for structural queries;
  - `ocr_low`-predominant penalty and suspect-text adjustment — corrupted OCR
    can no longer win on raw similarity alone;
  - back matter remains fully retrievable for genuine quotes/Q&A/quiz queries.
- Structural queries (chapter/conclusion/breakdown/compare) guarantee coverage:
  explicit chapter-ref fetch, conclusion fetch, and for breakdown queries a
  `DISTINCT ON (chapter_number)` fetch of the best chunk per chapter, plus
  best-per-chapter diversification of the final hit list.

**`packages/runtime/src/runtime.ts`** — `documentFragments` context assembly:

- Fragment header now names document title, edition
  (`Bookey summary edition`), region label (chapter label / "back matter
  (quotes/Q&A/quiz)" / "conclusion"), plus a numbering caveat for summary
  editions.
- Metadata carries region/quality fields through to the model context.
- Structural queries use `limit = max(baseLimit, 6)` fragments. 10 fragments
  overflowed the provider's 8000 TPM budget live (HTTP 413, 8542 requested);
  8 still overflowed after diversification (8542); **6 is the verified-safe
  ceiling** and each fragment is now a distinct chapter for breakdown queries.

### 2.3 Tests

- `tests/vvl-chunker.test.ts` — 6 new WP-F5 region tests; suite 23/23 pass.
  Proves: ch13 motorcycle content cannot be labelled Disclaimer; ch13/ch14
  cannot share a chunk; chapter summaries independently retrievable; overlap
  never crosses regions; back matter cannot merge into chapter summaries.
- `tests/vvl-retrieval*.test.ts`, `tests/vvl-indexing*.test.ts` — updated for
  candidate-pool param and new columns; all pass (28 + 8 unit, 33 PG incl.
  migration run).

---

## 3. OCR engine/model audit (Phase 1 requirement)

| Item | Verified value | Evidence |
|------|---------------|----------|
| Provider selection | `VVL_OCR_PROVIDER` unset → `auto` → first available = `rapidocr` | `settings/base.py:1191`, `adapters/__init__.py:45` |
| OCR package | `rapidocr-onnxruntime 1.2.3` (venv) | `pip list` |
| ONNX Runtime | `onnxruntime 1.31.0` | `pip list`, live import |
| OpenCV | `opencv-python 5.1.0.95` (cv2 5.1.0) | `pip list`, live import |
| PDF layer | `pymupdf 2.0`, `pymupdf4llm 2.0`, `pymupdf_layout 2.0` | `pip list` |
| Loaded models (actual files, not package names) | `ch_PP-OCRv3_det_infer.onnx`, `ch_PP-OCRv3_rec_infer.onnx`, `ch_ppocr_mobile_v2.0_cls_infer.onnx` — bundled inside `rapidocr_onnxruntime/models/` | `ls` + `md5sum` below |
| Model checksums (md5) | det `f3b6ff55…`, rec `ed1abe13…`, cls `c99c6bfc…` | recorded in this report |
| Init path | `RapidOCRProvider._ensure_engine` → `RapidOCR()` defaults → bundled ONNX models via onnxruntime CPU | `vvl/pipeline/adapters/ocr.py:51-52` |
| Quality recording | elements carry `source_kind:"ocr"`, `adapter_detail:"rapidocr"`, `extraction_method:"ocr_engine"`, `extraction_quality: ocr_high|ocr_low`, extractor `pymupdf/2.0` | canonical artifact `docver:vvl.3` |
| Tesseract | installed? No — `auto` resolved to rapidocr (first in `_OCR_PROVIDERS` order and available) | provider order + artifact `adapter_detail` |

The corrupted WP-F4 chunk (`LeatettspPorital shappeningaroundme…`) is genuine
RapidOCR output on a degraded page region — the engine ran correctly; the page
image itself is low quality. The remediation is therefore at the **ranking**
layer (quality-aware scoring), not the OCR engine, which was not modified.

---

## 4. Chunking results — re-chunk verification (dry run + live)

Canonical document: 2282 elements → **143 chunks** (was 138).

Region distribution on the rebuilt index:

| region_kind | chunks |
|-------------|--------|
| chapter | 50 |
| conclusion | 2 |
| frontmatter | 5 |
| backmatter (quotes 14 / qa 59 / quiz 13) | 86 |

Boundary verification on the re-chunked output:

- **0 region violations** (no chunk spans two regions).
- **0 overlap violations** (no overlap text crosses a region boundary).
- Chapter 13 motorcycle content now lives in `region_key=chapter:13` chunks
  (pages 55–57) — previously labelled `Disclaimer`.
- Chapter 13 ↔ 14 bleed eliminated in both directions.
- `embedding_text` sample verified: enriched `Source:/Edition:/Section:/Path:`
  header + readable text; original `text` preserved verbatim.

---

## 5. Extraction-quality policy

- Quality signal: `min_extraction_quality` per chunk (verified / ocr_high /
  ocr_low / reconstructed) derived from element provenance — **existing VVL
  metadata, no invented thresholds**.
- `text_suspect` heuristic flags garbled fragments (the WP-F4 example text
  trips it).
- Ranking: `ocr_low`-predominant chunks receive a score penalty; suspect text
  is further demoted. `ocr_high` and native/`verified` content is unpenalized —
  useful OCR text is preserved, nothing is excluded outright.
- Original extracted text and all diagnostic metadata are preserved on the
  chunk; only the ranking score and the (separate) `embedding_text` field are
  affected.

---

## 6. Retrieval-ranking changes (old → new)

| Aspect | Old | New |
|--------|-----|-----|
| Candidate pool | top-`limit` only | `limit*4`, reranked deterministically |
| Chapter identity in ranking | none | chapter-ref match boost; guaranteed chapter/conclusion fetches |
| Quality awareness | none — raw cosine only | ocr_low/suspect penalties; quality fields returned |
| Back matter vs structural queries | unfiltered — Q&A/quiz dominated | demoted for structural queries; still fully available for genuine quotes/Q&A/quiz queries |
| Breakdown queries | N/A (failed or chapter-starved) | best-chunk-per-chapter `DISTINCT ON` fetch + best-per-chapter diversification |
| Provenance returned | doc/version/pages/section path | + region, chapter number/label, quality, edition, raw_score |

---

## 7. Embedding representation changes

- Old: raw chunk `text` only — no chapter/section identity.
- New: `embedding_text` = enriched header
  (`Source: The Unplugged Alpha | Edition: bookey_summary | Section: Chapter 13 Summary : 12. Own a Motorcycle | Path: chapter:13 …`)
  + readable text. Readable `text` stored separately and unchanged.
- No chapter content is duplicated or invented; the header only restates
  provenance the chunker already verified.
- Consequence: all 143 chunks required **new embeddings** (embedding input
  changed for every chunk) — the re-index regenerated all vectors; no stale
  reuse was claimed.

---

## 8. Re-indexing evidence (Phase 7)

Staged lifecycle via `VvlIndexingPipeline.index()` for `docver:vvl.3`:

| index_version_id | status | chunks | created |
|------------------|--------|--------|---------|
| `idxver:vvl-idx.spark_vector_multilingual-e5-base.docver:vvl.3.580403e583d8` | **superseded** | 138 | 2026-12-28 23:11 |
| `idxver:vvl-idx.spark_vector_multilingual-e5-base.docver:vvl.3.2125cda79a3b` | **active** | 143 | 2026-12-29 00:08 |

- New version minted under `chunk-struct-v2` format (different hash → different
  `index_version_id`); old index row and chunks **preserved**, not deleted.
- Activation only after completeness checks; `status='active'` verified by
  direct SQL (above).
- **Rollback verified:** transactional status swap tested against the live DB
  (old↔new), then rolled back — new index remains `active`. Old index is
  fully recoverable by re-activating `…580403e583d8`.
- Canonical document and VVL extraction artifacts were not modified.

---

## 9. Retrieval evaluation — old vs new (Phase 8)

23-query suite covering: all 17 chapters, conclusion, motorcycle topic,
ch12-vs-13 compare, hypergamy, quotes, Q&A. Full per-query records (chunk IDs,
metadata, scores, quality, page refs) captured in the eval artifact; summary
metrics below.

### Headline metrics (top-5 hits per query, 23 queries each)

| Metric | Old index | New index |
|--------|-----------|-----------|
| Back-matter hits in top-5 | **92 / 115 (80%)** | 35 / 115 (30%) |
| Queries with back matter in top-5 | 23 / 23 | 18 / 23 (4 of those are genuine quotes/Q&A/quiz queries where back matter is the correct answer) |
| Chapter/conclusion queries with correct top-1 | **0 / 19** | **19 / 19** |

### Per-query top-1 results (new index)

- ch1–ch17: **all 17 top-1 hits are the correct `chapter:N` chunk** (scores
  0.869–0.956, all `verified` quality).
- conclusion: top-2 hits are `region_kind=conclusion` chunks (pages 70–72).
- motorcycle: top-1 = `chapter:13` pages 56–57 (0.825); Q&A motorcycle chunks
  also present (correct — the book discusses motorcycles in both).
- compare 12 vs 13: hits contain **both** `chapter:12` (pages 52–54) and
  `chapter:13` (pages 55–57) chunks.
- hypergamy: top hit is the Q&A chunk that literally discusses hypergamy
  (pages 157–159) — correct: in the Bookey edition the hypergamy Q&A is the
  densest source; chapter chunks also present.
- quotes: `backmatter:quotes` chunks rank 2nd/3rd/7th/8th.
- qa: top-8 are all `backmatter:qa` chunks.

Old index: every chapter query's top-1 was a frontmatter/back-matter chunk
(`chapter_number=null`) — e.g. ch1 top-1 was the cover/title chunk (0.816),
ch13 top-1 was a `Disclaimer/…Questions` chunk. This reproduces the WP-F4
observed failures exactly.

### Live conversation verification (post-reindex, new index active)

Two runs through the real gateway (`POST /v0/runs`, `docver:vvl.3` active):

1. **"What does Chapter 13 discuss? Cite chapter and page."** → `completed`.
   Answer correctly identifies "Chapter 13 (titled '12 – Own a Motorcycle')",
   lists 7 substantive points, cites pages 55–57 with
   `【source=docver:vvl.3, pages 55-57】`, and names the Bookey summary edition.
   No `Disclaimer` mislabeling.
2. **"Chapter-by-chapter breakdown of what each chapter covers."** →
   `completed` (previously HTTP 413 failure). Answer covers the 6 diversified
   chapter fragments retrieved (ch 1, 6, 7, 8, 13, 17) and **explicitly states**
   the remaining chapters "were not included in the supplied material" —
   honest insufficient-evidence behavior, no invented content.

---

## 10. Remaining limitations (honest)

- **Breakdown coverage is bounded by the provider TPM budget.** 6 diversified
  chapter fragments is the verified ceiling under the 8000 TPM limit; a full
  17-chapter single-prompt breakdown cannot fit. Per-chapter queries (the
  common case) are unaffected and fully correct. A follow-up could fan out
  per-chapter retrieval or raise the model tier.
- Back-matter share of top-5 on the new index (30%) is partly *correct*
  retrieval — quotes/Q&A/quiz queries legitimately return back matter, and
  chapter content genuinely overlaps Q&A answers.
- Retrieval remains global across active VVL indexes (no per-user ACL) —
  unchanged from WP-E.
- `ocr_low` chunks are demoted, not removed; severely garbled pages can still
  appear if nothing better matches — by design (preserve content, don't hide it).
- The Bookey edition's summary numbering ("Chapter 13 Summary : 12. Own a
  Motorcycle") differs from original-book numbering; the fragment header and
  model now surface this, but users comparing to the physical book should note
  the offset.
- WP-D-era test rows (`docver:vvl.9xxxx`) remain in `index_versions` as
  inactive test fixtures.

## 11. Files changed (this work package)

Spark (`Spark-main`):
- `packages/vvl-ingest/src/chunk/regions.ts` (new), `chunk/types.ts`,
  `chunk/chunker.ts`, `embed/index-store.ts`, `embed/pipeline.ts`,
  `retrieval.ts`, `idxver.ts` (format param), `index.ts`
- `packages/runtime/src/runtime.ts`, `contextAssembly.ts`
- `infra/migrations/0006_vvl_chunk_structure.sql`
- `tests/vvl-chunker.test.ts`, `tests/vvl-indexing.test.ts`,
  `tests/vvl-indexing.pg.test.ts`, retrieval test updates

VVL (`pwaninet`):
- `vvl/pipeline/structure.py` (chapter-heading level normalization) + fixtures

Ops (hosted-dev only): spark-gateway/spark-api restarted via
`hosted-dev.py spark` to load rebuilt `dist/`; no commits, pushes, or deploys.
