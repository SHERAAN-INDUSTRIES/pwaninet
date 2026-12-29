# VVL WP-F2.1 — User-Scoped Retrieval Isolation Report

Date: 2026-12-29 · Repos: `pwaninet` (Django/VVL), `Spark/Spark-main` · Branch: `main` (uncommitted)

## 1. Security problem addressed

`VvlDocumentRetriever` previously queried **every** `status='active'` index
version in `spark.vvl` for every user. All live documents were ownerless,
private and unreviewed, yet their chunks were globally retrievable into any
user's model context. There was no user identity at the retrieval layer and
no authorization check anywhere in the Spark retrieval path.

WP-F2.1 makes retrieval user-scoped: Django remains the sole authorization
authority; Spark resolves the requesting user's readable document-version
allowlist **per retrieval invocation** and enforces it inside PostgreSQL
before ranking.

## 2. Phase 1 containment (executed before WP-F2.1 code)

| Object | Before | After |
|---|---|---|
| `doc:vvl.3` — The Unplugged Alpha | private / unreviewed / owner NULL | `visibility='public'`, `moderation_state='approved'`, `published_at` set |
| `doc:vvl.1`, `doc:vvl.2` (ownerless smoke docs) | private / unreviewed | `moderation_state='quarantined'` (originals, canonical artifacts, chunks and history untouched; no owners assigned) |
| Spark `docver:vvl.900001`–`900006` (6 synthetic test indexes) | `status='active'`, globally retrievable | superseded (rows preserved, not deleted) |

Verified post-change via `access.iter_retrievable_versions`: anonymous and
non-owner users resolve only `('doc:vvl.3','docver:vvl.3')`; quarantined docs
deny `can_read` for everyone (`moderation_hold`). Only `docver:vvl.3`
(143 chunks) remains active in `spark.vvl`.

ModerationRecords were inserted for both dispositions.

## 3. Files modified

### pwaninet (Django)

- `vvl/access.py` — added `iter_retrievable_versions(user)`: yields
  `(document, version)` pairs. Stricter than `can_read` in exactly two ways:
  only `READY` versions, and `public` visibility additionally requires
  `moderation_state='approved'` (retrieval-specific gate; `can_read`
  unchanged — never weakened).
- `vvl/api/permissions.py` — `CAPABILITY_SCOPES` gained
  `'documents.authorized_versions': 'documents:read'`; deliberately NOT in
  `INDEXER_CAPABILITIES` (indexer credential is denied).
- `vvl/api/capabilities.py` — `_cap_documents_authorized_versions` (~line
  428): returns `{document_versions: [{document_id, document_version_id,
  version_number, title}]}` computed via `iter_retrievable_versions` as the
  delegated user; indexer mode → 403.
- `vvl/tests/test_retrievable_versions.py` — new: 17 resolver tests +
  6 capability endpoint tests (see §8).

### Spark-main

- `packages/vvl-ingest/src/retrieval.ts` — `VvlSearchOptions.
  allowedDocumentVersionIds?: readonly string[]`; SQL
  `AND c.document_version_id = ANY($n::text[])` added to the main kNN branch,
  the structural chapter/conclusion branch, and (via shared `filter`) the
  breakdown `DISTINCT ON` branch — **before** `ORDER BY ... <=>` ranking in
  all three. `undefined` = unrestricted (tooling/tests); `[]` = deny-all.
  Applies even when `indexVersionId` is pinned.
- `packages/vvl-ingest/src/client.ts` — `VvlApiClient.
  authorizedDocumentVersions(delegationToken)`: POST
  `/api/v1/vvl/spark/capabilities/documents.authorized_versions/` with
  `x-spark-app: spark` + `x-spark-delegation` headers; throws `ArtifactError`
  on any non-200/malformed response (fail closed).
- `packages/bridge/src/client.ts` — `delegationSnapshot()` (~line 799):
  returns `{token, expiresAt?, scopes?}` from adopted creds; `undefined` when
  no/pending delegation.
- `packages/runtime/src/runtime.ts` — `vvlAuthzClient` field, `vvlAuthz()`
  builder (`VASTO_BASE_URL`/`VASTO_SERVICE_TOKEN`, 5 s timeout),
  `vvlAllowedDocvers()` (~line 2994) resolving per invocation via
  `this.vastoClient?.delegationSnapshot()`, returning `null` on any failure;
  `vvlDocumentFragments()` closure calls it on every invocation, returns `[]`
  when `null`, else passes the allowlist to `retriever.search`.
- `tests/vvl-retrieval.test.ts` — +5 unit tests (allowlist param binding,
  empty-list deny-all, pin+allowlist interaction).
- `tests/vvl-retrieval-authz.pg.test.ts` — new: 10 real-PostgreSQL/pgvector
  tests (`SPARK_VVL_PGURL`-gated).

## 4. Authorization data flow

