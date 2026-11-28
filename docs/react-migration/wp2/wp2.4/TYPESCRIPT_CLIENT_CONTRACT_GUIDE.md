# WP2.4 — TypeScript Client Contract Guide

Readiness assessment for generating/consuming typed DTOs in
`vasto-frontend` (read-only during WP2.4 — no code generated there).

## Artifact inventory

| Artifact | Covers | Fitness for codegen |
|---|---|---|
| `evidence/openapi_drfx.yml` | 228 paths / 338 DRF operations | **Partial** — 528 pre-existing validation errors; safe for hand-checked endpoints only until serializer backlog triaged |
| `evidence/api-v1-supplementary.openapi.json` | all 16 `/api/v1/` endpoints | **Ready** — authored against verified WP2.2/WP2.3 contracts |
| `evidence/api_inventory.json` | 1002 resolved routes | Reference for route→contract mapping, not a schema |

## Type hazards the generator must respect

1. **Anonymous vs authenticated** — `/api/v1/auth/session/` returns
   `state: anonymous|challenge_pending|authenticated`; bootstrap returns
   401 for the first two. Types must be a discriminated union on `state`,
   never a single optional-account shape.
2. **Pending 2FA vs completed login** — `challenge_pending` carries a
   `challenge` object; `authenticated` carries `account`. Same union.
3. **int vs UUID identifiers** — comments/groups use `number`; posts,
   documents, uploads, Spark resources use UUID `string`. Never `number`
   for share_ids.
4. **JSON vs SSE** — `/api/pwanimate/chat/` returns JSON *or*
   `text/event-stream` depending on `Accept`; agent-run stream/events are
   always SSE/paginated-json respectively. Types must not conflate the
   SSE frame envelope (`event:`/`data:`) with the JSON payload inside the
   terminal `response`/`_sse_response` frame.
5. **File metadata vs bytes** — document/upload/pwanimate file endpoints
   return `FileResponse` bytes; metadata comes from the JSON detail/list
   endpoints. Do not type binary responses as JSON.
6. **Nullable vs optional** — bootstrap `unread.*` is `int|bool|null`
   (null = service unavailable); `release.*`/`invites.*` fields may be
   null; DRF serializers vary. Null ≠ absent.

## Recommended consumption strategy (for WP2.6/WP4)

1. Merge `api-v1-supplementary.openapi.json` paths into the DRF schema
   (or keep as a second document) — they are the auth/bootstrap contract.
2. For DRF surfaces, generate types per-domain after the serializer
   validation backlog is triaged; until then hand-write DTOs for the
   endpoints WP1 actually consumes (posts, comments, conversations,
   documents list/detail, notifications, uploads session).
3. WP1's typed transport already enforces: credentialed same-origin,
   CSRF header, reject HTML/redirect, account-generation keys. The
   backend contracts above satisfy those requirements.
4. Error parsing must accept BOTH families: WP2.x
   `{"error":{"code","message"}}` and DRF `{"detail"|field-errors}` —
   normalize client-side (see RESPONSE_AND_ERROR_CONTRACT.md).

## Route→integration mapping (highlights)

| React need | Backend route | Contract doc |
|---|---|---|
| Auth state | `GET /api/v1/auth/session/` | AUTH_API_CONTRACT (WP2.2) |
| CSRF bootstrap | `GET /api/v1/auth/csrf/` | same |
| Login/logout/2FA/recovery/email/accounts | `/api/v1/auth/*` | same + supplementary OpenAPI |
| App context | `GET /api/v1/bootstrap/` (+`/unread/`) | BOOTSTRAP_API_CONTRACT (WP2.3) |
| Feed/posts/comments | `/api/posts/`, `/api/comments/` | this inventory + DRF schema |
| Documents | `/documents/api/documents|my-documents/` | DRF schema; `share_id` uuid |
| Messaging | `/messaging/v1/conversations|messages/` | cursor `limit`+`before_id` |
| Notifications | `/notifications/api/` | PageNumber |
| Groups | `/groups/api/…` | mixed FBV+ViewSet actions |
| Spark chat | `POST /api/pwanimate/chat/` | SSE contract (this package) |
| Spark runs | `/api/pwanimate/agent-runs/…` | journal `seq`/`after_seq` |
| Uploads | `/api/uploads/…` | idempotent lifecycle |
| Search | `/search/suggest/` (partial) | unified search API = gap |

## Explicit gaps (not WP2.4 scope)

- Unified `GET /api/v1/search/` — WP0-documented missing contract.
- Preferences `GET/PATCH /api/v1/me/preferences/` — proposed, not built.
- Admin API surface `/api/v1/admin/…` — proposed, not built.
- WS event envelope versioning — WP2.5.
