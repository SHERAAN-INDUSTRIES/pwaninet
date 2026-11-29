"""
VCHAT-05B backend foundation tests.

Covers: gallery deduplication (B1), attachment metadata/thumbnail contract
(B2), user discovery (B3), global presence (B4), temp_id idempotency (B5)
and reaction-notification regression (B6).
"""

import io
import json
import os
import shutil
import tempfile
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from messaging.models import (
    Conversation, ConversationMember, Message, MessageAttachment, MessageReaction,
)
from messaging.views import get_conversation_media_items

User = get_user_model()


def _png_bytes(width=8, height=6, color=(200, 30, 30)):
    from PIL import Image
    buf = io.BytesIO()
    Image.new('RGB', (width, height), color).save(buf, format='PNG')
    return buf.getvalue()


def _make_conversation(*users):
    conv = Conversation.objects.create(type=Conversation.DIRECT)
    for u in users:
        ConversationMember.objects.create(conversation=conv, user=u)
    return conv


def _make_message(conv, sender, **kwargs):
    return Message.objects.create(conversation=conv, sender=sender, **kwargs)


@override_settings(MEDIA_ROOT=tempfile.mkdtemp(prefix='vchat05b_media_'))
class GalleryDedupTestCase(TestCase):
    """B1 — get_conversation_media_items must not duplicate dual-written rows."""

    def setUp(self):
        self.alice = User.objects.create_user(username='alice', password='pw')
        self.bob = User.objects.create_user(username='bob', password='pw')
        self.conv = _make_conversation(self.alice, self.bob)

    def _attachment(self, message, file_type='image', name='pic.png', **kw):
        f = SimpleUploadedFile(name, _png_bytes(), content_type='image/png')
        return MessageAttachment.objects.create(
            message=message, file=f, file_type=file_type, **kw
        )

    def test_modern_single_attachment_appears_once(self):
        # Dual-write shape: Message.attachment AND MessageAttachment row.
        msg = _make_message(self.conv, self.alice, attachment_type='image',
                            message_type='media')
        att = self._attachment(msg, 'image')
        msg.attachment = att.file
        msg.save(update_fields=['attachment'])

        items, has_next = get_conversation_media_items(self.conv, 'media')
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['id'], att.id)
        self.assertFalse(has_next)

    def test_media_group_returns_all_attachments_once(self):
        msg = _make_message(self.conv, self.alice, message_type='media_group')
        a1 = self._attachment(msg, 'image', 'a.png', order=0)
        a2 = self._attachment(msg, 'image', 'b.png', order=1)
        msg.attachment = a1.file
        msg.attachment_type = 'image'
        msg.save(update_fields=['attachment', 'attachment_type'])

        items, _ = get_conversation_media_items(self.conv, 'media')
        # attachments serialize in (order, id) order within the message
        self.assertEqual([i['id'] for i in items], [a1.id, a2.id])
        # no legacy duplicate
        self.assertEqual(len(items), 2)
        self.assertTrue(all(not str(i['id']).startswith('legacy_') for i in items))

    def test_true_legacy_attachment_still_listed(self):
        f = SimpleUploadedFile('old.png', _png_bytes(), content_type='image/png')
        msg = _make_message(self.conv, self.alice, attachment=f,
                            attachment_type='image', message_type='media')
        items, _ = get_conversation_media_items(self.conv, 'media')
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['id'], f'legacy_{msg.id}')
        self.assertEqual(items[0]['type'], 'image')

    def test_intentional_resend_stays_separate(self):
        for _ in range(2):
            msg = _make_message(self.conv, self.alice, message_type='media')
            self._attachment(msg, 'image', 'same-name.png')
        items, _ = get_conversation_media_items(self.conv, 'media')
        self.assertEqual(len(items), 2)
        self.assertEqual(len({i['id'] for i in items}), 2)

    def test_docs_and_audio_branches_dedupe(self):
        doc_msg = _make_message(self.conv, self.alice, message_type='media')
        doc = self._attachment(doc_msg, 'document', 'f.pdf')
        doc_msg.attachment = doc.file
        doc_msg.attachment_type = 'document'
        doc_msg.save(update_fields=['attachment', 'attachment_type'])

        audio_msg = _make_message(self.conv, self.alice, message_type='audio')
        aud = self._attachment(audio_msg, 'audio', 'v.webm')
        aud.file_type = 'audio'
        aud.save(update_fields=['file_type'])
        audio_msg.attachment = aud.file
        audio_msg.attachment_type = 'audio'
        audio_msg.save(update_fields=['attachment', 'attachment_type'])

        docs, _ = get_conversation_media_items(self.conv, 'docs')
        auds, _ = get_conversation_media_items(self.conv, 'audio')
        self.assertEqual([d['id'] for d in docs], [doc.id])
        self.assertEqual([a['id'] for a in auds], [aud.id])

    def test_pagination_stable_and_bounded(self):
        for i in range(30):
            msg = _make_message(self.conv, self.alice, message_type='media')
            self._attachment(msg, 'image', f'p{i}.png')
        p1, hn1 = get_conversation_media_items(self.conv, 'media', page=1, page_size=10)
        p2, hn2 = get_conversation_media_items(self.conv, 'media', page=2, page_size=10)
        p3, hn3 = get_conversation_media_items(self.conv, 'media', page=3, page_size=10)
        self.assertEqual(len(p1), 10)
        self.assertTrue(hn1 and hn2)
        self.assertFalse(hn3)
        all_ids = [i['id'] for i in p1 + p2 + p3]
        self.assertEqual(len(all_ids), 30)
        self.assertEqual(len(set(all_ids)), 30)

    def test_unknown_media_type_returns_empty(self):
        items, has_next = get_conversation_media_items(self.conv, 'bogus')
        self.assertEqual(items, [])
        self.assertFalse(has_next)


