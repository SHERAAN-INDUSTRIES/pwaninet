# 03 — React Streaming and Interactions

## Routing

`/pwanimate/*` → `routeLoaders.spark` → `IntegratedSpark`
(`src/features/spark/integrated.tsx`). On mount it calls
`GET /api/spark/engine/config/`:

- `{enabled:true}` → renders `SparkEnginePage`
  (`src/features/spark-engine/page.tsx`, ~1160 lines).
- otherwise → legacy `SparkPage` (unchanged rollback path).

The "Engine" badge and "Auto" model label in the header come from the
engine page; legacy conversations remain reachable through the legacy
page and are never migrated or deleted.

## Client (`src/features/spark-engine/api.ts`)

Typed wrapper over `fetch` for every endpoint in doc 02. The SSE consumer
uses `fetch` + `response.body.getReader()` (not `EventSource`, because
POST-adjacent auth headers/CSRF and `after=` replay are easier to control);
chunks are parsed into ordered `SparkEvent`s (`stream.connected`,
`run.accepted`, `run.started`, `message.started`, `message.text.delta`,
`message.completed`, `usage.updated`, `usage.finalized`, `run.completed`,
`run.failed`, `run.cancelled`, tool and interaction events). Sequence
numbers (`seq`) and `Last-Event-ID`/`?after=` give reconnect replay;
duplicate events are deduplicated by `id`/`seq`.

## Page behavior

- Composer `#pwanimate-input` + `#pwanimate-send-btn` (Enter submits,
  Shift+Enter newline). While a run is active the button becomes
  "Stop generation" → `POST …/cancel`.
- Conversation rail lists engine conversations from
  `GET …/conversations`; new chat → `POST …/conversations`; rename →
  `PATCH`; delete → `DELETE`.
- On conversation select: `GET …/messages?limit=100` restores history;
  `POST …/resume` refreshes metadata after reloads.
- Assistant text accumulates from `message.text.delta` events into the
  message keyed by `messageId`; rendered with the shared `SparkMarkdown`
  (KaTeX, code blocks). Verified: `katex` markup present after the math
  prompt.
- Model selector populated from `GET …/v0/models`; shows real availability
  (`ineligible` reasons surfaced, e.g. quota exhaustion). Selection is
  sent per-run (`model` field on `POST /v0/runs`); "Auto" omits it and
  uses profile defaults. Backend validates via `validateSelection`.
- Regenerate → `POST …/conversations/:id/regenerate` → new run; protected
  writes are not silently repeated (gateway `describeApproval` governs).
- Errors render as retryable states; engine-unavailable does not fall
  back to legacy inference mid-conversation.

## Interactions (SILC)

Interaction events render through `EngineTextAnswer` (multiple choice,
numeric, etc.) inside the assistant turn; submissions go to
`POST /v0/runs/:id/interactions/:iid/respond` — authoritative server-side
grading, no answer keys in the browser, unsupported kinds get text
fallbacks. No arbitrary model HTML/JS is executed.

## Verified in browser (Playwright, hosted dev, 2026-12-07)

| Check | Result |
|---|---|
| Login → `/pwanimate` engine mode | pass (`config` 200, composer present) |
| Greeting → streamed reply | pass (~10 s incl. provider latency) |
| LaTeX rendering | pass (`katex` in DOM) |
| Enrolled-units tool call | pass (`toolSucceeded:1`, honest empty answer) |
| New conversation | pass (201 + fresh run) |
| Reload restore | pass (`restoredHasProbe:true`) |
| Cancel running response | pass (`POST …/cancel` 200) |
| Mobile 390×844 | pass (composer visible/usable) |
| Explicit model run | pass (`gemini-3.1-flash-lite`, completed "OK") |
| Exhausted model | pass (429 `capacity`, real provider reason) |

See `evidence/browser-trace.json` (every `/api/spark/engine/*` request with
status) and `evidence/*.png`.

## Not yet exercised live

- A run that actually emits a SILC interaction (endpoint + renderer are
  wired; needs a prompt/scenario that triggers one).
- Like/dislike/sources/read-aloud: rendered disabled unless the engine
  reports support — no fabricated feedback records.
