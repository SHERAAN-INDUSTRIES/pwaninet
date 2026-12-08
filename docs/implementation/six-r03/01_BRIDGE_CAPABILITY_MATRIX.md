# SIX-R03 — 01 · Vasto Bridge Capability Matrix

Audit date: 2026-12-07 · Scope: read-only, end-to-end · Repos:
`pwaninet` (Django, `main` @ e41501d) · `Spark/Spark` (Spark Engine,
`feat/sp-bei-01` @ 1294012) · `vasto-frontend` (React, spark-engine feature)

Legend: ✅ verified working · ⚠️ works with defects/limitations ·
❌ verified failure · 🚧 not implemented (contract-only or absent)

## 0. Architecture recap (verified in code + live)

```
CLI:   spark CLI ──VastoBridgeClient──► Django /api/spark/{delegation,capabilities,academic}
                                     (service token + X-Spark-Delegation)
React: browser ──session+CSRF──► Django /api/spark/engine/v0/*
        ──HMAC assertion + embedded delegation──► Spark Fastify /v0/*
        ──SparkEventServer auth──► SparkGateway (per-user runtime)
        ──adoptDelegation──► same VastoBridgeClient ──► same Django endpoints
```

Both clients converge on identical Django endpoints executed as the
same delegated principal. There is exactly ONE capability implementation
(`SaraCapabilityService`) and ONE academic projection set
(`SparkAcademicBridgeView`) — no duplicate retrieval infrastructure exists
(the legacy `HttpCapabilityTransport`/`x-spark-context` prototype in
`packages/retrieval/src/sara-http.ts` is only reachable when
`SPARK_VASTO_BRIDGE` is unset and `SPARK_SARA_BRIDGE_URL` is configured;
it is incompatible with the real bridge and must not be pointed at it).

## 1. Delegated identity & account mapping

| Item | Status | Evidence |
|---|---|---|
| Service auth (DRF token + `ServiceAccount` allowlist + `X-Spark-App: spark`) | ✅ | `IsSparkBridgeRequest`; live probe: no token → 403 `service token required` |
| Delegation mint (session OR OAuth `spark-cli` + `spark:bridge` scope) | ✅ | `SparkDelegationView`; CLI OAuth login verified (`auth status` → logged_in, keyring) |
| Delegation verify per call (signature, exp, jti registry, user active, session/OAuth anchor alive) | ✅ | `verify_delegation_token`; revocation paths present |
| Scope vocabulary | ⚠️ | Only `documents:read`, `academic:read` exist; `academic:write`/`memory:*` are A04-side scopes only — see §6 |
| Session-anchor lifetime | ⚠️ | 900 s default (max 3600); gateway re-mints per HTTP request, but a single long SSE run holds one delegation for its whole duration — runs >15 min will see mid-run `auth_failed` (see 03 §F6) |
| Account mapping | ✅ | `uid` from verified claims; `principal:user:<pk>` cursor binding; gateway `subjectId` = Django `user.pk` via `x-spark-user` |

## 2. Academic projections — `GET /api/spark/academic/<section>/`

All seven sections verified live for the audited principal (~1.9–2.3 s
each, dominated by OAuth refresh + summary recomputation).

| Section | Status | Notes |
|---|---|---|
| `profile` | ✅ | Full academic summary; **side effect**: `get_student_academic_summary` persists resolved programme/level/semester back onto `User` inside a GET (write on read path) |
| `units` | ⚠️ | Works; calls `get_student_academic_summary` **3× per request** (wasted queries) |
| `semester` | ✅ | semester + year + level |
| `documents` | ✅ | unit→document associations via `DocumentAccessPolicy.can_read`; caps 200 docs / 500 links |
| `textbooks` | ⚠️ | Returns `candidates: []` + explicit `prescribed_textbook_designation: "none"` — honest empty, not a failure; no `category=book` docs authorized for this principal |
| `timetable` | ✅ | Real `ProgrammeTimetable` schedule_data returned; `active:false` when none |
| `planner` | ✅ | `SparkStudyPlan`/`SparkStudyBlock` projections; empty lists for this principal (honest empty) |

Section errors collapse to HTTP 500 `internal` — no distinction between
"no data" and "backend failure" beyond empty-vs-500, which is acceptable
but coarse.

## 3. SARA document capabilities — `POST /api/spark/capabilities/<cap>/`

Contract 2.0 only; 1.0 offered → `unsupported_version` (fail closed).

