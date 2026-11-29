# Transfer Retry Idempotency (VCHAT-05B / B5)

## Problem

`temp_id` was echoed in responses but never deduplicated. A retry after the
server committed (lost ack, timeout, double-tap) created duplicate messages —
for single attachments, media groups, and voice notes alike.

## Mechanism (`messaging/services/idempotency.py`)

Existing `PendingMessage` table is the idempotency ledger:

- Key: `temp_id = "{user_id}:{conversation_id}:{temp_id}"` (sha256-truncated
  to `h:{64-hex}` when >90 chars to fit the column).
- Scope: account + conversation — the same `temp_id` in another
  conversation or by another user is an independent send.
- States: `sending` (claimed) → `sent` (committed, `media_metadata.message_ids`
  + `server_message_id`) ; failures `abort_send` deletes the row so a later
  retry proceeds fresh.

Semantics (`begin_send` → `(pending, replay, conflict)`):

| Retry arrives | Result |
|---------------|--------|
| First send | claim row, proceed |
| After commit | replay originally created messages (same ids, captions, order, edited-media state) |
| While in-flight | `conflict` → HTTP 409 / WS silent drop; client retries |
| After failure | row dropped → fresh send |

## Coverage

- `POST /messaging/api/attachments/upload/` — single attachments and voice
  notes (`is_voice_note`) share this path.
- `POST /messaging/api/attachments/batch-upload/` — media groups; replays the
  full ordered message set for both single-message and multi-message
  response shapes.
- WS `ChatConsumer._save_message` — text/media WS sends carrying `temp_id`
  replay the committed `MessageSerializer` payload instead of duplicating.

## Guarantees preserved

- Captions, per-attachment `order`, and edited media are part of the
  committed rows — replay returns them unchanged.
- No frontend `sending` flag reliance; dedupe is entirely server-side.
- `temp_id`-less sends behave exactly as before (no ledger row).
