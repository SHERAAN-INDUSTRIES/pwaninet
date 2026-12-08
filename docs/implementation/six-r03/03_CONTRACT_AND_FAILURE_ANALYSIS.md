# SIX-R03 — 03 · Contract and Failure Analysis

Date: 2026-12-07 · Status: findings labeled **[VERIFIED]** (observed live or
in code+logs), **[CODE-VERIFIED]** (static path confirmed, not executed),
**[HYPOTHESIS]** (plausible, needs reproduction).

## A. Capability ownership matrix

| Contract capability | Bridge impl | Owner of data | Verdict |
|---|---|---|---|
| documents.* (10 caps) | `capabilities/service.py` | `pwaninate` document index | correct owner |
| citations.resolve | same service | citation registry | correct owner, **starved input** (C3) |
| checkpoint.get / checkpoint.update | none | ambiguous: Django study-session models vs Spark `SessionEvidenceLedger`/SALS | **ownership gap — contract promises, nothing serves** |
| memory.recall | none | Spark-side `spark.memory.recall` + A04 memory scopes | outside bridge scope, but contract lists it |
| academic.progress.get | none | `pwanimate/services/academic_progress.py` + SALS | **ownership gap** |
| academic.* sections | `SparkAcademicBridgeView` | `pwaninate` academic models | correct owner |

`checkpoint.update` is additionally a **write** capability inside a
bridge whose entire scope vocabulary (`documents:read`, `academic:read`)
is read-only. If ever implemented it needs `academic:write` (or a new
scope) plus an idempotency design — today it is dead code in Spark's
tool surface.

## B. Contract version & schema drift

- **[VERIFIED]** Bridge serves contract `2.0` only; `1.0` → clean
  `unsupported_version`.
- **[VERIFIED]** Unexposed-capability responses are ad-hoc 400 JSON
  (`{"detail": "capability X is not exposed by the bridge"}`), not
  `CapabilityResponseEnvelope`s — missing `request_id`, `contract_version`,
  `provenance`, `status`, `data|error`. The Spark client throws
  `contract_violation`/`http_error` and retries `retryable:true` tools.
- **[VERIFIED]** `checkpoint.*`/`memory.*`/`academic.progress.*` request
  schemas in `packages/contracts` lack `contract_version` — any future
  bridge implementation must not assume the field.
- **[VERIFIED]** `documents.inspect`: service raises `invalid_request` for
  non-render modes; contract error taxonomy reserves `unsupported_inspection`.
  SP-RI04-C doc `14_REMAINING_BLOCKERS.md` already predicted this drift —
  still present.
- **[CODE-VERIFIED]** `documents.list` accepts `filters.unit_ids` in the
  client contract but `_apply_document_filters` only reads `unit_ids`
  while the payload builder emits `academic_units` — the filter is
  silently dropped. Silent-accept is worse than rejection here.

## C. Response-semantics defects

- **[VERIFIED] C1 — mode misreport**: `documents.retrieve` with
  `mode:"iterative"` runs the hybrid path and reports
  `mode:"iterative"`; `mode:"direct"` runs direct and reports
  `"hybrid"`. Callers/auditors cannot trust the reported mode; iterative
  quality claims are unverifiable.
- **[VERIFIED] C2 — inspect error code** as above.
- **[VERIFIED] C3 — citation starvation**: `SessionEvidenceLedger`
  (`evidence-ledger.ts`) mints `cit:spark-N` locally when
  `provenance.citation_id` is absent; bridge rejects those as malformed.
  The 60 s `revalidateThrottled` + Spark commit `e1395d3` reduced the
  storm, but **no producer path was found that ever populates
  `provenance.citation_id`** from bridge responses — so citations remain
  effectively unresolvable end-to-end. Log: 361 errors / 2 ok.
- **[VERIFIED] C4 — coverage honesty vs usefulness**: `documents.coverage`
  returns `state:"unknown"` + zero counters when no
  `DocumentCoverageManifest` is persisted, even when the index verifiably
  holds chunks. Correctly *honest*, but indistinguishable from "no
  coverage data" vs "coverage pipeline never ran" — and gives the model
  nothing to reason about sufficiency.
