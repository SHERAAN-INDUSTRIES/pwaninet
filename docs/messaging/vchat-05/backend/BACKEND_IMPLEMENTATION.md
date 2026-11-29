# VCHAT-05B — Django Messaging & Presence Backend Foundations

Branch: `feat/vchat05-backend-foundation` (from `main` @ `563af7e`)
Scope approved by owner: B1–B6 as ticketed, `MessageAttachment.thumbnail`
nullable FileField migration (option a), presence broadcast scope =
conversation peers + follow graph, block-filtered, capped at 2000 watchers.

## What changed

| WP | Area | Files |
|----|------|-------|
| B1 | Gallery dedup — `get_conversation_media_items` | `messaging/views.py` |
| B2 | Attachment metadata contract, thumbnails | `messaging/models.py`, `serializers.py`, `services/thumbnails.py`, `tasks.py`, `signals.py`, `views.py`, migration `0023` |
| B3 | Discoverable user search | `messaging/react_api.py`, `messaging/throttling.py`, `messaging/urls.py` |
| B4 | Global presence | `messaging/presence.py`, `messaging/presence_events.py`, `realtime/consumers.py`, `messaging/tasks.py`, `messaging/react_api.py`, `pwaninet/settings/base.py` |
| B5 | temp_id send idempotency | `messaging/services/idempotency.py`, `messaging/views.py`, `messaging/consumers.py` |
| B6 | Reaction notification verification | tests only (`messaging/tests/test_vchat05b.py`) |

## Key design decisions

- **Gallery dedup**: `MessageAttachment` is authoritative. Legacy
  `Message.attachment` contributes only for messages with zero normalized
  attachments of that file type. Stable ids: attachment pk for modern rows,
  `legacy_{message_id}` for fallback rows. Ordering: `-created_at, -id` per
  message, `order, id` within. Applies to media/docs/audio; links unchanged.
- **Thumbnails**: new nullable `MessageAttachment.thumbnail` FileField
  (migration `0023`, additive only). Generation is per-attachment and lazy —
  Pillow inline for images (≤15 MiB probe cap), ffmpeg poster via Celery
  `media_queue` for video; a `post_save` signal enqueues new uploads and the
  authorized thumbnail endpoint lazily generates for historical rows. No bulk
  backfill. See `THUMBNAIL_SECURITY_AND_PROCESSING.md`.
- **Discovery**: additive `GET /messaging/v1/react/contacts/discover/` reuses
  `users.services.privacy.apply_user_discovery_exclusions` (blocks both ways,
  hidden authors, author preferences, profile_privacy, self, deactivated).
  Ranking friend → following → contact → user; offset pagination; 30/min
  `UserDiscoveryThrottle`. Does not grant conversation-start permission.
- **Presence**: unfroze `PresenceService.record_heartbeat` on
  `NotificationConsumer` connect + `heartbeat`/`ping`. Presence truth is Redis
  heartbeat freshness only — the `user.is_online` DB flag is untouched and not
  authoritative. Offline emitted on last-connection disconnect and reconciled
  every 60s by `messaging.tasks.reconcile_presence_offline` (Celery beat,
  `PRESENCE_RECONCILE_INTERVAL_SECONDS`). Scoped `user_status` broadcasts go
  only to watchers (conversation peers + follow graph, block-filtered,
  `MAX_WATCHERS=2000`). Snapshot: `GET /messaging/v1/react/presence/?ids=`.
- **Idempotency**: `PendingMessage` ledger keyed
  `{user}:{conversation}:{temp_id}` (hashed when >90 chars). Committed retry
  replays original message ids; in-flight retry → 409; failure drops the row.
  Wired into `attachment_upload`, `batch_attachment_upload` (single- and
  multi-message responses), voice notes (same `upload/` path via
  `is_voice_note`), and WS `ChatConsumer._save_message`.
- **Reactions**: no code change — verified add-only notify, self/mute/block
  suppression, toggle-remove does not notify, no unread increment.

## Migration

`messaging/migrations/0023_messageattachment_thumbnail.py` — adds one
nullable FileField. No data migration, no destructive operations. Apply with
the normal deploy migration step; rollback is `migrate messaging 0022`.

## Not done / boundaries

- No deploy or restart performed (coordinated with integration owner).
- No PWA/frontend changes.
- No bulk thumbnail backfill — lazy generation only; a bounded management
  command can be added later with separate approval.
- Legacy `/ws/online/` consumer and `is_online` DB flag preserved.
- `calling/` working-tree changes belong to the calling specialist and are
  intentionally excluded from this branch's commits.
