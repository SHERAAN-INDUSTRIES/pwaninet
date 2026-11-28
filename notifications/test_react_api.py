"""VNT-01 regression tests for the React-facing JSON endpoints."""
import json
import uuid

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from notifications.models import NotificationObject

User = get_user_model()


def _make_notification(user, **overrides):
    defaults = dict(
        notification_id=uuid.uuid4(),
        recipient=user,
        notification_type='LIKE',
        category='SOCIAL',
        priority='NORMAL',
        title='Test',
        summary='Someone liked your post',
        context_type='POST',
        status='CREATED',
        metadata={'actor_id': None},
        source_events=[],
    )
    defaults.update(overrides)
    return NotificationObject.objects.create(**defaults)


class ReactApiTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username='vnt-user', email='vnt@example.com', password='x')
        self.other = User.objects.create_user(
            username='vnt-other', email='o@example.com', password='x')
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.notif = _make_notification(self.user)

    def test_list_include_payload_serializes(self):
        r = self.client.get('/notifications/api/notifications/?include_payload=1')
        self.assertEqual(r.status_code, 200)
        row = next(x for x in r.data['results']
                   if x['notification_id'] == str(self.notif.notification_id))
        self.assertIsNotNone(row['payload'])
        self.assertEqual(row['payload']['type'], 'LIKE')
        self.assertIn('actors', row['payload'])

    def test_rendered_payload_json(self):
        r = self.client.get(
            f'/notifications/api/notifications/{self.notif.notification_id}/rendered_payload/')
        self.assertEqual(r.status_code, 200)
        self.assertIn('payload', r.data)
        self.assertIsInstance(r.data['payload'], dict)

    def test_target_url(self):
        r = self.client.get(
            f'/notifications/api/notifications/{self.notif.notification_id}/target/')
        self.assertEqual(r.status_code, 200)
        self.assertIn('url', r.data)

    def test_cross_account_denied(self):
        foreign = _make_notification(self.other)
        for action in ('target', 'rendered_payload', 'mark_read'):
            method = self.client.get if action != 'mark_read' else self.client.post
            r = method(
                f'/notifications/api/notifications/{foreign.notification_id}/{action}/')
            self.assertEqual(r.status_code, 404, action)

    def test_bulk_delete(self):
        r = self.client.post('/notifications/api/notifications/bulk_action/',
                             {'notification_ids': [str(self.notif.notification_id)],
                              'action': 'delete'}, format='json')
        self.assertEqual(r.status_code, 200)
        self.assertFalse(NotificationObject.objects.filter(
            notification_id=self.notif.notification_id).exists())

    def test_do_not_disturb_roundtrip(self):
        r = self.client.post('/notifications/api/notifications/do_not_disturb/',
                             {'hours': 2}, format='json')
        self.assertEqual(r.status_code, 200)
        r = self.client.delete('/notifications/api/notifications/do_not_disturb/')
        self.assertEqual(r.status_code, 200)

    def test_unread_semantics_cover_delivered_seen(self):
        """VNT-01: unread = not READ/ARCHIVED/EXPIRED, matching
        get_unread_count — notifications sit at DELIVERED/SEEN, not CREATED."""
        delivered = _make_notification(self.user, status='DELIVERED')
        seen = _make_notification(self.user, status='SEEN')
        r = self.client.get('/notifications/api/notifications/unread_count/')
        self.assertGreaterEqual(r.data['unread_count'], 3)
        # ?read=0 returns only non-terminal rows.
        r = self.client.get('/notifications/api/notifications/?read=0')
        ids = {row['notification_id'] for row in r.data['results']}
        self.assertIn(str(delivered.notification_id), ids)
        self.assertIn(str(seen.notification_id), ids)
        # ?read=1 returns only READ rows.
        r = self.client.get('/notifications/api/notifications/?read=1')
        self.assertTrue(all(
            row['status'] == 'READ' for row in r.data['results']))
        # mark_all_read flips every non-terminal row.
        r = self.client.post('/notifications/api/notifications/mark_all_read/')
        self.assertGreaterEqual(r.data['marked_read'], 3)
        r = self.client.get('/notifications/api/notifications/unread_count/')
        self.assertEqual(r.data['unread_count'], 0)
