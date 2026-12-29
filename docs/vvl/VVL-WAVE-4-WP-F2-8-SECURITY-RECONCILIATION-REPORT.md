# VVL Wave 4 — WP-F2.8: Security, Lifecycle Reconciliation and End-to-End Verification

Date: 2026-12-29 (UTC). Environment: hosted development only
(`app-dev.pwaninet.app`, Django `pwaninet.settings.hosted_dev`, Spark dev
stack, local PostgreSQL/Redis/Celery). No commits, pushes, or production
changes were made at any point.

This report covers the final F2-foundation verification wave: a full
authorization/retrieval-isolation audit, a new Django↔Spark lifecycle
reconciliation tool, event-reliability verification, versioning and
publication regression, hosted acceptance, and the regression suites.

Verification labels used below: **implemented**, **unit-tested**,
**integration-tested**, **live-verified**, **not verified**.

---

## 1. Initial environment and architecture audit

Runtime state recorded before any Wave-4 change:

- Django/uvicorn on `127.0.0.1:8010` (ASGI, `hosted_dev` settings), managed
  pid/state under `vasto-frontend/.cache/hosted-dev/`.
- Celery worker (prefork, 2 children) + Beat via
  `scripts/dev-services.py`; queues `default` + `vvl_queue`.
- Spark API `:3100`, gateway `:8790`; single `vvl-ingest` consumer process
  (`node packages/vvl-ingest/dist/run.js`) hosting **both** content and
  control lanes.
- PostgreSQL `127.0.0.1:5432` (`pwaninet_db`, Django) and
  `127.0.0.1:55432` (`spark` DB — owns the `vvl` schema: `index_versions`,
  `chunks`, `ingestions`, `docver_control`).
- Redis streams carry the VVL outbox; consumer groups
  `vvl-ingest-content` / `vvl-ingest-control`.
- nginx generated config at
  `/home/zayne/projects/vasto-frontend/.cache/hosted-dev/nginx.conf`
  retains `/api/vvl/`, `/api/v1/vvl/`, `/vvl/`, `/vvl/moderation/`.
- React release `20261229T045229Z`.

Code re-audited: `vvl/access.py` (`indexing_eligible`,
`iter_retrievable_versions`, grant helpers), `vvl/events.py`/`outbox.py`
(content/control lanes), `vvl/api/capabilities.py`
(`documents.authorized_versions` recomputes the allowlist per call),
`vvl/api/ack.py`, `vvl/reconcile.py` (pre-existing beat reconcile —
re-announces ready-event drift only, does **not** compare Spark-side
index state), Spark `consumer.ts`/`control.ts`/`retrieval.ts`/
`runtime.ts` (`vvlDocumentFragments`, allowlist enforced in SQL `WHERE`
before ranking in every branch; `[]` denies, delegation failure → `[]`
fail-closed, fresh allowlist per invocation — no process-wide cache).

Prior reports read: Wave-1 (F2.1–F2.3), Wave-2 (F2.4–F2.5), Wave-3
(F2.6–F2.7), WP-F2.1 retrieval isolation, WP-F5 retrieval quality.

## 2. Authorization security matrix

All checks used real authenticated sessions (`f21_verify_a` uid 223,
`f21_verify_b` uid 224, `f28_verify_c` uid 226, `f37_moderator` uid 225
staff) through nginx, plus the delegated service surface
(`/api/v1/vvl/spark/...` with service token + per-user delegation token).

