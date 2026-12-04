# 15 — Acceptance Report

**Verdict: PASS** (with noted conditions — see below)

Branch `feat/sara-document-intelligence`, worktree
`/home/zayne/projects/pwaninet-rag-i01`. All work local; nothing pushed,
merged, deployed, or re-indexed corpus-wide.

## Acceptance criteria

| Criterion | Status | Evidence |
|---|---|---|
| Zero silent embedding truncation in the new pipeline | ✅ | `spark_vector` STRICT_INPUT rejects oversized inputs (HTTP 400); chunker_v2 splits losslessly within measured budget; `validate_embedding_input` before submission; `test_rag_i01.py` TokenBudget/ChunkerV2 suites |
| Exact extracted-source span accounting | ✅ | `source_offsets`, `content_sha256`, per-element provenance; lossless-split tests (`"".join(pieces)==text`) |
| Every expected page accounted for | ✅ | `DocumentCoverageManifest` mutually-exclusive per-page outcomes; `record_extraction`/`reconcile` |
| OCR failures and unsupported regions explicitly recorded | ✅ | `failed_pages`/`uncertain_regions`/`scanned_pages`/`ocr_pages` manifest fields; `embedding_eligible=False` gap flagging |
| Versioned indexes activate atomically | ✅ | single-transaction activation in `activate_index`; staged chunks `is_active=False` until publish |
| Interrupted indexing can recover safely | ✅ | `_RESUMABLE_STATES`, idempotent `stage_index` (reuses in-flight generation), `select_for_update` concurrency guard |
| Existing access policies remain enforced | ✅ | no new read path; retrieval unchanged; staged indexes invisible by construction |
| Migration and rollback tests pass | ✅ | additive migrations `documents/0023`, `pwanimate/0043`; reverse-migration verified; lifecycle/rollback tests pass |
| Legacy document functionality remains operational | ✅ | `index_version=0` path untouched; legacy `documents/` search preserved; `manage.py check` clean |

## Test summary

`pwanimate.tests.test_rag_i01`: **27/27 PASS** (~26 s on isolated
`pwaninet_ragi01`). Details in doc 13.

## Conditions (non-blocking)

- **CONDITIONAL elements:** SARA-C01 contract snapshot absent → wire
  serializers deferred (doc 12); production-scale migration needs a window
  for the stored-generated-column rewrite (doc 09); corpus re-index requires
  founder approval + RAG-R04 coordination (doc 08 runbook ready).
- Extraction fidelity is **heuristic** — the manifest correctly disclaims
  that coverage ≠ semantic accuracy.

## Explicitly not done (per brief)

No deployment, production migration, corpus-wide re-indexing, merge to main,
or push — all await founder approval.
