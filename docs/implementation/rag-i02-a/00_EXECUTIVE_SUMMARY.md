# RAG-I02-A — Executive Summary

## Mission

Implement Vasto's permission-aware hybrid document retrieval capability layer
for SARA: authorized candidate retrieval, lexical + semantic legs, RRF fusion,
hierarchical evidence expansion, ordered traversal, and canonical capability
adapters — on top of the RAG-I01 document-intelligence index, without rebuilding
the document repository.

## Branch / worktree

- Worktree: `/home/zayne/projects/pwaninet-rag-i02a`
- Branch: `feat/sara-hybrid-retrieval`
- Base: `feat/sara-document-intelligence` @ `ac80e2f` (RAG-I01) — the I01
  worktree was not modified.
- Isolated DB: `pwaninet_ragi02a` (+ auto `test_pwaninet_ragi02a`).

## What was built

| Area | Implementation |
|---|---|
| Authorization-first scope | `pwanimate/retrieval/hybrid/scope.py` — every candidate set starts from `DocumentAccessPolicy.authorized_documents()`; explicit-document pins intersect with authorization; unauthorized pins land in `excluded_document_ids` (no existence oracle). |
| Lexical leg | `hybrid/legs.py::lexical_leg` — RAG-I01 `search_vector` FTS (`websearch_to_tsquery`) + exact-match/symbol fallback (`__icontains` on raw content for identifiers, math, code tokens FTS cannot represent). |
| Semantic leg | `hybrid/legs.py::semantic_leg` — scoped exact cosine via pgvector `CosineDistance`, pinned to live `index_version` and recorded `embedding_model`; incomplete embeddings excluded. HNSW deferred (see 05/12). |
| Fusion | `hybrid/fusion.py` — Reciprocal Rank Fusion, `k=60` default (configurable per call), rank-only (no raw-score mixing), per-leg rank provenance retained, dedupe + bound, **no rigid per-document cap**. |
| Document discovery | `hybrid/discovery.py` — title/author/edition/unit signals + cheap leg aggregations; personalization capped at `PERSONALIZATION_CAP` (0.05) and additive-only. |
| Evidence expansion | `hybrid/expansion.py` — ±N neighbors, parent-section walk, budgeted by items/tokens, pinned to same `(document_version, index_version)`. |
| Ordered traversal | `hybrid/traversal.py` + `hybrid/cursors.py` — deterministic section-ordered windows, HMAC-signed opaque cursors bound to principal/app/scope/pinned versions, TTL, tamper/expiry/kind checks. |
| Sufficiency | `hybrid/sufficiency.py` — structured `SufficiencyResult` (state, unresolved, conflicts, coverage, gaps); abstention is explicit, never fabricated. |
| Capabilities | `pwanimate/retrieval/capabilities/` — `documents.list/discover/resolve/retrieve/coverage/structure/traverse/expand/inspect` + `citations.resolve`; envelope per SARA-C01; server-derived identity; forbidden payload keys rejected. |
| HTTP surface | `POST /api/pwanimate/sara/capabilities/<capability>/` (`pwanimate/api/sara_capabilities.py`), IsAuthenticated, feature-flagged. |
| Legacy path | `UnifiedRetrievalService` hybrid branch delegates to `HybridRetrievalService` only when `PWANIMATE_HYBRID_RETRIEVAL_ENABLED=1` (default on; `=0` restores legacy byte-for-byte). Semantic/lexical modes untouched. |

## Key decisions (evidence-backed)

- **Doc-first discovery + passage fallback**: RAG-R04 measured doc-first as the
  strongest discovery variant (+10pt pass@R10 vs. corpus-wide). Implemented as
  default (`doc_first=True`); corpus-wide remains available.
- **RRF k=60**: adopted from RAG-R03 proposal; kept configurable (`rrf_k`
  parameter) pending the evaluation matrix in doc 11.
- **Exact cosine, not HNSW**: correctness baseline per brief §6; HNSW only when
  corpus size/latency measurements justify (doc 12).
- **Rank-only fusion**: lexical FTS scores and cosine distances are
  incomparable; RRF consumes ranks only (test `test_no_raw_score_mixing`).

## Verification status

- `pwanimate.tests.test_rag_i02a`: **49/49 PASS** (doc 15).
- Evaluation vs RAG-R04 frozen baseline: 149 queries, 6 variants — hybrid
  beats legacy (+0.015–0.018 MRR, better passR@10); full table doc 12.
- No production deployment, push, merge, or corpus re-index performed.

## Conditions / open items

- SARA-C02 canonical schemas are not on disk; adapters target the SARA-C01
  snapshot (`Spark-sara-c01`). Proposed contract amendments listed in doc 14.
- `documents.inspect` returns explicit capability errors for unsupported modes
  (no VLM inspection implemented in this phase).
- RAG-I03 caching/embedding scheduling interfaces not yet consumed — hooks are
  isolated in `legs.embed_query_safe` and the capability envelope.
