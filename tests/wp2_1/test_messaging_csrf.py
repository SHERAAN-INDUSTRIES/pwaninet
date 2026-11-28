"""WP2.1 messaging conversation-creation CSRF regression tests.

Run only through the disposable WP2.1 PostgreSQL runner:
    .venv/bin/python -m tests.wp2_1.run tests.wp2_1.test_messaging_csrf
"""
from django.contrib.auth import get_user_model
from django.test import Client, TestCase

from messaging.models import Conversation, ConversationMember

User = get_user_model()


class CreateConversationCsrfTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='msg-user', password='pw')
        self.peer = User.objects.create_user(username='msg-peer', password='pw')
        self.client = Client(enforce_csrf_checks=True)
        self.client.get('/accounts/login/')
        self.token = self.client.cookies['csrftoken'].value
        self.client.force_login(self.user)

    def test_missing_csrf_rejected_no_side_effects(self):
        response = self.client.post('/messaging/create/', {'user_id': self.peer.id, 'type': 'direct'})
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Conversation.objects.exists())

    def test_invalid_csrf_rejected(self):
        response = self.client.post(
            '/messaging/create/', {'user_id': self.peer.id, 'type': 'direct'},
            HTTP_X_CSRFTOKEN='bogus')
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Conversation.objects.exists())

    def test_valid_csrf_creates_conversation(self):
        response = self.client.post(
            '/messaging/create/', {'user_id': self.peer.id, 'type': 'direct'},
            HTTP_X_CSRFTOKEN=self.token)
        self.assertIn(response.status_code, (200, 302))
        conversation = Conversation.objects.get()
        self.assertTrue(ConversationMember.objects.filter(conversation=conversation, user=self.user).exists())
        self.assertTrue(ConversationMember.objects.filter(conversation=conversation, user=self.peer).exists())

    def test_anonymous_cannot_create(self):
        anon = Client(enforce_csrf_checks=True)
        anon.get('/accounts/login/')
        token = anon.cookies['csrftoken'].value
        response = anon.post(
            '/messaging/create/', {'user_id': self.peer.id, 'type': 'direct'},
            HTTP_X_CSRFTOKEN=token)
        self.assertIn(response.status_code, (302, 403))
        self.assertFalse(Conversation.objects.exists())
