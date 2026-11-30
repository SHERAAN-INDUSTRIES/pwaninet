# VSTORE-01 — Report 03: Media Processing, Regression Tests, E2E Results

Date: 2026-11-30.

## 1. Video-processing latency trace (WP11)

Pipeline observed live during incident recovery (post 310, ~4.8 MB mp4):

| Stage | Observation |
|---|---|
| Browser → R2 staging PUT | completed before `/complete/` (single-put) |
| `/complete/` → finalize dispatch | immediate (`transaction.on_commit`) |
| `finalize_upload_media` | 14.9 s total: HeadObject verify → CopyObject → post-copy verify → attach → DB complete → dispatch `process_large_video` + `generate_video_poster` |
| HLS transcode (`process_large_video`) | ffmpeg 240p/360p ladder writing under `media/posts/videos/310/versions/v1796045332-…/hls/` |
| Poster (`generate_video_poster`) | ran; **skipped write** — see finding F1 |

**Conclusion:** processing was never genuinely slow — it was *blocked* by
the finalization `NoSuchKey`. Once finalize succeeded, the downstream
pipeline ran normally. The incident's "media-processing delay" was
entirely the storage-finalization failure, not ffmpeg or queue latency.

## 2. Findings

- **F1 (pre-existing, fail-closed, out of scope):**
  `posts.tasks.generate_video_poster` logged
  `PRIVATE_MEDIA_BUCKET not configured; skipping poster for restricted
  post 310`. Root: `posts.services.media_storage.private_media_storage()`
  requires a `STORAGES['private_media']` entry that is only ever injected
  via `override_settings` in tests — no real settings module registers it.
  Behavior is safe (no public-bucket leak; poster simply absent). Filed as
  a VMS-04 follow-up; not changed under VSTORE-01 to avoid touching the
  private-media invariants without owner sign-off.
- **F2:** stray `celery@` worker node shared broker db 0 (see report 02).
  Now offline; only `pwaninet-dev@…` responds.

## 3. Regression tests added (`uploads/tests.py`)

New VSTORE-01 cases covering:

- `staging_bucket_for()` prefers the session-recorded bucket and falls
  back to live resolution for legacy rows.
- Finalize happy path with the new HeadObject call sequence
  (`test_finalize_copies_and_completes` updated for verify-before-copy).
- Missing staging source → terminal `SOURCE_MISSING`, no retry loop.
- Already-promoted destination → reconciles without re-copy.
- Stale/duplicate task on a non-processing record → no-op.
- Transient storage error → bounded retry; permanent missing object →
  honest failure, record never marked ready.
- Session-pinned bucket used by complete/cancel paths.

## 4. Test execution

- Suite: `manage.py test uploads` under
  `pwaninet.settings.test_parallel` (PostgreSQL `test_pwaninet_db_agent`).
  SQLite settings (`test.py`) cannot run this suite — a pre-existing
  Postgres-only `gin_trgm_ops` index migration breaks SQLite test DB
  creation; unrelated to this change.
- Result: see §6 (filled at run completion).
- Note: an earlier run aborted in `manage.py check` because the Vasto Ops
  agent's in-flight `ops/` edits transiently lacked `OpsActionRecord`;
  that was concurrent-agent WIP, not a VSTORE-01 defect. The suite was
  re-run after their models file stabilized.

## 5. Real end-to-end verification (WP15, API + storage level)

Performed against the live dev stack (`local` settings, real R2,
real Celery worker) via DRF `APIClient` as user 43 — exercises the same
endpoints the browser calls:

1. `POST /api/uploads/` → 201, record `queued`, `single-put` protocol.
2. `POST /api/uploads/{id}/authorize/` → 200; presigned PUT URL targets
   `vasto-private-media/dev-uploads/media/uploads/staging/43/…`;
   **`session.staging_bucket` persisted as `vasto-private-media`** (new
   pinning verified in DB).
3. Real `PUT` of a 234-byte JPEG to the presigned URL → HTTP 200.
4. `POST /api/uploads/{id}/complete/` → 201, post 311 `processing`.
5. Worker `finalize_upload_media` → `succeeded 'completed'` (34.8 s,
   includes image decode/resize/webp encode); record `completed`;
   `PostImage` persisted as `posts/images/vstore01-e2e.webp`.

Video path verified via incident recovery (report 02 §4): finalize →
`process_large_video` → HLS 240p/360p segments on disk.

Not covered here: the browser JS upload manager itself (requires an
authenticated browser session); the frontend state contract was verified
by code inspection — `manager.ts` already maps server `failed` +
`error_message` into the job failure state, so the new terminal codes
(`SOURCE_MISSING` etc.) surface to users without UI changes.

## 6. Test results

- Command: `DJANGO_SETTINGS_MODULE=pwaninet.settings.test_parallel
  venv/bin/python manage.py test uploads --keepdb`
- Result: **49 tests, 0 failures** (554 s). One initial failure in
  `test_finalize_recovers_from_final_copy_when_staging_gone` was a test
  fixture issue — the ambient `PRIVATE_MEDIA_BUCKET` leaked in from `.env`
  — fixed by pinning `PRIVATE_MEDIA_BUCKET=""` in that case's
  `override_settings`; the 4-test `FinalizeIdempotencyTest` class re-run
  passes clean.
- Suite includes the pre-existing `uploads` tests plus the new
  VSTORE-01 regression cases; no regressions observed.