```
React session (cookie)
 → Django spark_engine._mint_assertion_headers  (HMAC x-spark-* + signed meta
   carrying delegation.token; minted per run inside the request process)
 → Spark API :3100 → gateway :8790  (assertion verified; delegation adopted
   per request via VastoBridgeClient.creds — no process-wide identity)
 → SparkRuntime (one per user subjectId) → ContextAssemblyProvider
   → documentFragments(query)  [per provider request]
   → vvlAllowedDocvers()       [per invocation, no cache]
   → VvlApiClient.authorizedDocumentVersions(delegation.token)
   → https://app-dev.pwaninet.app → nginx → Django capability
   → iter_retrievable_versions(user) → VvlAccessPolicy.can_read (+ READY +
     public-approved gate) → docver allowlist
 → retriever.search(..., allowedDocumentVersionIds)
 → SQL WHERE c.document_version_id = ANY(...) BEFORE vector ranking
 → fragments → context assembly → model
```

Django never trusts Spark's copy of identity: the capability re-verifies the
delegation token (signature, jti registry, scope `documents:read`, live
session/OAuth anchor, active account) and recomputes policy per call.

## 5. SQL filtering implementation

Filtering is a `WHERE` predicate on `c.document_version_id` evaluated before
`ORDER BY c.embedding <=> $1::vector` in all three retrieval branches
(semantic top-k, structural chapter fetch, breakdown `DISTINCT ON`). An
unauthorized fragment cannot be returned regardless of similarity score,
including when an explicit `indexVersionId` pin is supplied. Verified by PG
tests asserting row-level exclusion and by code inspection of the generated
SQL parameter ordering.

## 6. Concurrency and caching protections

- `SparkRuntime` instances are per-user (`subjectId`); the adopted delegation
  lives on that runtime's `VastoBridgeClient` — no mutable global user state.
- `documentFragments` is a closure over the runtime; every invocation awaits
  a fresh `vvlAllowedDocvers()` — no memoization of the allowlist anywhere.
- Live evidence: interleaved runs for user A and user B on the same gateway
  process resolved different allowlists on consecutive invocations
  (`[docver:vvl.3, docver:vvl.4]` vs `[docver:vvl.3]`).
- `VvlApiClient` holds only the service credential; the delegated token is
  passed per call. Retrieval results are never cached across invocations.

## 7. Revocation behavior

- **Grant/document revocation:** `iter_retrievable_versions` re-reads grants
  on every call; deleting a grant or letting `expires_at` lapse denies on the
  very next resolution — proven live (§9) and in
  `test_revocation_between_calls_is_immediate` /
  `test_revoked_grant_rejected_immediately`.
- **Delegation revocation:** `DELETE /api/spark/delegation/` revokes the jti;
  the next capability call fails (`delegation token is not active`) →
  `vvlAllowedDocvers()` returns `null` → zero fragments (fail closed).
- **Index state is irrelevant to authorization:** even if a docver remains
  indexed/active, the SQL allowlist excludes it. WP-F2.2 (control-lane
  de-indexing) remains future work and is not required for correctness.
- **Failure modes fail closed:** missing delegation, expired delegation,
  capability HTTP error, malformed body, or timeout → `null` → `[]` fragments;
  ordinary chat continues unaffected.

## 8. Test results

### Django (`test_parallel` settings, real Postgres test DB)

- `vvl.tests.test_retrievable_versions` + `test_access` + `test_api` +
  `test_api_contract`: **70 tests, all OK** (274 s).
- Coverage maps to mandated scenarios: public-approved retrieval, public
  unapproved rejection, owner private, grantee private, stranger denial,
  expired/revoked grant, ownerless-private denial, quarantined denial,
  unlisted share_ref semantics, non-READY/unpublished/deleted exclusion,
  indexer denial, missing-delegation rejection, revocation-between-calls.
- Full `vvl.tests` suite: 167 tests — 161 pass; **6 pre-existing environment
  failures** in `test_pipeline` format-extraction tests (missing `openpyxl`,
  no OCR/docx toolchain) unrelated to WP-F2.1.

### Spark (vitest)

- `tests/vvl-retrieval.test.ts`: **15/15 pass** (incl. new allowlist tests).
- `tests/vvl-retrieval-authz.pg.test.ts`: **10/10 pass** against real
  PostgreSQL/pgvector (`SPARK_VVL_PGURL`): SQL-level filtering before ranking,
  empty allowlist deny-all, explicit-pin bypass attempt denied, multi-version
  isolation, concurrent-user queries, no cross-user contamination.
- Regression: `vvl-indexing.pg.test.ts`, `vvl-ingest.test.ts`,
  `vvl-indexing.test.ts`, `vvl-chunker.test.ts`: **64/64 pass**.
- `tsc --noEmit` clean for vvl-ingest, bridge, runtime (deps built first).

## 9. Live hosted-dev verification (2026-12-29 ~01:52–02:00 UTC)

Environment: uvicorn :8010 (hosted_dev), spark-api :3100, spark-gateway :8790,
spark-vvl-consumer, nginx :8088 behind `https://app-dev.pwaninet.app`.

Test users `f21_verify_a` (pk 223) and `f21_verify_b` (pk 224) created; real
sessions via `/api/v1/auth/login/`; real delegations minted in-process via
`POST /api/spark/delegation/` (jti `d006fe5a…` A, `f036c81b…` B).

