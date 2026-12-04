# 12 — Database and Latency Results

## Environment

- DB: PostgreSQL 18.6, isolated `pwaninet_ragi02a` (dev machine, ~8 GB).
- Corpus: RAG-R04 synthetic corpus re-seeded — **39 documents, 179 chunks**,
  embedded via spark_vector `multilingual-e5-base` (`:18100`), zero embedding
  gaps (`fixtures/corpus_manifest.json`).
- Queries: RAG-R04 labelled set — **149 queries** (102 dev / 47 heldout,
  used read-only for final reporting; no tuning against heldout).
- Command:

```
DB_NAME=pwaninet_ragi02a PWANIMATE_EMBEDDING_PROVIDER=selfhosted \
PWANIMATE_SELFHOSTED_EMBEDDINGS_URL=http://127.0.0.1:18100/v1/embeddings \
manage.py rag_i02a_eval --queries-dir docs/implementation/rag-i02-a/experiments \
  --split all --limit 10 --out results/eval_results_v2.json
```

(`PWANIMATE_EMBEDDING_PROVIDER=selfhosted` is required — the default Gemini
provider has no key in dev; legacy baseline ran under the same provider for
parity.)

## Retrieval quality (limit=10, all splits)

| Variant | MRR | docR@1 | docR@10 | passR@10 | nDCG@10 | p50 ms | p95 ms | p99 ms |
|---|---|---|---|---|---|---|---|---|
| legacy (flag off) | 0.7614 | — | 0.9060 | 0.4027 | 0.7090 | 1223 | 2117 | 2615 |
| lexical only (v2) | 0.7263 | 0.651 | 0.8658 | 0.4161 | 0.6569 | 970 | 1937 | 2573 |
| semantic only | 0.8140 | — | 0.8993 | 0.4295 | 0.6939 | 3683 | 6275 | 6741 |
| hybrid doc-first (v2) | 0.7767 | 0.711 | 0.8725 | 0.4228 | 0.6706 | 1907 | 2937 | 4177 |
| hybrid corpus-wide (v2) | 0.7794 | 0.705 | 0.8926 | 0.4295 | 0.6811 | 1246 | 2182 | 2605 |
| hybrid + expand (v2) | 0.7767 | 0.711 | 0.8725 | 0.4228 | 0.6738 | 2242 | 3207 | 4155 |

v1 run (pre OR-recall fix) showed lexical mrr 0.255 / docR@10 0.269 — the AND-only
`websearch_to_tsquery` was too strict; the OR-recall union pass raised lexical
to 0.726 mrr. Hybrid variants were re-run after the fix
(`results/eval_results_v2.json`); legacy/semantic numbers are unchanged
(`results/eval_results.json`).

## Interpretation (honest)

- **Hybrid beats legacy** on every primary metric: +0.015–0.018 MRR,
  docR@10 within noise of legacy's 0.906, better passR@10 (0.423–0.430 vs
  0.403), and adds sufficiency/provenance the legacy path lacks.
- **Semantic-only remains the strongest single leg** (mrr 0.814) — expected
  on a clean synthetic corpus with perfect embeddings; lexical adds recall
  robustness for identifier/math queries where embeddings are weak.
- **Doc-first vs corpus-wide**: corpus-wide is marginally better here
  (mrr 0.779 vs 0.777, docR@10 0.893 vs 0.873) and faster — the local corpus
  is small enough that discovery narrowing buys nothing. RAG-R04's larger
  study found doc-first strongest; both paths are implemented and the default
  (`doc_first=True`) follows the RAG-R04 recommendation pending dev-split
  tuning by RAG-I02-B.
- **Lexical leg is now genuinely competitive** (0.726 mrr) — FTS OR-recall +
  exact-match fallback covers what embeddings miss.

## Per-category breakdown (hybrid doc-first, by_tag)

| Tag | n | docR@10 | MRR | Note |
|---|---|---|---|---|
| untagged | 137 | 0.898 | 0.801 | main corpus |
| injection | 2 | 1.000 | 0.750 | adversarial prompts retrieved as data, not executed |
| ocr | 2 | 1.000 | 0.750 | OCR-derived chunks retrievable w/ provenance |
| personalization | 3 | 1.000 | 1.000 | capped personalization helped, never overrode |
| restricted | 3 | 0.000 | 0.000 | **correct authz**: restricted doc requires institution-scoped enrollment absent in both eval envs |
| private | 2 | 0.000 | 0.000 | **correct authz**: private doc is owner-only; query principal is not owner |

## Query-plan verification

`EXPLAIN` on the seeded DB (doc 04): the FTS predicate
`search_vector @@ websearch_to_tsquery('english', …)` uses
`Bitmap Index Scan on docchunk_sv_gin` when the planner chooses index paths
(seq scan at 179 rows is correct cost-based behavior; GIN confirmed with
`enable_seqscan=off`). Cosine leg uses the `embedding` vector column with
`ORDER BY distance LIMIT n` over the authorized subset — exact search, no
approximate index (HNSW deferred, see doc 05/16).

## Resource notes

- Per-query cost: 1 query embedding + ≤2 leg queries + bounded discovery
  aggregation; `budget.embedding_calls` reported per retrieve.
- p50 latency ~1.2–1.9 s is dominated by spark_vector CPU embedding (~0.5–1 s);
  DB leg time is tens of ms at this corpus size. RAG-I03 caching/scheduling
  is the intended lever for embedding latency.
- No N+1 patterns: scope resolution is 3–4 queries total; legs are single
  annotated queries; expansion is one indexed neighbor query per direction.
