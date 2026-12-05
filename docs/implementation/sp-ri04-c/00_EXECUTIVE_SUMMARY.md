# SP-RI04-C — Executive Summary

## Mission

Connect the independent Spark Engine to Vasto's authorized development
academic data through a secure capability bridge:

```
Spark CLI → Spark native runtime → authenticated Vasto capability bridge
         → Vasto authorization policy → authorized application data
```

Spark never queries Vasto's database directly; every read crosses an
authenticated, authorized, contract-validated HTTP boundary.

## Branches / worktrees

| Repo | Worktree | Branch |
|---|---|---|
| pwaninet (Vasto) | `/home/zayne/projects/pwaninet-sp-ri04-c` | `feat/sp-ri04-vasto-bridge` |
| Spark | `/home/zayne/projects/Spark/Spark-sp-ri04-c` | `feat/sp-ri04-vasto-bridge` |

## What was built

| Area | Implementation |
|---|---|
| Service authentication | `pwanimate/api/spark_bridge.py` — DRF `TokenAuthentication` restricted to allowlisted `ServiceAccount`s (`SPARK_BRIDGE_SERVICE_ACCOUNTS`), `X-Spark-App: spark` binding, feature flag `SPARK_BRIDGE_ENABLED` (default off). Session cookies are explicitly rejected as service credentials. |
| Delegated identity | `pwanimate/services/spark_delegation.py` — short-lived (≤3600 s, default 900 s) Django-signed delegation tokens bound to `{app, user, scopes, jti, session_key, exp}`; per-request verification of signature, audience, expiry, scope, registry membership, user status and live session; revocation via jti registry in the dedicated `sparkbridge` cache. |
| Delegation management | `POST/DELETE /api/spark/delegation/` — interactive session auth only; service accounts cannot self-delegate. |
| Capability surface | `POST /api/spark/capabilities/<cap>/` — all 10 SARA capabilities (`documents.list/discover/resolve/retrieve/coverage/structure/traverse/expand/inspect`, `citations.resolve`) executed as the delegated user through `SaraCapabilityService` + `DocumentAccessPolicy`. |
| Academic surface | `GET /api/spark/academic/<section>/` — `profile`, `units`, `semester`, `documents`, `textbooks`, `timetable`, `planner`; minimum authorized read projections of existing academic data only. |
| Contract reconciliation | Vasto capability serializers/service upgraded to emit **SARA contract 2.0** payloads (full provenance, `unicode_codepoints` source spans, delivered-content hashes, pinned `doc:`/`docver:`/`idxver:` ids, honest coverage/sufficiency/gap taxonomies). |
| Spark client | `packages/bridge/` (`@spark/bridge`) — `VastoBridgeClient` with CSRF→login→delegation-mint flow, credential store (`~/.config/spark/vasto-bridge.json`, mode 0600), contract-validated requests/responses, sanitized errors, delegation refresh/retry. |
| Spark CLI | `spark vasto status|login|logout|academic <section>|call <capability>` behind `SPARK_VASTO_BRIDGE=1` + `VASTO_BASE_URL` + `VASTO_SERVICE_TOKEN`. |
| Dev environment | `scripts/sp-ri04-c-dev.sh` + `scripts/sp_ri04c_dev_seed.py` — one-command isolated dev DB (`pwaninet_spri04c`), Mode-A corpus seed, service-account token issuance. |

## Key decisions

- **Delegation token over raw session forwarding**: Spark holds a user-bound,
  short-lived, scoped, revocable credential — never the user's password or
  session cookie on the wire to capability endpoints. See docs 02/03.
- **Server-derived identity always**: the delegated `user_id` comes from the
  verified token claims, never from request payloads or model output.
- **Contract 2.0 as the wire truth**: client validates every request payload
  and response payload against `packages/contracts` Zod schemas before use;
  violations fail closed as `contract_violation`.
- **Honest uncertainty**: no prescribed-textbook designation exists in Vasto,
  so `textbooks` returns candidates + explicit uncertainty; unsupported
  `documents.inspect` modes return explicit errors.

## Verification status

- Vasto `pwanimate.tests.test_spark_bridge`: **25/25 PASS**
- Vasto `pwanimate.tests.test_rag_i02a`: **49/49 PASS** (+21-test subset
  re-run after the discovery unit-id fix — PASS)
- Spark `pnpm check`: **488 tests PASS**, lint + workspace boundaries clean
- Live E2E on `pwaninet_spri04c` + spark_vector: login → delegation →
  `academic profile/units/semester/documents/textbooks/timetable/planner` →
  `documents.discover` → `documents.retrieve` → `documents.coverage` — all
  verified with real HTTP calls (doc 13).

## Conditions / open items

- Mode B (founder-approved controlled corpus) and Mode C (founder-approved
  real account) require founder action — precise asks in docs 06/14.
- `coverage_state` reports `unknown` for seeded documents because
  `DocumentCoverageManifest` rows are not produced by the synthetic seeder;
  the contract reports this honestly rather than fabricating coverage.
- No production deployment, push, merge, corpus-wide reindex, or legacy
  Spark migration performed.
