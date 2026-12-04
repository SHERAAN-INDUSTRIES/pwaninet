# 17 — Acceptance Report

## Verdict: CONDITIONAL PASS

Core acceptance criteria are met with evidence; conditions are contractual
(SARA-C02 schemas pending) and evaluative (baseline comparison is
environment-noisy). Details below.

## Acceptance criteria

| Criterion | Status | Evidence |
|---|---|---|
| Authorized retrieval verified | PASS | Authz-first scope via `DocumentAccessPolicy`; 49-test suite incl. cross-user/private/unavailable/pin/revocation cases (doc 13, 15) |
| Document discovery + hybrid retrieval functional | PASS | `discovery.py` + lexical/semantic legs + RRF; capability `documents.discover/retrieve` exercised end-to-end |
| Exact source provenance preserved | PASS | Every result carries `content_hash`, `source_spans`, `index_version`, `embedding_model`, page/section provenance; `citations.resolve` resolves/stale/unavailable |
| Ordered traversal bounded + authenticated | PASS | Signed opaque cursors (HMAC, TTL, principal/scope/version binding); window/token/byte bounds; `partial`/`done`/gaps explicit |
| Retrieval quality vs frozen baseline | CONDITIONAL | 149 RAG-R04 queries × 6 variants on re-seeded corpus: hybrid beats legacy (+0.015–0.018 MRR, +0.02–0.03 passR@10); semantic-only strongest on clean corpus; absolute deltas carry environment noise vs RAG-R04's own DB (doc 12) |
| Failure + abstention explicit | PASS | `degraded` legs, `failed_embedding`/`budget_truncated` gaps, `insufficient`/`conflicting` sufficiency states; semantic outage → lexical-only verified |
| Canonical contract conformance | CONDITIONAL | SARA-C01 snapshot implemented + local endpoint published; SARA-C02 canonical schemas not on disk — 6 amendments proposed (doc 14) |
| Existing document functionality preserved | PASS | Legacy path flag-gated and untouched; `UnifiedRetrievalService` fallback on hybrid failure; system check clean |

## Safety constraints honored

- No push, merge, deploy, production migration, or corpus-wide re-index.
- RAG-I01 worktree untouched; branch based on its HEAD.
- RAG-R04 fixtures/results read-only; corpus re-seeded only into isolated
  `pwaninet_ragi02a`.
- Spark harness/context engine unmodified.
- ~8 GB resource envelope: bounded pools (60/leg), window caps, batch-4
  embeddings, no new infrastructure.

## Conditions for full PASS

1. SARA-C02 schema publication → serializer conformance pass.
2. RAG-R04 baseline re-run in this environment (or accepted noise margin)
   → close retrieval-quality criterion.
3. Founder approval for any merge/deploy.
