# Backend Test Results (VCHAT-05B)

Suite: `messaging` app — `messaging/tests/test_vchat05b.py` (35 new tests)
plus existing `test_messaging.py`, `test_react_api.py`, `test_tasks.py`.
Command:
`python manage.py test messaging --settings=vchat05b_test_settings --noinput --keepdb`
(`vchat05b_test_settings.py` = `pwaninet.settings.test_parallel` with a
dedicated `TEST.NAME` (`test_pwaninet_db_vchat05b`) so concurrent suites on
`test_pwaninet_db_agent` cannot collide.)

Environment: local PostgreSQL test DB, Redis `127.0.0.1:6379` (docker),
ffmpeg/ffprobe on PATH, Pillow installed. `manage.py check` clean.

## Coverage map

| WP | Tests |
|----|-------|
| B1 gallery dedup | modern single, media group, true legacy, intentional re-send, docs+audio branches, pagination stability/bounds, unknown type |
| B2 metadata/thumbnails | serializer contract fields, image generation + server-side dimension probe, endpoint authz (member/non-member/anon), lazy generation, video enqueue path, real ffmpeg poster generation + metadata backfill |
| B3 discovery | non-followed discoverable search, ranking order, block/private/deactivated/self exclusion, reverse-block exclusion, pagination, minimal fields, anonymous denied |
| B4 presence | heartbeat→online, multi-connection + stale expiry, clear_heartbeat, offline-notified marker cycle, watcher scoping (conversation peer in / unrelated out), block filtering, snapshot endpoint |
| B5 idempotency | single-upload retry replay, batch group retry replay, voice-note retry replay, distinct temp_id → new message, per-conversation scoping |
| B6 reactions | add→notify once, toggle-remove→no second notify, self-reaction service suppression, dispatch payload (`notifications_{author}`, `event_kind=reaction`) |

## Results

**50 tests, 0 failures, 0 errors** (`Ran 50 tests in ~290s — OK`),
including all pre-existing messaging tests (no regressions).

Notable defects caught and fixed during verification:

- `get_presence_watchers` originally filtered and valued across the same
  multi-valued `members` relation, returning only the subject's own id —
  rewritten as a two-step conversation→member lookup.
- Test-auth lesson recorded: `APIClient.force_authenticate` does not apply
  to plain Django `login_required` views; session views need `force_login`.

## Known limitations / untested paths

- Full `NotificationConsumer` WebSocket connect/disconnect cycle is covered
  at service level (PresenceService + watcher scoping + reconciler logic),
  not via a live ASGI communicator in this suite.
- Celery worker execution of `generate_attachment_thumbnail_task` /
  `reconcile_presence_offline` is unit-verified by calling the underlying
  functions; broker round-trip not exercised.
- Rate-limit 429 path for discovery relies on DRF throttle config
  (`user_discovery: 30/minute`); not load-tested.
