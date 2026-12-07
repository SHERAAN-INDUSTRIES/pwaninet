# 01 — SP-LIVE-01 Live Integration Implementation

Independent Spark Engine end-to-end through the Vasto React Spark page.

Execution path (verified live):

```
Browser (React /pwanimate)
  → same-origin /api/spark/engine/*  (Django session + CSRF)
  → HMAC principal assertion (SPARK_ENGINE_ASSERTION_SECRET)
  → Spark Fastify API 127.0.0.1:3100  (/v0/* byte-level proxy)
  → spark serve --gateway 127.0.0.1:8790  (delegationAuth)
  → per-user connected SparkRuntime (e09 unified runtime)
  → provider engine (E08) + spark.academic.* bridge tools (Vasto delegation)
```

## Canonical commits

| Repo | Branch | Commit | Content |
|---|---|---|---|
| Spark/Spark | `main` | `910a639` | gateway, delegated auth, /v0 API, serve --gateway, Fastify proxy |
| pwaninet | `main` | `0ee3142` + `9289690` | `spark_engine.py` gateway, routes, settings; DRF passthrough fix |
| vasto-frontend | `main` | `109bab5` + `6cf3193` + `fa2eaae` | engine page/api, hosted spark supervision, nginx PATCH/PUT |

Note: the Spark working checkout currently sits on `feat/sp-bei-01` (another
agent's branch) which also carries an identical cherry-pick `1294012`; `main`
holds the canonical `910a639`. Runtime code is identical.

## What was built

### Spark Engine (`/home/zayne/projects/Spark/Spark`)

- `experiments/e03-streaming-protocol/src/sse.ts` — `delegationAuth`:
  HMAC-SHA256 principal assertions (`x-spark-app/user/exp/nonce/meta` +
  `x-spark-assertion`, skew via `maxSkewSeconds`); `modelsFor` hook for
  `GET /v0/models`; `regenerate` hook for
  `POST /v0/conversations/:id/regenerate`; `admit` accepts `history`.
- `experiments/e03-streaming-protocol/src/runs.ts` — history-aware admit.
- `experiments/e09-unified-runtime/src/gateway.ts` (new) — `SparkGateway`:
  lazy per-user connected `SparkRuntime` sessions keyed by delegated subject;
  `admitExtras` supplies provider/harness/eventTap/`describeApproval`/
  `history` (last 40 messages; regenerate excludes the final user turn);
  `persistHooks` append user + assistant messages to
  `SqliteConversationStore` on admit / `run.completed|failed|cancelled`.
- `experiments/e09-unified-runtime/src/index.ts` — `spark serve --gateway`
  (`SPARK_GATEWAY_SECRET` ≥32 chars, `SPARK_CONVERSATION_DIR`, `--offline`).
- `experiments/e09-unified-runtime/src/runtime.ts` — `admitBundle` accepts a
  per-request `selection` (explicit model outranks profile default, validated
  by `validateSelection`).
- `packages/bridge/src/client.ts` — `VastoBridgeClient.adoptDelegation()`:
  installs a delegated token in memory only (no persistence, no CLI OAuth).
- `packages/config/src/index.ts` — `SPARK_ENGINE_URL` (loopback-only default
  `http://127.0.0.1:8790`), `SPARK_ENGINE_PROXY_TIMEOUT_MS` (600000).
- `apps/api/src/index.ts` — `app.all("/v0/*")` streaming reverse proxy
  (`reply.hijack()` + `node:http` pipe, hop-by-hop headers stripped,
  `x-accel-buffering: no`, 502 JSON on upstream failure).
- `scripts/spark.mjs` — dispatches `serve` to the e09 entrypoint.

### PwaniNet (`/home/zayne/projects/pwaninet`)

- `pwanimate/api/spark_engine.py` (new) — `SparkEngineConfigView`
  (`GET /api/spark/engine/config/` → `{enabled, engine}`) and
  `SparkEngineProxyView` (`/api/spark/engine/v0/<path>`): session auth
  (`IsAuthenticated`), per-request delegation mint via
  `delegation.issue_delegation_token(user, request.session, scopes=ENGINE_SCOPES)`,
  HMAC assertion headers matching the Spark contract, streaming
  `StreamingHttpResponse` for `/events` or `Accept: text/event-stream`,
  JSON passthrough otherwise. Path-segment sanitization, hop-by-hop header
  filtering, `X-Accel-Buffering: no`.
- `pwanimate/api/spark_bridge.py` — mounts `engine/config/` and
  `engine/v0/…` routes.
- `pwninet/settings/base.py` — `SPARK_ENGINE_ENABLED` (default false),
  `SPARK_ENGINE_URL`, `SPARK_ENGINE_ASSERTION_SECRET` (must equal Spark's
  `SPARK_GATEWAY_SECRET`), `SPARK_ENGINE_ASSERTION_TTL_SECONDS` (120).
- `.env` (untracked) — `SPARK_ENGINE_ENABLED=true`,
  `SPARK_ENGINE_URL=http://127.0.0.1:3100`, assertion secret matching Spark.

### Vasto React (`/home/zayne/projects/vasto-frontend`)

- `src/features/spark-engine/api.ts` — typed `SparkEngineApi` client
  (config, models, conversations CRUD, runs, SSE event stream via fetch +
  ReadableStream, cancel, regenerate, interactions).
- `src/features/spark-engine/page.tsx` — `SparkEnginePage`: reuses the
  existing Spark visual identity (`spark.css`, `SparkMarkdown`, composer,
  conversation rail, model selector, stop/cancel, error/retry). No fabricated
  messages; all state comes from engine events + conversation API.
- `src/features/spark/integrated.tsx` — server-controlled branch: fetches
  `/api/spark/engine/config/`; `enabled` → `SparkEnginePage`, else legacy
  `SparkPage` (explicit rollback, no silent fallback).
- `src/features/spark/spark-page.tsx` — exports `SparkMarkdown`.
- `scripts/hosted-dev.py` + `package.json` — `spark-gateway` (:8790) and
  `spark-api` (:3100) supervised processes; `npm run hosted:spark`.
- `ops/hosted-dev/nginx.conf.template` — `/api/spark/` allows
  GET/POST/PUT/PATCH/DELETE (PATCH needed for conversation rename).

## Live verification highlights (2026-12-07, hosted dev)

- Real browser login → `/pwanimate` → engine mode → greeting streamed via
  SSE (`run.accepted → run.started → message.started → message.text.delta…
  → usage.updated → run.completed`), genuine provider tokens
  (e.g. 6969 in / 43 out on first run).
- Math question rendered LaTeX (`katex` present in assistant DOM).
- "Which units am I enrolled in?" → `toolSucceeded: 1` in run stats;
  honest "not enrolled" (user has zero `StudentUnitEnrollment` rows).
- Reload restored the conversation from `GET …/messages`.
- Cancel button → `POST /v0/runs/:id/cancel` → 200.
- Explicit model `gemini/gemini-3.1-flash-lite` run completed; exhausted
  `sambanova/*` model rejected up-front with HTTP 429 `capacity` and the
  real provider reason — no silent paid fallback.
- Cross-user access to a conversation → 404; foreign user's list empty.
- Mobile viewport (390×844): composer visible and usable.

Evidence: `evidence/` (screenshots, `browser-trace.json`, `sse-trace.txt`).

## Known limitations / remaining work

- SILC interaction rendering/submission path exists
  (`EngineTextAnswer`, `/v0/runs/:id/interactions/:iid/respond`) but no live
  SILC interaction was triggered during acceptance; needs a scenario that
  elicits one.
- Feedback controls (like/dislike/sources/read-aloud) are honest-disabled
  where the engine has no backing endpoint.
- Attachments/multimodal ride on SMIP workstream; not exercised here.
- Spark checkout runs from `feat/sp-bei-01` working tree; identical code is
  on `main` (`910a639`).
