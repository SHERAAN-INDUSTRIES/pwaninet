# SIX-R03 — 04 · Bridge Corrective Plan

Date: 2026-12-07 · Ordered by severity. Each item: problem → proposed
fix → verification. No code changed by this audit.

## P0 — Correctness defects that produce wrong/misleading results

### P0.1 Unexposed-capability error must be a valid envelope
- **Problem**: `capability X is not exposed by the bridge` returns bare
  400 JSON lacking `request_id`, `contract_version`, `provenance` →
  client throws `contract_violation`/`http_error` and may retry
  `retryable` tools against a permanently-unsupported capability.
- **Fix**: return `CapabilityResponseEnvelope` with
  `status:"error"`, `error.code:"unsupported_capability"` (add to
  taxonomy if missing), `request_id`, `provenance`, HTTP 400.
- **Verify**: `spark vasto call checkpoint.get` → clean
  `unsupported_capability`, no retry, no contract_violation.

### P0.2 `documents.retrieve` mode misreport
- **Problem**: `mode:"iterative"` executes hybrid and reports
  `"iterative"`; `mode:"direct"` executes direct and reports `"hybrid"`.
- **Fix**: report the mode actually executed (or implement true
  iterative retrieval); add regression test asserting echoed mode ==
  executed path.
- **Verify**: call each of the three modes; assert `mode` field matches
  backend dispatch log.

### P0.3 Citation starvation — populate `provenance.citation_id`
- **Problem**: bridge never emits `citation_id` in evidence provenance;
  Spark mints local `cit:spark-N` ids the bridge rejects → 361 errors /
  2 ok in logs. `citations.resolve` is effectively dead end-to-end.
- **Fix**: when `documents.retrieve`/`expand` returns evidence, attach
  bridge-issued `cit:` ids (the registry already mints them for
  `citations.resolve` inputs — reuse the same mint path); alternatively
  have `citations.resolve` accept Spark local ids via a mapping table.
  Keep the `e1395d3` mitigation until the producer side exists.
- **Verify**: end-to-end: retrieve → evidence carries `citation_id` →
  `citations.resolve` returns `status:"resolved"`; log error rate → 0.

### P0.4 `documents.list` `filters.unit_ids` silently dropped
- **Problem**: contract accepts the filter; `_list_filters` emits
  `academic_units` while `_apply_document_filters` reads `unit_ids`.
- **Fix**: either map `unit_ids` → `academic_units` in the filter
  builder, or reject unknown filter keys with `invalid_request`.
  Prefer mapping (capability already exists in projection code).
- **Verify**: list with `unit_ids:[<enrolled unit>]` returns only that
  unit's documents; unfiltered list unchanged.

### P0.5 `documents.inspect` error-code alignment
- **Problem**: non-render modes raise `invalid_request`; contract
  taxonomy has `unsupported_inspection`.
- **Fix**: raise `unsupported_inspection` for known-but-unsupported
  modes (render→ok descriptor, ocr/vlm→unsupported_inspection); keep
  `invalid_request` only for malformed payloads.
- **Verify**: `inspect:"ocr_region"` → `unsupported_inspection`;
  `inspect:"bogus"` → `invalid_request`.

## P1 — Reliability & operability

### P1.1 Transport: propagate abort + correlation ids
- **Problem**: tool `timeoutMs:15s` doesn't abort the fetch; envelope
  `request_id`/`correlation_id`/`budget` are dropped by
  `VastoBridgeTransport` → timed-out calls keep running server-side
  (retry amplification) and there is no end-to-end trace.
- **Fix**: pass `AbortSignal.timeout(timeoutMs)` into fetch; forward
  `request_id`/`correlation_id` in a header (e.g. `X-Request-Id`) and
  log it Django-side; enforce or strip `budget` honestly.
- **Verify**: artificially slow capability → single server-side
  execution despite client timeout; Django log line carries the id.

### P1.2 Mid-run delegation expiry on the React/engine path
- **Problem**: gateway adopts one delegation per SSE session (900 s
  TTL); >15 min runs hit `auth_failed` mid-run with a misleading
  "run spark login" message.
