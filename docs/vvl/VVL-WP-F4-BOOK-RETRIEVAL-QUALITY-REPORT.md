# VVL — WP-F4: Book Structure and Retrieval Quality Audit

**Document:** The Unplugged Alpha — `doc:vvl.3` / `docver:vvl.3` (188-page Bookey summary edition, Richard Cooper)
**Mode:** audit only — no code, data, or service changes.

## Verdict

**The chapter-level inconsistencies are real and reproducible, and they are NOT caused by missing source content.** The canonical document contains all 17 chapter-summary sections plus conclusion, and all of it is chunked and embedded. The failures come from three compounding defects:

- **(B) VVL section-hierarchy corruption** — chapters 9–17 are all parented under `Disclaimer` in `canonical.sections`, and heavy garbled "verified" text exists in the native text layer.
- **(C) Chunk boundary bleed** — the chunker merges across chapter boundaries; chapter 13's content survives only inside chunks labeled `Disclaimer`, and chapter 10/12/13 summary chunks frequently lose their chapter path entirely.
- **(D+E) Retrieval ranking + context limits** — 85 of 138 chunks (62%) are back-matter (Quotes/Q&A/Quiz); chapter summary chunks are thin (1–3 chunks each), carry no chapter signal in the embedded text, and are outranked by Q&A/quiz chunks that literally repeat chapter titles. Combined with `VVL_RETRIEVAL_LIMIT=5`, chapter material routinely falls below the context cutoff → the model reports "no source material" or hallucinates a chapter map (**F**).

Observed-issue verdicts:

| # | Observation | Verdict |
|---|-------------|---------|
| 1 | "Chapter 13 covers motorcycles" | **Correct, not an error.** Bookey edition numbering: `Chapter 13 Summary : 12. Own a Motorcycle` (pages 55–57). The Summary Content List confirms `Chapter 13 : 12. Own a Motorcycle`. Spark conflated Bookey summary numbering with original-book numbering — a presentation ambiguity, not a retrieval failure. |
| 2 | "Chapters 13–16 had no source material" | **Retrieval failure (D+E), not missing content.** Ch13 content exists only in `Disclaimer`-labeled boundary chunks (idx40/41); ch14–16 have 1–3 chunks each vs 59 Q&A chunks; none reached the top-5 context window for chapter-scoped queries (evidence below). |
| 3 | "Chapter 17 exists despite 'Chapters 1–16 + conclusion'" | **Model inconsistency (F) fed by conflicting source signals.** The document genuinely contains `Chapter 17 Summary : In Conclusion…` (pages 70–72) — Bookey numbers the conclusion as chapter 17 — while other chunks imply 16 chapters + conclusion. |
| 4 | "Chapter 11/12 overlapping pages, mixed subject matter" | **Confirmed (B+C).** Chunk idx36 (`Disclaimer`, pages 50–52) bleeds Chapter-11 "Da Girls" content into the Chapter-12 page range; idx37–39 carry Chapter 12 + `Audio` upsell sections; chapter paths collapsed to `Disclaimer`. |

---

## 1. Source structure (canonical document — `VvlCanonicalDocument` version_id=3)

41 sections, 2,282 elements (1,912 paragraph / 325 figure / 41 heading / 4 table). Section inventory:

- Front matter: title, About the book/author, **Summary Content List** (pages 6–8).
- **Chapter summaries**: `Chapter 1 Summary` … `Chapter 17 Summary : In Conclusion…` — Bookey per-chapter summaries of the original 16 chapters + conclusion, ~2–4 pages each (pages 8–72).
- Back matter: `Best Quotes` (73–93), `The Unplugged Alpha Questions` Q&A (94–171), `Quiz and Test` (172–188).

**Section-hierarchy defect (B):** `parent_section_id` chains are corrupted by unreliable PDF heading levels — `Chapter 9 Summary` through `Chapter 17 Summary` are all parented under `Disclaimer`; `Chapter 2 Summary` under `My Unplugging Journey`; `Chapter 4–8 Summary` under `Red Flags in Relationships`. Element-level `section_id`/`section_path_wire` fields remain correct (verified elements 348–371), so the damage is in the sections table's parent links — which the chunker's DCA section resolution consumes.

## 2. Persisted chunks (`vvl.chunks`, active index `idxver:vvl-idx.spark_vector_multilingual-e5-base.docver:vvl.3.580403e583d8`)

138 chunks, all embedded (768-dim, `multilingual-e5-base`). Distribution:

