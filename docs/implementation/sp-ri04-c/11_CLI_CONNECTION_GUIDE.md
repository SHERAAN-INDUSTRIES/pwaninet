# 11 — CLI Connection Guide

## Enable the integration (feature-flagged, off by default)

```bash
set -a; . /home/zayne/projects/pwaninet-sp-ri04-c/.env.sp-ri04-c.spark; set +a
# exports: SPARK_VASTO_BRIDGE=1, VASTO_BASE_URL, VASTO_SERVICE_TOKEN
cd /home/zayne/projects/Spark/Spark-sp-ri04-c
node apps/cli/dist/main.js vasto ...    # or `spark vasto ...` once packaged
```

## Commands

| Command | Behavior |
|---|---|
| `vasto status` | bridge flag, base URL, app id, login state, delegation expiry, scopes |
| `vasto login` | interactive prompt, or `VASTO_USERNAME`/`VASTO_PASSWORD` env; runs CSRF → session login → delegation mint |
| `vasto logout` | revokes the jti server-side, ends session, clears local credentials |
| `vasto academic <section>` | `profile\|units\|semester\|documents\|textbooks\|timetable\|planner` — pretty JSON |
| `vasto call <capability> [json]` | any of the 10 capabilities; payload validated client-side first |

Examples verified live:

```bash
node apps/cli/dist/main.js vasto academic profile
node apps/cli/dist/main.js vasto call documents.discover \
  '{"intent":"linear algebra vectors","scope_hint":"enrolled","limit":5}'
node apps/cli/dist/main.js vasto call documents.retrieve \
  '{"query":"vector spaces span basis","mode":"hybrid","scope":{"kind":"auto","unit_ids":["unit:1"]},"limit":3}'
node apps/cli/dist/main.js vasto call documents.coverage \
  '{"document":{"document_id":"doc:…","document_version_id":"docver:…:v1","index_version_id":"idxver:1:i0"}}'
```

## Credential storage

- `~/.config/spark/vasto-bridge.json` (override `SPARK_CREDENTIALS_FILE`),
  mode `0600`, dir `0700`: session cookie, CSRF token, delegation token,
  jti, expiry, scopes, display name.
- `VASTO_SERVICE_TOKEN` stays in the environment — never written to disk,
  never logged, never placed in model-visible payloads.
- Delegation auto-refreshes near expiry (`SPARK_DELEGATION_REFRESH_SKEW_SECONDS`);
  on 401/403 the client re-mints once, then asks for re-login.

## Errors

`Vasto bridge error [<code>]: <sanitized message>` — codes include
`not_enabled`, `auth_failed`, `contract_violation`, `delegation_failed`,
`http_error`, `bad_response`. Server internals are stripped before
display.