- **Fix**: re-adopt delegation on `auth_failed` by re-asserting through
  the gateway (delegation is re-minted per HTTP request already — the
  SSE channel needs a refresh message or shorter session TTL with
  client-side re-handshake).
- **Verify**: 20-min session run → no mid-run auth failure; or graceful
  session-end with resumable cursor state.

### P1.3 Capability coverage gap — decide ownership, then implement or deprecate
- **Problem**: contract advertises `checkpoint.get/update`,
  `memory.recall`, `academic.progress.get`; Spark registers
  `core.academic.checkpoint*` tools that always fail.
- **Options**:
  a. Implement `checkpoint.get`/`academic.progress.get` as read
     projections over `pwanimate` study-session/`academic_progress`
     models (same pattern as academic sections) with
     `documents:read`-equivalent scope (add `academic:read` coverage).
  b. Implement `checkpoint.update` only with a new `academic:write`
     scope + idempotency key — do NOT silently widen read scopes.
  c. Remove the four capabilities from `CAPABILITY_REQUEST_SCHEMAS`
     and unregister the Spark tools until owners exist.
- **Recommendation**: (a) for the two reads; (c) for `checkpoint.update`
  and `memory.recall` until a write/memory owner is designed.
- **Verify**: whichever path — tool surface matches bridge surface;
  contract schema and `SUPPORTED_CAPABILITIES` stay in lockstep (add a
  CI check diffing the two lists).

### P1.4 Cache backend for jti registry
- **Problem**: `sparkbridge` cache is LocMemCache in hosted_dev
  (1 worker — fine today); multi-worker prod would break jti
  uniqueness/revocation.
- **Fix**: verify production settings use a shared backend (Redis alias
  already referenced); add a startup check that fails loudly if
  LocMemCache is detected with >1 worker.
- **Verify**: two workers, revoke jti on one → rejected on the other.

## P2 — Hygiene

### P2.1 Academic projection efficiency & side effects
- `units` calls `get_student_academic_summary` 3× — compute once, pass
  through. Persist-on-read in `profile`/`units`/etc. writes `User`
  fields inside GET — move to an explicit sync or document it as
  intentional lazy-resolution (it also means read calls are not
  idempotent-safe under concurrency).

### P2.2 Coverage manifest pipeline
- Either populate `DocumentCoverageManifest` during indexing (preferred —
  makes `documents.coverage` actually useful) or add a distinct
  `coverage_unavailable` status so models don't read `state:"unknown"`
  as data.

### P2.3 Observability
- Log unmapped-capability rejections (currently silent — invisible in
  `spark bridge capability=` audit lines).
- Include envelope `request_id` in the audit log line; add `uid`+`jti`
  consistently to academic-section logs (already present).
- Emit a metric/counter for `status=error` per capability — the
  citation storm was only found by manual log archaeology.

### P2.4 Docs drift
- Update `sp-ri04-c/14_REMAINING_BLOCKERS.md`: `unsupported_inspection`
  drift is still live (P0.5); coverage-manifest limitation confirmed.
- Record the cursor-binding rule (per-principal fallback namespace) in
  the bridge README so CLI/engine session-id choices are deliberate.

## Coordination notes

- **SIX-R02**: no SIX-R02 artifacts were found in `pwaninet/docs` or
  `vasto-frontend/docs/implementation/` at audit time — findings here
  should be cross-referenced once that audit lands. The delegation/
  OAuth consent surface (sp-auth-01/02/03 commits) is the natural
  overlap; P1.2 touches the same gateway code.
- Prior audits consulted: `sp-ri04-c` (15 docs), `sp-auth-01`,
  `sp-live-01`, `ops-01` architecture audit (Spark commit e1395d3).

## Suggested sequencing

1. P0.1 + P0.5 (envelope/error-code correctness — small, unblocks
   client error handling).
2. P0.2 + P0.4 (silent-wrong-answer fixes).
3. P0.3 (citation producer fix — largest cross-repo change; Spark +
   Django).
4. P1.3 decision (needs product/architecture call on checkpoint
   ownership) — can proceed in parallel.
5. P1.1, P1.2, P2.* as capacity allows.
