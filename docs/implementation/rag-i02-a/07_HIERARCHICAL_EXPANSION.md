# 07 — Hierarchical Evidence Expansion

`hybrid/expansion.py::expand_around(seeds, direction, window, max_items,
max_tokens, authorized_ids)` widens evidence around fused seed chunks without
returning whole documents.

## Expansion axes

| Direction | Behavior |
|---|---|
| `neighbors` / `both` | `prev_chunk_index`/`next_chunk_index` walk within the same `(document_version, index_version)` — ±`window` chunks per seed |
| `parent` | climbs `section_path`/`parent_section_key` metadata to include the parent section's representative chunks (definitions/derivation context) |
| `section` | all chunks sharing the seed's `section_path` |

Referenced source regions (`source_spans`, page bounds) are carried through
unchanged — expansion adds *chunks*, never rewrites provenance.

## Hard guarantees

- **Version-pinned**: every expanded chunk must match the seed's
  `document_version_id` **and** `index_version` — verified by test
  `test_expansion_never_crosses_index_version` (staged-generation chunks are
  unreachable).
- **Authorization-pinned**: `authorized_ids` filters expanded documents;
  expansion cannot escape the resolved scope.
- **Budgeted**: `max_items` (default `limit*2`) and `max_tokens` (service
  passes 6000) caps; overflow produces explicit `budget_truncated` gaps and
  `partial=True` — never silent truncation.

## Narrow-question guard

Seeds are the top fused hits only (`max(3, limit//2)`); expansion is opt-in
(`expand=True` on `documents.retrieve`) so a narrow query is not inflated
into a textbook dump. Returned expansion items are marked
`retrieval_mode='expanded'` in metadata, distinct from fused hits.

## Tests

- `ExpansionTestCase.test_neighbor_expansion_same_version` — ±1 neighbors
  included, ordered.
- `test_expansion_never_crosses_index_version` — old-generation chunks excluded.
- `test_expansion_budget` — item/token caps produce bounded output + gaps.
- `CapabilityTestCase.test_expand_neighbors` — `documents.expand` contract.
