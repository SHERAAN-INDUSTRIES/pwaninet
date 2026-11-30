"""Phase 6: processing retries, reconciliation, cleanup.

No upload may sit 'in progress' forever with nobody working it: the finalize
task promotes verified staging objects to public keys with retries, and the
beat-driven reconciler stalls out dead transfers and sweeps R2 debris.
"""

import logging
from datetime import timedelta

from celery import shared_task
from django.db import transaction
from django.utils import timezone

from . import r2
from .models import UploadEvent, UploadRecord

logger = logging.getLogger(__name__)

STALLED_AFTER = timedelta(hours=2)
R2_DEBRIS_AFTER = timedelta(hours=24)

from django.conf import settings
dev_prefix = getattr(settings, "R2_DEV_PREFIX", "")
FINAL_PREFIX = f"{dev_prefix}/media/posts" if dev_prefix else "media/posts"

# File-signature table: (mime prefix or exact, magic check on head bytes).
# Unknown types pass (extension + MIME only); known types must match.
SIGNATURES = (
    ("image/jpeg", lambda h: h[:3] == b"\xff\xd8\xff"),
    ("image/png", lambda h: h[:4] == b"\x89PNG"),
    ("image/gif", lambda h: h[:4] in (b"GIF8",)),
    ("image/webp", lambda h: h[:4] == b"RIFF" and h[8:12] == b"WEBP"),
    ("application/pdf", lambda h: h[:4] == b"%PDF"),
    ("video/", lambda h: h[4:8] == b"ftyp" or h[:4] == b"\x00\x00\x00\x1c"),
    ("audio/mpeg", lambda h: h[:3] == b"ID3" or h[:2] == b"\xff\xfb"),
    ("audio/wav", lambda h: h[:4] == b"RIFF" and h[8:12] == b"WAVE"),
    ("audio/ogg", lambda h: h[:4] == b"OggS"),
)


def verify_signature(mime, head):
    mime = (mime or "").lower()
    for prefix, check in SIGNATURES:
        if mime == prefix or (prefix.endswith("/") and mime.startswith(prefix)):
            try:
                return bool(check(head or b""))
            except Exception:
                return False
    return True


def final_key_for(record):
    # FINAL_PREFIX already carries R2_DEV_PREFIX; prepending it again
    # produced keys like "dev-uploads/dev-uploads/media/posts/...".
    safe_name = (record.filename or "upload").replace("/", "_")[-180:]
    return f"{FINAL_PREFIX}/{record.user_id}/{record.id}/{safe_name}"


def _stat_object(client, bucket, key):
    """Return (size, None) for an existing object, (None, 'missing') when
    absent, or (None, error_code) for any other failure."""
    try:
        head = client.head_object(Bucket=bucket, Key=key)
        return head.get("ContentLength"), None
    except Exception as exc:
        code = (getattr(exc, "response", {}) or {}).get("Error", {}).get("Code", "")
        if code in ("NoSuchKey", "NoSuchBucket", "404", "NotFound"):
            return None, "missing"
        return None, code or type(exc).__name__


def _is_missing_error(exc):
    code = (getattr(exc, "response", {}) or {}).get("Error", {}).get("Code", "")
    return code in ("NoSuchKey", "NoSuchBucket", "404", "NotFound")


def _is_access_error(exc):
    code = (getattr(exc, "response", {}) or {}).get("Error", {}).get("Code", "")
    return code in ("AccessDenied", "InvalidAccessKeyId", "SignatureDoesNotMatch", "403", "Forbidden")


def _fail_record(record, error_code, message):
    """Persist an honest terminal failure. Caller holds no locks."""
    with transaction.atomic():
        record = UploadRecord.objects.select_for_update().get(id=record.id)
        if record.status in ("completed", "cancelled"):
            return
        try:
            record.transition_to("failed", error_code=error_code, error_message=message)
        except Exception:
            record.status = "failed"
            record.error_code = error_code
            record.error_message = message
        record.save()
        UploadEvent.objects.create(
            record=record, event_type=UploadEvent.EventType.FAILED,
            detail={"error_code": error_code},
        )