| Path / scenario | Result | Evidence |
|---|---|---|
| Owner read/download own private doc | 200 / 200 | live, all waves |
| Public approved doc: any authenticated user | 200 read + download; unauthenticated 403 | live doc:vvl.10 |
| Private READ grant | read 200, download 404 | live (W2/W3) |
| Private DOWNLOAD-only grant | no read, no Spark retrieval | unit + live (W3) |
| READ+DOWNLOAD | both 200 | live (W3) |
| **Expired grant** | file 404; absent from `authorized_versions` | **live this wave** (grant id 12, `expires_at` in past → C denied post-unpublish) |
| Revoked grant | next-request 404 everywhere; allowlist drops docver | live (W3) + per-invocation recompute verified |
| Pending-review doc | private; non-owner 404; not in others' allowlist | live (W3 + this wave resubmit) |
| Rejected doc | private preserved; owner retains access | unit-tested (W3); live reject path in W3 suite |
| Unpublished (public→private) | public users 404 next request; owner + READ grantees retain | **live this wave** doc:vvl.10 |
| Quarantined doc | `active_index_ineligible` found+repaired live; owner file 404 after suppression; never re-announced | live audit+repair this wave |
| Deleted doc | `document.version.deleted` → control lane suppresses+supersedes index; owner file 404 | **live this wave** doc:vvl.11/v13 |
| Unauthenticated | 403 on file API; delegation required on service API | live |
| Cross-document / cross-version | version-scoped grants deny other versions; doc detail 404 for unauthorized | unit + live (v1-scoped grant denied v2) |
| Grant management | non-manager create/list → 403 `forbidden`; non-owner ADMIN cannot mint ADMIN (delegation ceiling) | **live this wave** (B → 403) + unit |
| Moderation ops | non-staff approve → 404; non-staff queue → 403; staff approve/reject/publish/unpublish audited | **live this wave** + W3 |
| Document listing/discovery | `documents/` filters by `can_read`; B's list showed only authorized+public docs | live |
| Spark retrieval | allowlist computed per request from live Django policy; `[]` → zero rows; delegation error → `[]` | unit (PG) + live delegated calls |

Every private access decision flows through `VvlAccessPolicy`
(`can_read`/`can_download`) in Django and the delegated per-request
allowlist in Spark. UI hiding was never used as a control — all denials
above were verified at the API layer.

## 3. Spark retrieval-isolation evidence

- **Allowlist before ranking**: `retrieval.ts` applies
  `document_version_id = ANY($allowed)` inside the SQL `WHERE` of every
  branch — main kNN, structural chapter, chapter-breakdown, and the
  pinned `indexVersionId` path — before ordering/limit. `[]` yields zero
  rows; `undefined` (tests only) is unrestricted; the runtime always
  passes an array and maps delegation failure → `[]`.
- **No stale cache**: `vvlDocumentFragments`/`vvlAllowedDocvers` resolve
  fresh per invocation; revocation is visible on the next request (live:
  B's allowlist dropped `docver:vvl.10` versions within seconds of
  unpublish, regained exactly the granted set after re-grant).
- **Permission axis**: READ permits retrieval; DOWNLOAD-only does not
  (grant permission filter in `iter_retrievable_versions`); public
  eligibility additionally requires `visibility=public` AND
  `moderation_state=approved`.
- **Live delegated calls this wave** (service token + fresh delegation
  tokens minted via `/api/spark/delegation/`):
  - B post-unpublish: `[docver:vvl.3, docver:vvl.7, docver:vvl.12,
    docver:vvl.14]` — READ grant covers **both** versions of doc:vvl.10.
  - C (expired grant only): `[docver:vvl.3]` — no doc:vvl.10 versions.
- **PG integration tests**: `tests/vvl-retrieval-authz.pg.test.ts` (27
  tests) pass against real PostgreSQL; unit `vvl-retrieval.test.ts`,
  `vvl-control.test.ts`, `vvl-chunker.test.ts` pass (96 total in the
  vvl-ingest/vvl suites).

## 4. Lifecycle reconciliation

### 4.1 New tool (implemented + unit-tested + live-verified)

- `vvl/reconcile_lifecycle.py` — `audit_lifecycle(spark_conn=...)`
  read-only comparison of Django eligibility vs Spark `vvl` schema, plus
  `repair_findings(findings)`.
- `vvl/management/commands/vvl_lifecycle_audit.py` —
  `manage.py vvl_lifecycle_audit [--spark-dsn ...] [--repair]`.
  `--repair` is explicit and gated; dry-run is the default.
- Drift classes detected: `active_index_ineligible`,
  `wrongly_suppressed`, `eligible_without_active_index`,
  `stuck_ingestion`, `djangoside_stuck_announce`,
  `duplicate_active_index`, `identity_mismatch` (incl. chunk-identity
  rows and orphan ledger rows), `suppression_row_orphan`,
  `unapplied_control`.
- Repairs emit **outbox events only** (`access_changed` always;
  `document.version.ready` for eligible docvers, re-checking
  `access.indexing_eligible` first) and now also reopen the Django
  announce-ledger row so re-announces are tracked. No Spark DB mutation,
  no evidence deletion, idempotent, transactional.
