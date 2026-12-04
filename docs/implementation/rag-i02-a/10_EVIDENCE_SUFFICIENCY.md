# 10 — Evidence Sufficiency

`hybrid/sufficiency.py::assess_sufficiency(fused_hits, coverage, scope_gaps)`
returns a structured `SufficiencyResult` — retrieval *signals*, never an
answer-correctness claim.

## Result shape

```python
SufficiencyResult(
    state,            # 'sufficient' | 'insufficient' | 'unknown' | 'conflicting'
    score,            # composite diagnostic (not a probability)
    coverage,         # per-leg/scope coverage fractions
    unresolved,       # list of unmet evidence requirements
    gaps,             # explicit gap records (failed_embedding, budget_truncated…)
    conflicts,        # passages with divergent high signals
    uncertainty,      # extraction-quality / OCR-provenance uncertainty notes
    legs_used,        # which legs contributed
    degraded,         # legs that failed
)
```

## Rules

- **Empty/near-empty evidence** → `insufficient` with `unresolved` populated
  (supports explicit abstention — "no relevant evidence" is a first-class
  result, not an error).
- **Single weak hit** → `insufficient`/`unknown` depending on leg agreement.
- **Strong multi-leg agreement** (top hit ranked well in ≥2 legs or dominant
  fused score with coverage) → `sufficient`.
- **Divergent top hits across legs** → `conflicting` with both passages
  surfaced — Spark's orchestrator owns the final call.
- **Extraction uncertainty** propagates from chunk metadata
  (`extraction_quality`, OCR provenance) into `uncertainty` — high FTS/cosine
  scores on OCR-derived chunks are flagged, not hidden.

## Non-goals (per brief)

- Similarity ≠ correctness: scores are diagnostics for the orchestrator.
- No adaptive widening decisions here — Spark's orchestrator owns those;
  this layer reports `widening_path` and `gaps` so the decision is informed.
- Unsupported content (coverage-manifest gaps, `unsupported_regions`) is
  reported via `coverage`/`gaps`, not silently dropped.

## Tests

- `SufficiencyTestCase.test_empty_is_insufficient` — abstention path.
- `test_strong_evidence_sufficient` — multi-leg agreement.
- Integration: `test_no_results_abstains` asserts the pipeline returns an
  explicit insufficiency state rather than fabricating hits.
