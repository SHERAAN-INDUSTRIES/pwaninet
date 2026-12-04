# 05 — Semantic Retrieval

`hybrid/legs.py::semantic_leg(qs, query_vector, limit=50)` performs **exact**
cosine search over the authorized, version-pinned chunk queryset:

```python
qs.annotate(distance=CosineDistance('embedding', query_vector))
  .filter(distance__isnull=False)
  .order_by('distance')[:limit]
```

score = `1 - distance` (cosine similarity), kept per-hit in `signals`.

## Compatibility enforcement

- **Index version**: queryset is already pinned to the live
  `index_version` per document version (`scope._resolve_versions` →
  `pwanimate.services.coverage.live_index_version`). Staged/rolled-back index
  generations are invisible to retrieval.
- **Embedding model**: only chunks with `embedding_status='completed'` and a
  non-null `embedding` are eligible; `embedding_model` is recorded on every
  result's provenance. Mixed-model vectors within one generation are a
  lifecycle invariant from RAG-I01 (validation gate before activation).
- **Dimension safety**: `embed_query_safe` returns `None` on provider failure
  or dimension mismatch → semantic leg skipped, `degraded=['semantic']`.

## HNSW decision (measured, not assumed)

Brief §6: "Evaluate HNSW only when measured corpus size, latency and recall
justify it." Current state:

- Corpus is academic-document scale (hundreds–low thousands of chunks per
  authorized scope after doc-first narrowing), exact cosine over a bounded
  authorized set is already index-assisted (`vector` ops on filtered rows).
- RAG-I03 owns embedding scheduling; approximate filtered search additionally
  requires measuring recall **against authorized exact search** — deferred
  until corpus-size benchmarks (doc 12) show exact search is the bottleneck.
- **No recall guarantee is claimed for approximate search** anywhere in this
  layer; exact search is the correctness baseline.

## Degradation

Embedding provider failure → `embed_query_safe` → `None` → lexical-only
results + explicit `failed_embedding` gap in sufficiency. Never an exception
propagated to the caller, never fabricated vectors.

## Tests

- `SemanticLegTestCase.test_cosine_ordering` — nearer vector ranks first.
- `test_incomplete_embeddings_excluded` — pending/null embeddings excluded.
- `RetrievalIntegrationTestCase.test_semantic_failure_degrades_to_lexical`.
