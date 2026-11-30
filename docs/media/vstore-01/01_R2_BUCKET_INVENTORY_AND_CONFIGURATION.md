# VSTORE-01 — Report 01: R2 Bucket Inventory and Configuration

Date: 2026-11-30. Scope: Cloudflare R2 buckets used by the Vasto/PwaniNet
media pipeline. No credentials, tokens, or object contents are reproduced
here; bucket names, prefixes, and roles only.

## 1. Authoritative bucket inventory

Two existing R2 buckets are in use. They are **not** a staging/final pair —
staging and final objects live under different prefixes inside the private
bucket. Bucket selection is driven by `uploads/r2.py` and Django settings.

| Bucket | Logical role | Responsible app | Prefixes | Visibility | Consumers |
|---|---|---|---|---|---|
| `vasto-private-media` | Private-first media + upload staging/finalization | Django `uploads` app (presign, multipart, finalize), VMS media-grant reads | `dev-uploads/media/uploads/staging/{user}/{uuid}/{file}` (staging), `dev-uploads/media/posts/{user}/{record}/{file}` (finalized artifact), `media/…` (restricted post media, posters, audio) | Private — never public; delivery only via Django-authorized media grants / signed URLs | Browser direct-to-R2 PUT (presigned), Celery `finalize_upload_media`, `posts` media tasks, Home-media private fallback reader |
| `pwaninet-media` | Public media bucket (legacy Django application media + CDN) | Django `STORAGES['default']` when `USE_S3=1` (`S3Boto3Storage`, `custom_domain=cdn.pwaninet.app`) | `dev-uploads/media/…` (dev location prefix), `media/…` | Public-read via CDN domain | Django model file fields saved through default storage (post images/video on the public path), static-adjacent assets, legacy media references |

### How selection actually works (verified in code)

- `uploads/r2.py::get_staging_bucket()` returns `PRIVATE_MEDIA_BUCKET`
  (`vasto-private-media`) when `UPLOAD_STAGING_USE_PRIVATE` (default `1`)
  and the setting are present; otherwise `AWS_STORAGE_BUCKET_NAME`
  (`pwaninet-media`).
- `get_final_bucket()` returns the same value as staging — finalize is an
  intra-bucket `CopyObject` between prefixes, **not** a cross-bucket move.
- `STORAGES['default']` under `USE_S3=1` points at `pwaninet-media` with
  `location='dev-uploads/media'` (dev) — this is the public delivery bucket.
- `hosted_dev` settings (`pwaninet/settings/hosted_dev.py`) set `USE_S3=False`
  and `STORAGES['default']=FileSystemStorage` for isolation, but keep
  `PRIVATE_MEDIA_BUCKET`, `R2_BOTO3_CONFIG`, and the `home_media_private`
  read fallback so authorized Home-media reads still resolve private objects.
- `local` settings keep `USE_S3=1`: model-level media writes go to
  `pwaninet-media`; the uploads pipeline stages in `vasto-private-media`.

### Effective configuration fingerprints (sanitized)

| Setting | local | hosted_dev |
|---|---|---|
| `USE_S3` | 1 (env) | forced False after import |
| `AWS_STORAGE_BUCKET_NAME` | `pwaninet-media` | `pwaninet-media` (inherited) |
| `PRIVATE_MEDIA_BUCKET` | `vasto-private-media` | `vasto-private-media` (inherited) |
| `UPLOAD_STAGING_USE_PRIVATE` | 1 (default) | 1 (default) |
| `R2_DEV_PREFIX` | `dev-uploads` | `dev-uploads` |
| `get_staging_bucket()` | `vasto-private-media` | `vasto-private-media` |
| `get_final_bucket()` | `vasto-private-media` | `vasto-private-media` |
| `STORAGES['default']` | S3 → `pwaninet-media` | FileSystem (isolated) |

Verified live on 2026-11-30 under both settings modules: both resolve
staging/final to `vasto-private-media`.

## 2. Object-key layout

- Staging key (session `r2_key`):
  `{R2_DEV_PREFIX}/media/uploads/staging/{user_id}/{client_upload_id}/{safe_filename}`
- Finalized artifact key (`final_key_for(record)`):
  `{R2_DEV_PREFIX}/media/posts/{user_id}/{record_id}/{filename}`
- Restricted post media: `media/…` under `PRIVATE_MEDIA_LOCATION` in
  `vasto-private-media`, read via `home_media_private` / media grants.

## 3. CORS and access policy notes (WP8/WP9 audit summary)

- Browser upload path is **presigned PUT/POST against `vasto-private-media`**;
  the bucket needs CORS allowing `PUT`/`POST`/`GET`, `Content-Type` and
  `ETag` headers from `https://app-dev.pwaninet.app` and approved local
  origins. This was provisioned under VPS-02; the
  `UPLOAD_STAGING_USE_PRIVATE=0` escape hatch exists in `r2.py` for the
  period before the private bucket's CORS policy was live.
- `pwaninet-media` is public-read via `cdn.pwaninet.app`; it must never
  receive restricted-post bytes. `posts.services.media_storage.
  private_write_storage()` routes restricted writes to the private bucket
  and fails closed (skips the write) when it is unconfigured.
- No lifecycle rules were changed. Staging objects are deleted by the
  application sweep only after finalize success (see report 02/03).

## 4. Changes made under VSTORE-01

- `UploadSession.staging_bucket` (new nullable column, migration
  `uploads.0007`) records the bucket chosen at authorize time; all later
  steps resolve the source bucket from the session, not ambient settings.
- No new bucket was introduced; no bucket contents were migrated.
