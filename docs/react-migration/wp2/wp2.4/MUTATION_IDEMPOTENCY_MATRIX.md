# WP2.4 — Mutation Idempotency Matrix

Classification of mutation endpoints React will likely call. WP1 offline
outbox stays disabled; no new idempotency keys were added in WP2.4 —
improvements are documented per-endpoint for their feature packages.

Classes: **NATURAL** (retry converges), **KEYED** (idempotent with
validated key), **PROHIBITED** (non-idempotent; retry creates
duplicates), **NEEDS-SUPPORT** (requires server work first).

## Messaging

| Endpoint | Class | Evidence |
|---|---|---|
| `POST /messaging/v1/messages/` (send) | **PROHIBITED** | `MessageViewSet.create` always inserts; `temp_id`/`client_id` is echoed for correlation only — no server dedup (`messaging/views.py:384`). Retry → duplicate message. NEEDS-SUPPORT: unique `(conversation, sender, client_token)` or dedup window. |
| Reactions on messages | NATURAL-ish | toggle semantics via reaction endpoints; verify per-action before relying |
| `POST …/mark_read`, `add_member` | NATURAL | state-setting operations converge |
| Conversation create | PROHIBITED | `create_conversation` inserts; no dedup key observed |

## Posts / social

| Endpoint | Class | Evidence |
|---|---|---|
| `POST /api/posts/` | **PROHIBITED** | `PostViewSet.create` → `create_post_for_user`; no idempotency key |
| `POST /api/posts/{id}/like/`-style toggles (`like`, `image_like`, comment `like`) | NATURAL | `toggle_post_like_for_user` uses `select_for_update` + exists-check (`post_service.py:281`); comment like toggles (`comment_service.py:190`) |
| `POST …/repost/`, `DELETE …/repost/` | NATURAL | `toggle_repost` exists→delete / else create (`repost_service.py:154`) |
| `POST /api/comments/` | PROHIBITED | plain create; no dedup |
| Follow/unfollow, photo likes | NATURAL | toggle/`get_or_create` patterns |

## Documents / uploads

| Endpoint | Class | Evidence |
|---|---|---|
| `POST /api/uploads/` (session create) | PROHIBITED→KEYED candidate | creates `UploadRecord`; retry duplicates sessions. Upload `id` (uuid) is the natural key once created |
| `POST /api/uploads/{id}/authorize/` | NATURAL | "Re-call on expiry; never restarts" — mints presigned URLs idempotently |
| `POST /api/uploads/{id}/complete/` | **NATURAL (verified)** | `UploadCompleteView` docstring: "Fully idempotent" — repeat returns same post/document 200; `select_for_update` + `post_id`/`document_id` short-circuit; bad state → 409 (`uploads/views.py:259`) |
| `POST …/retry/`, `…/cancel/`, `…/delete/` | NATURAL | state-machine transitions; repeat safe |
| `PATCH/DELETE /documents/api/documents/{share_id}/` | NATURAL | PUT/PATCH converge; DELETE is soft-archive (idempotent-ish; second delete → 404/archived state) |
| Bookmark/rate | KEYED | `bookmark`/`rate` actions — bookmark toggles; rating upserts per user (verify serializer) |

## Spark / pwanimate

| Endpoint | Class | Evidence |
|---|---|---|
| `POST /api/pwanimate/chat/` (JSON) | **PROHIBITED** | each POST creates user+assistant turns; retry duplicates conversation turns. SSE path same |
| `POST …/agent-runs/{id}/cancel/`, `/retry/` | NATURAL | state transitions on durable run |
| `POST …/follow-ups/{id}/execute/` | **NEEDS-SUPPORT** | `execute_follow_up_action` runs the proposed action; result `{executed}`/202 — repeat may re-execute; needs executed-marker check per action type |
| `POST /api/pwanimate/actions/{id}/` (approve/decline/undo) | NATURAL-ish | `ActionService` transitions PendingAction status; verify consumed-state rejection per action |
| Memory write/delete, reminders | NATURAL | CRUD converge |
| Billing STK push | **PROHIBITED** | payment initiation must never auto-retry |

## Groups / notifications / misc

| Endpoint | Class | Evidence |
|---|---|---|
| Join/leave/approve/reject/assign-role | NATURAL | membership state transitions |
| Announcements CRUD | NATURAL | REST semantics |
| `POST /notifications/api/…/bulk_action/` | NATURAL | state transitions on notification set |
| Push subscribe/unsubscribe | NATURAL | endpoint upsert semantics |
| `POST /api/v1/auth/*` unsafe ops | per WP2.2 | login/register/recovery have their own rate limits + single-use grants; logout idempotent |

## Rules for React (WP1 contract)

- PROHIBITED endpoints: disable unsafe-write retry; show explicit
  "did it send?" uncertainty UI instead of silent resend.
- Upload flow is the safest write path: session → authorize → complete
  is designed idempotent end-to-end.
- Spark chat: never auto-retry a prompt; use `resume_run_id` continuation
  for durable agent runs.
- Any endpoint marked NEEDS-SUPPORT gets a feature-package ticket, not a
  WP2.4 patch — domain logic is out of scope.
