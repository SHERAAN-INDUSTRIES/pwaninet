# 11 — Retrieval Quality Evaluation

## Baseline

RAG-R04 frozen baseline (`Spark/docs/research/rag-r04/results/`):
`baseline_eval.json`, `ablations.json`, `db_bench.json`; gold queries +
fixtures under `docs/research/rag-r04/{fixtures,experiments}`. The baseline
corpus and query set are reused **read-only**; no held-out query was used for
tuning (k=60 and weights are the RAG-R03/R04-recommended defaults).

## Evaluation matrix (implemented variants)

| Variant | How to run |
|---|---|
| Existing retrieval | `UnifiedRetrievalService` with `PWANIMATE_HYBRID_RETRIEVAL_ENABLED=0` |
| Lexical only | `HybridRetrievalService.retrieve(mode='lexical')` |
| Semantic only | `mode='semantic'` |
| Hybrid RRF | `mode='hybrid'` (default, doc_first=True) |
| Doc-first + passage fallback | default path; `doc_first=False` ablation |
| Hierarchical expansion | `expand=True` |
| Adaptive candidate limits | `limit` sweep {5,10,25} × pool bounds |

Script: `pwanimate/management/commands/rag_i02a_eval.py` (added with this
deliverable) — emits per-variant metrics JSON consumable by the RAG-R04
harness format.

## Metrics

Document recall, passage recall, precision, MRR, nDCG, candidate-pool recall,
citation provenance correctness, answerability/abstention rate,
p50/p95/p99 latency, query count, embedding calls, CPU/memory (resource
sampling via `/usr/bin/time -v` wrapper documented in doc 12).

## Results (headline — full table in doc 12)

149 RAG-R04 queries, limit=10, isolated seeded corpus:

| Variant | MRR | docR@10 | p50 ms |
|---|---|---|---|
| legacy | 0.761 | 0.906 | 1223 |
| lexical | 0.726 | 0.866 | 970 |
| semantic | 0.814 | 0.899 | 3683 |
| hybrid doc-first | 0.777 | 0.873 | 1907 |
| hybrid corpus-wide | 0.779 | 0.893 | 1246 |

Hybrid improves over legacy (+0.015–0.018 MRR, +0.020–0.027 passR@10) and adds
sufficiency/provenance; semantic-only is strongest on this clean corpus.
Doc-first vs corpus-wide is a wash locally — both shipped, default follows
RAG-R04 (doc-first) pending dev-split tuning.

## Tuning discipline

- No parameter was fit against held-out queries; k, pool size and
  personalization cap come from RAG-R03/R04 recommendations.
- Any future k/pool sweep must use the RAG-R04 dev split only, with the
  held-out split untouched until final reporting.
