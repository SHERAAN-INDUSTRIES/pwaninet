# Migration Requirements (VCHAT-05B)

## Applied in this change

`messaging/migrations/0023_messageattachment_thumbnail.py`

- Adds `MessageAttachment.thumbnail` — `FileField(upload_to='message_thumbnails/%Y/%m/%d/', blank=True, null=True)`.
- Additive only; nullable; no default; no data migration; no index changes.
- Rollback: `python manage.py migrate messaging 0022` — drops the column;
  thumbnail files on disk become orphaned but harmless (private storage).

Apply during the normal coordinated deploy migration step. Do **not** run
against shared/live databases outside the release process.

## Celery beat schedule (settings, not a migration)

`pwaninet/settings/base.py` adds beat entry `messaging-reconcile-presence`
→ `messaging.tasks.reconcile_presence_offline`, interval from
`PRESENCE_RECONCILE_INTERVAL_SECONDS` (default `60`). Requires the beat
scheduler to pick up the new schedule on deploy — no schema impact.

## Intentionally NOT included

- No bulk thumbnail backfill migration/command — historical rows generate
  lazily on first authorized request; a bounded pre-warm command requires
  separate owner approval before any large run.
- No dual-write retirement, no `Message.attachment` deprecation, no data
  cleanup of legacy rows.
- No changes to `PendingMessage` schema (reuses existing columns:
  `temp_id`, `server_message_id`, `media_metadata`, `status`, `synced_at`,
  `sent_at`).
- No Redis schema migration — presence keys are TTL'd and self-cleaning.
