# 06 — Canonical Merge and Startup Runbook

## Canonical state (2026-12-07)

| Repo | Branch | Commits |
|---|---|---|
| `/home/zayne/projects/Spark/Spark` | `main` | `910a639` feat(sp-live-01): spark engine gateway |
| `/home/zayne/projects/pwaninet` | `main` | `0ee3142` consolidate SP-LIVE-01 gateway (+ SP-RI04-C, NVIDIA); `9289690` DRF passthrough fix |
| `/home/zayne/projects/vasto-frontend` | `main` | `109bab5` spark integration (engine page/api); `6cf3193` hosted spark supervision; `fa2eaae` nginx PATCH/PUT |

Caveats:

- The Spark **working checkout** is currently on `feat/sp-bei-01` (SP-BEI-01
  agent's branch, dirty scenario files preserved). It also carries an
  identical cherry-pick `1294012`; canonical `main` = `910a639`. Services
  run from the working tree — code identical to main for all SP-LIVE-01
  files.
- pwninet `0ee3142` bundles SP-LIVE-01 gateway work with SP-RI04-C bridge
  and NVIDIA provider consolidation (same commit, owner-authored).
- Docs live in `pwninet/docs/implementation/sp-live-01/` (this directory).

## Founder startup (hosted dev, this machine)

```bash
# 1. Spark engine services (gateway :8790 + API :3100)
cd /home/zayne/projects/vasto-frontend
npm run hosted:spark          # ensures both; refuses port conflicts

# 2. Backend must have in /home/zayne/projects/pwaninet/.env:
#    SPARK_ENGINE_ENABLED=true
#    SPARK_ENGINE_URL=http://127.0.0.1:3100
#    SPARK_ENGINE_ASSERTION_SECRET=<same as Spark SPARK_GATEWAY_SECRET>
#    SPARK_ENGINE_ASSERTION_TTL_SECONDS=120

# 3. If backend code changed:
npm run hosted:backend        # restarts uvicorn only (brief API blip)

# 4. Frontend release (only when src/ changed):
npm run hosted:deploy         # build + atomic publish + health gate

# 5. Verify
npm run hosted:status         # backend, proxy, spark-gateway, spark-api
npm run hosted:verify
curl -s https://app-dev.pwaninet.app/api/spark/engine/config/   # 403 anon
# logged-in: {"enabled":true,"engine":"spark"}
```

Logs: `.cache/hosted-dev/{backend,spark-gateway,spark-api,proxy}.log`.

## Spark-side manual run (without hosted supervisor)

```bash
cd /home/zayne/projects/Spark/Spark
set -a; . ./.env; set +a
node experiments/e09-unified-runtime/src/index.ts serve --gateway --port 8790 &
pnpm --filter @spark/api build && node apps/api/dist/main.js &   # :3100
```

`SPARK_GATEWAY_SECRET` (≥32 chars) and `SPARK_CONVERSATION_DIR` come from
`.env`; `SPARK_DEFAULT_PROVIDER`, `SPARK_FREE_ONLY`, `VASTO_BASE_URL`,
`SPARK_VASTO_BRIDGE`, `VASTO_SERVICE_TOKEN` configure the connected
runtime and bridge.

## Cutover / rollback

- Engine routing is server-controlled: `SPARK_ENGINE_ENABLED=false` in
  pwninet `.env` → config returns `{enabled:false}` → React serves the
  legacy Spark page. No data migration; legacy conversations untouched.
- To disable Spark services: `npm run hosted:stop` stops all supervised
  processes; Django keeps serving legacy Spark.

## Verification commands actually run

- Spark: `tsc -p` on e09 (clean); e03 has a PRE-EXISTING
  `benchmark.ts(39,10)` TS2352 unrelated to this work.
- pwninet: `manage.py check` (0 issues) under `hosted_dev`; import check
  of `spark_engine` under both `local` and `hosted_dev`.
- vasto-frontend: `tsc --noEmit`, eslint, prettier clean (earlier
  session); `hosted:backend`/`hosted:verify` health gates all PASS.
- Live: Playwright acceptance script + curl API matrix (doc 04).

## Handover notes for SP-INT-01

- `pwanimate/ai/*` provider work (NVIDIA etc.) was committed by the owner
  in `0ee3142`; SP-LIVE-01 does not route through it — engine conversations
  never touch legacy Pwanimate inference.
- `spark.academic.*` bridge calls reuse `spark_delegation` + the existing
  `/api/spark/academic/*` and `/api/spark/capabilities/*` endpoints.
- SILC/memory/SALS events flow through the same A03 event journal; memory
  consent/proposal interactions render via existing components where the
  runtime emits them.
