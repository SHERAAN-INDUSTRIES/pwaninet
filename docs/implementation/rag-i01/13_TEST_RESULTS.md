# 13 — Test Results

Suite: `pwanimate/tests/test_rag_i01.py` — 27 tests.
Command:

```bash
cd /home/zayne/projects/pwaninet-rag-i01
DB_NAME=pwaninet_ragi01 DB_HOST=127.0.0.1 \
  /home/zayne/projects/pwaninet/venv/bin/python manage.py test \
  pwanimate.tests.test_rag_i01 --settings=pwaninet.settings.local -v 1
```

## Coverage by area

| Area | Tests | Result |
|---|---|---|
| Token budget (real tokenizer, verified 508 budget, lossless split, boundary, unicode/math/code) | `TokenBudgetTestCase` (6) | PASS |
| Chunker v2 (typing, hierarchy, index_version, overlap metadata, oversize split/flag, content hash) | `ChunkerV2TestCase` (7) | PASS |
| Selective OCR (scan detection, blank vs scanned, engine-missing gap, fake-engine provenance, disabled flag) | `SelectiveOcrTestCase` (5) | PASS |
| Lifecycle (stage, idempotent re-stage, full lifecycle→publish, activation blocked on incomplete embeddings, manifest reconciliation) | `LifecycleTestCase` (5) | PASS |
| Lexical index (generated tsvector populated, FTS match, math preserved in content, GIN index) | `LexicalIndexTestCase` (4) | PASS |

**Final: 27/27 PASS** (see doc 15 for the acceptance mapping).

## Defects caught & fixed during testing

1. `DocumentFile` fixture missing NOT NULL `size_bytes`/`uploaded_by` — test setup fix.
2. Token-offset boundary drift (±1 token) → added post-verify shrink loop in
   `split_text_by_token_budget`; whitespace/punctuation gaps at piece
   boundaries now assigned to the preceding piece for true lossless join.
3. `'simple'` tsvector config didn't match Django's config-less
   `plainto_tsquery` → switched generated column to `'english'` (matches the
   existing `documents` search convention); test asserts stemmed lexeme.
4. `stage_index` re-stage allocated a fresh `index_version` instead of
   resuming the in-flight manifest → now reuses resumable-state generation.

## Environment

- Postgres 18.6 (`pwaninet_ragi01`), pgvector + amcheck present.
- Real tokenizer verified: `embedding budget verified: {max_length: 512,
  special_tokens: 2, prefix_tokens: 2, content_budget: 508, exact: True}`.
- `manage.py check`: 0 issues.