**Capability endpoint, live:**

| Caller | Result |
|---|---|
| A (no private docs) | `['docver:vvl.3']` |
| B | `['docver:vvl.3']` |
| A after creating private doc 4 (owner) | `['docver:vvl.3','docver:vvl.4']` |
| B after `VvlAccessGrant` read on doc 4 | `['docver:vvl.3','docver:vvl.4']` |
| B after grant `expires_at` past | `['docver:vvl.3']` (immediate) |
| B with revoked delegation jti | `delegation token is not active` |
| no delegation header | `malformed delegation token` |
| `X-VVL-Indexer: service` | `capability not available to indexer` |

(Test doc 4 and its grant were deleted after verification.)

**End-to-end hosted path:** POST `/api/spark/engine/v0/runs` as each user
through the same Django proxy the React app uses. A temporary instrumented
build of `runtime.js` logged the per-invocation resolution (probe removed and
dist rebuilt/restarted afterwards):

```
[f21-probe] authorized_versions FAIL authorized_versions rejected (HTTP 404)   ← before nginx fix
[f21-probe] authorized_versions OK docvers=["docver:vvl.3","docver:vvl.4"]     ← user A run
[f21-probe] authorized_versions OK docvers=["docver:vvl.3"]                   ← user B run
```

Both runs completed normally (`run.completed`), proving ordinary chat is
unaffected. The 404 line is the pre-fix evidence: the generated
`.cache/hosted-dev/nginx.conf` predated the `/api/v1/vvl/` location already
present in `ops/hosted-dev/nginx.conf.template`; `ensure_proxy_config()`
regenerated + gracefully reloaded nginx — no template change was needed.

## 10. Remaining security limitations

- **Per-invocation latency:** every retrieval invocation costs one Django
  capability round-trip (5 s timeout). Acceptable at current scale; consider
  a short-TTL signed assertion if profiling shows cost.
- **Delegation expiry mid-run:** if the 15-min delegation lapses during a
  long session, retrieval degrades to zero fragments until the next engine
  run mints a fresh delegation (renewal path exists at
  `/api/spark/delegation/renew/`). Secure degradation, not a leak.
- **hosted_dev cache caveat:** `hosted_dev` overrides CACHES to a per-process
  LocMemCache with no `sparkbridge` alias, so the delegation jti registry is
  process-local. This works only because mint and verify occur in the same
  single-worker uvicorn process; production uses the Redis-backed
  `sparkbridge` alias. A multi-worker hosted_dev deployment would break
  delegation verification (fail closed, not open).
- **Index hygiene:** quarantined/superseded rows remain in `spark.vvl`
  (intentional — WP-F2.2 owns de-indexing). The allowlist makes them
  unreachable regardless.
- **`documents.list` cap:** unchanged (50/current-version); the new
  capability is the correct surface for retrieval and is not subject to it.
- Retrieval quality/recall was not re-evaluated; WP-F5 eval harness
  (`scripts/vvl-retrieval-eval.mjs`) can be re-run if desired.

## 11. Git status

**pwaninet** (`main`, uncommitted — WP-F2.1 files plus preserved WP-F5/WP-A
work):

- Modified: `vvl/access.py`, `vvl/api/capabilities.py`,
  `vvl/api/permissions.py` (WP-F2.1); `vvl/api/urls.py`,
  `vvl/pipeline/structure.py`, `vvl/tests/test_pipeline.py`,
  `pwanimate/api/views.py`, `pwanimate/orchestrator/types.py`, docs
  (pre-existing WP-F5/other work, untouched).
- New: `vvl/tests/test_retrievable_versions.py`,
  `vvl/api/artifacts.py`, `vvl/tests/test_artifacts.py`, WP-* audit reports.

**Spark-main** (`main`, uncommitted — WP-F2.1 delta inside the larger
uncommitted WP-F5/vvl-ingest tree):

- Modified: `packages/vvl-ingest/src/retrieval.ts`,
  `packages/vvl-ingest/src/client.ts`, `packages/bridge/src/client.ts`,
  `packages/runtime/src/runtime.ts` (plus pre-existing WP-F5 modifications
  to `contextAssembly.ts`, `gateway.ts`, etc.).
- New: `tests/vvl-retrieval-authz.pg.test.ts` (+ additions to
  `tests/vvl-retrieval.test.ts`).

**Runtime state:** spark-gateway restarted onto rebuilt `dist/` (probe
removed); Django uvicorn restarted earlier onto current code; nginx
gracefully reloaded with regenerated config. No commits, no pushes, no
production changes.

## 12. Acceptance summary

- Unauthorized private fragments cannot enter retrieval results or model
  context: enforcement is a SQL `WHERE` predicate before ranking, fed by a
  per-invocation Django-authoritative allowlist, fail-closed on every error
  path — verified by unit tests, real-PG integration tests, live capability
  calls, and live end-to-end runs for two users with different access.
- The Unplugged Alpha is publicly retrievable only through its approved
  publication state; the two ownerless docs remain quarantined and
  unretrievable; the six synthetic test indexes are superseded, not deleted.
