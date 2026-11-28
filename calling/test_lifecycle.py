"""VCALL-04 regression coverage: lifecycle hardening, abandoned-call
reconciliation, media cleanup, webhooks, throttles and device ownership.

LiveKit is always mocked here — these tests verify Django behavior, not real
media transport (see LIVE_INTEGRATION_ACCEPTANCE for live verification).
"""
import base64
import hashlib
import json
import uuid
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from messaging.models import Conversation, ConversationMember
from . import media, services, tasks
from .models import Call, CallParticipant

LIVEKIT = dict(CALLING_ENABLED=True, LIVEKIT_URL='wss://example.invalid',
               LIVEKIT_API_KEY='test-key',
               LIVEKIT_API_SECRET='test-secret-at-least-thirty-two-bytes')


def _stale(participant, seconds=400):
    CallParticipant.objects.filter(pk=participant.pk).update(
        last_seen_at=timezone.now() - timedelta(seconds=seconds))


@override_settings(**LIVEKIT)
class LifecycleReconcileTests(TestCase):
    def setUp(self):
        cache.clear()
        self.caller, self.recipient = [
            get_user_model().objects.create_user(username=n, password='t')
            for n in ['caller', 'recipient']]
        self.conversation = Conversation.objects.create()
        for u in (self.caller, self.recipient):
            ConversationMember.objects.create(conversation=self.conversation, user=u)
        self.client = APIClient()
        self.client.force_login(self.caller)

    def active_call(self):
        call = services.start(self.conversation.pk, self.caller, 'caller-device')
        services.transition(call.pk, self.recipient, 'phone', 'accept')
        call.refresh_from_db()
        return call

    def test_polling_stamps_participant_heartbeat(self):
        call = self.active_call()
        participant = call.participants.get(user=self.caller)
        self.assertIsNone(participant.last_seen_at)
        self.client.get(f'/api/calling/{call.pk}/')
        participant.refresh_from_db()
        self.assertIsNotNone(participant.last_seen_at)

    def test_abandoned_active_call_is_reaped_and_frees_participants(self):
        call = self.active_call()
        for p in call.participants.all():
            _stale(p)
        with patch.object(media, 'room_participant_count', return_value=0):
            self.assertEqual(services.reconcile_active_call(call.pk), 'ended')
        call.refresh_from_db()
        self.assertEqual(call.status, 'ended')
        self.assertIsNotNone(call.history_message)
        # A new call can now be started by either participant.
        new_call = services.start(self.conversation.pk, self.recipient, 'phone')
        self.assertNotEqual(new_call.pk, call.pk)

    def test_healthy_active_call_survives_reconciliation(self):
        call = self.active_call()
        # Fresh heartbeat from a single authorized poll is enough.
        self.client.get(f'/api/calling/{call.pk}/')
        with patch.object(media, 'room_participant_count', return_value=0):
            self.assertEqual(services.reconcile_active_call(call.pk), 'alive')
        call.refresh_from_db()
        self.assertEqual(call.status, 'active')

    def test_livekit_presence_overrides_stale_heartbeat(self):
        call = self.active_call()
        for p in call.participants.all():
            _stale(p)
        with patch.object(media, 'room_participant_count', return_value=1):
            self.assertEqual(services.reconcile_active_call(call.pk), 'alive-media')
        call.refresh_from_db()
        self.assertEqual(call.status, 'active')

    def test_livekit_outage_falls_back_to_heartbeat_only(self):
        call = self.active_call()
        for p in call.participants.all():
            _stale(p)
        with patch.object(media, 'room_participant_count', return_value=None):
            self.assertEqual(services.reconcile_active_call(call.pk), 'ended')

    def test_start_lazily_reaps_abandoned_call_before_busy_check(self):
        call = self.active_call()
        for p in call.participants.all():
            _stale(p)
        self.client.force_login(self.recipient)
        with patch.object(media, 'room_participant_count', return_value=0):
            new_call = services.start(self.conversation.pk, self.recipient, 'phone')
        call.refresh_from_db()
        self.assertEqual(call.status, 'ended')
        self.assertEqual(new_call.status, 'inviting')

    def test_terminal_call_cannot_be_reopened_by_late_actions(self):
        call = self.active_call()
        services.transition(call.pk, self.recipient, 'phone', 'leave')
        call.refresh_from_db()
        self.assertEqual(call.status, 'ended')
        # Late accept/leave/ringing are absorbed without resurrecting.
        for action in ('accept', 'leave', 'ringing', 'decline', 'cancel'):
            result = services.transition(call.pk, self.recipient, 'phone', action)
            self.assertEqual(result.status, 'ended')
        self.assertEqual(self.conversation.messages.filter(
            message_type='voice_call').count(), 1)

    def test_history_message_created_exactly_once_under_finish_race(self):
        call = self.active_call()
        with patch.object(media, 'room_participant_count', return_value=0):
            for p in call.participants.all():
                _stale(p)
            services.reconcile_active_call(call.pk)
            services.reconcile_active_call(call.pk)  # second pass is a no-op
        call.refresh_from_db()
        self.assertEqual(call.status, 'ended')
        self.assertEqual(self.conversation.messages.filter(
            message_type='voice_call').count(), 1)


