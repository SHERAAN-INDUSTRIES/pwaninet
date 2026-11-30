# VSTORE-01 — Report 04: Deployment and Owner Acceptance

Date: 2026-11-30. Backend repo `pwaninet` @ `main`; frontend repo
`vasto-frontend` untouched (no changes required — see §4).

## 1. Change summary (backend only)

| File | Change |
|---|---|
| `uploads/models.py` | `UploadSession.staging_bucket` field |
| `uploads/migrations/0007_uploadsession_staging_bucket.py` | additive, nullable — backward compatible |
| `uploads/r2.py` | `staging_bucket_for(session)` authoritative resolver |
| `uploads/views.py` | pin bucket at authorize; pinned source for complete/cancel/delete/document/timetable; pre-dispatch `HeadObject` verify (`OBJECT_MISSING` 422) |
| `uploads/tasks.py` | idempotent `finalize_upload_media`: stale guard, verified copy, source fallback, bounded retries, honest terminal codes; sweep uses recorded bucket |
| `uploads/tests.py` | VSTORE-01 regression coverage |
| `docs/media/vstore-01/01–04` | these reports |

Settings files `base.py`/`hosted_dev.py` show as modified in the working
tree only by comment-level clarifications made during the audit; no
behavioral settings change was required — effective bucket resolution was
already consistent once the stray worker was removed.

## 2. Deployment provenance

- Migration applied to dev DB `pwaninet_db`:
  `manage.py migrate uploads` → `uploads.0007 … OK` (hosted_dev settings;
  same database).
- Worker: restarted via `scripts/dev-services.py start --settings
  pwaninet.settings.local --only worker` after the previous instance
  (running forbidden `hosted_dev` settings on the shared broker) drained.
  Verified: pid-file managed, `DJANGO_SETTINGS_MODULE=
  pwaninet.settings.local`, queues `default,media_queue,docs_queue,
  search_queue`, concurrency 2, `inspect ping` → PONG.
  Beat untouched. The unmanaged `celery@` node is offline.
- Git: commit `81cbbff` on `main`, pushed to `origin`
  (`SHERAAN-INDUSTRIES/pwaninet`). No AI-attribution trailers; existing
  git identity preserved. Concurrent VCHAT-06/ops agent work was not
  touched; their in-flight `base.py` beat-schedule hunk was intentionally
  left out of this commit (it shipped separately under `9370119`).
- Hosted release: `npm run hosted:release` passed backend preflight
  (`check`, `makemigrations --check` → "No changes detected"), applied
  pending migrations (`ops.0002`, plus `uploads.0007` applied earlier),
  and restarted Celery worker+Beat under `pwaninet.settings.local`.
  The release's Celery step then hit a **pre-existing timing flake** in
  `scripts/dev-services.py`: the Beat liveness probe (~25 s) is shorter
  than Beat's ~26 s cold start, so `hosted:release` exited non-zero twice
  while Beat was in fact starting normally. Worker and Beat were verified
  running healthy afterwards; the remaining release steps were completed
  via `npm run hosted:backend` (uvicorn restart, pid 386228 → 563396, all
  14 health checks PASS) and `npm run hosted:deploy`.
- Frontend publish: release `20261130T144404Z` — build clean
  (`tsc --noEmit` + vite), atomic publish, post-deploy health gate all
  PASS, proxy reloaded once for config drift. Backend pid unchanged by
  the frontend publish as designed.
- Ops note for Vasto Ops agent: `dev-services.py` Beat readiness check
  needs a longer window (or pidfile-aware wait) — flagged, not modified
  (their file, uncommitted WIP).

## 3. Acceptance status

| Item | Status |
|---|---|
| Both buckets distinguished | ✅ report 01 |
| Authoritative, consistent storage roles | ✅ session pinning + `staging_bucket_for` |
| Django/Celery resolve intended destinations | ✅ verified live (authorize pins `vasto-private-media`; worker copies from it) |
| Finalization reliable + idempotent | ✅ code + recovery run + E2E image upload |
| Missing objects → honest failure | ✅ terminal codes implemented; covered by tests |
| Stranded uploads recovered | ✅ record `8fa4d8d6…` → `completed`, post 310 media attached, HLS generated |
| Media-processing latency measured | ✅ report 03 §1 — delay was finalization blockage, not processing |
| Real uploads verified | ✅ API+storage E2E (image); video via recovery; browser-JS path not exercised — owner spot-check recommended |
| Private-media authorization preserved | ✅ private-first staging/final unchanged; no public bucket writes added; fail-closed poster path untouched |
| Main synchronized | ✅ commit `81cbbff` pushed |
| Hosted dev deployed | ✅ release `20261130T144404Z`, health gate PASS |

## 4. Frontend

No frontend changes were needed: `src/features/uploads/manager.ts`
already distinguishes preparing/uploading/finalizing/processing/failed
and propagates server `error_message` on `failed` records (reconciliation
on refresh and conversation navigation included). The new terminal error
codes therefore surface through the existing contract.

## 5. Owner action items

1. Spot-check one browser upload on `https://app-dev.pwaninet.app`
   (image + short video) to close the browser-JS verification gap.
2. Confirm no other stray `celery@` workers are started manually; the
   managed worker is the only intended consumer of db 0.
3. Optional follow-up (VMS-04): register a real `private_media`
   `STORAGES` backend so restricted-post derived assets (posters) can be
   written private-first under `local`/`hosted_dev` (currently fail-closed
   skip — finding F1, report 03).