@override_settings(MEDIA_ROOT=tempfile.mkdtemp(prefix='vchat05b_media_'))
class ThumbnailContractTestCase(TestCase):
    """B2 — metadata fields, image thumbnail generation, authorized endpoint."""

    def setUp(self):
        self.alice = User.objects.create_user(username='alice', password='pw')
        self.bob = User.objects.create_user(username='bob', password='pw')
        self.mallory = User.objects.create_user(username='mallory', password='pw')
        self.conv = _make_conversation(self.alice, self.bob)
        self.client = APIClient()

    def _image_attachment(self, width=None, height=None):
        msg = _make_message(self.conv, self.alice, message_type='media')
        f = SimpleUploadedFile('pic.png', _png_bytes(64, 48), content_type='image/png')
        return MessageAttachment.objects.create(
            message=msg, file=f, file_type='image',
            width=width, height=height, size=f.size,
        )

    def test_serializer_metadata_fields(self):
        att = self._image_attachment()
        self.client.force_authenticate(user=self.alice)
        msg = att.message
        from messaging.serializers import MessageSerializer
        data = MessageSerializer(msg, context={'request': None}).data
        ser = data['attachments'][0]
        for field in ('thumbnail_url', 'media_version', 'processing_status',
                      'width', 'height', 'size', 'duration', 'order'):
            self.assertIn(field, ser)
        self.assertTrue(ser['media_version'].startswith(f'att:{att.id}:'))
        self.assertIsNone(ser['thumbnail_url'])

    def test_image_thumbnail_generation_and_probe(self):
        att = self._image_attachment()
        from messaging.services.thumbnails import generate_image_thumbnail
        self.assertTrue(generate_image_thumbnail(att))
        att.refresh_from_db()
        self.assertTrue(att.thumbnail)
        # server-side probe overrides/sets authoritative geometry
        self.assertEqual((att.width, att.height), (64, 48))
        # thumbnail bytes are a real JPEG
        att.thumbnail.open('rb')
        head = att.thumbnail.read(3)
        att.thumbnail.close()
        self.assertEqual(head, b'\xff\xd8\xff')

    def test_thumbnail_endpoint_authorization(self):
        att = self._image_attachment()
        from messaging.services.thumbnails import generate_image_thumbnail
        generate_image_thumbnail(att)
        url = f'/messaging/api/media/attachments/{att.id}/thumbnail/'

        # member allowed (Django view -> session login, not DRF auth)
        self.client.force_login(self.bob)
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        self.assertIn('private', resp['Cache-Control'])

        # non-member denied
        self.client.force_login(self.mallory)
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 404)

        # anonymous denied
        self.client.logout()
        resp = self.client.get(url)
        self.assertIn(resp.status_code, (302, 401, 403))

    def test_thumbnail_endpoint_lazy_generation(self):
        att = self._image_attachment()
        self.assertFalse(bool(att.thumbnail))
        self.client.force_login(self.alice)
        url = f'/messaging/api/media/attachments/{att.id}/thumbnail/'
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        att.refresh_from_db()
        self.assertTrue(att.thumbnail)

    def test_video_thumbnail_enqueue_path(self):
        msg = _make_message(self.conv, self.alice, message_type='media')
        f = SimpleUploadedFile('v.mp4', b'\x00' * 100, content_type='video/mp4')
        att = MessageAttachment.objects.create(
            message=msg, file=f, file_type='video', size=f.size,
        )
        from messaging.services.thumbnails import ensure_thumbnail
        with mock.patch(
            'messaging.tasks.generate_attachment_thumbnail_task.apply_async'
        ) as enqueue:
            self.assertFalse(ensure_thumbnail(att))
            enqueue.assert_called_once()

    def test_video_poster_generation(self):
        ffmpeg = shutil.which('ffmpeg')
        if not ffmpeg:
            self.skipTest('ffmpeg not available')
        # build a real 1s test video
        tmp = tempfile.NamedTemporaryFile(suffix='.mp4', delete=False)
        tmp.close()
        try:
            import subprocess
            subprocess.run(
                [ffmpeg, '-y', '-f', 'lavfi', '-i',
                 'testsrc=duration=1:size=160x120:rate=10',
                 '-pix_fmt', 'yuv420p', tmp.name],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60,
                check=True)
            with open(tmp.name, 'rb') as fh:
                data = fh.read()
        finally:
            os.unlink(tmp.name)

        msg = _make_message(self.conv, self.alice, message_type='media')
        att = MessageAttachment.objects.create(
            message=msg,
            file=SimpleUploadedFile('clip.mp4', data, content_type='video/mp4'),
            file_type='video', size=len(data),
        )
        from messaging.services.thumbnails import generate_video_thumbnail
        self.assertTrue(generate_video_thumbnail(att))
        att.refresh_from_db()
        self.assertTrue(att.thumbnail)
        self.assertTrue(att.width and att.height)
        self.assertTrue(att.duration)


