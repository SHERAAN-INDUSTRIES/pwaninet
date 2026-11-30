import uuid
from unittest.mock import MagicMock, patch

from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from users.models import User

from . import states
from .models import UploadEvent, UploadRecord


def make_user(username="uploader"):
    return User.objects.create_user(username=username, password="pass12345")


class StateMachineTest(TestCase):
    def setUp(self):
        self.user = make_user()
        self.record = UploadRecord.objects.create(
            user=self.user,
            client_upload_id=uuid.uuid4(),
            filename="clip.mp4",
            file_size=100,
            total_bytes=100,
        )

    def test_happy_path_transitions(self):
        for nxt in ["preparing", "uploading", "verifying", "processing", "publishing", "completed"]:
            self.record.transition_to(nxt)
            self.record.save()
        self.assertEqual(self.record.status, states.COMPLETED)

    def test_illegal_transition_rejected(self):
        with self.assertRaises(ValidationError):
            self.record.transition_to(states.COMPLETED)  # queued -> completed
        self.assertEqual(self.record.status, states.QUEUED)

    def test_pause_resume_and_retry_entries(self):
        self.record.transition_to(states.PREPARING)
        self.record.transition_to(states.UPLOADING)
        self.record.transition_to(states.PAUSED)
        self.record.transition_to(states.UPLOADING)  # resume, no restart
        self.record.transition_to(states.VERIFYING)
        self.record.transition_to(states.UPLOADING)  # parts mismatch refill
        self.record.transition_to(states.VERIFYING)
        self.record.transition_to(states.PROCESSING)
        self.record.transition_to(states.FAILED, error_code="TRANSCODE")
        self.record.transition_to(states.PROCESSING)  # processing retry, no re-upload
        self.assertEqual(self.record.error_code, "TRANSCODE")

    def test_terminal_states_locked(self):
        self.record.transition_to(states.CANCELLED)
        with self.assertRaises(ValidationError):
            self.record.transition_to(states.QUEUED)


class CreateRecoverAPITest(TestCase):
    def setUp(self):
        self.user = make_user("api_uploader")
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.payload = {
            "client_upload_id": str(uuid.uuid4()),
            "filename": "coastline.jpg",
            "mime_type": "image/jpeg",
            "file_size": 4_200_000,
        }

    def test_create_then_recover_same_record(self):
        first = self.client.post("/api/uploads/", self.payload, format="json")
        self.assertEqual(first.status_code, 201)
        second = self.client.post("/api/uploads/", self.payload, format="json")
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.data["id"], second.data["id"])
        self.assertEqual(
            UploadRecord.objects.filter(
                user=self.user, client_upload_id=self.payload["client_upload_id"]
            ).count(),
            1,
        )
        types = list(
            UploadEvent.objects.filter(record_id=first.data["id"])
            .order_by("created_at")
            .values_list("event_type", flat=True)
        )
        self.assertEqual(types, ["created", "recovered"])

    def test_single_put_protocol_for_small_file(self):
        response = self.client.post("/api/uploads/", self.payload, format="json")
        record = UploadRecord.objects.get(id=response.data["id"])
        self.assertEqual(record.session.protocol, "single-put")
        self.assertEqual(record.session.total_parts, 1)
        self.assertIn("media/uploads/staging/", record.session.r2_key)

    def test_multipart_protocol_for_large_file(self):
        payload = dict(self.payload, client_upload_id=str(uuid.uuid4()),
                       filename="reel.mp4", mime_type="video/mp4",
                       file_size=82_000_000)
        response = self.client.post("/api/uploads/", payload, format="json")
        record = UploadRecord.objects.get(id=response.data["id"])
        self.assertEqual(record.session.protocol, "s3-multipart")
        self.assertEqual(record.session.total_parts, 10)  # ceil(82M / 8MiB)

    def test_auth_required(self):
        self.client.force_authenticate(user=None)
        response = self.client.post("/api/uploads/", self.payload, format="json")
        self.assertIn(response.status_code, (401, 403))