| Capability | Bridge | Model tool (`core.academic.*`) | Live result |
|---|---|---|---|
| `documents.list` | ✅ | 🚧 not registered | ok; `lstv1` cursor pagination verified (offset 3→6) |
| `documents.discover` | ✅ | ✅ `discover` | ok; scored candidates, `scope_used` echoed |
| `documents.resolve` | ✅ | ✅ `resolve` | ok; ambiguous titles → candidates; unknown id → `not_found` |
| `documents.retrieve` | ⚠️ | ✅ `retrieve` | ok; **mode misreport** (see 03 §C1) |
| `documents.coverage` | ⚠️ | ✅ `coverage` | ok but `state:"unknown"`, all-zero counters when no `DocumentCoverageManifest` exists — honest yet misleading vs. actual indexed chunks (see 03 §C4) |
| `documents.structure` | ✅ | ✅ `structure` | ok; root `/` + `sec:` ids |
| `documents.traverse` | ✅ | ✅ `traverse` | ok; `trvv1` cursor round-trip verified; bad signature → `invalid_cursor` envelope |
| `documents.expand` | ✅ | ✅ `expand` | ok; `unresolved_refs` reported, never substituted |
| `documents.inspect` | ⚠️ | 🚧 not registered | `render` → ok metadata descriptor only; every other mode → `invalid_request` (should be `unsupported_inspection` per contract taxonomy — see 03 §C2) |
| `citations.resolve` | ⚠️ | ✅ `citations` | Resolves `cit:<share>:<hash16>` correctly, BUT no evidence item ever carries `provenance.citation_id`, so the model is never given a resolvable citation id in practice (see 03 §C3) |
| `checkpoint.get` | ❌ | ✅ `checkpoint` registered | HTTP 400 `invalid_request: capability checkpoint.get is not exposed by the bridge`; error body fails envelope schema client-side (no `request_id`/`provenance`) |
| `checkpoint.update` | ❌ | ✅ `checkpoint_update` registered, requires `academic:write` | same 400; additionally a **write** capability in a read-only bridge — see 03 §C5 |
| `memory.recall` | ❌ | 🚧 contract-only (Spark-side `spark.memory.recall` exists separately) | HTTP 400 not exposed |
| `academic.progress.get` | ❌ | 🚧 contract-only (SALS tools cover progress Spark-side) | HTTP 400 not exposed |

## 4. Cursor validation

| Check | Status | Evidence |
|---|---|---|
| Wire format `kind.vN.<b64>.<hmac>` cross-language compatible | ✅ | `cursors.py` mirrors `packages/contracts/src/cursor.ts`; fixtures exist |
| HMAC signature verification | ✅ | forged `trvv1.AAA.AAA` → `invalid_cursor: cursor signature mismatch` |
| Binding (app + session + principal + version pins) | ✅ | per-principal fallback `sess:api:principal:user:<pk>`; verified live |
| Expiry | ✅ | `cursor_expired` distinct code; 30 min TTL |
| `documents.list` resume cursor | ✅ | live continuation verified |
| `documents.traverse` resume cursor | ✅ | live continuation verified (`done:true` on final window) |

## 5. Checkpoint & academic-progress ownership

- **Contract** defines `checkpoint.get`, `checkpoint.update`,
  `memory.recall`, `academic.progress.get` (`CAPABILITY_REQUEST_SCHEMAS`).
- **Django bridge** exposes none of them; `SPARK_BRIDGE_SCOPES` has no
  write scope at all.
- **Spark runtime** registers `core.academic.checkpoint` and
  `core.academic.checkpoint_update` as model-visible tools in connected
  sessions → guaranteed failure on every invocation (verified live).
- Academic progress/checkpoint *data* lives in two other places:
  Django `pwanimate` study-session/checkpoint models +
  `services/academic_progress.py`, and Spark-side SALS
  (`packages/sals`, `registerSalsTools`) + `SessionEvidenceLedger`.
  The bridge was never the owner — the contract outpaced the bridge.

## 6. Contract version compatibility

- Only `2.0` served; client injects `contract_version:"2.0"` into
  retrieve/traverse payloads; other payloads rely on server default —
  consistent.
- `checkpoint.*`/`memory.*`/`academic.progress.*` request schemas do
  **not** all carry `contract_version` (e.g. `CheckpointLoadRequestSchema`
  is a strictObject without it) — harmless today since the bridge rejects
  them earlier, but a future bridge implementation must not assume the
  field exists.
- Unmapped-capability error responses are **not** valid
  `CapabilityResponseEnvelope`s (missing `request_id`, `provenance`) →
  client-side `contract_violation`/`http_error` instead of canonical
  `invalid_request`/`unsupported_capability` (verified live).

## 7. Verified failure summary (details in 02/03)

1. ❌ `checkpoint.get` / `checkpoint.update` tools always fail at bridge.
2. ❌ `citations.resolve` is effectively unusable: no `citation_id` is
   ever emitted in evidence provenance; historical log shows **361
   error vs 2 ok** calls (retry storm, since mitigated client-side).
3. ⚠️ `documents.retrieve mode:"iterative"` executes hybrid but reports
   `"iterative"` (silent downgrade + false reporting); `"direct"`
   executes direct but reports `"hybrid"`.
4. ⚠️ `documents.list` `filters.unit_ids` silently ignored
   (`_list_filters` emits `academic_units`, `_apply_document_filters`
   only reads `unit_ids`).
5. ⚠️ `documents.inspect` non-render modes → `invalid_request` instead
   of contract `unsupported_inspection`.
6. ⚠️ Coverage manifests absent → `coverage.state:"unknown"` with zeroed
   counters while chunks verifiably exist (honest but misleading).
7. ⚠️ Envelope-level `request_id`/`correlation_id`/`budget` dropped by
   `VastoBridgeTransport` → no end-to-end correlation; budget unenforced.
8. ⚠️ Tool `timeoutMs:15s`/`retryable:true` vs client 30 s fetch timeout
   and **no abort propagation** → timed-out calls keep running
   server-side; retries can duplicate work.
9. ⚠️ Mid-run delegation expiry (>15 min runs) → `auth_failed` with a
   misleading "run spark login" message on the React path.
10. ℹ️ `get_student_academic_summary` writes user fields inside GET
    projections; `units` recomputes the summary 3×.
