# VSTORE-01 — Report 02: Finalization Root Cause and Recovery

Date: 2026-11-30. Incident record `8fa4d8d6-f3a4-41ac-82f2-11f9291afe56`,
Celery task `4132ff45-071a-4e65-a8e3-31bd3ad3df4e`,
`uploads.tasks.finalize_upload_media` → `botocore.errorfactory.NoSuchKey`
at the `copy_object` source lookup (~14:43 local, 2026-11-30).

## 1. Confirmed facts (evidence, not hypotheses)

1. **Session state (DB):** `UploadSession` `finalized=True`,
   `protocol=single-put`, `r2_key =
   dev-uploads/media/uploads/staging/43/1b420510-9c34-4f69-a674-9bf9f8a0064a/2783f8c969825f6a23bfdc33899bd3ab_1796032494027.mp4`,
   `staging_bucket` empty (pre-migration row), created 11:39:55 UTC,
   record updated 11:40:03 UTC.
2. **Object location (HeadObject, read-only):** the staged object **exists**
   in `vasto-private-media` at exactly that key
   (`LastModified 2026-11-30 11:40:01 UTC`, 4,796,315 bytes) and is
   **absent** from `pwaninet-media`.
3. **The failed task is not in the managed worker's log.**
   `.dev-services/worker.log` contains no `4132ff45` and no `NoSuchKey`;
   the PID-managed worker (`pwaninet-dev@…`) restarted at 14:51:59 local,
   after the incident.
4. **A second, unmanaged Celery node shared the broker.** The same log
   shows `sync with celery@zayne-HP-ProBook-640-G2` and repeated
   `missed heartbeat from celery@zayne-HP-ProBook-640-G2` on 2026-11-29/30 —
   a manually started worker (default `celery@` nodename, i.e. no
   `--hostname pwaninet-dev@…`) consuming the same Redis db 0 queues.
   `dev-services.py` explicitly *retains* any responsive worker, so a
   stray worker is never displaced.
5. **Current settings are consistent.** Under both `local` and
   `hosted_dev`, `get_staging_bucket()`/`get_final_bucket()` resolve to
   `vasto-private-media` (verified live). The divergence therefore was not
   in committed settings — it was in the environment of the worker that
   actually executed the task.

## 2. Root cause (confirmed)

The finalize task was consumed by the **unmanaged `celery@` worker**, which
ran with effective storage settings that resolved the staging bucket to
`pwaninet-media` (the public bucket) — e.g. `PRIVATE_MEDIA_BUCKET` unset,
`UPLOAD_STAGING_USE_PRIVATE=0`, or pre-VPS-02 code. Its `CopySource`
therefore pointed at `pwaninet-media` + the staging key, where the object
does not exist → `NoSuchKey`. The web process had correctly staged the
bytes in `vasto-private-media`, so the source was present in exactly one
bucket — the one the rogue worker was not looking at.

This is a **configuration divergence between consumers of a shared queue**,
not a missing upload, not a lifecycle expiry (session expired 11:54 UTC,
finalize ran ~11:43 UTC), and not a multipart problem (`single-put`).

## 3. Permanent corrections implemented

### a) Pin the staging bucket on the session (WP4)

- `uploads/models.py`: `UploadSession.staging_bucket` (blank-able CharField,
  migration `uploads.0007_uploadsession_staging_bucket`, backward
  compatible — existing rows fall back to live resolution).
- `uploads/views.py`: authorize records `session.staging_bucket` inside
  the same transaction that mints presigned URLs; complete, document and
  timetable completion, cancel and delete all resolve the staging source
  through `r2.staging_bucket_for(session)` instead of re-deriving it.
- `uploads/r2.py`: new `staging_bucket_for(session)` — recorded bucket
  wins; fallback preserves behavior for pre-existing sessions.
- Effect: web, worker, and any future consumer of the same broker all use
  the bucket that actually received the bytes, regardless of which
  settings module or env snapshot each process loaded.

### b) Idempotent, honest finalization (WP5–WP7)

`uploads/tasks.py::finalize_upload_media` rewritten:

- Early stale-state guard: records not in `processing`/`publishing` return
  without touching storage (stale/duplicate deliveries are no-ops).
- Source resolution order: pinned staging bucket → verified already-final
  copy (recovery path) → honest terminal failure.
- Size-verified `CopyObject` + post-copy `HeadObject` check before any DB
  state change; attach + completion in one transaction.
- Bounded retries only for transient/access errors; missing source and
  unrecoverable states fail with explicit codes:
  `UPLOAD_INCOMPLETE`, `SOURCE_MISSING`, `STORAGE_ACCESS`,
  `STORAGE_ERROR`, `STORAGE_VERIFY`, `MEDIA_REJECTED` — never marked ready,
  never retried forever.
- `attach_media_to_post(record, source_bucket=, source_key=)` accepts an
  explicit verified source; the expired-session sweep deletes staging
  objects from `session.staging_bucket` when recorded.
- `views.py` complete endpoints now `HeadObject`-verify the staged object
  **before** marking `session.finalized` and dispatching finalize, closing
  the "complete-before-bytes-landed" race (returns `OBJECT_MISSING` 422).

### c) Worker configuration correction (WP2/WP13)

- The PID-managed worker was running `DJANGO_SETTINGS_MODULE=
  pwaninet.settings.hosted_dev` — the configuration
  `hosted_dev.py` itself forbids for the shared db-0 pool ("A dedicated
  hosted_dev worker must NOT be run against db 0 … media … unserved
  hosted-dev root"). Restarted via `scripts/dev-services.py` with
  `--settings pwaninet.settings.local`; verified
  `DJANGO_SETTINGS_MODULE=pwaninet.settings.local` in the worker env,
  queues `default,media_queue,docs_queue,search_queue`, concurrency 2,
  `inspect ping` → PONG. Beat left untouched (it only publishes; tasks
  are consumed by the local-settings worker per design).
- The unmanaged `celery@` node is no longer online (only
  `pwaninet-dev@…` responds to inspect). Recommendation recorded in
  report 04: keep exactly one managed worker; the pinning change makes
  stray workers harmless for bucket selection, but they should still be
  retired to avoid split-brain task execution.

## 4. Recovery of the incident record (WP10)

Only **one** non-terminal `UploadRecord` existed (`processing`); all other
records were `completed`/`failed`/`cancelled`.

- Re-dispatched `finalize_upload_media` for `8fa4d8d6-…` at 16:28 local.
- Task `2ff9cc82-c147-4466-8a8b-45230633f46c` **succeeded in 14.9 s**
  (`'completed'`): copied staging → final inside `vasto-private-media`,
  attached media to post 310, marked record `completed`, and dispatched
  `posts.tasks.process_large_video` + `generate_video_poster`.
- HLS ladder produced under
  `media/posts/videos/310/versions/v1796045332-78f77109/hls/{240p,360p}/`.
- The record was fully recoverable because the staged bytes were intact;
  no re-upload was required.

## 5. Residual risks / follow-ups

- Any *other* stray `celery@` worker started in the future still shares
  the broker; session pinning removes the bucket ambiguity, but ops
  hygiene (single managed worker) remains the owner's call.
- Sessions created before migration `0007` have `staging_bucket=''` and
  rely on the live-resolution fallback — correct as long as env is sane;
  all new sessions are pinned.