def _client_error(code):
    from botocore.exceptions import ClientError
    return ClientError({"Error": {"Code": code, "Message": code}}, "HeadObject")


def mock_r2():
    client = MagicMock()
    client.create_multipart_upload.return_value = {"UploadId": "mpu-123"}
    client.generate_presigned_url.side_effect = lambda op, Params, ExpiresIn: (
        f"https://r2.test/{op}/{Params.get('PartNumber', 0)}"
    )
    paginator = MagicMock()
    paginator.paginate.return_value = [
        {"Parts": [{"PartNumber": 1, "ETag": '"aaa"'}]}
    ]
    client.get_paginator.return_value = paginator
    return client


@override_settings(USE_S3=True, AWS_STORAGE_BUCKET_NAME="test-bucket")
class AuthorizeCompleteTest(TestCase):
    def setUp(self):
        self.user = make_user("phase2_user")
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def _create(self, file_size=4_200_000):
        payload = {
            "client_upload_id": str(uuid.uuid4()),
            "filename": "clip.mp4",
            "mime_type": "video/mp4",
            "file_size": file_size,
        }
        response = self.client.post("/api/uploads/", payload, format="json")
        self.assertEqual(response.status_code, 201)
        return response.data["id"]

    def test_authorize_single_put(self):
        upload_id = self._create()
        with patch("uploads.views.r2.get_r2_client", return_value=mock_r2()):
            response = self.client.post(
                f"/api/uploads/{upload_id}/authorize/", {}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["protocol"], "single-put")
        self.assertEqual(len(response.data["parts"]), 1)
        record = UploadRecord.objects.get(id=upload_id)
        self.assertEqual(record.status, "uploading")

    def test_authorize_multipart_lists_upload_id(self):
        upload_id = self._create(file_size=82_000_000)
        with patch("uploads.views.r2.get_r2_client", return_value=mock_r2()):
            response = self.client.post(
                f"/api/uploads/{upload_id}/authorize/",
                {"parts": [1, 2]}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["upload_id"], "mpu-123")
        self.assertEqual(len(response.data["parts"]), 2)

    def test_complete_multipart_idempotent(self):
        upload_id = self._create(file_size=20_000_000)  # 3 parts
        r2mock = mock_r2()
        paginator = MagicMock()
        paginator.paginate.return_value = [
            {"Parts": [
                {"PartNumber": 1, "ETag": '"aaa"'},
                {"PartNumber": 2, "ETag": '"bbb"'},
                {"PartNumber": 3, "ETag": '"ccc"'},
            ]}
        ]
        r2mock.get_paginator.return_value = paginator
        body = {"parts": [
            {"part_number": 1, "etag": "aaa"},
            {"part_number": 2, "etag": "bbb"},
            {"part_number": 3, "etag": "ccc"},
        ], "post": {"content": "hello"}}
        with patch("uploads.views.r2.get_r2_client", return_value=r2mock):
            self.client.post(
                f"/api/uploads/{upload_id}/authorize/", {}, format="json")
            first = self.client.post(
                f"/api/uploads/{upload_id}/complete/", body, format="json")
            self.assertEqual(first.status_code, 201)
            second = self.client.post(
                f"/api/uploads/{upload_id}/complete/", body, format="json")
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.data["post_id"], second.data["post_id"])
        record = UploadRecord.objects.get(id=upload_id)
        self.assertEqual(record.status, "processing")
        self.assertEqual(record.post.content, "hello")

    def _create_typed(self, filename, mime_type, file_size=20_000_000):
        payload = {
            "client_upload_id": str(uuid.uuid4()),
            "filename": filename,
            "mime_type": mime_type,
            "file_size": file_size,
        }
        response = self.client.post("/api/uploads/", payload, format="json")
        self.assertEqual(response.status_code, 201)
        return response.data["id"]

    def _complete_post(self, upload_id, post):
        r2mock = mock_r2()
        paginator = MagicMock()
        paginator.paginate.return_value = [
            {"Parts": [
                {"PartNumber": 1, "ETag": '"aaa"'},
                {"PartNumber": 2, "ETag": '"bbb"'},
                {"PartNumber": 3, "ETag": '"ccc"'},
            ]}
        ]
        r2mock.get_paginator.return_value = paginator
        body = {"parts": [
            {"part_number": 1, "etag": "aaa"},
            {"part_number": 2, "etag": "bbb"},
            {"part_number": 3, "etag": "ccc"},
        ], "post": post}
        with patch("uploads.views.r2.get_r2_client", return_value=r2mock):
            self.client.post(
                f"/api/uploads/{upload_id}/authorize/", {}, format="json")
            return self.client.post(
                f"/api/uploads/{upload_id}/complete/", body, format="json")

    def test_audio_post_preserves_gradient_class(self):
        # spec §5: background audio does not suppress gradient styling.
        upload_id = self._create_typed("song.m4a", "audio/mp4")
        response = self._complete_post(
            upload_id, {"content": "hi", "gradient_class": "grad-ocean"})
        self.assertEqual(response.status_code, 201)
        record = UploadRecord.objects.get(id=upload_id)
        self.assertEqual(record.post.gradient_class, "grad-ocean")

    def test_audio_post_preserves_custom_gradient_fields(self):
        upload_id = self._create_typed("song.m4a", "audio/mp4")
        response = self._complete_post(upload_id, {
            "content": "hi",
            "gradient_class": "bg-username-pattern",
            "custom_gradient_text": "boss",
            "custom_gradient_color1": "#112233",
            "custom_gradient_color2": "#445566",
            "custom_gradient_text_color": "#ffffff",
        })
        self.assertEqual(response.status_code, 201)
        post = UploadRecord.objects.get(id=upload_id).post
        self.assertEqual(post.gradient_class, "bg-username-pattern")
        self.assertEqual(post.custom_gradient_text, "boss")
        self.assertEqual(post.custom_gradient_color1, "#112233")
        self.assertEqual(post.custom_gradient_color2, "#445566")
        self.assertEqual(post.custom_gradient_text_color, "#ffffff")

    def test_video_post_forces_gradient_none(self):
        upload_id = self._create_typed("clip.mp4", "video/mp4")
        response = self._complete_post(
            upload_id, {"content": "hi", "gradient_class": "grad-ocean"})
        self.assertEqual(response.status_code, 201)
        record = UploadRecord.objects.get(id=upload_id)
        self.assertEqual(record.post.gradient_class, "none")

    def test_audio_post_invalid_gradient_defaults_none(self):
        upload_id = self._create_typed("song.m4a", "audio/mp4")
        response = self._complete_post(
            upload_id, {"content": "hi", "gradient_class": "not-a-gradient"})
        self.assertEqual(response.status_code, 201)
        record = UploadRecord.objects.get(id=upload_id)
        self.assertEqual(record.post.gradient_class, "none")

    def test_complete_mismatch_returns_422_with_verified(self):
        upload_id = self._create(file_size=20_000_000)  # multipart, 3 parts
        with patch("uploads.views.r2.get_r2_client", return_value=mock_r2()):
            self.client.post(
                f"/api/uploads/{upload_id}/authorize/", {}, format="json")
            response = self.client.post(
                f"/api/uploads/{upload_id}/complete/",
                {"parts": [{"part_number": 1, "etag": "WRONG"}]},
                format="json")
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.data["error_code"], "PARTS_MISMATCH")
        self.assertEqual(response.data["verified_parts"], [1])
        record = UploadRecord.objects.get(id=upload_id)
        self.assertEqual(record.status, "uploading")  # refill, not restart

    def test_retry_and_cancel(self):
        upload_id = self._create()
        record = UploadRecord.objects.get(id=upload_id)
        record.transition_to("preparing")
        record.transition_to("uploading")
        record.transition_to("paused")
        record.save()
        response = self.client.post(f"/api/uploads/{upload_id}/retry/", {}, format="json")
        self.assertEqual(response.data["status"], "uploading")
        response = self.client.post(f"/api/uploads/{upload_id}/cancel/", {}, format="json")
        self.assertEqual(response.data["status"], "cancelled")

    def test_r2_unavailable_returns_503(self):
        upload_id = self._create()
        # VPS-02: availability is governed by R2_BOTO3_CONFIG, not USE_S3
        # (hosted_dev keeps USE_S3=False while R2 stays configured).
        with override_settings(R2_BOTO3_CONFIG=None):
            response = self.client.post(
                f"/api/uploads/{upload_id}/authorize/", {}, format="json")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.data["error_code"], "R2_NOT_CONFIGURED")