class DiscoveryEndpointTestCase(TestCase):
    """B3 — discoverable-user search contract."""

    def setUp(self):
        self.me = User.objects.create_user(username='me', password='pw',
                                         first_name='Me', last_name='User')
        self.friend = User.objects.create_user(username='amy_friend', password='pw',
                                               first_name='Amy', last_name='Friend')
        self.followed = User.objects.create_user(username='ben_followed', password='pw')
        self.stranger = User.objects.create_user(username='zed_stranger', password='pw')
        self.blocked = User.objects.create_user(username='blocked_user', password='pw')
        self.private_user = User.objects.create_user(
            username='private_user', password='pw', profile_privacy='PRIVATE')
        self.deactivated = User.objects.create_user(username='gone_user', password='pw')
        self.deactivated.is_active = False
        self.deactivated.save(update_fields=['is_active'])

        from users.models import Follow, Block
        Follow.objects.create(follower=self.me, followed=self.friend)
        Follow.objects.create(follower=self.friend, followed=self.me)  # mutual -> friend
        Follow.objects.create(follower=self.me, followed=self.followed)
        Block.objects.create(blocker=self.me, blocked=self.blocked)

        # existing direct conversation with 'stranger' -> contact rank
        self.conv = _make_conversation(self.me, self.stranger)

        self.client = APIClient()
        self.client.force_login(self.me)
        self.url = '/messaging/v1/react/contacts/discover/'

    def test_finds_non_followed_discoverable_users(self):
        resp = self.client.get(self.url, {'q': 'stranger'})
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        usernames = [r['username'] for r in data['results']]
        self.assertIn('zed_stranger', usernames)

    def test_ranking_friends_first(self):
        # no q -> browse all discoverable users; assert relationship ranks
        resp = self.client.get(self.url)
        data = resp.json()
        rels = [r['relationship'] for r in data['results']]
        self.assertEqual(rels[0], 'friend')
        by_name = {r['username']: r['relationship'] for r in data['results']}
        self.assertEqual(by_name['amy_friend'], 'friend')
        self.assertEqual(by_name['ben_followed'], 'following')
        self.assertEqual(by_name['zed_stranger'], 'contact')

    def test_blocked_and_private_and_deactivated_excluded(self):
        resp = self.client.get(self.url)
        usernames = [r['username'] for r in resp.json()['results']]
        self.assertNotIn('blocked_user', usernames)
        self.assertNotIn('private_user', usernames)
        self.assertNotIn('gone_user', usernames)
        self.assertNotIn('me', usernames)

    def test_block_reverse_direction_excluded(self):
        from users.models import Block
        other = User.objects.create_user(username='other', password='pw')
        Block.objects.create(blocker=other, blocked=self.me)
        resp = self.client.get(self.url, {'q': 'other'})
        self.assertEqual(resp.json()['results'], [])

    def test_pagination_contract(self):
        for i in range(5):
            User.objects.create_user(username=f'pageuser{i:02d}', password='pw')
        resp = self.client.get(self.url, {'page_size': 3, 'page': 1})
        data = resp.json()
        self.assertEqual(len(data['results']), 3)
        self.assertTrue(data['has_next'])
        resp2 = self.client.get(self.url, {'page_size': 3, 'page': 2})
        data2 = resp2.json()
        ids1 = {r['id'] for r in data['results']}
        ids2 = {r['id'] for r in data2['results']}
        self.assertFalse(ids1 & ids2)

    def test_minimal_fields_and_relationship_metadata(self):
        resp = self.client.get(self.url, {'q': 'amy'})
        r = resp.json()['results'][0]
        for field in ('id', 'username', 'first_name', 'last_name',
                      'profile_pic', 'profile_pic_url', 'relationship',
                      'has_conversation'):
            self.assertIn(field, r)
        self.assertNotIn('email', r)
        self.assertNotIn('password', r)

    def test_anonymous_denied(self):
        self.client.logout()
        resp = self.client.get(self.url)
        self.assertIn(resp.status_code, (302, 401, 403))


