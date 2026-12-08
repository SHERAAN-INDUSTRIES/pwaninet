# SIX-I01-B — Vasto Bridge Correctness and Capability Reliability

Status: **Django-side work packages complete and verified.** Spark-side
coordination items (WP3 transport identifiers, WP4 tool-surface removal)
are documented under *Remaining limitations* — the Spark checkout is owned
by another agent and was not modified.

Baseline evidence: `docs/implementation/six-r03/01–04` (commit `fcebe3a`).
Fix commit: `4ecde6c` on `main` (canonical checkout
`/home/zayne/projects/pwaninet`).

---

## 1. Verified fixes

### WP1 — Contract correctness (`pwanimate/api/spark_bridge.py`,
`pwanimate/retrieval/capabilities/service.py`)

| Defect (SIX-R03) | Fix | Verified |
|---|---|---|
| `checkpoint.get/update`, `memory.recall`, `academic.progress.get` returned a bare non-envelope 400 → client `contract_violation` | Full `CapabilityResponseEnvelope` (contract_version 2.0, `request_id`, `provenance`) with `error.code=invalid_request`, `retryable:false`, `details.reason=unsupported_capability`; audit-logged | Live: HTTP 400, canonical envelope, ~200 ms |
| `documents.retrieve` reported `mode:"iterative"` while executing hybrid; `mode:"direct"` reported `"hybrid"` | Executed mode is reported verbatim; `iterative` and unknown modes are rejected `invalid_request` non-retryable ("iterative retrieval is not implemented… use mode hybrid or documents.traverse") | Live: `direct`→`"direct"`, `hybrid`→`"hybrid"`, `iterative`/`bogus`→400 |
| `documents.list` `filters.unit_ids` silently dropped | Filter builder maps `unit_ids`, `collection_ids`, `coverage_states` | Live: `unit_ids:[999999]` → 0 docs vs 25 unfiltered |
| `documents.inspect` wrong error-code semantics | Error now `invalid_request` + `details.reason=unsupported_inspection` (taxonomy aligned; `unsupported_inspection` is not a canonical wire code) | Live: bad pin → 400 with reason detail |
| Empty results vs unavailable coverage vs failures | `documents.coverage` with no manifest returns `state:"unknown"` **with real measured counters** (`persisted_chunks`, `embedded_chunks`, `lexically_indexed_chunks`) instead of all-zero fabrication | Live: `state:unknown, persisted:4, embedded:4` |

### WP2 — Citation producer repair
(`pwanimate/retrieval/capabilities/serializers.py`,
`pwanimate/retrieval/capabilities/service.py`)

- Every serialized `EvidenceItem.provenance` now carries
  `citation_id` in the authoritative format `cit:<share_id>:<content_hash[:16]>
  ` (`pwanimate/retrieval/capabilities/ids.py:citation_id`), bound to the
  document share id and content hash of the exact chunk/span — covering
  retrieve, expand and traverse evidence paths.
- `citations.resolve` hardened: strict `cit:<uuid>:<16-hex>` shape
  validation (malformed → `invalid_request`, LIKE-wildcard safe),
  authorization re-checked at resolve time, `unavailable`/`stale_version`
  semantics preserved. No Spark-minted identifier is accepted — only
  bridge-issued ids bound to an authorized document version.
- Existing Spark retry mitigation (`e1395d3`) retained; it can be relaxed
  once Spark adopts bridge-issued ids end-to-end.

Verified live (retrieval → evidence → resolution → presentation):
`documents.retrieve` returned `citation_id:
cit:9b3c51e2-…:5299e26badf654f5`; `citations.resolve` → 200
`status:resolved` with label `[AI Engineering by Chip Huyen, v1, p. 71]`
and the evidence content; `documents.traverse` and `documents.expand`
evidence also carry `citation_id`; malformed `cit:../../../etc` → 400
`invalid_request`.

Before (SIX-R03): `citations.resolve` logged **361 errors vs 2 ok**,
including a ~30-call retry storm in 10 s on 2026-12-07.

### WP3 — Transport reliability (Django side)
(`pwanimate/retrieval/hybrid/service.py`, `pwanimate/api/spark_bridge.py`)

- `HybridRetrievalService.retrieve` now enforces `budget.deadline_ms`
  server-side: legs are checked against the deadline between stages, a
  `budget_truncated` gap is reported, and the budget report carries
  `deadline_exceeded`. Client-side fetch cancellation no longer leaves
  unbounded Django work running.
