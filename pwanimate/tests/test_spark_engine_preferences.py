import json
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import DatabaseError
from django.test import TestCase

from pwanimate.api.spark_engine import SparkEngineProxyView
from pwanimate.models import PwanimatePreferences


class SparkEnginePreferencesTest(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username='spark-preferences-test',
            password='test-password',
        )
        self.view = SparkEngineProxyView()

    def request(self, body):
        return SimpleNamespace(
            method='POST',
            body=json.dumps(body).encode('utf-8'),
            user=self.user,
        )

    def test_injects_preferences_from_authenticated_user_record(self):
        PwanimatePreferences.objects.create(
            user=self.user,
            nickname='Ari',
            tone='academic',
            response_style='detailed',
            personal_instructions='Use examples.',
        )

        payload = json.loads(self.view._run_body_with_preferences(
            self.request({
                'input': 'Explain matrices.',
                'preferences': {'tone': 'friendly'},
            }),
            'v0/runs',
        ))

        self.assertEqual(payload['input'], 'Explain matrices.')
        self.assertEqual(
            payload['preferences'],
            {
                'tone': 'academic',
                'responseDepth': 'detailed',
                'nickname': 'Ari',
                'personalInstructions': 'Use examples.',
            },
        )

    def test_uses_safe_defaults_without_creating_a_record(self):
        payload = json.loads(self.view._run_body_with_preferences(
            self.request({'input': 'Hi'}),
            'v0/runs',
        ))

        self.assertEqual(payload['preferences'], {
            'tone': 'neutral',
            'responseDepth': 'standard',
        })
        self.assertFalse(
            PwanimatePreferences.objects.filter(user=self.user).exists()
        )

    def test_database_failure_returns_an_explicit_unavailable_response(self):
        with patch(
            'pwanimate.models.PwanimatePreferences.objects.filter',
            side_effect=DatabaseError('database unavailable'),
        ):
            with patch.object(self.view, '_forward_headers', return_value={}):
                response = self.view._proxy_json(
                    self.request({'input': 'Hi'}),
                    'http://engine/v0/runs',
                    'v0/runs',
                )

        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            json.loads(response.content)['error']['code'],
            'personalization_unavailable',
        )

    def test_non_admission_requests_are_unchanged(self):
        request = self.request({'input': 'Hi'})
        original = request.body

        body = self.view._run_body_with_preferences(request, 'v0/models')

        self.assertEqual(body, original)