@shared_task(bind=True, max_retries=3, default_retry_delay=60)
def finalize_upload_media(self, record_id):
    """Promote the verified staging object and materialize post media.

    Idempotent by design (VSTORE-01/WP6): safe against redelivery,
    duplicate dispatch, worker interruption and partial prior runs. The
    whole finalize runs inside one DB transaction so a crash rolls back
    every row write; storage objects are content-addressed by key and
    re-verified by size before reuse.
    """
    try:
        record = UploadRecord.objects.select_related("session").get(id=record_id)
    except UploadRecord.DoesNotExist:
        logger.warning("finalize: record %s gone, acking", record_id)
        return "gone"
    if record.status in ("completed", "cancelled") or record.deleted_at is not None:
        return "already-done"  # idempotent exit for redelivered tasks
    session = record.session
    if record.status not in ("processing", "publishing"):
        # Stale or premature task: only a record awaiting materialization
        # may be finalized. Checked before any storage work so a stale
        # delivery cannot even promote an object.
        return "stale"
    if not session.finalized:
        # The complete endpoint never verified this transfer; a finalize
        # task for it is either premature or stale. Bounded retries cover
        # the commit-ordering edge, then fail honestly.
        if self.request.retries >= self.max_retries:
            _fail_record(record, "UPLOAD_INCOMPLETE",
                         "Upload was never verified complete. Please upload again.")
            return "failed"
        raise self.retry(exc=Exception("transfer not finalized yet"),
                         countdown=120)
    try:
        client = r2.get_r2_client()
    except r2.R2Unavailable as exc:
        raise self.retry(exc=exc, countdown=300)

    # VSTORE-01: the session pins the bucket its bytes were staged into;
    # never re-derive it from ambient settings inside a worker.
    staging_bucket = r2.staging_bucket_for(session)
    final_bucket = r2.get_final_bucket()
    final_key = final_key_for(record)

    # --- Locate verified source bytes -------------------------------------
    # Prefer the staging object; fall back to the already-promoted final
    # copy so a record whose staging object was swept (or whose previous
    # attempt died after the copy) still finalizes instead of failing.
    src_size, err = _stat_object(client, staging_bucket, session.r2_key)
    if err not in (None, "missing"):
        if self.request.retries >= self.max_retries:
            _fail_record(record, "STORAGE_ERROR",
                         "Storage check failed. Please retry the upload.")
            return "failed"
        raise self.retry(exc=Exception(f"stat staging failed: {err}"),
                         countdown=min(300, 30 * (2 ** self.request.retries)))
    if src_size is not None:
        src_bucket, src_key = staging_bucket, session.r2_key
    else:
        dst_probe, derr = _stat_object(client, final_bucket, final_key)
        if derr not in (None, "missing"):
            if self.request.retries >= self.max_retries:
                _fail_record(record, "STORAGE_ERROR",
                             "Storage check failed. Please retry the upload.")
                return "failed"
            raise self.retry(exc=Exception(f"stat final failed: {derr}"),
                             countdown=min(300, 30 * (2 ** self.request.retries)))
        if dst_probe is None:
            # Neither copy exists: the upload cannot be recovered without
            # the client re-sending bytes. Honest terminal failure — never
            # mark ready, never fabricate an object.
            _fail_record(
                record, "SOURCE_MISSING",
                "The uploaded file is no longer available in storage. "
                "Please upload it again.")
            return "failed"
        src_bucket, src_key, src_size = final_bucket, final_key, dst_probe

    # --- Ensure the promoted final copy exists with matching integrity ----
    dst_size, derr = _stat_object(client, final_bucket, final_key)
    if derr not in (None, "missing"):
        if self.request.retries >= self.max_retries:
            _fail_record(record, "STORAGE_ERROR",
                         "Storage check failed. Please retry the upload.")
            return "failed"
        raise self.retry(exc=Exception(f"stat final failed: {derr}"),
                         countdown=min(300, 30 * (2 ** self.request.retries)))
    if dst_size != src_size:
        # Missing or size-mismatched destination: (re)copy from the
        # verified source. copy_object overwrites atomically; the post-copy
        # head check below is the integrity gate.
        try:
            client.copy_object(
                CopySource={"Bucket": src_bucket, "Key": src_key},
                Bucket=final_bucket,
                Key=final_key,
            )
        except Exception as exc:
            if _is_missing_error(exc):
                _fail_record(record, "SOURCE_MISSING",
                             "The uploaded file is no longer available in "
                             "storage. Please upload it again.")
                return "failed"
            if _is_access_error(exc):
                _fail_record(record, "STORAGE_ACCESS",
                             "Storage authorization failed. Please contact support.")
                return "failed"
            if self.request.retries >= self.max_retries:
                _fail_record(record, "STORAGE_ERROR",
                             "Could not promote the upload. Please retry.")
                return "failed"
            raise self.retry(exc=exc,
                             countdown=min(300, 30 * (2 ** self.request.retries)))
        verify, verr = _stat_object(client, final_bucket, final_key)
        if verr is not None or verify != src_size:
            if self.request.retries >= self.max_retries:
                _fail_record(record, "STORAGE_VERIFY",
                             "Promoted copy could not be verified. Please retry.")
                return "failed"
            raise self.retry(
                exc=Exception(f"final verify failed: {verr or verify}"),
                countdown=min(300, 30 * (2 ** self.request.retries)))

    # --- Materialize post media + complete, atomically ---------------------
    # One transaction: a crash anywhere rolls back every row write, so a
    # retried task never sees a half-attached post. Storage writes are
    # content-keyed and re-verified above, so re-running them is safe.
    with transaction.atomic():
        record = UploadRecord.objects.select_for_update().get(id=record_id)
        if record.status in ("completed", "cancelled") or record.deleted_at is not None:
            return "already-done"
        if record.status not in ("processing", "publishing"):
            # Stale task: the record moved on (e.g. user retried the
            # transfer). Never overwrite newer upload state.
            return "stale"
        if not record.session.finalized:
            return "stale"

        attach_error = attach_media_to_post(
            record, source_bucket=src_bucket, source_key=src_key)
        if attach_error:
            record.transition_to(
                "failed", error_code="MEDIA_REJECTED", error_message=attach_error)
            record.save()
            UploadEvent.objects.create(
                record=record, event_type=UploadEvent.EventType.FAILED,
                detail={"error_code": "MEDIA_REJECTED"},
            )
            return "rejected"

        if record.status == "processing":
            record.transition_to("publishing")
            record.save()
        record.transition_to("completed")
        record.progress_bytes = record.total_bytes
        record.save()
        UploadEvent.objects.create(
            record=record, event_type=UploadEvent.EventType.COMPLETED,
            detail={"final_key": final_key},
        )
    return "completed"


