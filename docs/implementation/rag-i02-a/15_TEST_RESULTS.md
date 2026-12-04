# 15 — Test Results

## Command

```
cd /home/zayne/projects/pwaninet-rag-i02a
DB_NAME=pwaninet_ragi02a DB_HOST=127.0.0.1 \
  /home/zayne/projects/pwaninet/venv/bin/python manage.py test \
  pwanimate.tests.test_rag_i02a --settings=pwaninet.settings.local --keepdb
```

## Result: 49/49 PASS (1200s, isolated test DB `test_pwaninet_ragi02a`)

Final full-suite run after all fixes: `Ran 49 tests ... OK`.

## Coverage map

| Area | Tests |
|---|---|
| Cursors | roundtrip, tamper, binding mismatch, kind mismatch, expiry (5) |
| Authorization scope | public/private/unavailable/explicit-pin/version-pin (5) |
| Lexical leg | FTS terms, identifier exact fallback, math symbols (3) |
| Semantic leg | cosine ordering, incomplete-embedding exclusion (2) |
| Fusion | RRF combine, k configurable, no raw-score mixing (3) |
| Discovery | title rank, personalization cap, ambiguity (3) |
| Expansion | neighbors, index-version isolation, budget gaps (3) |
| Traversal | windowed resume, tamper, principal binding, unauthorized sanitize, page range, version pinning (6) |
| Sufficiency | empty→insufficient, strong→sufficient (2) |
| Capabilities | retrieve bundle, identity rejection, cross-user oracle, list, discover, resolve ambiguity, structure, traverse, inspect error, citations unavailable+roundtrip, expand, coverage (13) |
| Integration | end-to-end hybrid, semantic-failure degrade, lexical-only, abstention (4) |

## Notable bugs found & fixed during testing

1. `SearchVectorField` has no `__search` lookup → FTS leg now emits
   `search_vector @@ websearch_to_tsquery('english', %s)` via `RawSQL`
   (verified GIN `Bitmap Index Scan on docchunk_sv_gin`).
2. Cursor kind `'trv'` contains `'v'` → head parsing now matches longest
   known kind prefix.
3. `require_indexed=True` default hid unembedded chunks from lexical leg →
   service passes `require_indexed=False` (semantic leg self-filters).
4. Traversal cursor state indexed dict-style into ORM objects → fixed to
   chunk attributes; item ref uses contract `ev:` id.
5. `$`-wrapped math exact-match now also tries the stripped variant.

## Regression note

Suite exercises real Postgres FTS/pgvector — runtime ~20 min on the dev box;
primarily authorization + leg queries. No mocks of the database layer.