- `vvl/tests/test_reconcile_lifecycle.py` — 8 tests, all pass
  (fake-connection injectable).

### 4.2 Findings and before/after evidence

First live audit: **16 findings** —
`active_index_ineligible` docver:vvl.1 (quarantined smoke-test doc with
live index), 11 `identity_mismatch` (synthetic PG-test residue +
chunk-identity rows), 2 `stuck_ingestion` failed-ledger rows
(docver:vvl.2/.5 — both quarantined docs → correctly terminal, excluded
from drift after refinement), 2 `djangoside_stuck_announce`.

`--repair` emitted one `access_changed` for docver:vvl.1; the control
lane superseded its active index → `active_index_ineligible` cleared on
re-audit.

**Real defect discovered by the audit and fixed this wave** — see §5.

Final live audit (post-fix, post-backfill): **12 findings, all
`identity_mismatch`** — every one is synthetic test residue
(`docver:vvl.900xxx`/`910xxx` rows written by Spark-side PG integration
tests that have no Django counterpart, 48 chunk-identity rows, one
failed ledger row for quarantined doc:vvl.5). `identity_mismatch` is a
report-only class by design; these rows are test artifacts in the shared
dev Spark DB and were deliberately not deleted (no destructive cleanup).
Zero actionable drift remained: no active index for ineligible docs, no
missing indexes for eligible READY versions, no suppression mismatches,
no duplicate active indexes, no stuck announces, no unapplied control
events.

## 5. Defect found and fixed: announce-ledger never settles

**Root cause.** `VvlSparkIngestionState` is keyed
`(version, index_version_id)`. `services.mark_ready` creates the announce
ledger row with `index_version_id=''` (status `ANNOUNCED`);
`api/ack.py` writes a *separate* row keyed by the real `idxver`. Nothing
ever transitioned the `''` row, so it stayed `ANNOUNCED` forever.
`reconcile_ingestion` treats an `ANNOUNCED` `''` row older than the
unacked threshold as lost-event drift → **re-announced
`document.version.ready` for every indexed version on every reconcile
pass** (observed live: 3 spurious ready events at 06:02:54 UTC;
`reannounced: 3` in worker log; would recur hourly per doc).

**Fix (all in `vvl/`, Django-side only):**

- `vvl/api/ack.py` — a `complete` ack now also settles the `''` ledger
  row to `ACKED` (+`acked_at`, `announced_hash`). `partial`/`failed`/
  `gone` acks deliberately leave it `ANNOUNCED` so failed ingestion is
  still retried by reconcile.
- `vvl/services.py` `mark_ready` — re-announcing previously settled
  content reopens the ledger row to `ANNOUNCED`.
- `vvl/reconcile.py` — the hash-drift branch now resets `ack_status` to
  `ANNOUNCED` and clears `acked_at`, so a re-announced version can be
  settled by its next ack.
- `vvl/reconcile_lifecycle.py` repair — ready re-announces now refresh
  the ledger row (`ANNOUNCED`, fresh `announced_at`/hash) inside the same
  transaction.

**Backfill.** The 10 stale `''` rows that already had `ACKED` idxver
siblings were marked `ACKED` (idempotent, logged). The 2 remaining
`ANNOUNCED` rows (docver:vvl.2 quarantined, docver:vvl.9 failed version)
are correctly unacked — both versions are ineligible and are never
re-announced.

**Post-fix live proof.** Manual `reconcile_ingestion()` →
`{'scanned': 8, 'announced': 0, 'reannounced': 0, 'hash_reannounced': 0}`
(was re-announcing hourly before). Backend (uvicorn pid 1257706) and
Celery worker restarted onto the new code; all 18 post-restart health
checks PASS.

**Tests added**: `test_complete_ack_accepted` now asserts the `''` row
settles; `test_partial_and_failed_statuses` asserts non-complete acks do
*not* settle it; `test_hash_drift_on_acked_reopens_announce` covers the
reopen path. Touched suites: 79 tests, all pass.

## 6. Event reliability and recovery (live-verified)

- **Consumer kill with pending events**: consumer stopped, doc uploaded,
  `ready` event stranded in stream; on restart the event was consumed and
  the doc indexed — pending recovery works.
