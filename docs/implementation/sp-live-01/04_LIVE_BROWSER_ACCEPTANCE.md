# 04 — Live Browser Acceptance

Environment: hosted development stack on this machine —
`https://app-dev.pwaninet.app` (nginx :8088 → uvicorn :8010,
settings `pwaninet.settings.hosted_dev`), Spark gateway :8790,
Spark API :3100, Celery workers, PostgreSQL/Redis via `.dev-services`.
Test account: `oauth_test_user` (uid 109) on hosted_dev DB.

Browser automation: Playwright Chromium via
`.cache/acceptance.mjs` (script preserved in the session; equivalent steps
below are manual-reproducible).

## Sanitized runtime trace (curl equivalent of the browser path)

```
POST /api/spark/engine/v0/conversations            → 201 conv-57a6dd55…
POST /api/spark/engine/v0/runs {input, conv_id}    → 202 run_mxd53w6u…
GET  /api/spark/engine/v0/runs/run_mxd53w6u…/events
  stream.connected → run.accepted → run.started → message.started
  → message.text.delta ×3 ("Integration" " successful" ".")
  → usage.updated {inputTokens:6969, outputTokens:43, source:"harness"}
  → message.completed → usage.finalized → run.completed
GET  …/conversations/conv-…/messages               → user+assistant persisted
```

Full SSE capture: `evidence/sse-trace.txt` (run `run_mxd5g35v51a7lrg9`,
reply "trace-ok", 8125/2 tokens).

## Browser acceptance results (2026-12-07 ~13:45–13:52 +0300)

| # | Criterion | Result | Evidence |
|---|---|---|---|
| 1 | Login to Vasto | pass — redirected to `/home` | `01-after-login.png` |
| 2 | Open Spark page | pass — engine mode, "Spark Engine" badge | `02-spark-page.png` |
| 3 | Send greeting | pass — conversation auto-created (201) | `03-greeting-response.png` |
| 4 | Genuine streamed response | pass — SSE 200, deltas rendered live | `browser-trace.json` |
| 5 | Mathematical question | pass — integral answered with working | `04-math.png` |
| 6 | LaTeX render | pass — `katex` markup in assistant DOM | `04-math.png` |
| 7 | Enrolled units | pass — `toolSucceeded:1`; honest "not enrolled" (0 enrollments in DB) | `05-units.png` |
| 9 | Authorized documents | partially — same academic bridge scope; user has no enrolled units/documents to retrieve, so no positive document hit was possible with this account | — |
| 10 | Cancel running response | pass — Stop → `POST …/cancel` 200 | `07-cancel.png` |
| 11 | New conversation | pass — fresh conv + run | `browser-trace.json` |
| 12 | Restore after reload | pass — `restoredHasProbe:true` | `06-after-reload.png` |
| 13 | Switch model | pass — explicit `gemini/gemini-3.1-flash-lite` run completed; selector lists real inventory | API trace |
| 14 | Provider failure handling | pass — exhausted `sambanova/*` → 429 `capacity` with real provider error; no silent fallback | curl |
| 15 | Conversation ownership | pass — uid 113 GET on uid 109 conv → 404; list empty | curl |
| 16 | Mobile responsiveness | pass — 390×844 composer usable | `08-mobile.png` |
| 17 | SILC interaction | not triggered — no run emitted an interaction; renderer/submission path implemented | — |
| 18 | Legacy path not invoked | pass — all traffic observed on `/api/spark/engine/*`; zero `/api/pwanimate/` AI calls during engine runs | `browser-trace.json` |

Conversation CRUD additionally verified via API: rename (PATCH → title
"Linear Algebra help"), delete (200 `{deleted:true}`), regenerate
(202 → new `run_id`), resume, messages pagination.

## Traces linking the full path

Browser request → `browser-trace.json` (URL + status per call) →
Django `backend.log` (`spark delegation issued jti=… uid=109 scopes=…`
per proxied request) → Spark `spark-api.log` (`/v0/*` incoming requests)
→ `spark-gateway.log` (`spark gateway runtime on http://127.0.0.1:8790`)
→ SSE event journal (`evidence/sse-trace.txt`) → provider usage payloads
(`usage.updated`/`usage.finalized`, `source:"harness"`).

## Defects found and fixed during acceptance

1. DRF `Response` re-encoded upstream JSON as a string and 406'd
   event-stream requests → `HttpResponse` passthrough + pinned
   `perform_content_negotiation` (pwninet `9289690`).
2. nginx `/api/spark/` `limit_except` denied PATCH → template updated
   (vasto-frontend `fa2eaae`).

## Remaining blockers

- SILC live interaction unproven (needs an interaction-emitting scenario).
- Document retrieval positive case needs a test account with enrollments
  and authorized documents.
- Provider breadth limited by free-only policy: openrouter daily quota and
  sambanova credits are exhausted; gemini/groq/cerebras/gemma-free models
  remain eligible (see `/v0/models` `ineligible` flags).
