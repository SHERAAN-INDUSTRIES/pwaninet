# SIX-R03 — 02 · Authenticated Tool Execution Evidence

Date: 2026-12-07 · Method: live read-only calls through the real
authorized path (`spark` CLI, OAuth session in OS keyring, service token
from `.env`) against `https://app-dev.pwaninet.app`, plus unauthenticated
probes and Django backend-log correlation.

**Privacy**: the audited principal is referred to as `uid=96`
(«test account»). Document `share_id` UUIDs are opaque authorized-surface
identifiers retained only where needed as evidence. No credentials,
delegation tokens, session cookies or student PII beyond unit codes are
reproduced.

## 1. Unauthenticated probes (fail-closed verification)

| Request | Result |
|---|---|
| `GET /api/spark/engine/config/` | 403 `Authentication credentials were not provided.` |
| `POST /api/spark/capabilities/documents.list/` (no headers) | 403 `service token required` |
| `GET /api/spark/academic/profile/` (no headers) | 403 `service token required` |
| `GET /api/health/ready/` | 200 |

The bridge is enabled (`SPARK_BRIDGE_ENABLED=true` in `.env`,
`hosted_dev` settings) and every surface fails closed without both
credential layers.

## 2. CLI-originated authenticated calls (`spark vasto …`)

Client stack: `VastoBridgeClient` → OAuth Bearer (`spark-cli` client,
`spark:bridge` scope) → delegation mint → service-token POSTs.

### 2.1 Academic sections — all 7 returned real data

| Section | Result | Wall time |
|---|---|---|
| profile | ok — programme/year/level + 7 enrolled units | ~2 s |
| units | ok — same 7 units, `count:7` | 2.19 s |
| semester | ok — Semester 1, AY 2026/2027, Year 2 | 1.85 s |
| documents | ok — unit↔document associations | 2.26 s |
| textbooks | ok — `candidates: []` + explicit uncertainty notice | 2.00 s |
| timetable | ok — full lecture schedule (real `schedule_data`) | 2.07 s |
| planner | ok — `study_plans:[]`, `upcoming_blocks:[]` (honest empty) | 1.85 s |

Backend log corroboration (uid=96, single jti
`55de58979a8243cda4206e8e1694e0eb`):

```
17:01:57 spark academic section=profile   jti=55de… uid=96
17:02:02 spark academic section=units     jti=55de… uid=96
17:02:04 spark academic section=semester  jti=55de… uid=96
17:02:06 spark academic section=documents jti=55de… uid=96
17:02:08 spark academic section=textbooks jti=55de… uid=96
17:02:10 spark academic section=timetable jti=55de… uid=96
17:02:12 spark academic section=planner   jti=55de… uid=96
```

One delegation token covered the whole sweep (900 s TTL) — the
`ensureDelegation` refresh path was not exercised because the token was
fresh.

### 2.2 Capability calls — envelope results

| Call | HTTP | Envelope status | Notes |
|---|---|---|---|
| `documents.list` `{pagination.limit:3}` | 200 | ok | 3 refs + `next_cursor` (`lstv1…`, binding `principal:user:96`, `sess:api:principal:user:96`) |
| `documents.list` page 2 via cursor | 200 | ok | offset advanced 3→6, new cursor minted |
| `documents.discover` `{intent:"data structures"}` | 200 | ok | scored candidates; `matched_units:[]` |
| `documents.retrieve` `{query:"graphs breadth first search",mode:hybrid}` | 200 | ok | `elapsed_ms:703`, `sufficiency.state:sufficient`, `embedding_calls:1` |
| `documents.retrieve` `{…,mode:"iterative"}` | 200 | ok | **`"mode":"iterative"` echoed although hybrid executed** — see 03 §C1 |
| `documents.resolve` by `document_id` | 200 | ok | pinned `docver:…:v1`, `idxver:133:i0` |
| `documents.resolve` unknown id | 200 | error | `not_found` — sanitized, no existence oracle |
| `documents.structure` pinned doc | 200 | ok | root `/` + `sec:` ids |
| `documents.traverse` window=3 | 200 | ok | `trvv1` `next_cursor`, coverage 3/4 |
| `documents.traverse` + cursor | 200 | ok | `done:true` final window |
| `documents.traverse` forged cursor | 200 | error | `invalid_cursor: cursor signature mismatch` |
| `documents.coverage` pinned doc | 200 | ok | `state:"unknown"`, all counters 0 — see 03 §C4 |
| `documents.expand` evidence neighbor | 200 | ok | `resolved_anchors:1`, `unresolved_refs:[]` |
| `citations.resolve` constructed `cit:` id | 200 | ok | `status:"resolved"` + evidence item |
| `documents.inspect` `{inspect:"render",page:1}` | 200 | ok | descriptor only (`media_type:application/json`), no pixels |
| `checkpoint.get` valid payload | **400** | — | `invalid_request: capability checkpoint.get is not exposed by the bridge`; body fails client envelope schema → `BridgeError http_error` |
| `checkpoint.update`-class / `memory.recall` / `academic.progress.get` | **400** | — | same non-envelope error |
| `documents.list` `{user_id:1}` | — | — | rejected client-side: `(root):unrecognized_keys` (strict contract) |