@override_settings(USE_S3=True, AWS_STORAGE_BUCKET_NAME="test-bucket")
class FinalizeReconcileTest(TestCase):
    def setUp(self):
        self.user = make_user("phase6_user")
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def _processing_record(self):
        from .models import UploadSession
        record = UploadRecord.objects.create(
            user=self.user, client_upload_id=uuid.uuid4(),
            filename="done.mp4", file_size=100, total_bytes=100,
            status="processing",
        )
        UploadSession.objects.create(
            record=record, protocol="single-put",
            r2_key="media/uploads/staging/x/done.mp4", finalized=True,
        )
        return record

    def test_finalize_copies_and_completes(self):
        from .tasks import finalize_upload_media
        record = self._processing_record()
        from posts.models import Post
        record.post = Post.objects.create(author=self.user, content="shell")
        record.save()
        r2mock = MagicMock()
        # staging HEAD ok -> final HEAD missing -> post-copy HEAD ok
        r2mock.head_object.side_effect = [
            {"ContentLength": 100},
            _client_error("NoSuchKey"),
            {"ContentLength": 100},
        ]
        with patch("uploads.tasks.r2.get_r2_client", return_value=r2mock):
            result = finalize_upload_media(str(record.id))
        self.assertEqual(result, "completed")
        record.refresh_from_db()
        self.assertEqual(record.status, "completed")
        args, kwargs = r2mock.copy_object.call_args
        self.assertIn("media/posts/", kwargs["Key"])
        # Redelivery is a no-op, never a duplicate.
        with patch("uploads.tasks.r2.get_r2_client", return_value=r2mock):
            self.assertEqual(finalize_upload_media(str(record.id)), "already-done")

    def test_reconcile_fails_stalled_upload(self):
        from django.utils import timezone
        from datetime import timedelta
        from .models import UploadSession
        from .tasks import reconcile_stale_uploads
        record = UploadRecord.objects.create(
            user=self.user, client_upload_id=uuid.uuid4(),
            filename="stuck.mp4", file_size=100, total_bytes=100,
            status="uploading",
        )
        UploadSession.objects.create(
            record=record, protocol="s3-multipart",
            r2_key="media/uploads/staging/x/stuck.mp4",
        )
        UploadRecord.objects.filter(id=record.id).update(
            updated_at=timezone.now() - timedelta(hours=3))
        from . import r2 as r2mod
        with patch("uploads.tasks.r2.get_r2_client",
                   side_effect=r2mod.R2Unavailable("test")):
            reconcile_stale_uploads()
        record.refresh_from_db()
        self.assertEqual(record.status, "failed")
        self.assertEqual(record.error_code, "STALLED")

    def test_delete_tombstone_blocks_uuid_reuse(self):
        payload = {
            "client_upload_id": str(uuid.uuid4()),
            "filename": "gone.jpg",
            "file_size": 1000,
        }
        created = self.client.post("/api/uploads/", payload, format="json")
        upload_id = created.data["id"]
        deleted = self.client.delete(f"/api/uploads/{upload_id}/delete/")
        self.assertEqual(deleted.status_code, 204)
        reuse = self.client.post("/api/uploads/", payload, format="json")
        self.assertEqual(reuse.status_code, 410)
        self.assertEqual(reuse.data["error_code"], "UPLOAD_DELETED")