| Region | Chunks |
|--------|--------|
| Chapter summaries (ch1–17) | ~30 total, several chapters 1–3 chunks |
| `Disclaimer`-labeled boundary chunks | 8 (incl. ch13/14/15/16 bleed) |
| Best Quotes | 13 |
| **Questions Q&A** | **59** |
| Quiz and Test | 13 |

Chunk-type mix: 116 `mixed`, 17 `paragraph`, 5 `table` — the `mixed` dominance reflects cross-section merges.

**Chapter-13 evidence:** canonical elements 349–369 correctly carry `section_id=…/Chapter 13 Summary : 12. Own a Motorcycle`, but persisted chunks show **no chunk with a Chapter-13 path**. Chunk idx40 (`Disclaimer`, pages 54–56) is mostly garbled OCR (`LeatettspPorital shappeningaroundme…`, `quality_mix {ocr_low:1, ocr_high:2, verified:9}`); idx41 (`Disclaimer`, pages 56–58) holds the real motorcycle prose but DCA-collapsed to `Disclaimer` because it straddles the ch13→ch14 boundary (includes the `Chapter 14 Summary` heading element). Same pattern: idx42 starts with motorcycle text under `Chapter 14` path — **boundary bleed in both directions**.

**Chapter-10 evidence:** only chunk idx33 carries the path; it never reached top-8 on its own chapter query.

## 3. Controlled retrieval tests

Method: replicated `VvlDocumentRetriever.search` exactly — `POST :18100/v1/embeddings {task_type:"RETRIEVAL_QUERY"}` → pgvector `<=>` over `vvl.chunks ⋈ index_versions(status='active')`, `document_version_id='docver:vvl.3'`, top-8. Script: `/tmp/wpf4/retrieval-audit.mjs` (read-only).

| Query | Top hits (score, pages, path) | Chapter chunk reached? |
|-------|------------------------------|------------------------|
| ch01 "What does Chapter 1 cover?" | 83.3% quiz idx136; 80.5% Q&A idx122; 80.5% title idx0; **79.6% idx8 `My Unplugging Journey` only at #8** | weak — summary chunk barely inside top-8 |
| ch02 "…female primary social order" | quiz/Q&A/book-promo dominate; idx8 at #8 (79.6%) | **missed** — ch2 summary chunks (idx9–11) absent |
| ch03 "Women's rules" | all Q&A/quotes; ch3's single chunk absent | **missed** |
| ch04 "genuine burning desire" | 84.4% **garbled** idx14 #1; idx17 ch4-summary #4 (81.7%) | partial |
| ch05 "20 red flags" | idx20 (83.0%), idx22 (82.9%), idx23 (81.3%) — genuine hits | yes |
| ch06 "single mothers" | idx24 ch6-summary #3 (82.8%) + relevant Q&A | yes |
| ch07 "hire slowly fire quickly" | Q&A idx86 #1; idx26 ch7-summary #4 (83.4%) | yes |
| ch08 "looks money status game" | Q&A/quiz dominate; idx28 ch8-summary #7 (77.7%) | marginal |
| ch09 "endocrine system" | idx31 ch9-summary #2 (85.4%) | yes |
| ch10 "manage the fucks you give" | **no ch10 chunk in top-8** — ch9 tail, quotes, quiz, TOC | **missed** |
| ch11 "Da Girls online" | Q&A idx101 #1 (81.6%) contains `Chapter 11 \| 10. Getting "Da Girls" Online \| Q&A`; ch11 summary idx35 absent | via Q&A only |
| ch12 "promiscuous primates" | idx36 `Disclaimer` pages 50–52 #1 (81.6%, ch11-tail bleed); ch12 summary idx37–39 absent | **missed / mislabeled** |
| ch13 "own a motorcycle" | **garbled idx40 #1 (84.5%)**; Q&A idx107/110; real content idx41 #7 (82.7%) | content yes, ranking poisoned |
| ch13 alt "motorcycle rite of passage…" | same pattern — idx40 #1, idx41 #4 | same |
| ch14 "master violence" | quiz idx134 #1; ch14 summary idx42 #6 (79.9%, starts with motorcycle bleed) | marginal |
| ch15 "MGTOW" | idx44 ch15-summary #2 (85.2%) + Q&A | yes |
| ch16 "smart men avoid marriage" | **garbled idx46 #2 (85.8%)** — text `HE Don Masteringtheartofpower10 FASTANDSLOW…`; ch16 path present but content corrupted | degraded |
| ch17 "conclusion" | quiz idx136 #1; ch17 summary idx50 only #8 (77.5%) | weak |
| "list the chapters…" | all back-matter; TOC chunks idx3/idx4 mid-table | **effectively missed** |