- **[CODE-VERIFIED] C5 — write-on-read**: `get_student_academic_summary`
  persists resolved programme/level/semester onto `User` inside a GET
  projection; `units` recomputes it 3× per request.

## D. Empty results vs failures

| Surface | Empty | Failure | Distinguishable? |
|---|---|---|---|
| academic sections | `[]`/`active:false` + `prescribed_textbook_designation:"none"` | HTTP 500 `internal` | yes, but 500 covers every backend error |
| documents.list/discover | `[]` results, `matched_units:[]` | `not_found`/`invalid_*` | yes |
| planner | `study_plans:[]` | 500 | yes |
| coverage | `state:"unknown"` | error envelope | yes — but semantically weak (C4) |
| checkpoint.* | — | 400 non-envelope | n/a — capability absent |

No case found where empty results were mistaken for success-with-data or
vice versa; the risk is the reverse — `state:"unknown"` may be read by a
model as "coverage exists".

## E. Identity & binding correctness

- **[VERIFIED]** Cursor binding is per-principal
  (`sess:api:principal:user:<pk>` fallback when no `session_id`); CLI
  session ids `sess:spark-cli-N` are accepted but do **not** match the
  fallback namespace — cursors minted under one session id fail under
  another. Cross-client cursor reuse is impossible **by design** (good),
  but the CLI does not persist/pass a stable `session_id`, so page-2 of
  a list issued in a *new* CLI invocation re-mints a fresh cursor —
  **[HYPOTHESIS]** cursor reuse across CLI invocations fails; only
  within-process continuation was verified.
- **[VERIFIED]** `subjectId` in engine assertions = Django `user.pk`;
  gateway builds session ids `sess:api:principal:user:<pk>` consistently.
- **[VERIFIED]** Delegation jti registry is `sparkbridge` cache; hosted_dev
  uses LocMemCache + 1 worker → single-node consistent. **[HYPOTHESIS]**
  multi-worker/multi-node deploy without shared cache would break
  revocation/jti checks — production settings alias exists but unexercised.

## F. Timeout, retry & latency

- **[VERIFIED]** Tool `timeoutMs` = 15 s; `VastoBridgeClient` fetch has
  a 30 s timeout and **no AbortSignal propagation** into the fetch —
  a timed-out tool call leaves the server request running; the retryable
  flag then issues a second request → **retry amplification** (same class
  of bug as the citation storm, now at transport level).
- **[VERIFIED]** Bridge calls measured 1.8–2.3 s (academic) and
  ~0.7 s `elapsed_ms` (retrieve) — well inside budgets; no systematic
  latency failure observed. `documents.*` calls dominated by
  `get_student_academic_summary` recomputation on the academic path.
- **[VERIFIED]** No per-capability server-side timeout/deadline visible;
  envelope has `budget` field but client drops it — **[CODE-VERIFIED]**.
- **[HYPOTHESIS]** Mid-run delegation expiry: gateway adopts one
  delegation per SSE session (900 s default TTL). Runs >15 min will hit
  `auth_failed` mid-run; React surfaces a misleading "run spark login"
  hint though re-assertion happens per HTTP request, not per tool call.
- **[VERIFIED]** `VastoBridgeTransport` forwards only the payload —
  envelope `request_id`, `correlation_id`, `budget` never reach Django;
  Django logs `jti`+`uid` but not request id → **no end-to-end trace**.

## G. Failure taxonomy summary

| Class | Example | Client-visible result |
|---|---|---|
| Unsupported capability | checkpoint.get | 400 + non-envelope → `http_error` (should be `unsupported_capability`) |
| Invalid args | bad cursor, schema violation | `invalid_cursor`/`invalid_request` envelope (good) or client-side `contract_violation` |
| Auth failure | missing/expired delegation | 403 / `auth_failed` |
| Empty result | planner, textbooks | honest empty payload |
| Degraded/unknown | coverage manifest absent | `state:"unknown"` |
| Misreported | retrieve mode, inspect code | silent contract lie |
| Retry-amplified | citations.resolve storm | 361 errors in log burst |
