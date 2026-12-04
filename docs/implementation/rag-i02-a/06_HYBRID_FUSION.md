# 06 — Hybrid Fusion

`hybrid/fusion.py` implements **Reciprocal Rank Fusion** over independently
produced leg rankings.

## Algorithm

```
RRF(d) = Σ_legs  w_leg / (k + rank_leg(d))
```

- `k=60` default (`service.RRF_K`), overridable per call (`rrf_k`) — the
  RAG-R03 proposal is adopted as the starting point, not assumed optimal;
  the evaluation matrix (doc 11) sweeps k before any tuning claim.
- `weights` supported but default equal — RAG-R04 rejected score-weighted
  leg dominance.

## Score hygiene

- **Rank-only**: raw FTS `ts_rank` and cosine distance are incomparable
  magnitudes; fusion consumes *positions* only. `FusedHit.score` is the RRF
  score (diagnostic), never presented as a probability of correctness.
- **Provenance retained**: `FusedHit.legs` records best rank per leg;
  `signals` keeps strongest observed values plus `rrf_score`,
  `lexical_rank`, `semantic_rank` — surfaced in result metadata for
  diagnostics.

## Bounds & diversity

- `dedupe_and_bound(fused, limit)` — hard bound, chunk-pk dedupe.
- `per_document_cap=None` by default: **no rigid 3-chunk-per-document
  limit** — a single document containing the answer may fill the window
  (explicit brief requirement; the legacy path's cap=3 behavior is *not*
  inherited).
- Optional `per_document_cap`/`diversity_bonus` parameters exist for
  evaluation ablations only.
- Section diversity emerges from expansion/chunk ordering rather than a
  post-hoc penalty; adaptive result limits are driven by sufficiency +
  caller `limit`, not by silently widening pools.

## Candidate-pool bounds

Each leg is bounded (`DEFAULT_POOL=60`); doc-first mode narrows the passage
pool to top discovered documents before legs run, which is the measured
recall-positive bound from RAG-R04 — widening is explicit (`widening_path`
records `doc_first_scope`, `neighbor_expansion`) rather than hidden.

## Tests

- `FusionTestCase.test_rrf_combines_ranks` — dual-leg hit outranks single-leg.
- `test_rrf_k_configurable` — k changes fused scores.
- `test_no_raw_score_mixing` — rank-1 lexical with raw score 999 ties
  rank-1 semantic with 0.001 (positions, not magnitudes).