@override_settings(**LIVEKIT)
class MediaCleanupTests(TestCase):
    def setUp(self):
        cache.clear()
        self.caller, self.recipient = [
            get_user_model().objects.create_user(username=n, password='t')
            for n in ['caller', 'recipient']]
        self.conversation = Conversation.objects.create()
        for u in (self.caller, self.recipient):
            ConversationMember.objects.create(conversation=self.conversation, user=u)

    def test_finish_marks_media_cleanup_pending(self):
        call = services.start(self.conversation.pk, self.caller, 'dev')
        services.transition(call.pk, self.caller, 'dev', 'cancel')
        call.refresh_from_db()
        self.assertTrue(call.media_cleanup_pending)

    def test_cleanup_task_deletes_room_and_clears_flag(self):
        call = services.start(self.conversation.pk, self.caller, 'dev')
        services.transition(call.pk, self.caller, 'dev', 'cancel')
        with patch.object(media, 'delete_room', return_value=True) as delete:
            self.assertTrue(tasks.run_media_cleanup(str(call.pk)))
        delete.assert_called_once_with(call.room_name)
        call.refresh_from_db()
        self.assertFalse(call.media_cleanup_pending)
        self.assertEqual(call.media_cleanup_attempts, 1)

    def test_cleanup_failure_keeps_pending_for_retry(self):
        call = services.start(self.conversation.pk, self.caller, 'dev')
        services.transition(call.pk, self.caller, 'dev', 'cancel')
        with patch.object(media, 'delete_room', return_value=False):
            self.assertFalse(tasks.run_media_cleanup(str(call.pk)))
        call.refresh_from_db()
        self.assertTrue(call.media_cleanup_pending)
        self.assertEqual(call.media_cleanup_attempts, 1)

    def test_reconcile_task_retries_pending_cleanup(self):
        call = services.start(self.conversation.pk, self.caller, 'dev')
        services.transition(call.pk, self.caller, 'dev', 'cancel')
        with patch.object(media, 'delete_room', return_value=True):
            result = tasks.reconcile_calls()
        call.refresh_from_db()
        self.assertFalse(call.media_cleanup_pending)
        self.assertGreaterEqual(result['cleaned'], 1)


@override_settings(**LIVEKIT, CALLING_RECALL_COOLDOWN_SECONDS=120)
class ThrottleAndCooldownTests(TestCase):
    def setUp(self):
        cache.clear()
        self.caller, self.recipient = [
            get_user_model().objects.create_user(username=n, password='t')
            for n in ['caller', 'recipient']]
        self.conversation = Conversation.objects.create()
        for u in (self.caller, self.recipient):
            ConversationMember.objects.create(conversation=self.conversation, user=u)
        self.client = APIClient()
        self.client.force_login(self.caller)

    def test_declined_call_imposes_caller_recall_cooldown(self):
        call = services.start(self.conversation.pk, self.caller, 'dev')
        services.transition(call.pk, self.recipient, 'phone', 'decline')
        with self.assertRaises(services.Throttled):
            services.start(self.conversation.pk, self.caller, 'dev')
        # The recipient may still call back — cooldown is per caller->peer.
        self.assertEqual(
            services.start(self.conversation.pk, self.recipient, 'phone').status,
            'inviting')

    def test_missed_call_imposes_cooldown(self):
        call = services.start(self.conversation.pk, self.caller, 'dev')
        Call.objects.filter(pk=call.pk).update(
            expires_at=timezone.now() - timedelta(seconds=1))
        services.transition(call.pk, self.recipient, 'phone', 'accept')
        call.refresh_from_db()
        self.assertEqual(call.status, 'missed')
        with self.assertRaises(services.Throttled):
            services.start(self.conversation.pk, self.caller, 'dev')

    def test_ended_call_does_not_impose_cooldown(self):
        call = services.start(self.conversation.pk, self.caller, 'dev')
        services.transition(call.pk, self.caller, 'dev', 'cancel')
        self.assertEqual(
            services.start(self.conversation.pk, self.caller, 'dev').status,
            'inviting')

    def test_start_endpoint_throttles_repeated_initiation(self):
        for _ in range(5):
            response = self.client.post('/api/calling/',
                                        {'conversation_id': self.conversation.pk},
                                        format='json')
            self.assertEqual(response.status_code, 201)
            call_id = response.data['id']
            self.client.post(f'/api/calling/{call_id}/', {'action': 'cancel'},
                             format='json')
        response = self.client.post('/api/calling/',
                                    {'conversation_id': self.conversation.pk},
                                    format='json')
        self.assertEqual(response.status_code, 429)
        self.assertIn('Retry-After', response)

    def test_hangup_and_decline_are_not_throttled(self):
        call = services.start(self.conversation.pk, self.caller, 'dev')
        for _ in range(10):
            response = self.client.post(f'/api/calling/{call.pk}/',
                                        {'action': 'cancel'}, format='json')
            self.assertEqual(response.status_code, 200)


