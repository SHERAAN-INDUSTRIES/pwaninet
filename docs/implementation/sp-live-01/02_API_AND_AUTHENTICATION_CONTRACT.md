# 02 — API and Authentication Contract

## Trust chain

1. Browser holds only the Django session cookie
   (`__Host-vasto_app_dev_sessionid`, Secure, HttpOnly, SameSite=Lax) plus a
   `csrftoken` cookie for unsafe methods. No Spark credential ever reaches
   the browser.
2. Django (`SparkEngineProxyView`) authenticates the session
   (`IsAuthenticated`), mints a short-lived delegation via
   `pwanimate.services.spark_delegation.issue_delegation_token(user,
   request.session, scopes=ENGINE_SCOPES)` (session-bound, revocable), and
   adds HMAC assertion headers.
3. Spark `SparkEventServer` (`delegationAuth`) verifies the assertion:
   `x-spark-app`, `x-spark-user`, `x-spark-exp`, `x-spark-nonce`,
   `x-spark-meta` (base64url) and `x-spark-assertion` = hex HMAC-SHA256 over
   `v1\n<app>\n<user>\n<exp>\n<nonce>\n<meta>` keyed by
   `SPARK_GATEWAY_SECRET` (≥32 chars). Clock skew bounded by
   `maxSkewSeconds`.
4. The gateway maps the asserted principal to a per-user connected
   `SparkRuntime`; `VastoBridgeClient.adoptDelegation` installs the
   delegated token in memory for `spark.academic.*` / capability calls back
   into Vasto (`/api/spark/academic/*`, `/api/spark/capabilities/*`).

## Endpoint inventory (browser-facing, same origin)

All under `/api/spark/engine/` on `app-dev.pwaninet.app`. Session auth +
CSRF (`X-CSRFToken` header or `csrfmiddlewaretoken`) for POST/PUT/PATCH/
DELETE; `Referer` required by Django CSRF for unsafe methods.

| Method | Path | Upstream | Notes |
|---|---|---|---|
| GET | `/api/spark/engine/config/` | — | `{enabled, engine:"spark"}` routing flag |
| GET | `/api/spark/engine/v0/models` | `GET /v0/models` | provider/model inventory with honest `ineligible` reasons |
| GET | `/api/spark/engine/v0/conversations` | `GET /v0/conversations` | list, `?q&offset&limit` |
| POST | `/api/spark/engine/v0/conversations` | `POST /v0/conversations` | create (model field rejected — profile defaults) |
| GET | `/api/spark/engine/v0/conversations/:id` | `GET /v0/conversations/:id` | summary incl. per-run stats |
| PATCH | `/api/spark/engine/v0/conversations/:id` | `PATCH …` | rename (`{title}`) |
| DELETE | `/api/spark/engine/v0/conversations/:id` | `DELETE …` | delete |
| GET | `/api/spark/engine/v0/conversations/:id/messages` | `GET …/messages` | paginated messages |
| POST | `/api/spark/engine/v0/conversations/:id/resume` | `POST …/resume` | resume metadata |
| POST | `/api/spark/engine/v0/conversations/:id/regenerate` | `POST …/regenerate` | re-run latest user turn → `{run_id, events_url}` |
| POST | `/api/spark/engine/v0/runs` | `POST /v0/runs` | admit run `{input, conv_id?, client_request_id?, model?}` → 202 `{run_id, events_url}` |
| GET | `/api/spark/engine/v0/runs/:runId` | `GET /v0/runs/:runId` | run snapshot (status, text, usage, interactions) |
| GET | `/api/spark/engine/v0/runs/:runId/events?after=<seq>` | `GET …/events` | SSE stream, `Last-Event-ID` honored, replay via `after` |
| POST | `/api/spark/engine/v0/runs/:runId/cancel` | `POST …/cancel` | cancel running run |
| POST | `/api/spark/engine/v0/runs/:runId/interactions/:iid/respond` | same | SILC/interaction submission `{answer, submission_id}` |

Catch-all: any other `/v0/*` path is forwarded verbatim after segment
sanitization (`''`, `.`, `..`, `\`, NUL rejected → 400).

For run admission and regeneration, Django replaces any client-supplied
`preferences` value with the authenticated user's persisted Pwanimate
preferences. A database read failure returns 503 rather than silently
generating with defaults; the native A05 instruction assembler validates
and applies supported preferences.

## Streaming behavior

- `/events` paths or `Accept: text/event-stream` → `StreamingHttpResponse`,
  `Cache-Control: no-cache`, `X-Accel-Buffering: no`; upstream bytes are
  yielded chunk-by-chunk (`requests` `stream=True`, 4 KiB reads).
- All other responses → `HttpResponse` byte passthrough (never DRF
  `Response` — that re-encodes bodies and 406s on event-stream Accept).
- `perform_content_negotiation` is pinned to `JSONRenderer` so DRF's
  `initial()` cannot 406 a request whose `Accept` matches no renderer.
- nginx `/api/spark/` location: `proxy_buffering off`, 600 s
  read/send timeouts, `spark_write` rate zone (30 r/m, burst 20).
- Fastify `/v0/*` proxy: `reply.hijack()` + raw `node:http` pipe,
  hop-by-hop headers stripped, abort propagation both directions.

## Security properties verified

- Unauthenticated `/api/spark/engine/config/` → 403 DRF detail.
- Cross-user conversation read → 404 `not_found`; foreign list → empty.
- Conversation `owner` = `{appId:"spark", userId:"<django pk>"}` —
  stable delegated identity, no model-supplied identity anywhere.
- Delegation tokens: short TTL (≤3600 s, default 900 s), session-bound
  revocation, scoped (`academic:read`, `documents:read`, …).
- Assertion secret shared only between Django settings and Spark `.env`;
  never sent to the browser; `SPARK_ENGINE_URL` restricted to loopback.
- CSRF enforced by Django on unsafe methods; nginx `limit_except` mirrors
  the allowed verb set.
- Provider API keys live only in Spark `.env`; `/v0/models` exposes model
  IDs and eligibility, never keys.

## Error contract (observed)

- Ineligible/exhausted explicit model → HTTP 429
  `{"error":"capacity","message":"selection '…' is not authorized …"}`.
- Upstream unreachable → 502 `{"error":{"code":"engine_unavailable"}}`.
- Invalid path segments → 400 `invalid_request`.
- Engine disabled (`SPARK_ENGINE_ENABLED=false`) → honest unavailable
  response; frontend falls back to legacy Spark page only via the explicit
  config flag, never silently mid-conversation.