@override_settings(MEDIA_ROOT=tempfile.mkdtemp(prefix='vchat05b_media_'))
class PresenceServiceTestCase(TestCase):
    """B4 — Redis heartbeat presence semantics."""

    def setUp(self):
        from pwaninet.redis_client import get_redis_client
        self.redis = get_redis_client()
        self.alice = User.objects.create_user(username='p_alice', password='pw')
        self.bob = User.objects.create_user(username='p_bob', password='pw')
        self._cleanup()

    def tearDown(self):
        self._cleanup()

    def _cleanup(self):
        for uid in (self.alice.id, self.bob.id):
            self.redis.delete(
                f'presence:heartbeat:{uid}',
                f'presence:connections:{uid}',
                f'presence:last_seen:{uid}',
                f'presence:offline_notified:{uid}',
            )

    def test_heartbeat_makes_user_online(self):
        from messaging.presence import PresenceService
        self.assertFalse(PresenceService.is_user_online(self.alice.id))
        PresenceService.record_heartbeat(self.alice.id, 'conn-1')
        self.assertTrue(PresenceService.is_user_online(self.alice.id))

    def test_multiconnection_and_stale_expiry(self):
        from messaging.presence import PresenceService, HEARTBEAT_TIMEOUT
        PresenceService.record_heartbeat(self.alice.id, 'conn-1')
        PresenceService.record_heartbeat(self.alice.id, 'conn-2')
        self.assertEqual(PresenceService.get_active_connection_count(self.alice.id), 2)
        # simulate stale conn-1
        key = f'presence:connections:{self.alice.id}'
        raw = self.redis.hget(key, 'conn:conn-1')
        import json as _json
        data = _json.loads(raw)
        data['last_heartbeat'] = 0
        self.redis.hset(key, 'conn:conn-1', _json.dumps(data))
        self.assertEqual(PresenceService.get_active_connection_count(self.alice.id), 1)
        # heartbeat key expiry -> offline
        self.redis.set(f'presence:heartbeat:{self.alice.id}',
                       '0', ex=HEARTBEAT_TIMEOUT + 5)
        # force staleness by writing an old timestamp
        import time
        self.redis.set(f'presence:heartbeat:{self.alice.id}', str(time.time() - 120))
        self.assertFalse(PresenceService.is_user_online(self.alice.id))

    def test_clear_heartbeat(self):
        from messaging.presence import PresenceService
        PresenceService.record_heartbeat(self.alice.id, 'conn-1')
        PresenceService.clear_heartbeat(self.alice.id)
        self.assertFalse(PresenceService.is_user_online(self.alice.id))

    def test_offline_notified_marker_cycle(self):
        from messaging.presence import PresenceService
        PresenceService.mark_offline_notified(self.alice.id)
        self.assertTrue(PresenceService.is_offline_notified(self.alice.id))
        PresenceService.record_heartbeat(self.alice.id, 'conn-1')
        self.assertFalse(PresenceService.is_offline_notified(self.alice.id))

    def _watchers(self, user_id):
        # sync helper — sync_to_async would use a separate DB connection
        # that cannot see TestCase's uncommitted rows.
        from messaging.presence_events import _compute_presence_watchers
        return _compute_presence_watchers(user_id)

    def test_watchers_scoping(self):
        # bob shares a conversation -> watcher; mallory unrelated -> not
        mallory = User.objects.create_user(username='p_mallory', password='pw')
        _make_conversation(self.alice, self.bob)
        watchers = self._watchers(self.alice.id)
        self.assertIn(self.bob.id, watchers)
        self.assertNotIn(mallory.id, watchers)
        self.assertNotIn(self.alice.id, watchers)

    def test_watchers_block_filtered(self):
        from users.models import Block, Follow
        _make_conversation(self.alice, self.bob)
        Follow.objects.create(follower=self.bob, followed=self.alice)
        Block.objects.create(blocker=self.bob, blocked=self.alice)
        watchers = self._watchers(self.alice.id)
        self.assertNotIn(self.bob.id, watchers)

    def test_presence_snapshot_endpoint(self):
        from messaging.presence import PresenceService
        _make_conversation(self.alice, self.bob)
        # snapshot as bob for alice (conversation peer)
        self.client = APIClient()
        self.client.force_login(self.bob)
        PresenceService.record_heartbeat(self.alice.id, 'conn-x')
        resp = self.client.get('/messaging/v1/react/presence/',
                               {'ids': f'{self.alice.id},{self.bob.id}'})
        self.assertEqual(resp.status_code, 200)
        data = resp.json()['presence']
        self.assertIn(str(self.alice.id), data)
        self.assertTrue(data[str(self.alice.id)]['online'])
        # self id excluded
        self.assertNotIn(str(self.bob.id), data)