@override_settings(USE_S3=True, AWS_STORAGE_BUCKET_NAME="test-bucket")
class PostGroupTest(TestCase):
    def setUp(self):
        self.user = make_user("group_user")
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def _complete_single_put(self, group_id):
        payload = {
            "client_upload_id": str(uuid.uuid4()),
            "post_group": str(group_id),
            "filename": "a.jpg",
            "mime_type": "image/jpeg",
            "file_size": 1000,
        }
        created = self.client.post("/api/uploads/", payload, format="json")
        self.assertEqual(created.status_code, 201)
        upload_id = created.data["id"]
        with patch("uploads.views.r2.get_r2_client", return_value=mock_r2()):
            self.client.post(f"/api/uploads/{upload_id}/authorize/", {}, format="json")
            done = self.client.post(
                f"/api/uploads/{upload_id}/complete/",
                {"parts": [], "post": {"content": "group post"}},
                format="json")
        self.assertEqual(done.status_code, 201)
        return done.data["post_id"]

    def test_group_completes_attach_to_one_post(self):
        from .models import UploadPostGroup
        from posts.models import Post
        group_id = uuid.uuid4()
        before = Post.objects.count()
        first = self._complete_single_put(group_id)
        second = self._complete_single_put(group_id)
        self.assertEqual(first, second)
        self.assertEqual(Post.objects.count(), before + 1)
        self.assertEqual(
            UploadPostGroup.objects.filter(
                user=self.user, group_id=group_id).count(), 1)

    def test_size_cap_enforced_at_create(self):
        response = self.client.post("/api/uploads/", {
            "client_upload_id": str(uuid.uuid4()),
            "filename": "huge.jpg",
            "mime_type": "image/jpeg",
            "file_size": 50 * 1024 * 1024,
        }, format="json")
        self.assertEqual(response.status_code, 400)


