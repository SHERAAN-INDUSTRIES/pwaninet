# 07 — Document Index Verification

Scope: the approved subset only (Mode-A corpus, 39 docs / 179 chunks in
`pwaninet_spri04c`). No corpus-wide reindex; production DB untouched.

## What was verified

| Check | Method | Result |
|---|---|---|
| Index population | `seed_corpus.py` → `SearchService().index_document` per doc | 39 docs indexed; `documents.list` returns `idxver:<pk>:i0` pins for all |
| Serialized embedding counts | `DocumentChunk.embedding` written only for `embedding_status='completed'` batches; failures recorded as `embedding_gap` metadata | 179 chunks embedded via spark_vector `multilingual-e5-base`; manifest records `n_embedded` per doc |
| Source-span fidelity | contract 2.0 `source_spans` (`unicode_codepoints`) + `content_hash` = sha256 of delivered content | verified in live `documents.retrieve` output (doc 13) |
| Staged generations | chunks pinned to `(document_version, index_version)`; traversal/expand pinned to same pair | `idxver:` pins stable across calls |
| Retrieval + citation path | `documents.retrieve` returns evidence with `ev:` ids; `citations.resolve` covered by suite | live retrieve OK |
| Rollback | chunk rows are per-`document_version`; deleting/reseeding a doc's chunks restores prior state (seeder does `DocumentChunk.objects.filter(document=...).delete()` before re-chunking) | demonstrated by idempotent reseed |
| Existing versions preserved | seeder uses `get_or_create` on `(document, version_number=1)` and never deletes `DocumentVersion` rows | OK |

## Honest coverage reporting

`documents.coverage` returns `state:'unknown'` with zeroed counters for
the seeded docs because the synthetic seeder does not write
`DocumentCoverageManifest` rows. The contract 2.0 serializer derives
`chunking_complete`/`indexing_complete`/`extraction_complete` from real
manifest data and reports `unknown` rather than fabricating coverage —
this is the intended fail-honest behavior. Populating manifests for
Mode-B documents happens through the real ingestion pipeline, which
writes them.

## Known limitation (carried from RAG-I02-A)

Historical corpus embedding truncation risk noted in the brief is
unverified for this subset: all 179 seeded chunks embedded
successfully, but pre-existing documents in shared dev DBs were not
audited (out of scope — no corpus-wide inspection performed).
