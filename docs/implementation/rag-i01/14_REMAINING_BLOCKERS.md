# 14 — Remaining Blockers & Open Items

## Blockers

1. **SARA-C01 interface snapshot unavailable.** Not present in pwaninet or the
   Spark reference repo at implementation time. Internal types are contract-
   ready (see doc 12) but the wire serializers are intentionally deferred until
   the authoritative snapshot lands. **Owner:** SARA-C01 / Boss Ramsey.
2. **OCR engine coverage.** Only the configured Ollama vision provider is
   available on this machine; tesseract is absent. Pages needing OCR when no
   engine is reachable are recorded as explicit gaps (correct behavior), but
   real scanned-document fidelity depends on the Ollama model being deployed.
   **Owner:** ops / Boss Ramsey.

## Open items (not blockers, need decisions)

3. **Large-table migration window.** `search_vector` is a STORED generated
   column → table rewrite + ACCESS EXCLUSIVE lock on apply. Fine at dev scale;
   needs a maintenance window or `CONCURRENTLY` GIN strategy on production.
   **Owner:** whoever schedules the production migration.
4. **Corpus re-index approval.** The controlled runbook exists (doc 08) but
   executing it against shared dev/prod DBs requires founder approval and
   coordination with RAG-R04 for embedding-worker load.
5. **Retrieval cutover.** New `index_version≥1` chunks are produced but the
   live retrieval path still reads `index_version=0`. Flipping retrieval to
   pin a manifest-published generation is a deliberate follow-up (out of scope:
   "do not change production retrieval ranking in this assignment").
6. **`transformers` absent.** Token accounting uses `tokenizers` directly —
   correct and lighter, but if the embedding service's tokenizer assets change
   format, `PWANIMATE_EMBEDDING_TOKENIZER_PATH` must point at the new file.

## Known limitations (accepted)

7. **Heuristic classification.** `classify.py` types elements by patterns; it
   will miss unconventional formatting (→ `UNKNOWN`/`UNCERTAIN`, never
   fabricated). Acceptable for coverage accounting; semantic accuracy is a
   separate concern the manifest explicitly disclaims.
8. **Overlap is metadata-only.** Intentional overlap is recorded, not used to
   merge/dedupe content — preserves losslessness.
9. **`estimate_tokens` legacy path retained.** `chunker.py` is unchanged for
   the legacy `index_version=0` path; `chunker_v2` is the new pipeline. Both
   coexist until cutover.