Scores cluster 77–86% — the 0.55 floor (`VVL_RETRIEVAL_MIN_SCORE`) passes nearly everything, so ranking quality, not the threshold, decides what the model sees. `VVL_RETRIEVAL_LIMIT=5` means anything below top-5 never reaches context.

## 4. Context assembly trace

`runtime.ts` → `vvlDocumentFragments(query)` → `VvlDocumentRetriever.search(lastUserMessage, {limit:5})` → fragments injected once per request as `retrieved_evidence`/`untrusted_retrieved` with header `[VVL document id (docver), pages N — section]`, content truncated at 2,400 chars. Consequences observed:

- The section label in the provenance header comes from `section_path_wire` — for boundary-bleed chunks the model sees **"Disclaimer, pages 56–58"** for motorcycle content → actively misleading chapter attribution.
- Only 5 fragments/request; chapter queries typically fill all 5 slots with Q&A/quiz chunks → "no source material" answers.
- Follow-up questions re-run retrieval on the latest message only; a follow-up like "what about chapter 14?" retrieves fresh (good) but equally starved.

## 5. Discrepancy classification

| Discrepancy | Primary causes | Evidence |
|-------------|----------------|----------|
| "Ch 13 = motorcycles" | **F** (numbering ambiguity) — actually correct for Bookey edition | canonical section + TOC |
| "Ch 13–16 no source material" | **D+E** retrieval starvation; **C** mislabeled/boundary chunks for ch13 | retrieval table ch10–ch14 |
| "Ch 17 vs 1–16+conclusion" | **F** model inconsistency; source contains both signals (17 summaries + conclusion framing) | canonical sections list |
| Ch11/12 overlap + mixed matter | **B+C** — `Disclaimer` parent corruption + min-merge/budget bleed across section boundaries; `Audio`/upsell sections interleaved | chunks idx36–39, canonical elements 345–371 |
| Garbled text ranking high | **B** extraction — PDF text layer itself is corrupted on several pages, marked `verified`/`native_text`; **D** — ranking ignores `min_extraction_quality` | idx14, idx40, idx46, idx136 quality_mix |
| Back-matter dominance | **A-ish/C** — 62% of chunks are Q&A/quotes/quiz; not a bug in chunking (content exists) but no chapter-aware weighting | chunk distribution table |

## 6. What is NOT broken

- Canonical artifact integrity, element→section bindings, page refs, element IDs — all correct at element level.
- Embedding pipeline — all 138 chunks embedded, deterministic IDs, active-index gating works.
- Retrieval mechanics — cosine search returns plausible neighbors; failures are ranking/content-mix, not infrastructure.
- Ordinary semantic queries (hypergamy etc.) — WP-E/WP-F0 grounded answers were good because Q&A chunks genuinely contain chapter-relevant prose.

## 7. Recommended follow-ups (not implemented — audit only)

1. **Re-chunk or re-label boundary chunks**: prevent min-merge/budget packing across `section_id` changes (hard section boundary rule); re-run WP-C on the same canonical doc — deterministic, no VVL changes needed.
2. **Fix canonical section parents**: heading-level normalization in VVL structure stage (WP-VL-side; `Chapter N Summary` headings should be level-1 siblings, not children of `Disclaimer`).
3. **Ranking**: boost `section_path_wire`/title match for chapter-scoped queries (e.g., prepend section path to embedded text or add a metadata filter/boost); penalize `min_extraction_quality ∈ {ocr_low, uncertain}`; consider down-weighting `page_furniture`/upsell (`Install Bookey App`, `Audio`) elements at extraction.
4. **Context**: raise `VVL_RETRIEVAL_LIMIT` for chapter/structure queries or add a two-stage retrieve→rerank; include `document title` in fragment header (currently only docver id).
5. **Model guidance**: system-prompt note that this edition is a Bookey *summary* (17 summary sections ≠ original 16 chapters + conclusion) to reduce numbering-confused claims.

## Evidence index

- Canonical: `VvlCanonicalDocument` pk=3 (`canonical_json`), sections/element dump via Django shell (hosted_dev settings).
- Chunks: `vvl.chunks` queries above (Spark PG `127.0.0.1:55432/spark`).
- Retrieval: `/tmp/wpf4/retrieval-audit.mjs` output (19 queries × top-8).
- Code: `packages/vvl-ingest/src/retrieval.ts:60-118`, `chunk/chunker.ts:494-516` (DCA section resolution), `runtime.ts` `vvlDocumentFragments`.