def _dispatch_audio(post_id):
    try:
        from posts.tasks import process_audio
        process_audio.delay(post_id)
    except Exception:
        logger.warning("audio dispatch failed for post %s", post_id, exc_info=True)


def attach_media_to_post(record, source_bucket=None, source_key=None):
    """Verify file signature and materialize staged bytes into post media.

    Returns an error string on permanent rejection, else None. Images and
    docs/audio (bounded sizes) load into memory; video streams to a temp file
    and reuses the legacy local-spool + transcode pipeline.

    ``source_bucket``/``source_key`` override the staging location — the
    finalize task passes them so a record whose staging object was already
    promoted (or swept) still attaches from the verified final copy.
    """
    from django.core.files.base import ContentFile
    from django.core.files import File as DjangoFile

    client = r2.get_r2_client()
    # VPS-02/B7: verified bytes live in the private staging bucket.
    # VSTORE-01: callers may pin an explicit verified source.
    bucket = source_bucket or r2.staging_bucket_for(record.session)
    key = source_key or record.session.r2_key
    try:
        head = client.get_object(Bucket=bucket, Key=key, Range="bytes=0-15")["Body"].read()
    except Exception:
        head = b""
    if not verify_signature(record.mime_type, head):
        return f"File signature does not match {record.mime_type or 'declared type'}."
    post = record.post
    if post is None:
        return "No post linked to this upload."
    mime = (record.mime_type or "").lower()
    safe_name = (record.filename or "upload").replace("/", "_")[-180:]
    # VMS-04E-FINAL — restricted posts keep every attached medium inside
    # the private bucket for its whole lifecycle; no public copy is
    # written. Public posts keep the legacy default_storage path during
    # the migration window.
    from posts.services.media_storage import (
        post_is_private, private_field_storage, private_write_storage,
        save_post_file,
    )
    restricted = post_is_private(post)
    private_storage = private_write_storage(post) if restricted else None
    try:
        if mime.startswith("image/"):
            from posts.models import PostImage
            body = client.get_object(Bucket=bucket, Key=key)["Body"].read()
            # VPS-02: preserve the composer attachment order — the client
            # finalizes files sequentially, so creation order is authoritative.
            # The post row lock keeps concurrent finalize workers honest.
            with transaction.atomic():
                from posts.models import Post as _Post
                _Post.objects.select_for_update().get(id=post.id)
                order = PostImage.objects.filter(post=post).count()
                with private_field_storage(
                    PostImage, ("image", "thumbnail_400", "thumbnail_800"),
                    enabled=private_storage is not None,
                ):
                    PostImage.objects.create(
                        post=post, image=ContentFile(body, name=safe_name), order=order)
        elif mime.startswith("video/"):
            import tempfile, os
            from posts.tasks import generate_video_poster, process_large_video
            tmp = tempfile.NamedTemporaryFile(delete=False, suffix=os.path.splitext(safe_name)[1])
            try:
                stream = client.get_object(Bucket=bucket, Key=key)["Body"]
                while True:
                    chunk = stream.read(4 * 1024 * 1024)
                    if not chunk:
                        break
                    tmp.write(chunk)
                tmp.close()
                with open(tmp.name, "rb") as fh:
                    post.video.save(safe_name, DjangoFile(fh), save=True)
            finally:
                try:
                    os.unlink(tmp.name)
                except OSError:
                    pass
            transaction.on_commit(lambda: process_large_video.delay(post.id))
            transaction.on_commit(lambda: generate_video_poster.delay(post.id))
        elif mime == "application/pdf":
            body = client.get_object(Bucket=bucket, Key=key)["Body"].read()
            # VPS-02/B2: parity with PostCreateSerializer — post.docs keeps
            # the file reference AND the document repo gets the same
            # Document/processing pipeline via the shared integrator.
            from posts.services.post_documents import integrate_post_document
            save_post_file(post, "docs", safe_name, ContentFile(body, name=safe_name),
                           storage=private_storage)
            pdf_file = ContentFile(body, name=safe_name)
            pdf_file.content_type = record.mime_type or "application/pdf"
            integrate_post_document(post, record.user, pdf_file, private=restricted)
        elif mime.startswith("audio/"):
            body = client.get_object(Bucket=bucket, Key=key)["Body"].read()
            save_post_file(post, "audio", safe_name, ContentFile(body),
                           storage=private_storage)
            # VPS-02/B4: trim selected segment server-side when requested.
            if post.audio_start is not None or post.audio_end is not None:
                transaction.on_commit(lambda pid=post.id: _dispatch_audio(pid))
    except Exception as exc:
        logger.warning("attach failed for %s", record.id, exc_info=True)
        return f"Media processing failed: {exc}"
    return None


