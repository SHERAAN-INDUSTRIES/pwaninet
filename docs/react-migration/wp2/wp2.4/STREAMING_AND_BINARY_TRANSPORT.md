# WP2.4 — Streaming & Binary Transport Contract

Verified against source; no transport code changed (Spark/SALS untouched,
WS credential work stays WP2.5).

## SSE endpoints

### `POST /api/pwanimate/chat/` — conversational SSE

- Negotiation: `Accept: text/event-stream` on POST (`views.py:227`);
  `EventStreamRenderer` registered so Accept negotiation works.
- Without SSE Accept → normal JSON `Response` (same `_post_chat` logic).
- Framing: `event: <type>\ndata: <json>\n\n`; keep-alive `: keep-alive\n\n`
  every ~12s queue timeout.
- Event types: `status` (`{stage}`), `activity` (public-safe activity
  events), `academic_consent`, `chunk` (`{text}` token deltas),
  terminal `response` (`{status_code, data}` — the usual JSON payload
  serialized inside the event). UTF-8 JSON, compact separators.
- Headers: `Content-Type: text/event-stream`,
  `Cache-Control: no-cache, no-transform`, `X-Accel-Buffering: no`,
  `X-Content-Type-Options: nosniff`.
- Execution: orchestrator runs on a daemon `threading.Thread`; disconnect
  does **not** cancel it (queue producer keeps running; bounded by
  daemon/thread lifetime). For durable work use agent-runs instead.
- Continuation: `resume_run_id`/`interaction_id` payloads route to
  `resume_run_response` → journal-tail SSE (below), never the in-process
  queue.

### Agent-run journal-tail SSE — `/api/pwanimate/agent-runs/{run_id}/stream/`
(+ `/events/` polling, `/cancel/`, `/retry/`)

- Durable: journal lives in Postgres (`agent_journal.events_after`),
  seq-cursor `after_seq`; works across processes/restarts.
- Events replay missed journal entries then live-poll (`TAIL_POLL_SECONDS`)
  until settled or `TAIL_MAX_SECONDS`; terminal `_sse_response(200,…)`;
  timeout yields `504 {"error":"still running…"}` SSE frame.
- `interaction_accepted` event carries `{run_id, interaction_id}`.
- **Disconnect does NOT cancel the durable run** — verified: the run is
  journaled server-side; clients resume via `resume_run_id`/`after_seq`.
  (Requirement satisfied by existing architecture; no change made.)
- Token deltas are not journaled (bounded strategy) — clients get
  activity events live + final answer at completion.

### Upload progress

- **Not SSE.** `GET /api/uploads/{id}/events/` = paginated JSON list
  (`UploadEventSerializer`, PageNumber 20); clients poll. Upload
  authorize/complete/retry/cancel are JSON POSTs.

## Binary / file contracts

| Route family | Transport | Auth | Headers/behavior |
|---|---|---|---|
| `documents/document/<uuid:share_id>/download/` (`serve_download`) | `FileResponse` attachment | policy-checked; private docs owner-only else 404 | `Content-Disposition: attachment`, `private, no-store`, records `DocumentDownload` |
| `documents/private-resource-files/<file_id>/<asset>/` | `FileResponse` inline | `DocumentAccessPolicy.can_read` + owner for AI resources | `inline`, sanitized filename, `private, no-store, max-age=0`, `nosniff` |
| Pwanimate offline document file | `FileResponse` | owner/policy | same family |
| `/download/app/latest/` etc. (APK) | file download | public | binary APK/QR SVG |
| `/api/media/klipy/`, `messaging/api/media-proxy/` | proxied media | varies | media bytes, not JSON |

- **Range requests**: not implemented — `FileResponse` streams whole
  files; no `Accept-Ranges`/`Content-Range` support found. PDF viewing
  relies on browser fetch of full file or preview assets
  (`preview`/`thumbnail` JPEG derivatives exist for AI resources).
  Documented gap; adding Range is a feature-package decision.
- MIME types from `mimetypes.guess_type` / stored `mime_type`;
  `X-Content-Type-Options: nosniff` on private assets.
- Private/no-store preserved on all private binary responses (WP2.1
  policy holds).

## WebSocket event schemas

- Channels consumers under `realtime/consumers.py` + app consumers;
  groups like `chat_{conversation_id}`, `notifications_{user_id}`.
- WP2.1 hardened origin allowlist + session auth; WP2.2 logout broadcasts
  `force_logout`; **WS credential/token replacement remains WP2.5** —
  out of scope here.
- Event payload shapes are per-consumer (chat_message, notification,
  presence); React must treat them as versioned-by-deployment, not
  contract-frozen until WP2.5 documents the envelope.

## Client rules

- SSE: parse `event:`/`data:` frames; handle `: keep-alive`; the terminal
  `response`/`_sse_response` frame carries the real status+payload —
  HTTP 200 on the stream does NOT mean the operation succeeded.
- Never retry SSE POSTs automatically (WP1 rule); durable runs resume via
  `resume_run_id`, not by resubmitting the prompt.
- Binary: use `fetch`/`<a download>`; do not JSON-parse; honor
  `Content-Disposition` filename; expect no Range support.
