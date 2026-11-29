# Thumbnail Security & Processing (VCHAT-05B / B2)

## Storage

`MessageAttachment.thumbnail` — nullable `FileField` (migration `0023`,
additive). Stored under the same private media storage as originals; never
public, never a CDN URL.

## Generation pipeline (`messaging/services/thumbnails.py`)

| file_type | Path | Where it runs |
|-----------|------|---------------|
| image | Pillow: EXIF transpose → RGB → `thumbnail((320,320), LANCZOS)` → JPEG q80 | Inline on first authorized thumbnail request (bounded: probe skipped >15 MiB) and via Celery for new uploads |
| video | ffmpeg single frame at 0.5s, scaled ≤320px, `-q:v 4`; ffprobe backfills `width`/`height`/`duration` only when absent | Celery task `generate_attachment_thumbnail_task` on `media_queue` (90s soft / 120s hard limit) |
| other | unsupported — `thumbnail_url` stays `null` | — |

Triggers:

1. `post_save` signal on new `MessageAttachment` (`created=True`, image/video
   with file) → `apply_async` to `media_queue`. Broker failure is swallowed —
   the lazy path covers it.
2. `GET .../thumbnail/` on an attachment without a derivative →
   `ensure_thumbnail()`: images generate inline; videos enqueue the poster
   task and the endpoint returns 404 until ready (client retries / falls back
   to `media_version` + geometry placeholder).

## Authorization

`chat_attachment_thumbnail` (`messaging/views.py`) enforces the **same**
`can_access_conversation` membership check as the original media endpoint,
then `_chat_media_response` — ETag, Range support, `Cache-Control:
private, no-store`. Non-members and missing rows both get 404 (no existence
leak). Thumbnails of non-image/video types → 404.

## Safety bounds

- Per-attachment work only — no bulk backfill anywhere in this change.
- `IMAGE_PROBE_MAX_BYTES = 15 MiB` caps inline Pillow decode.
- `FFMPEG_TIMEOUT = 60s`, `FFPROBE_TIMEOUT = 30s` inside the Celery task.
- All generators fail closed (`False` + logged warning); thumbnail failure
  never breaks send or media delivery.
- Dimension writes: image probe may correct `width`/`height`; video probe
  only fills missing values. Client-supplied geometry is validated at upload
  (`_clean_dimension`, 1–65535) but never trusted as authoritative.

## Backfill policy

Historical attachments generate lazily on first authorized thumbnail request.
A bounded management command for pre-warming is **not** included — it requires
separate approval before any large-scale run (see `MIGRATION_REQUIREMENTS.md`).