class IdempotencyTestCase(TestCase):
    """B5 — temp_id dedupe for single, batch and voice-note uploads."""

    def setUp(self):
        self.alice = User.objects.create_user(username='i_alice', password='pw')
        self.bob = User.objects.create_user(username='i_bob', password='pw')
        self.conv = _make_conversation(self.alice, self.bob)
        self.client = APIClient()
        self.client.force_authenticate(user=self.alice)

    def _png_upload(self, name='p.png'):
        return SimpleUploadedFile(name, _png_bytes(), content_type='image/png')

    def test_single_upload_retry_replays(self):
        url = '/messaging/api/attachments/upload/'
        payload = {
            'conversation_id': self.conv.id,
            'temp_id': 't_retry_1',
            'file': self._png_upload(),
        }
        r1 = self.client.post(url, payload, format='multipart')
        self.assertEqual(r1.status_code, 201)
        count_after_first = Message.objects.filter(conversation=self.conv).count()

        payload['file'] = self._png_upload()
        r2 = self.client.post(url, payload, format='multipart')
        self.assertEqual(r2.status_code, 201)
        self.assertEqual(r2.json()['id'], r1.json()['id'])
        self.assertEqual(r2.json()['temp_id'], 't_retry_1')
        self.assertEqual(
            Message.objects.filter(conversation=self.conv).count(), count_after_first)

    def test_batch_upload_retry_replays_group(self):
        url = '/messaging/api/attachments/batch-upload/'
        payload = {
            'conversation_id': self.conv.id,
            'temp_id': 't_batch_1',
            'global_caption': 'group',
            'files': [self._png_upload('a.png'), self._png_upload('b.png')],
        }
        r1 = self.client.post(url, payload, format='multipart')
        self.assertEqual(r1.status_code, 201)
        msgs_after = Message.objects.filter(conversation=self.conv).count()
        att_after = MessageAttachment.objects.count()

        payload['files'] = [self._png_upload('a.png'), self._png_upload('b.png')]
        r2 = self.client.post(url, payload, format='multipart')
        self.assertEqual(r2.status_code, 201)
        self.assertEqual(
            Message.objects.filter(conversation=self.conv).count(), msgs_after)
        self.assertEqual(MessageAttachment.objects.count(), att_after)
        ids1 = {m['id'] for m in (r1.json() if isinstance(r1.json(), list) else [r1.json()])}
        ids2 = {m['id'] for m in (r2.json() if isinstance(r2.json(), list) else [r2.json()])}
        self.assertEqual(ids1, ids2)

    def test_voice_note_upload_retry_replays(self):
        url = '/messaging/api/attachments/upload/'
        audio = SimpleUploadedFile(
            'voice_123.webm', b'\x1a\x45\xdf\xa3' + b'\x00' * 50,
            content_type='audio/webm')
        payload = {
            'conversation_id': self.conv.id,
            'temp_id': 't_voice_1',
            'is_voice_note': 'true',
            'file': audio,
        }
        r1 = self.client.post(url, payload, format='multipart')
        self.assertEqual(r1.status_code, 201)
        count = Message.objects.filter(conversation=self.conv).count()

        payload['file'] = SimpleUploadedFile(
            'voice_123.webm', b'\x1a\x45\xdf\xa3' + b'\x00' * 50,
            content_type='audio/webm')
        r2 = self.client.post(url, payload, format='multipart')
        self.assertEqual(r2.status_code, 201)
        self.assertEqual(r2.json()['id'], r1.json()['id'])
        self.assertEqual(Message.objects.filter(conversation=self.conv).count(), count)

    def test_different_temp_id_creates_new_message(self):
        url = '/messaging/api/attachments/upload/'
        for tid in ('t_a', 't_b'):
            r = self.client.post(url, {
                'conversation_id': self.conv.id,
                'temp_id': tid,
                'file': self._png_upload(),
            }, format='multipart')
            self.assertEqual(r.status_code, 201)
        self.assertEqual(Message.objects.filter(conversation=self.conv).count(), 2)

    def test_idempotency_scoped_per_conversation(self):
        other_conv = _make_conversation(self.alice, self.bob)
        # reuse same temp_id in another conversation -> independent send
        url = '/messaging/api/attachments/upload/'
        for conv in (self.conv, other_conv):
            r = self.client.post(url, {
                'conversation_id': conv.id,
                'temp_id': 't_shared',
                'file': self._png_upload(),
            }, format='multipart')
            self.assertEqual(r.status_code, 201)
        self.assertEqual(Message.objects.filter(conversation=self.conv).count(), 1)
        self.assertEqual(Message.objects.filter(conversation=other_conv).count(), 1)


