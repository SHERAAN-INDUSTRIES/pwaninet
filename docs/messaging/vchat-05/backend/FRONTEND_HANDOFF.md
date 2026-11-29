# Frontend Handoff (VCHAT-05B)

Contracts the React client can consume now. All endpoints are same-origin,
session-authenticated, JSON unless noted.

## 1. Gallery / media rail

`GET /messaging/v1/react/conversations/{id}/media/?type=media|docs|audio|links&page=N`

- `type=media` now deduplicated: each item appears once. Item:
  `{id, type, url, created_at, name}`; `id` is the `MessageAttachment` pk
  (or `legacy_{message_id}` for pre-normalization rows — treat as opaque).
- `url` is the authorized transport (Range + `private, no-store`) — use for
  full media, not thumbnails.
- `has_next` / `next_page` for pagination.

## 2. Attachment metadata (in message payloads)

`MessageSerializer.attachments[]` now includes:

```json
{"id": 123, "file_url": "/messaging/api/media/attachments/123/",
 "file_type": "image", "caption": null, "order": 0,
 "size": 123456, "width": 1600, "height": 900, "duration": null,
 "processing_status": "...", "thumbnail_url": null,
 "media_version": "att:123:ab12cd34...", "created_at": "..."}
```

- `thumbnail_url`: `null` until generated — render geometry-based
  placeholder; retry later or on `processing_status` change. Never hotlink
  storage URLs.
- `media_version`: stable per stored bytes — use as image cache key
  (`?v=` is unnecessary; the URL is stable, version is for your store).
- `width`/`height`/`duration` may be `null` — layout must tolerate.

## 3. Thumbnails

`GET /messaging/api/media/attachments/{id}/thumbnail/` (via `thumbnail_url`)

- 200 = JPEG derivative (≤320px). 404 = not a member / unsupported type /
  video poster still rendering — fall back, do not retry aggressively.
- Same auth as originals; `private, no-store` — do not put in shared caches.

## 4. Discovery search

`GET /messaging/v1/react/contacts/discover/?q=&page=&page_size=`

See `DISCOVERY_API_CONTRACT.md`. Key points: `relationship` ∈
`friend|following|contact|user`, `has_conversation` flag, stable ordering,
30 req/min per user. Search covers non-followed discoverable accounts.
Starting a chat still uses the existing create-conversation flow.

## 5. Presence

Two surfaces:

- **Snapshot**: `GET /messaging/v1/react/presence/?ids=1,2,3` →
  `{presence: {"1": {online, last_seen}}}`; absent id = unknown (not
  offline). Call on conversation-list / avatar render.
- **Live**: `user_status` events arrive on the existing
  `/ws/notifications/` socket (no new endpoint):
  `{type:'user_status', user_id, username, is_online, last_seen}` —
  scoped to users you share a conversation or follow graph with.
  Handle `is_online:false` → show `last_seen`; `true` → clear it.

Do not use `user.is_online` from user payloads for live presence — it is a
legacy DB flag, not authoritative.

## 6. Send idempotency

Keep sending `temp_id` (UUID per outgoing message/group) on:

- `POST /messaging/api/attachments/upload/` (incl. `is_voice_note`)
- `POST /messaging/api/attachments/batch-upload/`
- WS send payloads

On retry after a lost ack, resend the **same** `temp_id` — the server
replays the committed messages (same ids). A `409` means the original send
is still in-flight; retry shortly. Never regenerate `temp_id` for a retry.

## 7. Reactions

No contract change. Existing add/remove toggle + `reaction` conversation
events unchanged; self-reactions never notify.
