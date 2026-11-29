# Media Metadata Contract (VCHAT-05B / B2)

Authoritative source: `MessageAttachment` rows serialized by
`MessageAttachmentSerializer` (`messaging/serializers.py`) inside
`MessageSerializer.attachments`, and surfaced on gallery items by
`get_conversation_media_items`.

## Attachment identity

| Field | Type | Notes |
|-------|------|-------|
| `id` | int | Stable `MessageAttachment` pk. Gallery items use this id; true-legacy `Message.attachment` rows use `legacy_{message_id}`. |
| `media_version` | string | `att:{id}:{sha1(file.name:size)[:16]}` — changes when stored bytes change (e.g. transcode). Use for client cache validation. |
| `order` | int | Position within the message (media groups). |

## Media descriptors

| Field | Type | Notes |
|-------|------|-------|
| `file_type` | string | `image`, `video`, `document`, `audio`, `sticker`, `gif`. |
| `size` | int | Bytes. |
| `width` / `height` | int? | Client-supplied values are validated (`_clean_dimension`, 1–65535) at upload; Pillow probe overrides image geometry authoritatively; ffprobe backfills video geometry only when absent. |
| `duration` | float? | Seconds where applicable (audio/video). |
| `processing_status` | string | Existing pipeline status field, now exposed in the contract. |
| `caption` | string? | Per-attachment caption. |
| `created_at` | datetime | ISO-8601. |

## URLs

| Field | URL | Auth |
|-------|-----|------|
| `file_url` | `/messaging/api/media/attachments/{id}/` | Conversation membership; ETag + Range; `Cache-Control: private, no-store`. |
| `thumbnail_url` | `/messaging/api/media/attachments/{id}/thumbnail/` | Same membership check; `null` until a derivative exists — clients must treat null as "not yet" and fall back to geometry/placeholder. |

Both are same-origin authorized transports (`messaging/views.py`:
`chat_attachment_media`, `chat_attachment_thumbnail` → `_chat_media_response`).
Raw storage/CDN URLs are never emitted for chat attachments.

## Realtime exposure

`MessageSerializer` output is what `ChatConsumer` broadcasts on send/edit and
what `react_conversation_media` returns for the gallery rail — attachments
carry the full contract in both paths. Gallery items from
`get_conversation_media_items` expose `{id, type, url, created_at, name}`
(lightweight rail shape; fetch message payload for full metadata).

## Client-supplied geometry policy

- Upload accepts optional `width`/`height` (validated, bounded).
- Server-side verification wins: image dimensions are probed with Pillow at
  thumbnail time; video dimensions/duration are backfilled from ffprobe only
  when missing — never overwrite supplied values with probe output.
- Malformed values are dropped at the boundary, not stored.
