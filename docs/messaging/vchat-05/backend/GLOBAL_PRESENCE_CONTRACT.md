# Global Presence Contract (VCHAT-05B / B4)

## Model

Presence truth = Redis heartbeat freshness via
`messaging.presence.PresenceService` (existing service, previously frozen on
the notification socket). Per-connection heartbeats under
`presence:heartbeat:{uid}` / `presence:connections:{uid}`; TTL-bounded;
multi-tab/multi-device safe. **No DB writes per heartbeat.** The legacy
`user.is_online` flag is not authoritative and is unchanged; legacy
`/ws/online/` consumer preserved.

## Connection lifecycle (`realtime/consumers.py::NotificationConsumer`)

- `connect`: `record_heartbeat(user, connection_id)`; emits scoped
  `user_status{is_online:true}` only on an offline→online transition.
- `receive` `heartbeat`/`ping`: refreshes heartbeat (and emits online
  transition if the user had gone stale), then `pong`.
- `disconnect`: `remove_connection`; when the last fresh connection is gone,
  `clear_heartbeat`, persist `last_seen`, emit scoped
  `user_status{is_online:false, last_seen}` — deduped via
  `presence:offline_notified:{uid}` (cleared on next heartbeat).

## Reconciler

`messaging.tasks.reconcile_presence_offline` (Celery beat
`messaging-reconcile-presence`, default every 60s,
`PRESENCE_RECONCILE_INTERVAL_SECONDS`) scans heartbeat keys; for users whose
heartbeat expired without a clean disconnect it emits the same offline
transition (deduped by the offline-notified marker). Guarantees eventual
offline even on crash/network drop.

## Broadcast scope (`messaging/presence_events.py`)

`user_status` events go only to `notifications_{uid}` groups of **watchers**:
users sharing a conversation with the subject OR in the subject's follow
graph (either direction), minus the subject, deactivated accounts, and anyone
block-related to the subject. `MAX_WATCHERS = 2000` defensive cap. Presence
is never broadcast to all connected accounts.

Event payload:

```json
{"type": "user_status", "user_id": 7, "username": "amy",
 "is_online": true, "last_seen": null}
```

## Snapshot endpoint

`GET /messaging/v1/react/presence/?ids=1,2,3` (login required, ≤100 ids)

```json
{"presence": {"1": {"online": true, "last_seen": null},
              "3": {"online": false, "last_seen": "2026-..."}}}
```

- Only ids with a relationship to the requester are returned; self excluded;
  blocked/unrelated/deactivated ids are **absent** (unknown ≠ offline).
- `last_seen` ISO-8601 or null.

## Isolation

- Account/session isolation: heartbeats keyed by user id; watchers computed
  per subject with block filtering both directions.
- Stale connection expiry handled by heartbeat TTL + per-connection tracking;
  `get_active_connection_count` ignores heartbeats older than the timeout.
