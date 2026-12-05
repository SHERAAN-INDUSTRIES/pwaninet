# 13 — Test Results

All commands run in the SP-RI04-C worktrees on 2026-12-04.

## Vasto — bridge suite

```bash
cd /home/zayne/projects/pwaninet-sp-ri04-c
DJANGO_SETTINGS_MODULE=pwaninet.settings.local \
  /home/zayne/projects/pwaninet/venv/bin/python manage.py test \
  --noinput --keepdb pwanimate.tests.test_spark_bridge
```

**Result: 25 tests, OK** (~206 s; each test pays synchronous
notification/device-alert timeouts — log noise is expected).

Covers: issuance, scoped subsets, session requirement, service-account
self-delegation block, single/cross-user revocation, logout-kills-
delegation, flag disabled, session-auth rejection, non-service token,
inactive/unlisted service account, wrong app header, missing/tampered/
expired/wrong-app delegation, insufficient scope, cross-user isolation,
unknown section, unsupported capability, no-secrets-in-response.

## Vasto — RAG-I02-A regression

```bash
DJANGO_SETTINGS_MODULE=pwaninet.settings.local \
  /home/zayne/projects/pwaninet/venv/bin/python manage.py test \
  --noinput --keepdb pwanimate.tests.test_rag_i02a
```

**Result: 49 tests, OK** (~282 s). After the `unit:<pk>` discovery fix,
targeted re-run `DiscoveryTestCase + ScopeTestCase + CapabilityTestCase`
= **21 tests, OK**.

## Spark — workspace checks

```bash
cd /home/zayne/projects/Spark/Spark-sp-ri04-c
pnpm check        # prettier + eslint + boundaries + build + typecheck + vitest + build
pnpm exec vitest run tests/vasto-bridge.test.ts
```

**Result: `pnpm check` fully green — 23 files, 488 tests passed.**
Bridge suite alone: 10/10.

## Live E2E (real HTTP, `pwaninet_spri04c` + spark_vector)

Server: `runserver 127.0.0.1:8010` with `SPARK_BRIDGE_ENABLED=true`,
`SPARK_BRIDGE_SERVICE_ACCOUNTS=spark-cli`,
`PWANIMATE_SELFHOSTED_EMBEDDINGS_URL=http://127.0.0.1:18100/v1/embeddings`.

```bash
set -a; . .env.sp-ri04-c.spark; set +a   # SPARK_VASTO_BRIDGE=1 etc.
node apps/cli/dist/main.js vasto login             # → "Logged in … sp_ri04c_student"
node apps/cli/dist/main.js vasto status            # logged in, scopes listed
node apps/cli/dist/main.js vasto academic profile  # real enrollment data
node apps/cli/dist/main.js vasto academic units    # SMA B203 + SCS B207
node apps/cli/dist/main.js vasto academic documents # unit→doc associations
node apps/cli/dist/main.js vasto call documents.discover \
  '{"intent":"linear algebra vectors","scope_hint":"enrolled","limit":5}'
node apps/cli/dist/main.js vasto call documents.retrieve \
  '{"query":"vector spaces span basis","mode":"hybrid","scope":{"kind":"auto","unit_ids":["unit:1"]},"limit":3}'
node apps/cli/dist/main.js vasto call documents.coverage '{"document":{…}}'
```

Observed:
- `academic profile` → `user_id`, programme/level/semester/year,
  2 enrolled units — all real rows.
- All 7 academic sections returned 200 with honest empty states where
  no data exists (`textbooks.candidates:[]`, `timetable.active:false`,
  `planner` empty arrays).
- `documents.discover` → ranked candidates, `matched_units:["unit:1"]`,
  contract-validated response.
- `documents.retrieve` → `status:"partial"` EvidenceBundle with full
  provenance (`origin:extracted_source`, `extraction_method:
  native_parser`, `unicode_codepoints` source spans, sha256
  `content_hash`, `doc:`/`docver:`/`idxver:` pins).
- `documents.coverage` → honest `state:"unknown"` report (no manifest
  rows for seeded docs — see doc 07).

## Not executed

- Mode B/C with real founder documents/accounts (founder action
  required — doc 06/14).
- `documents.traverse`/`expand`/`inspect`/`citations.resolve` over live
  HTTP — covered by the 49-test suite on the same code path; traverse
  additionally exercised in `TraversalTestCase`.
