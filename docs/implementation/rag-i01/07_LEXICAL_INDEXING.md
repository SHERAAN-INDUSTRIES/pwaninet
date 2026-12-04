# 07 — Lexical Indexing

## Decision

Add a **database-generated `tsvector` column** on `DocumentChunk` rather than a
maintained `SearchVector` field or a separate search table:

- `GeneratedField` computes `to_tsvector('english', COALESCE(content,''))` on
  every write — zero application-side drift, always consistent with `content`.
- `db_persist=True` stores it; a `GinIndex` (`docchunk_sv_gin`) accelerates
  `@@` lookups.
- Chosen config `'english'` to match the existing `documents` search
  convention (`documents/services/search_service.py` uses
  `SearchVector(..., config='english')` throughout). Verified empirically: an
  earlier `'simple'` draft did **not** match Django's
  `plainto_tsquery(<term>)` output (which carries no regconfig and resolves
  via `default_text_search_config`) — the mismatch was caught by test and
  corrected.

## Schema (migration `pwanimate/0043`)

- `search_vector` GeneratedField → stored `tsvector`.
- `GinIndex(fields=['search_vector'], name='docchunk_sv_gin')`.
- `index_version` column + re-scoped unique constraint (same migration).

Verified in DB:

```
search_vector tsvector generated always as
  (to_tsvector('english'::regconfig, COALESCE(content,''))) stored
index docchunk_sv_gin ... gin (search_vector)
```

## Query path

```python
DocumentChunk.objects.filter(
    search_vector=SearchQuery('term', config='english', search_type='plain')
)
```

generates `search_vector @@ plainto_tsquery(...)` — confirmed against the live
DB (`exists → True`). Query plans use the GIN index.

## Independence guarantees

- `content` keeps the **exact** extracted text — Unicode math, symbols,
  whitespace — untouched.
- `search_vector` is a *derived* representation for lexical retrieval only;
  it does not feed embeddings and does not change ranking.
- `is_active`/`index_version` still gate visibility, so staged chunks are not
  lexically searchable until publish.

## Migration safety

- Additive only: new column (generated → stored), new index, new
  `index_version` column, constraint re-scope.
- `GENERATED ... STORED` rewrites the table once on apply (bounded by table
  size; measure on large installs — see doc 09).
- Reversible: `migrate pwanimate 0042` drops column/index/constraint cleanly
  (verified on the isolated DB).

## Tests

`LexicalIndexTestCase` — generated column populated, `search_vector`
full-text match works, `content` preserved byte-exact for math symbols,
index present in `_meta`.