- **Redis stream/group loss → NOGROUP**: both consumer groups deleted;
  consumer `ensureGroup()` recovery (Wave-2 fix) recreated them and a
  pending `access_changed` for doc:vvl.11 was applied (`suppressed=false`
  watermark written). Verified live.
- **Celery worker kill mid-pipeline**: doc:vvl.11 run killed during
  processing → `sweep_stuck_runs` (stale 2400s) requeued → run completed;
  sibling doc:vvl.13 reached active index.
- **Celery worker restart** via `dev-services.py restart --only worker` —
  clean, beat unaffected.
- **Backend restart** — full health gate PASS (18/18 checks).
- **Idempotency**: duplicate ingestion acks are no-ops returning the same
  `ack_id` (unit-tested); stale/out-of-order control events cannot
  resurrect suppressed indexes — control lane stores a suppression
  watermark and stale events resolve as duplicates (unit + PG tests);
  re-announced `ready` events are safe because Spark dedupes on
  `(document_version_id, canonical_document_hash)`.
- **Observability**: failed stages emit structured `vvl stage failed`
  logs; outbox drain reports `{published, failed, dlq}` per pass.

## 7. Versioning and publication regression (live-verified, doc:vvl.10)

Full cycle executed with real sessions:

1. v1 (`docver:vvl.12`) submitted → approved → published → public.
   B and C (no grants) read file 200; unauthenticated 403; B's document
   list discovered it.
2. v2 (`docver:vvl.14`) created via `services.create_version` → doc
   auto-reset to `private`/`unreviewed` (WP-F2.7 rule). **Instant
   effect**: B/C got 404 on *both* v1 and v2 files; owner A retained 200
   on both. Version-scoped authorization held.
3. v2 required its own approval: owner resubmit → `pending_review` →
   staff approve (`approved_version` must equal current version —
   publish of stale approval correctly rejected earlier with
   `invalid_state`) → publish → public again; B/C 200 on v2.
4. A granted B READ (doc-wide) and C READ with `expires_at` in the past.
   Moderator unpublished → `private`/`approved`.
   - B (valid grant): file **200**, allowlist still contains
     `docver:vvl.12` + `docver:vvl.14` — grants survive unpublish.
   - C (expired grant): file **404**, allowlist excludes doc:vvl.10.
   - A (owner): 200. Unauthenticated: 403.

## 8. Hosted-dev end-to-end acceptance

Executed across Waves 2–4 on isolated test users/docs; this wave
re-verified the terminal states live: private upload → process → index →
owner-only → grant READ → recipient reads but cannot download → revoke →
next-request denial → submit → pending stays private → staff
approve+publish → public discover/read/download → unpublish → public
access lost, owner+grantee access retained → new version → private +
unreviewed + own approval required → Spark allowlist and Django state
consistent after every transition (final audit: zero actionable drift).
Both upload paths remain operational: `source=library` (doc:vvl.10/12)
and `source=spark_chat` (doc:vvl.8, W2) feed the identical
`create_version` → Celery → outbox → Spark pipeline.

## 9. Operational verification

- Django health `/api/health/` 200; session API 200; SPA shell 200.
- Spark API `:3100/health/ready` 200; gateway process alive.
- PostgreSQL (both DSNs) and Redis reachable; consumer groups present.
- Celery worker + Beat running; `vvl_queue` draining (5s cadence);
  `reconcile_spark_ingestion` on 600s cadence — post-fix run reported
  `reannounced: 0`.
- nginx generated config retains `/api/vvl/`, `/api/v1/vvl/`, `/vvl/`,
  `/vvl/moderation/`; React release `20261229T045229Z` unchanged.
- No unrelated services restarted; only uvicorn + Celery worker were
  restarted (required to load the ack/reconcile fix), each through the
  established hosted-dev procedures with health gates.

## 10. Files changed this wave

New:
- `vvl/reconcile_lifecycle.py`
- `vvl/management/commands/vvl_lifecycle_audit.py`
- `vvl/tests/test_reconcile_lifecycle.py`
- `docs/vvl/VVL-WAVE-4-WP-F2-8-SECURITY-RECONCILIATION-REPORT.md` (this file)

