# 02 — Tokenizer-Aware Chunking

## Problem

The legacy `StructureAwareChunker` sized chunks with `estimate_tokens()` — a
characters-per-token heuristic. The real embedding input is

```
"passage: " + [optional academic context prefix] + content + <s></s>
```

encoded by the multilingual-e5-base SentencePiece tokenizer with
`max_length=512`. Prefixes cost ~2 tokens, specials 2 → **content budget ≈ 508
tokens**, but this is *measured at runtime*, never hardcoded (the brief forbids a
universal constant).

## Implementation

### `pwanimate/ai/embeddings/token_budget.py` (new)

- `EmbeddingTokenCounter` — loads the **actual** `tokenizer.json` shipped with
  spark_vector (`PWANIMATE_EMBEDDING_TOKENIZER_PATH` override, default
  `spark_vector/assets/tokenizer.json`) via the `tokenizers` library. No
  transformers dependency required.
- On init it **verifies the budget empirically**: encodes probe strings, counts
  prefix tokens, special tokens, and computes `content_budget` — logged as
  `embedding budget verified: {max_length, special_tokens, prefix_tokens,
  content_budget, exact: True}`.
- `content_tokens(text)` — token count attributable to content after removing
  specials and the measured passage-prefix cost.
- `embedding_input_tokens(text)` — full input size including prefix + specials
  (the number spark_vector validates against `max_length`).
- `validate_embedding_input(text)` — raises if the complete input would exceed
  the model limit (used before submission).
- `split_text_by_token_budget(text, budget)` — **lossless** splitter:
  - Encodes once with `add_special_tokens=False` and uses token offsets.
  - Greedy token windows; prefers sentence/paragraph boundaries inside the
    window (`_prefer_boundary`).
  - **Post-verifies each piece with `content_tokens()`** — the same measure the
    validator uses — absorbing ±1-token drift from prefix tokenization.
  - Boundary gaps (whitespace/punctuation uncovered by token offsets) are
    assigned to the preceding piece, so `"".join(pieces) == text` exactly;
    leading/trailing whitespace is preserved.
  - Falls back to a verified char-window splitter if offsets are unusable.

### `pwanimate/ingestion/chunker_v2.py` (new)

`chunk_document_v2(document_version)` → `ChunkingResult`:

- Emits `ChunkData` with `index_version`, `pipeline_version`
  (`rag-i01-v1`), `chunking_config_version` (`tokenizer-aware-v1`),
  `source_offsets` (element/page provenance), `embedding_eligible`, and
  `prev_chunk_id`/`next_chunk_id` links.
- Buffers prose elements up to the measured token budget; oversized structured
  elements (equations, tables, code) are split via `split_text_by_token_budget`
  and marked `oversize_split: True` in metadata.
- Elements that cannot be safely represented are flagged
  `embedding_eligible=False` + explicit gap metadata — never silently dropped.
- Intentional overlap is **recorded separately** in chunk metadata
  (`overlap.intentional`, `overlap.source`) — distinct from content.
- Preserves ordering, whitespace, and emits per-chunk `content_sha256`.

### `DocumentChunk` model additions

- `index_version` (PositiveIntegerField, default 0 = legacy live index).
- Unique constraint re-scoped to `(document_version, index_version,
  chunk_index)` — additive, reversible.
- New `chunk_type` choices: `list`, `equation`, `figure`, `caption`,
  `unknown`, `unsupported`.

## Tests (`pwanimate/tests/test_rag_i01.py`)

- `TokenBudgetTestCase` — real tokenizer loaded, budget verified `exact: True`,
  `content_tokens`/`embedding_input_tokens` consistent.
- `test_split_lossless` — `"".join(split_text_by_token_budget(text)) == text`
  for long synthetic content including math/code.
- `test_long_paragraph_split_within_budget` — every emitted piece ≤ 508
  content tokens (regression for the observed ±1 prefix-drift boundary).
- `ChunkerV2TestCase` — hierarchy preserved, `index_version` stamped,
  `test_overlap_recorded_explicitly`, oversized elements split/flagged,
  `content_sha256` stable.

## Reproduction

```bash
cd /home/zayne/projects/pwaninet-rag-i01
DB_NAME=pwaninet_ragi01 DB_HOST=127.0.0.1 \
  /home/zayne/projects/pwaninet/venv/bin/python manage.py test \
  pwanimate.tests.test_rag_i01.TokenBudgetTestCase \
  pwanimate.tests.test_rag_i01.ChunkerV2TestCase \
  --settings=pwaninet.settings.local -v 2
```
