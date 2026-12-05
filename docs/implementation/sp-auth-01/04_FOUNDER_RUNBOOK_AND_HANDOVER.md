# SP-AUTH-01 — Founder Runbook & Handover

## Branches and commits

| Repo | Worktree | Branch | Commit |
|---|---|---|---|
| pwaninet (Vasto) | `/home/zayne/projects/pwaninet-sp-auth-01` | `feat/sp-auth-01` | `e84d227` (+ this hash fix) |
| Spark | `/home/zayne/projects/Spark/Spark-sp-auth-01` | `feat/sp-auth-01` | `8cbc568` |

The integrated baseline both branches sit on:
`pwaninet main @ fa6575a` (SP-RI04 integration) and
`Spark main @ 8d75298` (incl. SPARK-TUI-02 branding).

## One-time Vasto setup (dev)

```bash
cd /home/zayne/projects/pwaninet-sp-auth-01
# uses the shared venv; isolated DB pwaninet_spri04c
SP_RI04C_PORT=8011 VENV=/home/zayne/projects/pwaninet/venv \
  bash scripts/sp-ri04-c-dev.sh --seed-corpus

# register the public OAuth client (idempotent)
DB_NAME=pwaninet_spri04c DJANGO_SETTINGS_MODULE=pwaninet.settings.local \
  SPARK_BRIDGE_ENABLED=true /home/zayne/projects/pwaninet/venv/bin/python \
  manage.py register_spark_cli_oauth
```

The dev server comes up on `http://127.0.0.1:8011` with the bridge
enabled and writes `.env.sp-ri04-c.spark` (port-aware).

## Spark CLI setup

```bash
cd /home/zayne/projects/Spark/Spark-sp-auth-01
pnpm install && pnpm -r build
set -a; . /home/zayne/projects/pwaninet-sp-auth-01/.env.sp-ri04-c.spark; set +a
# or: export SPARK_VASTO_BRIDGE=1 VASTO_BASE_URL=http://127.0.0.1:8011 \
#        VASTO_SERVICE_TOKEN=<from .env.sp-ri04-c>
```

## Daily commands

```bash
spark login                  # browser OAuth (opens Vasto authorize page)
spark login --no-browser     # prints URL for manual/browser-on-another-device
spark whoami                 # live identity from /o/userinfo/
spark auth status            # non-secret state: method, user, expiry, backend
spark auth refresh           # force refresh-token rotation
spark logout                 # revoke delegations + token family, clear creds
spark doctor [--deep]        # connectivity + config + credential checks
spark chat                   # TUI; gate offers Sign in / Offline / Exit
spark chat --offline         # explicit local-only mode
spark vasto academic profile # capability bridge calls (unchanged)
```

`spark` resolves via `pnpm spark` → `scripts/spark.mjs`; `spark chat`
dispatches to the e09 unified runtime.

## Account switching

1. `spark logout` (revokes server-side; clears keyring/file).
2. `spark login` as the other account.
3. Conversation history is isolated automatically — the store is
   `~/.local/state/spark/conversations/workspace-<account>.sqlite`.

## Credential storage

- **Preferred**: OS keyring — Secret Service via `secret-tool`
  (Linux), detected by a real store/lookup/clear probe.
- **Fallback**: `~/.config/spark/vasto-bridge.json`, mode 0600 — used
  only when no keyring answers; `auth status` reports which backend is
  active (`credential_backend`).
- `VASTO_SERVICE_TOKEN` stays env-only and is never written to disk by
  the client.

## Environment variables

| Var | Purpose | Default |
|---|---|---|
| `SPARK_VASTO_BRIDGE` | enable bridge+auth gate | `0` |
| `VASTO_BASE_URL` | Vasto origin | `http://127.0.0.1:8000` |
| `VASTO_SERVICE_TOKEN` | service credential (env only) | — |
| `VASTO_OAUTH_CLIENT_ID` | public client id | `spark-cli` |
| `VASTO_OAUTH_SCOPES` | authorize scopes | `openid profile spark:bridge` |
| `SPARK_OAUTH_TIMEOUT_SECONDS` | browser wait | `300` |
| `SPARK_OAUTH_REFRESH_SKEW_SECONDS` | refresh skew | `60` |
| `SPARK_CREDENTIALS_FILE` | override file-store path | XDG path |
| `SPARK_AUTH_GATE` | `off` disables TUI gate (tests/headless) | — |
| `SPARK_CONVERSATION_DIR` | override conversation store dir | `~/.local/state/spark/conversations` |

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `spark doctor` → vasto unreachable | backend not running: `bash scripts/sp-ri04-c-dev.sh --check` |
| authorize page 404s / wrong consent page | ensure server runs the `feat/sp-auth-01` worktree code (reloader picks up edits) |
| login hangs at "Waiting for authorization" | browser never completed; timeout is 300 s — rerun `spark login` |
| `auth status` shows `file` backend | no Secret Service daemon; file fallback is intentional — check `secret-tool` availability |
| capability calls 401 after login | delegation TTL is 900 s — the client re-mints automatically; if it persists, `spark auth refresh` then retry |
| `spark chat` exits with auth message (non-TTY) | expected fail-closed; use `spark login` first or `--offline` |
| issuer shows port 8000 while server is on another port | cosmetic in dev; client normalizes endpoints to `VASTO_BASE_URL` |

## Rollback

- Spark: `git checkout main` (or previous branch) in `Spark-sp-auth-01`;
  `pnpm -r build`. CLI reverts to `vasto`-only commands; stored OAuth
  creds are ignored by the old schema (extra fields tolerated, but run
  `spark logout` first on the new build to revoke server-side).
- Vasto: `git checkout main` in `pwaninet-sp-auth-01`; restart the dev
  server. DOT provider config reverts; `spark-cli` Application row can
  remain (unused) or be deleted via Django shell.
- No database migrations were added; no production deploy performed.

## Remaining blockers / founder actions

1. **Real-account browser pass** — scenarios A, B, G, J with the
   founder's own Vasto account in a real browser (procedure: run
   `spark login`, complete the Vasto consent page, verify `spark whoami`
   and `spark chat`).
2. **Mode B/C corpus** — founder-approved documents/account for
   scenarios D–F (carried over from SP-RI04-C).
3. **Second account** for scenario G isolation proof.
4. Optional: branded DOT consent template; Device Authorization Grant
   for headless environments.