@override_settings(USE_S3=True, AWS_STORAGE_BUCKET_NAME="test-bucket")
class FinalizeAttachTest(TestCase):
    @classmethod
    def setUpClass(cls):
        import tempfile
        cls._media_tmp = tempfile.TemporaryDirectory()
        super().setUpClass()

    def setUp(self):
        self.user = make_user("attach_user")
        # PostImage writes go to a temp local dir, never to (mocked) R2.
        local = {
            "default": {
                "BACKEND": "django.core.files.storage.FileSystemStorage",
                "OPTIONS": {"location": self._media_tmp.name},
            },
            "staticfiles": {
                "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
            },
        }
        self._storages = override_settings(STORAGES=local, MEDIA_ROOT=self._media_tmp.name)
        self._storages.enable()
        self.addCleanup(self._storages.disable)

    def _record(self, filename="pic.png", mime="image/png", body=None):
        from .models import UploadSession
        record = UploadRecord.objects.create(
            user=self.user, client_upload_id=uuid.uuid4(),
            filename=filename, mime_type=mime, file_size=len(body or b"x"),
            total_bytes=len(body or b"x"), status="processing",
        )
        UploadSession.objects.create(
            record=record, protocol="single-put",
            r2_key="media/uploads/staging/x/" + filename, finalized=True,
        )
        return record

    def test_image_attached_as_post_image(self):
        import io
        from PIL import Image
        from posts.models import Post, PostImage
        from .tasks import finalize_upload_media
        buf = io.BytesIO()
        Image.new("RGB", (10, 10), "red").save(buf, format="PNG")
        body = buf.getvalue()
        record = self._record(body=body)
        post = Post.objects.create(author=self.user, content="img")
        record.post = post
        record.save()
        r2mock = MagicMock()
        r2mock.get_object.return_value = {"Body": MagicMock(read=MagicMock(return_value=body))}
        with patch("uploads.tasks.r2.get_r2_client", return_value=r2mock):
            self.assertEqual(finalize_upload_media(str(record.id)), "completed")
        self.assertEqual(PostImage.objects.filter(post=post).count(), 1)

    def test_signature_mismatch_rejects(self):
        from .tasks import finalize_upload_media
        record = self._record(filename="fake.png", mime="image/png", body=b"not an image at all...........")
        from posts.models import Post
        record.post = Post.objects.create(author=self.user, content="x")
        record.save()
        r2mock = MagicMock()
        r2mock.get_object.return_value = {"Body": MagicMock(read=MagicMock(return_value=b"not an image at all..........."))}
        with patch("uploads.tasks.r2.get_r2_client", return_value=r2mock):
            self.assertEqual(finalize_upload_media(str(record.id)), "rejected")
        record.refresh_from_db()
        self.assertEqual(record.status, "failed")
        self.assertEqual(record.error_code, "MEDIA_REJECTED")