@override_settings(**LIVEKIT)
class DeviceOwnershipTests(TestCase):
    def setUp(self):
        self.caller, self.recipient = [
            get_user_model().objects.create_user(username=n, password='t')
            for n in ['caller', 'recipient']]
        self.conversation = Conversation.objects.create()
        for u in (self.caller, self.recipient):
            ConversationMember.objects.create(conversation=self.conversation, user=u)
        self.client = APIClient()

    def test_second_device_cannot_answer_or_leave(self):
        call = services.start(self.conversation.pk, self.caller, 'caller-dev')
        services.transition(call.pk, self.recipient, 'phone-a', 'accept')
        with self.assertRaises(services.Conflict):
            services.transition(call.pk, self.recipient, 'phone-b', 'accept')
        with self.assertRaises(services.Conflict):
            services.transition(call.pk, self.recipient, 'phone-b', 'leave')
        # The answering device retains control.
        result = services.transition(call.pk, self.recipient, 'phone-a', 'leave')
        self.assertEqual(result.status, 'ended')

    def test_token_endpoint_rejects_wrong_device_and_wrong_user(self):
        call = services.start(self.conversation.pk, self.caller, 'caller-dev')
        services.transition(call.pk, self.recipient, 'phone-a', 'accept')
        self.client.force_login(self.caller)
        # Right user, wrong device session.
        response = self.client.post(f'/api/calling/{call.pk}/connection/', {}, format='json')
        self.assertEqual(response.status_code, 409)
        # Stranger gets 404 before any device check.
        stranger = get_user_model().objects.create_user(username='stranger', password='t')
        self.client.force_login(stranger)
        response = self.client.post(f'/api/calling/{call.pk}/connection/', {}, format='json')
        self.assertEqual(response.status_code, 404)

    def test_simultaneous_accept_second_device_gets_conflict(self):
        call = services.start(self.conversation.pk, self.caller, 'dev')
        first = services.transition(call.pk, self.recipient, 'phone-a', 'accept')
        self.assertEqual(first.status, 'active')
        with self.assertRaises(services.Conflict):
            services.transition(call.pk, self.recipient, 'phone-b', 'accept')
        # Same device retry is idempotent.
        again = services.transition(call.pk, self.recipient, 'phone-a', 'accept')
        self.assertEqual(again.status, 'active')