@shared_task
def reconcile_stale_uploads():
    """Beat task: fail dead transfers, redrive stuck processing, sweep R2."""
    now = timezone.now()
    stalled = UploadRecord.objects.filter(
        status__in=("uploading", "verifying"),
        session__finalized=False,
        deleted_at__isnull=True,
        updated_at__lt=now - STALLED_AFTER,
    )
    for record in stalled.iterator():
        try:
            with transaction.atomic():
                record = UploadRecord.objects.select_for_update().get(id=record.id)
                if record.status not in ("uploading", "verifying"):
                    continue
                record.transition_to(
                    "failed", error_code="STALLED",
                    error_message="No progress for over 2 hours. Retry to resume.",
                )
                record.save()
                UploadEvent.objects.create(
                    record=record, event_type=UploadEvent.EventType.FAILED,
                    detail={"error_code": "STALLED"},
                )
        except Exception:
            logger.warning("reconcile: stall-mark failed for %s", record.id, exc_info=True)

    stuck = UploadRecord.objects.filter(
        status__in=("processing", "publishing"),
        deleted_at__isnull=True,
        updated_at__lt=now - STALLED_AFTER,
    )
    for record in stuck.iterator():
        if record.retry_count >= 3:
            with transaction.atomic():
                record = UploadRecord.objects.select_for_update().get(id=record.id)
                if record.status not in ("processing", "publishing"):
                    continue
                record.transition_to(
                    "failed", error_code="PROCESSING_EXHAUSTED",
                    error_message="Processing could not finish. Retry available.",
                )
                record.save()
        else:
            record.retry_count += 1
            record.save(update_fields=["retry_count", "updated_at"])
            transaction.on_commit(
                lambda rid=str(record.id): finalize_upload_media.delay(rid))

    try:
        sweep_r2_debris()
    except r2.R2Unavailable:
        pass
    except Exception:
        logger.warning("reconcile: R2 sweep failed", exc_info=True)
    return "ok"


def sweep_r2_debris():
    """Abort stale staging multiparts and delete staging copies of finished work."""
    client = r2.get_r2_client()
    # VPS-02/B7: staging debris lives in the private bucket.
    bucket = r2.get_staging_bucket()
    cutoff = timezone.now() - R2_DEBRIS_AFTER
    staging_prefix = r2.STAGING_PREFIX  # This already includes dev prefix from r2.py
    paginator = client.get_paginator("list_multipart_uploads")
    for page in paginator.paginate(Bucket=bucket, Prefix=staging_prefix):
        for upload in page.get("Uploads", []):
            initiated = upload.get("Initiated")
            if initiated is not None:
                if timezone.is_naive(initiated):
                    initiated = timezone.make_aware(initiated)
                if initiated > cutoff:
                    continue
            try:
                client.abort_multipart_upload(
                    Bucket=bucket, Key=upload["Key"], UploadId=upload["UploadId"])
            except Exception:
                logger.warning("sweep: abort failed for %s", upload.get("Key"), exc_info=True)
    finished_keys = UploadRecord.objects.filter(
        status__in=("completed", "cancelled", "failed"),
        updated_at__lt=cutoff,
        session__finalized=True,
    ).values_list("session__r2_key", "session__staging_bucket")[:500]
    for key, recorded_bucket in finished_keys:
        # VSTORE-01: delete from the bucket the session actually used —
        # legacy sessions may have staged into a different bucket than
        # the one ambient config resolves today.
        target_bucket = recorded_bucket or bucket
        try:
            client.delete_object(Bucket=target_bucket, Key=key)
        except Exception:
            logger.warning("sweep: delete failed for %s", key, exc_info=True)
