# 04 — Lexical Retrieval

`hybrid/legs.py::lexical_leg(qs, query, limit=50)` runs over the authorized,
version-pinned chunk queryset only.

## Primary path — PostgreSQL FTS (RAG-I01 index)

- Uses the generated `DocumentChunk.search_vector` (`tsvector`, `english`
  config, GIN-indexed — built in RAG-I01 migration `pwanimate.0043`).
- Query side: `SearchQuery(websearch_to_tsquery)` matching the same `english`
  configuration, ranked by `SearchRank` (ts_rank_cd).
- Verified with `EXPLAIN` on the isolated DB: the GIN index is used for the
  `@@` predicate (see doc 12 for the captured plan).

## Fallback path — exact / symbol-aware matching

PostgreSQL FTS is **not** sufficient for mathematics, code identifiers and
exact phrases (stemming destroys `λ_max`, `Cramers_rule`, `matrix_A`; the
`simple`-vs-`english` config mismatch also silently drops matches). The leg
therefore adds a bounded exact-match pass:

- Extract "exact terms" — tokens containing `_`, digits+symbols, `$…$`,
  camelCase/snake_case identifiers, and quoted phrases.
- `content__icontains` OR-query over those terms (parameterized, bounded by
  `limit`), scored below FTS hits but above nothing — they fill recall gaps
  FTS cannot represent.
- Hits carry `signals['exact_match']=True` for diagnostics.

This stays inside Postgres — no Elasticsearch or external cluster, per brief.

## Bounds

- Candidate pool `DEFAULT_POOL=60` per leg; `limit` clamped ≤ 50 at service.
- Both passes are single queries (no N+1); exact fallback only runs terms the
  FTS query did not already surface, deduped by chunk pk.

## Tests

- `LexicalLegTestCase.test_fts_finds_terms` — natural-language FTS hit.
- `test_exact_fallback_for_identifiers` — `Cramers_rule`, `PV=nRT` found via
  exact path with `exact_match` signal.
- `test_math_symbols_exact` — `$\lambda_{max}$` retrievable.
- `RetrievalIntegrationTestCase.test_lexical_only_mode`.