Modified (defect fix + tests):
- `vvl/api/ack.py` — settle announce ledger on `complete` ack.
- `vvl/services.py` — `mark_ready` reopens ledger on re-announce.
- `vvl/reconcile.py` — hash-drift branch reopens ledger.
- `vvl/reconcile_lifecycle.py` — repair refreshes ledger row.
- `vvl/tests/test_api_contract.py`, `vvl/tests/test_reconcile.py` —
  regression coverage.

No migrations (no schema changes). No Spark-repo changes this wave.
No frontend changes this wave.

## 11. Test commands and exact results

| Command | Result |
|---|---|
| `venv/bin/python manage.py test vvl -v1` (full suite, `local` settings, **post-fix**) | **246 tests, OK** (440s) |
| `venv/bin/python manage.py test vvl.tests.test_api_contract vvl.tests.test_reconcile vvl.tests.test_reconcile_lifecycle vvl.tests.test_pipeline` | **79 tests, OK** (post-fix) |
| `venv/bin/python manage.py test vvl.tests.test_reconcile_lifecycle` | 8/8 OK |
| Spark `npx vitest run tests/vvl-*.test.ts` (unit) | 96 passed |
| Spark PG tests (`SPARK_VVL_PGURL=postgresql://spark_admin:***@127.0.0.1:55432/spark`) | 27 passed |
| Spark targeted runtime/context: `a06-context`, `e09-unified-runtime`, `sara-c01-contracts`, `vvl-retrieval` | 90/91 passed; **1 pre-existing unrelated failure** (see §12) |
| Frontend `npx eslint src/features/vvl/` | clean |
| Frontend `npx tsc --noEmit` | clean (exit 0) |
| `manage.py vvl_lifecycle_audit` (live, with `VVL_SPARK_DSN`) | 12 findings, all `identity_mismatch` test residue |
| `manage.py shell → reconcile_ingestion()` (live, post-fix) | `{scanned: 8, announced: 0, reannounced: 0, hash_reannounced: 0}` |

Note on the earlier failed run: an initial full-suite invocation used
`DJANGO_SETTINGS_MODULE=pwaninet.settings.hosted_dev`, whose
`SECURE_SSL_REDIRECT=True` produced 301-vs-JSON failures (108F/13E). That
was a **test-invocation artifact, not a code regression** — the suite was
re-run under the default `pwaninet.settings.local` (manage.py default)
and passed 245/245. No code change was needed.

## 12. Unresolved risks and deferred work

- **Pre-existing Spark test failure**: `tests/e09-unified-runtime.test.ts`
  S11 expects `spark-cli` tool count = `zane` + 15 (got 22 vs 37). No
  Wave-4 (or VVL) change touches tool registration; the working tree
  contains unrelated uncommitted work. Classified **pre-existing /
  unrelated** — not fixed (out of scope).
- **Synthetic identity residue**: `docver:vvl.900xxx/910xxx` index rows in
  the dev Spark DB are PG-test artifacts; audit reports them as
  `identity_mismatch` (report-only). Cleaning them is a destructive dev-DB
  operation left to the owner.
- **Unbounded failed-ingestion retries**: a `failed`/`gone` ack leaves the
  announce ledger `ANNOUNCED`, so reconcile re-announces roughly hourly
  until success or manual retry. Bounded only by Spark-side idempotency;
  a max-attempt policy would be a follow-up, not implemented (no new
  features this wave).
- **No HTTP new-version endpoint**: adding a version to an existing
  document is only reachable via `services.create_version` (used by the
  pipeline and tests); the browser upload API creates new documents only.
  Documented as a functional gap for a future wave — the versioning
  regression therefore exercised the canonical service path.
- **Not verified**: a live end-to-end Spark *chat turn* consuming VVL
  fragments was not re-exercised this wave (covered by Spark runtime unit
  tests and prior-wave live retrieval proofs); production deployment,
  WP-F1 citations, library redesign and cover generation remain out of
  scope per the stop condition.
- This wave passing is **not** a production-readiness claim.

## 13. Confirmations

- **No commits, pushes, stashes, resets, or production deployments**
  occurred at any point in Wave 4.
- **All existing uncommitted work preserved** — both repositories' dirty
  trees are intact; Wave-4 changes are additive/fix-scoped only.
- Hosted-dev only; the only restarts performed were the uvicorn adapter
  and Celery worker (required to load the ack/reconcile fix), each via
  the established dev-services path with health gates.
