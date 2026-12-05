# 12 — Legacy Compatibility

## Feature flags (all default-off / opt-in)

| Flag | Default | Effect |
|---|---|---|
| `SPARK_BRIDGE_ENABLED` (Vasto) | `false` | delegation endpoint 404, bridge endpoints 403 |
| `SPARK_BRIDGE_SERVICE_ACCOUNTS` | `spark-cli` | allowlist of ServiceAccount names |
| `SPARK_VASTO_BRIDGE` (Spark) | unset/`0` | `vasto` commands report `not_enabled` |
| `VASTO_BASE_URL`, `VASTO_SERVICE_TOKEN` | unset | required when flag on |

## Untouched legacy paths

- `POST /api/pwanimate/sara/capabilities/<cap>/`
  (`pwanimate/api/sara_capabilities.py`) — session-authed SARA endpoint
  unchanged; still works exactly as before.
- `UnifiedRetrievalService`, legacy Spark implementation, React frontend —
  not modified.
- `pwanimate/tests/test_rag_i02a.py` — only contract-version pins and one
  payload key updated for 2.0 (`expanded`→`sections`); all 49 tests pass.

## Contract version negotiation

`SUPPORTED_CONTRACT_VERSIONS = ["1.0","2.0"]`; Vasto now emits `2.0`.
`negotiatedContractVersion` fails closed on unknown versions. The Spark
client injects `contract_version: "2.0"` into retrieve/traverse payloads
when absent. Existing 1.0-era internal callers are unaffected — the
service's internal API is version-agnostic; only wire payloads changed.

## Workspace boundaries (Spark repo)

`@spark/bridge` added to `scripts/boundaries.mjs` allowlist and root
`package.json` workspace deps. Note: the allowlist is global, so
`@spark/bridge` is importable from any package — same treatment as
`@spark/config`/`@spark/contracts`. The bridge package itself imports
only `@spark/contracts`, `zod`, and Node builtins (verified in
`packages/bridge/package.json`).

## Regression evidence

- `pnpm check` (Spark): format, eslint+boundaries, build, typecheck,
  **488 vitest tests**, all green.
- Vasto bridge suite 25/25; RAG-I02-A suite 49/49 (+21-test targeted
  re-run after the discovery unit-id change — green).
- No migrations added; no model fields changed; no destructive ops.
