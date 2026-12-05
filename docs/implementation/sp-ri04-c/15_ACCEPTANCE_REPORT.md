# 15 — Acceptance Report

Milestone: **SP-RI04-C — Secure Vasto Development Capability Bridge**
Branches: `feat/sp-ri04-vasto-bridge` in both worktrees. Date: 2026-12-04.

## Requirement checklist

### Architecture
- [x] Spark CLI → authenticated bridge → authorization → authorized app
      data; Spark never touches Vasto's DB (all access via HTTP
      capabilities; verified in code + E2E).
- [x] Isolated worktrees on `feat/sp-ri04-vasto-bridge` in both repos.

### Authentication (brief §3)
- [x] Spark application authenticated (DRF service token +
      `ServiceAccount` allowlist + `X-Spark-App` binding).
- [x] Vasto user identity established independently of model output
      (session login → signed delegation; `uid` from verified claims).
- [x] Delegated authority bound to app + user (+ implicit tenant =
      deployment); short-lived (≤3600 s, default 900 s), scoped.
- [x] Audience, expiry, integrity verified per request; replay bounded
      by jti registry + session binding; revocation supported (jti delete,
      logout, service-account deactivation, flag off).
- [x] Least privilege: two read scopes; no write capabilities added.
- [x] Service credentials never exposed to the model or disk
      (env-only `VASTO_SERVICE_TOKEN`).
- [x] Arbitrary identity headers never trusted (strict contract schemas
      reject identity fields; `request.spark_user` server-derived).
- [x] No unrestricted impersonation (service accounts cannot delegate;
      scopes ⊆ user permissions).
- [x] Existing auth infra reused (authtoken, ServiceAccount, sessions,
      cache backends); mechanism + alternatives + threat model +
      dev→prod path documented (doc 02).
- [x] No permanent dev bypass (flag defaults off; all paths verified).

### Capability integration (brief §4)
- [x] All 10 capabilities reconciled to contract 2.0 and verified
      (suite + live calls).
- [x] Unsupported inspection modes → explicit errors (no fabricated
      diagram/OCR/VLM interpretation).
- [x] Academic reads: profile, units, semester, unit-document
      associations, textbook candidates w/ uncertainty, timetable,
      planner — all from existing authorized data; no invented records;
      no new writes.

### Test data (brief §5)
- [x] Mode A deterministic synthetic corpus seeded and verified.
- [~] Mode B controlled corpus — ingestion path ready; **founder
      documents required** (doc 06/14).
- [~] Mode C authorized account — dev-account path proven with
      `sp_ri04c_student`; **founder account required** for the real
      demonstration (doc 06/14).

### Controlled indexing (brief §6)
- [x] Subset inspected, embedded via spark_vector, pinned generations,
      staged chunks per version, retrieval + citation path verified,
      rollback/idempotency demonstrated, existing versions preserved.
- [x] No corpus-wide reindex; no production DB; isolated dev infra.

### Textbook identification (brief §7)
- [x] Unit resolution, document associations, metadata, structure,
      coverage all available; absent authoritative designation →
      candidates + explicit uncertainty; no popularity-based "main"
      textbook (doc 08).

### Security & isolation (brief §8)
- [x] Full matrix in doc 09 — 25 bridge tests + 49 capability tests +
      10 client tests + live E2E; sanitized errors, no sensitive logs,
      no model-controlled authz.

### Development operations (brief §9)
- [x] `scripts/sp-ri04-c-dev.sh` one-command startup; ports/env/health
      checks documented without secrets (doc 10).

### Compatibility (brief §10)
- [x] Legacy paths untouched; feature flags default off; no React
      frontend work; no legacy Spark migration (doc 12).

### Reports (brief §11)
- [x] All 16 reports under `docs/implementation/sp-ri04-c/` (00–15).

## Verification summary

| Suite | Result |
|---|---|
| `test_spark_bridge` | 25/25 PASS |
| `test_rag_i02a` | 49/49 PASS (+21 targeted re-run PASS) |
| Spark `pnpm check` | 488 tests PASS, lint+boundaries clean |
| Live E2E | login, 7 academic sections, discover, retrieve, coverage — all verified |

## Acceptance status

**Conditionally accepted** — all implementable scope is complete and
verified. Final acceptance of Mode B/C data paths awaits the founder
actions listed in doc 14; the code paths they exercise are already
proven with the synthetic corpus and dev account.