Representative request/correlation trace (CLI → Django):

```
client  req id (envelope, dropped in transit): req:spark-<ts>-<n>   [never reaches Django]
server  envelope request_id:                  req:e2867890-… (documents.list)
server  log line:  capability=documents.list jti=55de… uid=96 status=ok
```

The server mints its own `req:`/`corr:` ids; the Spark-side
`req:spark-*` id and any caller `correlation_id` are **discarded** by
`VastoBridgeTransport` (payload-only forwarding). Django logs carry
`jti`+`uid`+capability but **not** the envelope `request_id`, so
end-to-end correlation currently relies on timestamp proximity only.

## 3. React-originated path (code-verified; live run not executed)

Path verified statically; no browser session was available for a live
React run, so runtime equivalence is asserted from code, not observed:

1. React `SparkEngineApi` → `GET /api/spark/engine/config/` then
   `/v0/*` under Django session+CSRF (`features/spark-engine/api.ts`).
2. `SparkEngineProxyView` mints a fresh delegation **per request**
   (`ENGINE_SCOPES = [academic:read, documents:read]`) and signs an HMAC
   assertion carrying `meta.delegation` (`spark_engine.py:90-128`).
3. Spark Fastify `/v0/*` → event server `authenticateAssertion`
   verifies HMAC+expiry and lands `principal.vastoDelegation`
   (`e03-streaming-protocol/src/sse.ts:185-279`).
4. `SparkGateway.sessionFor` → `client.adoptDelegation(...)` installs
   the token in-memory; `registerSparkBridgeTools` +
   `registerAcademicTools` + `VastoBridgeTransport` then call the exact
   same Django endpoints as the CLI.

Equivalence verdict: **same principal, same endpoints, same service** —
results are equivalent by construction. Differences are lifecycle, not
data: the adopted delegation is never persisted and cannot be re-minted
client-side (no session/cookie), so it relies on the gateway re-asserting
on each new HTTP request; inside one long-lived SSE run the delegation
is fixed at admit time (900 s TTL → mid-run expiry risk, 03 §F6).

Backend log shows the same bridge surface serving other principals
today (uid=43 hit all 7 academic sections twice ~16:12–16:32; uid=109
`units` repeatedly; uid=193 timetable+planner at 14:04) — consistent
with React/CLI mixed usage against one implementation.

## 4. Backend log forensics (hosted-dev `backend.log`)

- 510 `spark bridge capability=` lines total.
- Error breakdown: **`citations.resolve` 361 error / 2 ok**;
  `documents.traverse` 3, `documents.inspect` 3, `documents.resolve` 1.
- The citation storm clustered at 2026-12-07 01:38 (≈30 calls in ~20 s,
  all `status=error`, single jti) — matches the retry amplification fixed
  by Spark commit `e1395d3` ("stop retrying unresolvable citations").
- Unmapped-capability rejections (`checkpoint.*`, `memory.recall`,
  `academic.progress.get`) return **before** the audit `logger.info`, so
  they are invisible in bridge logs — observability gap.
- No `ERROR`/`WARNING` spark-bridge entries; all failures are clean
  sanitized envelopes.

## 5. Verified vs. hypothesis

**Verified live**: all §2 results; fail-closed auth; cursor round-trips;
non-envelope error for unexposed capabilities; `mode:"iterative"`
misreport; `citations.resolve` historical failure rate; empty-vs-error
distinction for textbooks/planner.

**Verified by code, not executed live**: React gateway adoption path;
`documents.list` unit-filter drop; mid-run delegation expiry; tool
timeout/abort gap; `checkpoint_update` write attempt path.

**Not verified**: multi-worker cache behavior (hosted_dev forces
LocMemCache + 1 worker — fine today; production Redis alias
`sparkbridge` exists in code but is unexercised here).