class ReactionNotificationRegressionTestCase(TestCase):
    """B6 — verify add-only, self-suppression, toggle semantics."""

    def setUp(self):
        self.alice = User.objects.create_user(username='r_alice', password='pw')
        self.bob = User.objects.create_user(username='r_bob', password='pw')
        self.conv = _make_conversation(self.alice, self.bob)
        self.msg = _make_message(self.conv, self.alice, content='hi')
        self.client = APIClient()

    def test_add_notifies_remove_does_not(self):
        self.client.force_authenticate(user=self.bob)
        with mock.patch(
            'messaging.views.ChatNotificationService.notify_reaction'
        ) as notify:
            r1 = self.client.post(
                f'/messaging/v1/messages/{self.msg.id}/add_reaction/',
                {'emoji': '❤️'}, format='json')
            self.assertEqual(r1.status_code, 201)
            notify.assert_called_once()

            r2 = self.client.post(
                f'/messaging/v1/messages/{self.msg.id}/add_reaction/',
                {'emoji': '❤️'}, format='json')
            self.assertEqual(r2.status_code, 200)
            # still only one notify call — remove path does not notify
            self.assertEqual(notify.call_count, 1)

    def test_self_reaction_suppressed_by_service(self):
        # sender reacting to own message: service must return before any
        # channel/push dispatch.
        from messaging.services.chat_notification_service import ChatNotificationService
        self.client.force_authenticate(user=self.alice)
        self.client.post(
            f'/messaging/v1/messages/{self.msg.id}/add_reaction/',
            {'emoji': '👍'}, format='json')
        self.assertTrue(
            MessageReaction.objects.filter(message=self.msg, user=self.alice).exists())
        with mock.patch(
            'messaging.services.chat_notification_service.get_channel_layer'
        ) as layer:
            ChatNotificationService.notify_reaction(self.msg, self.alice, '👍')
            layer.assert_not_called()

    def test_reaction_to_others_message_dispatches(self):
        from messaging.services.chat_notification_service import ChatNotificationService
        with mock.patch(
            'messaging.services.chat_notification_service.get_channel_layer'
        ) as layer:
            fake = mock.Mock()
            fake.group_send = mock.AsyncMock()
            layer.return_value = fake
            ChatNotificationService.notify_reaction(self.msg, self.bob, '❤️')
            fake.group_send.assert_called_once()
            group, event = fake.group_send.call_args[0]
            self.assertEqual(group, f'notifications_{self.alice.id}')
            self.assertEqual(event['event_kind'], 'reaction')
            self.assertEqual(event['message_id'], self.msg.id)
            self.assertIn('❤️', event['banner_body'])
