# Gallery Deduplication (VCHAT-05B / B1)

## Defect

`get_conversation_media_items` (`messaging/views.py`) unioned normalized
`MessageAttachment` rows with overlapping legacy `Message.attachment` records.
Uploads dual-write both fields, so every modern media/docs/audio item appeared
twice in the gallery rail.

## Fix

`MessageAttachment` is now the authoritative source per message:

- `_GALLERY_FILE_TYPES` maps gallery categories → attachment `file_type`s:
  `media` → `(image, video)`, `docs` → `(document,)`, `audio` → `(audio,)`.
  `links` keeps its existing preview-based path.
- `_gallery_message_items` emits one item per normalized attachment (ordered
  `order, id` within the message). Only when a message has **zero** normalized
  attachments of that file type may its legacy `Message.attachment` contribute
  a single fallback item — preserving true-legacy rows.
- Intentional re-sends remain separate: each send creates its own
  `Message` + `MessageAttachment` rows with distinct ids.

## Stable identities

- Modern item id = `MessageAttachment.id` (int).
- Legacy fallback id = `legacy_{message_id}` (string) — cannot collide with
  integer attachment ids.

## Ordering

Messages iterate `-created_at, -id` (newest first, deterministic tiebreak);
attachments within a message iterate `order, id`. Pages are slices of that
single deterministic stream — `page`/`page_size` with one-row lookahead for
`has_next`. No Python-side sort over full tables beyond the bounded
`needed = offset + page_size + 1` collection window.

## Item shape

```json
{"id": 123, "type": "image", "url": "/messaging/api/media/attachments/123/",
 "created_at": "...", "name": "photo.jpg"}
```

`url` is the authorized same-origin transport (membership-checked,
`private, no-store`, Range-capable) — unchanged from VCHAT-04C-E.

## Coverage

- `media`, `docs`, `audio` branches all use the corrected path.
- Dual-written rows (attachment field + normalized row) → one item.
- Groups (multi-attachment messages) → all attachments, once each.
- Legacy-only messages → `legacy_{id}` fallback item.
- Re-sends of identical filenames → distinct items.
- Historical records untouched; no migration of stored data.