@override_settings(USE_S3=True, AWS_STORAGE_BUCKET_NAME="test-bucket")
class BucketRoleResolutionTest(TestCase):
    """VSTORE-01: staging bucket resolution must be identical no matter
    which settings module a process loaded, and sessions pin the bucket
    their bytes were actually written to."""

    def test_private_bucket_preferred_when_configured(self):
        from . import r2
        with override_settings(PRIVATE_MEDIA_BUCKET="priv-bucket",
                               UPLOAD_STAGING_USE_PRIVATE=True):
            self.assertEqual(r2.get_staging_bucket(), "priv-bucket")
            self.assertEqual(r2.get_final_bucket(), "priv-bucket")

    def test_public_fallback_without_private_bucket(self):
        from . import r2
        with override_settings(PRIVATE_MEDIA_BUCKET="",
                               UPLOAD_STAGING_USE_PRIVATE=True):
            self.assertEqual(r2.get_staging_bucket(), "test-bucket")

    def test_staging_bucket_for_prefers_recorded(self):
        from . import r2
        from .models import UploadSession, UploadRecord
        user = make_user("bucket_user")
        record = UploadRecord.objects.create(
            user=user, client_upload_id=uuid.uuid4(),
            filename="x.bin", file_size=1, total_bytes=1,
        )
        session = UploadSession.objects.create(
            record=record, r2_key="media/uploads/staging/x/x.bin",
            staging_bucket="recorded-bucket",
        )
        with override_settings(PRIVATE_MEDIA_BUCKET="other-bucket"):
            self.assertEqual(r2.staging_bucket_for(session), "recorded-bucket")
        session.staging_bucket = ""
        session.save()
        with override_settings(PRIVATE_MEDIA_BUCKET="other-bucket"):
            self.assertEqual(r2.staging_bucket_for(session), "other-bucket")

    def test_authorize_pins_staging_bucket(self):
        user = make_user("pin_user")
        client = APIClient()
        client.force_authenticate(user=user)
        created = client.post("/api/uploads/", {
            "client_upload_id": str(uuid.uuid4()),
            "filename": "pin.png", "mime_type": "image/png", "file_size": 1000,
        }, format="json")
        self.assertEqual(created.status_code, 201)
        upload_id = created.data["id"]
        with override_settings(PRIVATE_MEDIA_BUCKET="priv-bucket",
                               UPLOAD_STAGING_USE_PRIVATE=True), \
                patch("uploads.views.r2.get_r2_client", return_value=mock_r2()):
            response = client.post(
                f"/api/uploads/{upload_id}/authorize/", {}, format="json")
        self.assertEqual(response.status_code, 200)
        from .models import UploadRecord
        session = UploadRecord.objects.get(id=upload_id).session
        self.assertEqual(session.staging_bucket, "priv-bucket")