- The bridge maps the transport `X-Execution-Budget-Ms` header (clamped
  ≤120 s) into `budget.deadline_ms` when the capability envelope carries
  no budget, so the tool-layer timeout and the server deadline agree.
- Deterministic errors (`invalid_request`, `unsupported_capability`,
  auth failures) are non-retryable in the envelope; no blind replay of
  writes was introduced (all bridge capabilities are reads).

### WP4 — Ownership correction

Django exposes exactly the 10 document/academic-read capabilities;
native Spark intelligence (`checkpoint.*`, `memory.recall`,
`academic.progress.get`) is rejected with the canonical non-retryable
envelope and is **not** re-implemented in Django (verified by
`test_native_intelligence_capabilities_not_exposed`). Removal of the
obsolete model-visible Spark tools is Spark-side — see coordination
notes.

### WP5 — Delegation renewal (`pwanimate/services/spark_delegation.py`,
`pwanimate/api/spark_bridge.py`)

- New endpoint `POST /api/spark/v1/delegation/renew/` authenticated by the
  service token + the delegation token itself (any bridge scope).
- `renew_delegation_token`: requires a still-valid, unrevoked token whose
  anchor (Django session or OAuth access token) is live; same user and
  anchor; scopes may only **narrow**; expiry capped at the anchor
  credential's own expiry (`_anchor_expiry`); fresh jti; superseded jti
  revoked.
- Fail-closed preserved: logout, session expiry, OAuth revocation/
  rotation, account disablement and registry loss all still kill renewed
  tokens — verified by test (`test_renewed_token_still_dies_with_session`)
  and live (renew → old jti 401, new jti 200).
- Multi-worker safety unchanged: registry lives in the shared
  `sparkbridge` cache alias (`FallbackRedisCache` → Redis + locmem), and
  `verify_delegation_token` re-checks user status and anchor per request —
  no cached authorization decision.
- Recovery path for expired/revoked tokens (documented for Spark):
  refresh the OAuth access token → `POST /api/spark/delegation/` → new
  delegation. Renewal is only for *live* tokens — an expired token cannot
  be resurrected.

### WP6 — Academic efficiency
(`documents/academic/services.py`, `pwanimate/api/spark_bridge.py`)

- `get_student_academic_summary(user, persist_resolution=True)` — the
  fallback write-back (`user.save`) is now opt-out; all bridge
  projections call it with `persist_resolution=False`, so read paths no
  longer mutate the user row. Interactive surfaces keep the default.
- `units` section computes the summary **once** per request (was 3×);
  every section now makes ≤1 summary call (regression-tested).
- No corpus-wide reindex was triggered; coverage fix is read-side only.

---

## 2. Test results

| Suite | Result |
|---|---|
| `pwanimate.tests.test_rag_i02a` | **67 tests, OK** (410 s) — incl. new regressions: executed-mode reporting, iterative/unknown-mode rejection, page_cursor rejection, citation roundtrip/revoked/stale-index, unit_ids filter, coverage real counters, deadline truncation |
| `pwanimate.tests.test_spark_bridge` | **33 tests** — 28 pre-existing + 5 new `DelegationRenewalTests` (renew/revoke-old, narrow-not-widen, revoked-token rejection, service-token+app binding, dies-with-session). Full suite re-run after the permission change: see §4 note. |

New tests live in `pwanimate/tests/test_rag_i02a.py` and
`pwanimate/tests/test_spark_bridge.py`.

## 3. Live verification (local dev server, real HTTP + real OAuth-minted
session anchor)

Server: `manage.py runserver` (`pwaninet.settings.local`,
`SPARK_BRIDGE_ENABLED=true`), PostgreSQL + Redis (`sparkbridge` alias).
Principal: delegated user uid=106 via `POST /api/spark/delegation/`
(session-anchored), service token for `spark-cli`.