class WebhookTests(TestCase):
    """Signature verification uses the real livekit-api WebhookReceiver;
    events are minted with the same test secret."""

    def setUp(self):
        cache.clear()
        self.caller, self.recipient = [
            get_user_model().objects.create_user(username=n, password='t')
            for n in ['caller', 'recipient']]
        self.conversation = Conversation.objects.create()
        for u in (self.caller, self.recipient):
            ConversationMember.objects.create(conversation=self.conversation, user=u)
        self.call = services.start(self.conversation.pk, self.caller, 'dev')
        # Plain Django client: the webhook is server-to-server and must be
        # exercised without DRF's request encoding.
        self.client = Client()

    def _sign(self, body: bytes) -> str:
        from livekit.api import AccessToken
        digest = base64.b64encode(hashlib.sha256(body).digest()).decode()
        token = (AccessToken(LIVEKIT['LIVEKIT_API_KEY'],
                             LIVEKIT['LIVEKIT_API_SECRET'])
                 .with_sha256(digest).to_jwt())
        return token

    def _post(self, payload: dict, sign=True, secret=None):
        body = json.dumps(payload).encode()
        headers = {}
        if sign:
            headers['HTTP_AUTHORIZATION'] = self._sign(body)
        with override_settings(LIVEKIT_API_SECRET=secret or LIVEKIT['LIVEKIT_API_SECRET']):
            return self.client.post('/api/calling/webhooks/livekit/', body,
                                    content_type='application/json', **headers)

    def _event(self, kind, **extra):
        event = {'event': kind, 'id': str(uuid.uuid4()), 'createdAt': 1767225600,
                 'room': {'name': self.call.room_name}, **extra}
        return event

    @override_settings(**LIVEKIT)
    def test_invalid_signature_rejected(self):
        response = self._post(self._event('room_finished'), sign=False)
        self.assertEqual(response.status_code, 400)
        # Tampered body under a valid signature for different content.
        body = json.dumps(self._event('room_finished')).encode()
        from livekit.api import AccessToken
        digest = base64.b64encode(hashlib.sha256(b'{"tampered":true}').digest()).decode()
        token = (AccessToken(LIVEKIT['LIVEKIT_API_KEY'], LIVEKIT['LIVEKIT_API_SECRET'])
                 .with_sha256(digest).to_jwt())
        response = self.client.post('/api/calling/webhooks/livekit/', body,
                                    content_type='application/json',
                                    HTTP_AUTHORIZATION=token)
        self.assertEqual(response.status_code, 400)

    @override_settings(**LIVEKIT)
    def test_room_finished_ends_active_call_once(self):
        services.transition(self.call.pk, self.recipient, 'phone', 'accept')
        self.call.refresh_from_db()
        self.assertEqual(self.call.status, 'active')
        event = self._event('room_finished')
        first = self._post(event)
        self.assertEqual(first.status_code, 200)
        self.call.refresh_from_db()
        self.assertEqual(self.call.status, 'ended')
        # Duplicate delivery is a no-op and does not create a second history row.
        second = self._post(event)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(self.conversation.messages.filter(
            message_type='voice_call').count(), 1)

    @override_settings(**LIVEKIT)
    def test_participant_left_does_not_immediately_terminate(self):
        services.transition(self.call.pk, self.recipient, 'phone', 'accept')
        self.call.refresh_from_db()
        with patch.object(media, 'room_participant_count', return_value=1):
            response = self._post(self._event('participant_left',
                                              participant={'identity': 'x'}))
        self.assertEqual(response.status_code, 200)
        self.call.refresh_from_db()
        self.assertEqual(self.call.status, 'active')

    @override_settings(**LIVEKIT)
    def test_participant_joined_on_terminal_call_triggers_room_cleanup(self):
        services.transition(self.call.pk, self.caller, 'dev', 'cancel')
        self.call.refresh_from_db()
        self.assertEqual(self.call.status, 'cancelled')
        with patch.object(media, 'delete_room', return_value=True) as delete:
            response = self._post(self._event('participant_joined',
                                              participant={'identity': 'stale'}))
        self.assertEqual(response.status_code, 200)
        delete.assert_called_once_with(self.call.room_name)

    @override_settings(**LIVEKIT)
    def test_unknown_room_is_accepted_and_ignored(self):
        event = self._event('room_finished')
        event['room']['name'] = 'call_not-a-uuid'
        response = self._post(event)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['result'], 'ignored-room')

    @override_settings(**LIVEKIT)
    def test_terminated_call_cannot_issue_connection_token(self):
        services.transition(self.call.pk, self.recipient, 'phone', 'accept')
        services.transition(self.call.pk, self.caller, 'dev', 'leave')
        self.call.refresh_from_db()
        self.assertEqual(self.call.status, 'ended')
        # Terminated calls cannot mint fresh media grants.
        caller_client = APIClient()
        caller_client.force_login(self.caller)
        response = caller_client.post(f'/api/calling/{self.call.pk}/connection/',
                                      {}, format='json')
        self.assertEqual(response.status_code, 409)
        self.assertNotIn('participant_token', response.data)

    @override_settings(**LIVEKIT)
    def test_get_method_rejected(self):
        self.assertEqual(self.client.get('/api/calling/webhooks/livekit/').status_code, 405)
