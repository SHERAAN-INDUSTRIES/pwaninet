# 05 — Security and Performance

## Security model

| Layer | Control |
|---|---|
| Browser → Django | Session cookie (`__Host-` prefixed, Secure, HttpOnly, SameSite=Lax); CSRF token + Referer on unsafe methods; `IsAuthenticated` on every engine route; nginx `limit_except` verb allowlist + `spark_write` rate zone. |
| Django → Spark | Per-request HMAC-SHA256 assertion (`v1\napp\nuser\nexp\nnonce\nmeta`), TTL ≤120 s, shared secret only in backend `.env` ↔ Spark `.env`; `SPARK_ENGINE_URL` loopback-only; no service credential in browser, localStorage, or model output. |
| Spark → Vasto bridge | Delegation token installed in memory only (`adoptDelegation`); session-bound revocation; scopes `academic:read`, `documents:read` (+ engine-required set); stable `userId` = Django pk; per-user `SparkRuntime` keyed by asserted subject → account-switch isolation. |
| Runtime → providers | Keys only in Spark `.env`; free-only policy enforced by provider eligibility (`SPARK_FREE_ONLY=true`); exhausted/paid models rejected before any spend (`429 capacity` observed). |
| Content | Path segment sanitization (`..`, `\`, NUL rejected); hop-by-hop headers stripped at both proxies; `Accept-Encoding: identity` so SSE is never compressed; no model HTML/JS execution (SILC specs are validated data). |

Verified negative tests: unauthenticated config → 403; foreign
conversation → 404; foreign list → empty; invalid model → 429 with real
reason; PATCH before nginx fix → 403 (now allowed deliberately).

## Performance measurements (observed, hosted dev, single user)

| Metric | Observed |
|---|---|
| Browser→gateway→Spark admit (`POST /v0/runs`) | ~1.3 s (incl. delegation mint + runtime connect) |
| First `message.text.delta` after admit | ~3.7–8.4 s (provider TTFT; run-dependent) |
| Full greeting run (submit→`run.completed`) | ~4–10 s |
| Usage per run | ~7–8k input tokens (system+context), 1–43 output |
| `/v0/models` inventory | ~15k models, single request, honest `ineligible` reasons |
| SSE delivery | chunked, `X-Accel-Buffering: no` end-to-end; deltas rendered incrementally (no full-response buffering observed) |

Design choices protecting latency:

- Per-user runtimes are created lazily and reused across runs in a
  conversation (no per-message process/provider spin-up beyond the first).
- History capped at 40 messages for admit context.
- `requests` stream passthrough with 4 KiB reads; no intermediate
  buffering in Django or Fastify.
- `SPARK_ENGINE_PROXY_TIMEOUT_MS=600000` covers long provider runs;
  nginx timeouts 600 s match.

Not yet measured: peak runtime memory under concurrency, multi-user
load. The gateway is single-process; horizontal scale-out would need
sticky routing or shared run journal (documented as future work, not a
current blocker for the founder's dev environment).

## Resource notes

- Three supervised processes added to hosted dev: `spark-gateway`
  (node, e09), `spark-api` (node, Fastify), plus existing Django/Celery.
- Conversation persistence is SQLite
  (`SPARK_CONVERSATION_DIR` or `~/.local/state/spark/conversations/
  workspace.sqlite`) — server-safe, survives restarts (verified via
  reload + backend restarts during the session).