@override_settings(USE_S3=True, AWS_STORAGE_BUCKET_NAME="test-bucket")
class FinalizeIdempotencyTest(TestCase):
    def setUp(self):
        self.user = make_user("idem_user")

    def _record(self, status="processing", staging_bucket=""):
        from .models import UploadSession
        from posts.models import Post
        record = UploadRecord.objects.create(
            user=self.user, client_upload_id=uuid.uuid4(),
            filename="clip.mp4", mime_type="",
            file_size=100, total_bytes=100, status=status,
        )
        UploadSession.objects.create(
            record=record, protocol="single-put",
            r2_key="media/uploads/staging/x/clip.mp4",
            staging_bucket=staging_bucket, finalized=True,
        )
        record.post = Post.objects.create(author=self.user, content="shell")
        record.save()
        return record

    def test_finalize_recovers_from_final_copy_when_staging_gone(self):
        """Staging object missing but the promoted final copy verified:
        finalize must complete using the final object as source."""
        from .tasks import finalize_upload_media, final_key_for
        record = self._record(staging_bucket="priv-bucket")
        r2mock = MagicMock()
        # staging HEAD -> missing; final HEAD (probe) -> ok; final HEAD (verify) -> ok
        r2mock.head_object.side_effect = [
            _client_error("NoSuchKey"),
            {"ContentLength": 100},
            {"ContentLength": 100},
        ]
        r2mock.get_object.return_value = {"Body": MagicMock(read=MagicMock(return_value=b""))}
        with patch("uploads.tasks.r2.get_r2_client", return_value=r2mock), \
                override_settings(PRIVATE_MEDIA_BUCKET=""):
            result = finalize_upload_media(str(record.id))
        self.assertEqual(result, "completed")
        record.refresh_from_db()
        self.assertEqual(record.status, "completed")
        # No copy needed: source and destination are the same object.
        r2mock.copy_object.assert_not_called()
        # attach read from the final key in the final (public-config) bucket
        get_call = r2mock.get_object.call_args
        self.assertEqual(get_call.kwargs["Bucket"], "test-bucket")

    def test_finalize_missing_source_and_destination_fails_honestly(self):
        from .tasks import finalize_upload_media
        record = self._record(staging_bucket="priv-bucket")
        r2mock = MagicMock()
        r2mock.head_object.side_effect = [
            _client_error("NoSuchKey"),   # staging
            _client_error("NoSuchKey"),   # final probe
        ]
        with patch("uploads.tasks.r2.get_r2_client", return_value=r2mock), \
                override_settings(PRIVATE_MEDIA_BUCKET="priv-bucket"):
            result = finalize_upload_media(str(record.id))
        self.assertEqual(result, "failed")
        record.refresh_from_db()
        self.assertEqual(record.status, "failed")
        self.assertEqual(record.error_code, "SOURCE_MISSING")
        self.assertIn("upload it again", record.error_message)

    def test_finalize_stale_status_never_touches_storage(self):
        from .tasks import finalize_upload_media
        record = self._record(status="uploading")
        r2mock = MagicMock()
        with patch("uploads.tasks.r2.get_r2_client", return_value=r2mock):
            result = finalize_upload_media(str(record.id))
        self.assertEqual(result, "stale")
        r2mock.head_object.assert_not_called()
        r2mock.copy_object.assert_not_called()
        record.refresh_from_db()
        self.assertEqual(record.status, "uploading")

    def test_finalize_uses_session_pinned_bucket_not_ambient(self):
        """Regression for the incident: the worker's ambient bucket config
        must not override the bucket the session actually used."""
        from .tasks import finalize_upload_media
        record = self._record(staging_bucket="priv-bucket")
        r2mock = MagicMock()
        r2mock.head_object.side_effect = [
            {"ContentLength": 100},   # staging HEAD in priv-bucket
            _client_error("NoSuchKey"),  # final HEAD in test-bucket
            {"ContentLength": 100},   # post-copy verify
        ]
        r2mock.get_object.return_value = {"Body": MagicMock(read=MagicMock(return_value=b""))}
        seen = []
        real_head = r2mock.head_object
        def spy_head(**kwargs):
            seen.append(kwargs.get("Bucket"))
            return real_head(**kwargs)
        r2mock.head_object = spy_head
        with patch("uploads.tasks.r2.get_r2_client", return_value=r2mock), \
                override_settings(PRIVATE_MEDIA_BUCKET="ambient-bucket"):
            result = finalize_upload_media(str(record.id))
        self.assertEqual(result, "completed")
        # staging stat + final stat + post-copy verify: staging bucket is
        # the pinned 'priv-bucket', final bucket follows ambient config.
        self.assertEqual(seen[0], "priv-bucket")
        copy_kwargs = r2mock.copy_object.call_args.kwargs
        self.assertEqual(copy_kwargs["CopySource"]["Bucket"], "priv-bucket")