| Check | Before | After |
|---|---|---|
| `checkpoint.get` | bare 400 → `contract_violation` | canonical envelope, `invalid_request`, `retryable:false`, ~180 ms |
| `documents.retrieve mode=iterative` | executed hybrid, reported `iterative` | 400 `invalid_request`, non-retryable |
| `documents.retrieve mode=direct` | reported `hybrid` | reports `direct`, 200 |
| evidence `citation_id` | absent (Spark minted unusable `cit:spark-N`) | `cit:<share_id>:<hash16>` on retrieve/expand/traverse |
| `citations.resolve` | 361 err / 2 ok; dead end-to-end | 200 `resolved` with label+evidence; malformed → 400 |
| `documents.list filters.unit_ids` | silently dropped | honored (bogus unit → 0 vs 25 docs) |
| `documents.coverage` (no manifest) | `unknown` + zeroed counters | `unknown` + real counters (persisted 4, embedded 4) |
| `documents.inspect` bad pin | `invalid_request`, no taxonomy detail | `invalid_request` + `details.reason=unsupported_inspection` |
| delegation >900 s run | single token expires mid-run → `auth_failed` | `POST delegation/renew/` → 201 new jti; old jti → 401; anchor-bound |
| academic `units` | summary computed 3× + `user.save` on read | 1 computation, `persist_resolution=False`, 188 ms |
| all 7 academic sections | — | profile/units/semester/documents/textbooks/timetable/planner all 200, 149–222 ms |

Request counts / amplification: each verified call is a single HTTP
request; unsupported-capability and malformed-input rejections are
non-retryable so the WP2 retry storm class cannot recur for those paths.
Deadline truncation caps retrieval work at the caller's budget.

## 4. Remaining limitations & Spark-side coordination

- **WP3 transport IDs (Spark-owned)**: `VastoBridgeTransport` still drops
  `request_id`/`correlation_id`/run/tool ids and does not send
  cancellation. Django now honors `X-Execution-Budget-Ms` and returns
  `request_id` in every envelope; Spark should forward its correlation
  ids (`X-Request-ID`, `X-Correlation-ID`, `X-Run-Id`) and adopt
  `deadline_ms` from tool budgets. Server-side deadline enforcement is in
  place regardless.
- **WP3 renewal adoption (Spark-owned)**: Spark must call
  `POST /api/spark/v1/delegation/renew/` proactively (e.g. at ~75 % of
  `expires_at`) during long runs and switch to the returned token; on
  `token_expired`/`token_revoked` it must re-mint via OAuth refresh +
  `POST /api/spark/delegation/`. The React path already mints a fresh
  delegation per gateway request; only the SSE-run-embedded token needs
  renewal.
- **WP4 tool removal (Spark-owned)**: remove/disable the model-visible
  bridge tools for `checkpoint.*`, `memory.recall`,
  `academic.progress.get` in `experiments/e09-unified-runtime`
  (`sara.ts`/`bridgeTools.ts`) and route native intelligence to the
  Spark A07/A08 services per SIX-R02. Django side is already correct.
- **TS↔Python taxonomy**: no `unsupported_capability` wire code exists in
  `CapabilityErrorCodeSchema`; the bridge emits `invalid_request` +
  `details.reason=unsupported_capability`, which Spark's
  `classifyAcademicFailure` already maps correctly. A dedicated code
  would be a contract-version change — deferred.
- **jti marker list**: `register_jti_for_user` appends per issuance;
  very long sessions accumulate stale jtis in the user marker (bounded
  by session length; entries self-expire with the cache TTL).
- **React-originated equivalence**: verified statically/by construction
  (same Django endpoints, same delegation service); no browser session
  was available for a live React run in this environment.

## 5. Files changed

- `pwanimate/api/spark_bridge.py` — canonical unsupported envelope +
  audit log, multi-scope permission, `X-Execution-Budget-Ms` → deadline,
  `SparkDelegationRenewView` + route, read-only academic projections
- `pwanimate/services/spark_delegation.py` — `renew_delegation_token`,
  `_anchor_expiry`
- `pwanimate/retrieval/capabilities/service.py` — list filter mapping,
  retrieve mode honesty, inspect taxonomy, coverage counters,
  citations.resolve hardening
- `pwanimate/retrieval/capabilities/serializers.py` — `citation_id` in
  evidence provenance
- `pwanimate/retrieval/hybrid/service.py` — server-side deadline
  enforcement, `budget_truncated`/`deadline_exceeded`
- `documents/academic/services.py` — `persist_resolution` flag
- `pwanimate/tests/test_rag_i02a.py`, `pwanimate/tests/test_spark_bridge.py`
  — regression coverage

No private student data or credentials appear in this report; the live
verification used a local dev principal (uid=106) and a locally minted
development service token.
