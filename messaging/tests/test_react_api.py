"""VCH-01 — regression coverage for the additive React JSON endpoints.

These mirror the authorization guarantees of the DRF viewsets: every
endpoint must be login-required and conversation-scoped through
accessible_conversations.
"""
from django.test import TestCase
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient

from messaging.models import Conversation, ConversationMember, Message

User = get_user_model()


class ReactApiTestCase(TestCase):
    def setUp(self):
        self.user1 = User.objects.create_user(
            username='react_alice', password='password123', email='ra@example.com')
        self.user2 = User.objects.create_user(
            username='react_bob', password='password123', email='rb@example.com')
        self.user3 = User.objects.create_user(
            username='react_charlie', password='password123', email='rc@example.com')

        self.conv = Conversation.objects.create(type=Conversation.DIRECT)
        ConversationMember.objects.create(conversation=self.conv, user=self.user1)
        ConversationMember.objects.create(conversation=self.conv, user=self.user2)
        Message.objects.create(
            conversation=self.conv, sender=self.user2, content='hello react api')

        self.client = APIClient()

    def test_conversations_requires_auth(self):
        response = self.client.get('/messaging/v1/react/conversations/')
        self.assertIn(response.status_code, (302, 401, 403))

    def test_conversations_payload(self):
        self.client.force_login(self.user1)
        response = self.client.get('/messaging/v1/react/conversations/')
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertIn('conversations', data)
        conv = next(c for c in data['conversations'] if c['id'] == self.conv.id)
        self.assertEqual(conv['type'], Conversation.DIRECT)
        self.assertEqual(conv['unread_count'], 1)
        self.assertIsNotNone(conv['partner'])
        self.assertEqual(conv['partner']['username'], 'react_bob')

    def test_contacts_payload(self):
        self.client.force_login(self.user1)
        response = self.client.get('/messaging/v1/react/contacts/')
        self.assertEqual(response.status_code, 200)
        data = response.json()
        for key in ('users', 'unmessaged', 'suggested', 'existing_direct_user_ids'):
            self.assertIn(key, data)

    def test_conversation_detail_member_only(self):
        self.client.force_login(self.user3)
        response = self.client.get(
            f'/messaging/v1/react/conversations/{self.conv.id}/')
        self.assertEqual(response.status_code, 404)

    def test_conversation_detail_payload(self):
        self.client.force_login(self.user1)
        response = self.client.get(
            f'/messaging/v1/react/conversations/{self.conv.id}/')
        self.assertEqual(response.status_code, 200)
        conv = response.json()['conversation']
        self.assertEqual(conv['id'], self.conv.id)
        self.assertEqual(len(conv['members']), 2)

    def test_media_member_only(self):
        self.client.force_login(self.user3)
        response = self.client.get(
            f'/messaging/v1/react/conversations/{self.conv.id}/media/')
        self.assertEqual(response.status_code, 404)

    def test_media_payload(self):
        self.client.force_login(self.user1)
        response = self.client.get(
            f'/messaging/v1/react/conversations/{self.conv.id}/media/')
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertIn('items', data)
        self.assertIn('has_next', data)

    def test_unread_count(self):
        self.client.force_login(self.user1)
        response = self.client.get('/messaging/v1/react/unread-count/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['count'], 1)

    def test_message_search(self):
        self.client.force_login(self.user1)
        response = self.client.get(
            '/messaging/v1/react/messages/search/',
            {'conversation': self.conv.id, 'q': 'react api'})
        self.assertEqual(response.status_code, 200)
        results = response.json()['results']
        self.assertEqual(len(results), 1)
        self.assertIn('react api', results[0]['content'])

    def test_message_search_member_only(self):
        self.client.force_login(self.user3)
        response = self.client.get(
            '/messaging/v1/react/messages/search/',
            {'conversation': self.conv.id, 'q': 'react'})
        self.assertEqual(response.status_code, 404)
