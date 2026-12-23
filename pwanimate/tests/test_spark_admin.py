"""SP-ADMIN-01 — staff-only Spark Engine admin BFF tests.

Covers the Django side of the admin contract: staff gating, the distinct
admin-scoped assertion (audience/scope/no delegation/fresh nonce),
upstream forwarding, the user-proxy admin-path guard, read-only methods
and audit publication. No provider calls; upstream is always mocked.
"""

import base64
import hashlib
import hmac
import json
from types import SimpleNamespace
from unittest import mock

from django.contrib.auth import get_user_model
from django.http import StreamingHttpResponse
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from pwanimate.api import spark_admin, spark_engine

User = get_user_model()

ADMIN_URL = '/api/v1/admin/spark/v0/catalogue'
USER_PROXY_ADMIN_URL = '/api/spark/engine/v0/admin/catalogue'


def _upstream_ok(payload=b'{"ok": true}'):
    return SimpleNamespace(
        status_code=200,
        content=payload,
        headers={'Content-Type': 'application/json'},
    )


def _decode_meta(headers):
    meta_b64 = headers['x-spark-meta']
    padded = meta_b64 + '=' * (-len(meta_b64) % 4)
    return json.loads(base64.urlsafe_b64decode(padded.encode()))


@override_settings(
    SPARK_ENGINE_ENABLED=True,
    SPARK_ENGINE_URL='http://engine.test:3100',
    SPARK_ENGINE_ASSERTION_SECRET='test-secret-' + 'x' * 40,
)
class SparkAdminBffTests(TestCase):
    def setUp(self):
        self.staff = User.objects.create_user(
            username='root-admin', email='root@example.com',
            password='x', is_staff=True)
        self.user = User.objects.create_user(
            username='ordinary', email='o@example.com', password='x')
        self.client = APIClient()

    def test_anonymous_and_non_staff_are_denied(self):
        anon = APIClient().get(ADMIN_URL)
        self.assertEqual(anon.status_code, 401)

        self.client.force_authenticate(self.user)
        denied = self.client.get(ADMIN_URL)
        self.assertEqual(denied.status_code, 403)

    def test_engine_disabled_returns_404(self):
        self.client.force_authenticate(self.staff)
        with mock.patch.object(spark_engine, '_engine_enabled',
                               return_value=False):
            res = self.client.get(ADMIN_URL)
        self.assertEqual(res.status_code, 404)

    def test_staff_get_forwards_admin_assertion_and_passes_through(self):
        self.client.force_authenticate(self.staff)
        captured = {}

        def fake_get(url, **kwargs):
            captured['url'] = url
            captured['headers'] = kwargs['headers']
            captured['params'] = kwargs.get('params')
            return _upstream_ok()

        with mock.patch.object(spark_engine._ENGINE_SESSION, 'get',
                               side_effect=fake_get), \
                mock.patch(
                    'notifications.events.publisher.EventPublisher.publish'
                ) as publish:
            res = self.client.get(ADMIN_URL + '?foo=bar')

        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json(), {'ok': True})
        self.assertEqual(captured['url'],
                         'http://engine.test:3100/v0/admin/catalogue')
        headers = captured['headers']
        self.assertEqual(headers['x-spark-app'], 'spark')
        self.assertEqual(headers['x-spark-user'], str(self.staff.pk))
        meta = _decode_meta(headers)
        self.assertEqual(meta['admin']['aud'], 'spark-admin')
        self.assertEqual(meta['admin']['scope'], 'admin:read')
        self.assertEqual(meta['admin']['actor'], 'root-admin')
        # Admin assertions never carry a delegated user credential.
        self.assertNotIn('delegation', meta)
        self.assertTrue(publish.called)
        kwargs = publish.call_args.kwargs
        self.assertEqual(kwargs['event_type'], 'admin.spark.api.accessed')
        self.assertEqual(kwargs['actor'], self.staff)
        self.assertEqual(kwargs['metadata']['endpoint'],
                         'v0/admin/catalogue')

    def test_each_request_mints_a_fresh_nonce(self):
        self.client.force_authenticate(self.staff)
        nonces = []

        def fake_get(url, **kwargs):
            nonces.append(kwargs['headers']['x-spark-nonce'])
            return _upstream_ok()

        with mock.patch.object(spark_engine._ENGINE_SESSION, 'get',
                               side_effect=fake_get), \
                mock.patch(
                    'notifications.events.publisher.EventPublisher.publish'):
            self.client.get(ADMIN_URL)
            self.client.get(ADMIN_URL)
        self.assertEqual(len(nonces), 2)
        self.assertNotEqual(nonces[0], nonces[1])

    def test_assertion_signature_covers_admin_claim(self):
        request = SimpleNamespace(user=self.staff)
        headers = spark_admin._admin_assertion_headers(request)
        message = '\n'.join([
            spark_engine.ASSERTION_VERSION,
            spark_engine.BRIDGE_APP_ID,
            str(self.staff.pk),
            headers['x-spark-exp'],
            headers['x-spark-nonce'],
            headers['x-spark-meta'],
        ])
        expected = hmac.new(
            spark_engine._assertion_secret().encode(),
            message.encode(), hashlib.sha256).hexdigest()
        self.assertEqual(headers['x-spark-assertion'], expected)

    def test_only_get_and_families_post_are_implemented(self):
        self.client.force_authenticate(self.staff)
        # POST is implemented but confined to the families config subtree.
        res = self.client.post(ADMIN_URL, {}, format='json')
        self.assertEqual(res.status_code, 404)
        for method in ('put', 'patch', 'delete'):
            res = getattr(self.client, method)(ADMIN_URL, {}, format='json')
            self.assertEqual(res.status_code, 405, method)

    def test_staff_post_forwards_config_scope_and_body(self):
        self.client.force_authenticate(self.staff)
        captured = {}

        def fake_post(url, **kwargs):
            captured['url'] = url
            captured['headers'] = kwargs['headers']
            captured['data'] = kwargs.get('data')
            return SimpleNamespace(
                status_code=201,
                content=b'{"version": 2, "activeVersion": 2}',
                headers={'Content-Type': 'application/json'},
            )

        url = ('/api/v1/admin/spark/v0/families/proposals/'
               'abc-123/activate')
        with mock.patch.object(spark_engine._ENGINE_SESSION, 'post',
                               side_effect=fake_post), \
                mock.patch(
                    'notifications.events.publisher.EventPublisher.publish'
                ) as publish:
            res = self.client.post(
                url, {'expectedVersion': 1}, format='json')

        self.assertEqual(res.status_code, 201)
        self.assertEqual(captured['url'],
                         'http://engine.test:3100/v0/admin/families/'
                         'proposals/abc-123/activate')
        self.assertEqual(captured['data'], b'{"expectedVersion":1}')
        headers = captured['headers']
        meta = _decode_meta(headers)
        self.assertEqual(meta['admin']['aud'], 'spark-admin')
        self.assertEqual(meta['admin']['scope'], 'admin:read admin:config')
        self.assertNotIn('delegation', meta)
        kwargs = publish.call_args.kwargs
        self.assertEqual(kwargs['metadata']['method'], 'POST')
        self.assertEqual(kwargs['metadata']['version'], 2)
        self.assertEqual(kwargs['metadata']['endpoint'],
                         'v0/admin/families/proposals/abc-123/activate')

    def test_models_post_forwards_models_scope_and_body(self):
        """SP-ADMIN-03: model-availability POSTs mint admin:models."""
        self.client.force_authenticate(self.staff)
        captured = {}

        def fake_post(url, **kwargs):
            captured['url'] = url
            captured['headers'] = kwargs['headers']
            captured['data'] = kwargs.get('data')
            return SimpleNamespace(
                status_code=200,
                content=b'{"model": {"availability": "disabled"}}',
                headers={'Content-Type': 'application/json'},
            )

        url = '/api/v1/admin/spark/v0/models/availability'
        with mock.patch.object(spark_engine._ENGINE_SESSION, 'post',
                               side_effect=fake_post), \
                mock.patch(
                    'notifications.events.publisher.EventPublisher.publish'
                ) as publish:
            res = self.client.post(
                url,
                {'providerId': 'openrouter', 'modelId': 'gpt-5',
                 'availability': 'disabled'},
                format='json')

        self.assertEqual(res.status_code, 200)
        self.assertEqual(captured['url'],
                         'http://engine.test:3100/v0/admin/models/availability')
        self.assertEqual(
            json.loads(captured['data']),
            {'providerId': 'openrouter', 'modelId': 'gpt-5',
             'availability': 'disabled'})
        meta = _decode_meta(captured['headers'])
        self.assertEqual(meta['admin']['aud'], 'spark-admin')
        self.assertEqual(meta['admin']['scope'],
                         'admin:read admin:models')
        self.assertNotIn('delegation', meta)
        kwargs = publish.call_args.kwargs
        self.assertEqual(kwargs['metadata']['method'], 'POST')
        self.assertEqual(kwargs['metadata']['endpoint'],
                         'v0/admin/models/availability')

    def test_providers_post_forwards_admin_config_scope_and_body(self):
        """SP-PROV-01/02: provider state/verify POSTs mint admin:config."""
        self.client.force_authenticate(self.staff)
        captured = {}

        def fake_post(url, **kwargs):
            captured['url'] = url
            captured['headers'] = kwargs['headers']
            captured['data'] = kwargs.get('data')
            return SimpleNamespace(
                status_code=200,
                content=b'{"provider": {"enabled": false}}',
                headers={'Content-Type': 'application/json'},
            )

        url = '/api/v1/admin/spark/v0/providers/groq/state'
        with mock.patch.object(spark_engine._ENGINE_SESSION, 'post',
                               side_effect=fake_post), \
                mock.patch(
                    'notifications.events.publisher.EventPublisher.publish'
                ) as publish:
            res = self.client.post(
                url, {'enabled': False}, format='json')

        self.assertEqual(res.status_code, 200)
        self.assertEqual(captured['url'],
                         'http://engine.test:3100/v0/admin/providers/'
                         'groq/state')
        self.assertEqual(json.loads(captured['data']), {'enabled': False})
        meta = _decode_meta(captured['headers'])
        self.assertEqual(meta['admin']['aud'], 'spark-admin')
        self.assertEqual(meta['admin']['scope'],
                         'admin:read admin:config')
        self.assertNotIn('delegation', meta)
        kwargs = publish.call_args.kwargs
        self.assertEqual(kwargs['metadata']['method'], 'POST')
        self.assertEqual(kwargs['metadata']['endpoint'],
                         'v0/admin/providers/groq/state')

    def test_providers_verify_post_is_forwarded(self):
        """The verify subtree is part of the providers mutation surface."""
        self.client.force_authenticate(self.staff)
        captured = {}

        def fake_post(url, **kwargs):
            captured['url'] = url
            return _upstream_ok(b'{"verification": {"overall": "verified"}}')

        with mock.patch.object(spark_engine._ENGINE_SESSION, 'post',
                               side_effect=fake_post):
            res = self.client.post(
                '/api/v1/admin/spark/v0/providers/groq/verify',
                {'includeInference': False}, format='json')
        self.assertEqual(res.status_code, 200)
        self.assertTrue(captured['url'].endswith(
            '/v0/admin/providers/groq/verify'))

    def test_playground_post_forwards_models_scope_and_body(self):
        """SP-PLAY-01: playground mutations mint admin:models."""
        self.client.force_authenticate(self.staff)
        captured = {}

        def fake_post(url, **kwargs):
            captured['url'] = url
            captured['headers'] = kwargs['headers']
            captured['data'] = kwargs.get('data')
            return SimpleNamespace(
                status_code=201,
                content=b'{"session": {"id": "pgs-1"}}',
                headers={'Content-Type': 'application/json'},
            )

        url = '/api/v1/admin/spark/v0/playground/sessions'
        with mock.patch.object(spark_engine._ENGINE_SESSION, 'post',
                               side_effect=fake_post), \
                mock.patch(
                    'notifications.events.publisher.EventPublisher.publish'
                ) as publish:
            res = self.client.post(
                url,
                {'providerId': 'openrouter', 'modelId': 'gpt-5'},
                format='json')

        self.assertEqual(res.status_code, 201)
        self.assertEqual(captured['url'],
                         'http://engine.test:3100/v0/admin/playground/sessions')
        self.assertEqual(
            json.loads(captured['data']),
            {'providerId': 'openrouter', 'modelId': 'gpt-5'})
        meta = _decode_meta(captured['headers'])
        self.assertEqual(meta['admin']['scope'],
                         'admin:read admin:models')
        self.assertNotIn('delegation', meta)
        kwargs = publish.call_args.kwargs
        self.assertEqual(kwargs['metadata']['method'], 'POST')
        self.assertEqual(kwargs['metadata']['endpoint'],
                         'v0/admin/playground/sessions')

    def test_playground_stream_post_uses_streaming_passthrough(self):
        """SP-PLAY-03: only the message stream is streamed; the assertion
        scope and audit stay identical to the buffered playground POST."""
        self.client.force_authenticate(self.staff)
        captured = {}
        sentinel = StreamingHttpResponse(iter(()), content_type='text/event-stream')

        def fake_stream(**kwargs):
            captured.update(kwargs)
            return sentinel

        url = ('/api/v1/admin/spark/v0/playground/sessions/pgs-1'
               '/message/stream')
        with mock.patch.object(spark_engine, 'proxy_stream_response',
                               side_effect=fake_stream), \
                mock.patch.object(spark_engine._ENGINE_SESSION, 'post') as post, \
                mock.patch(
                    'notifications.events.publisher.EventPublisher.publish'
                ) as publish:
            res = self.client.post(url, {'input': 'hello'}, format='json')
            # The audit callback records the upstream status once it arrives.
            captured['on_status'](200)

        self.assertIs(res, sentinel)
        post.assert_not_called()
        self.assertEqual(captured['method'], 'POST')
        self.assertEqual(
            captured['url'],
            'http://engine.test:3100/v0/admin/playground/sessions/pgs-1'
            '/message/stream')
        self.assertEqual(json.loads(captured['data']), {'input': 'hello'})
        meta = _decode_meta(captured['headers'])
        self.assertEqual(meta['admin']['scope'], 'admin:read admin:models')
        kwargs = publish.call_args.kwargs
        self.assertEqual(kwargs['metadata']['method'], 'POST')
        self.assertEqual(kwargs['metadata']['upstream_status'], 200)
        self.assertEqual(kwargs['metadata']['endpoint'],
                         'v0/admin/playground/sessions/pgs-1/message/stream')

    def test_playground_get_forwards_with_admin_read(self):
        """SP-PLAY-01: playground reads ride the ordinary admin:read GET."""
        self.client.force_authenticate(self.staff)
        captured = {}

        def fake_get(url, **kwargs):
            captured['url'] = url
            captured['headers'] = kwargs['headers']
            return _upstream_ok(b'{"models": []}')

        with mock.patch.object(spark_engine._ENGINE_SESSION, 'get',
                               side_effect=fake_get):
            res = self.client.get(
                '/api/v1/admin/spark/v0/playground/models')
        self.assertEqual(res.status_code, 200)
        self.assertTrue(captured['url'].endswith(
            '/v0/admin/playground/models'))
        meta = _decode_meta(captured['headers'])
        self.assertEqual(meta['admin']['scope'], 'admin:read')

    def test_models_post_denies_non_staff_and_non_models_paths(self):
        self.client.force_authenticate(self.user)
        res = self.client.post(
            '/api/v1/admin/spark/v0/models/availability', {}, format='json')
        self.assertEqual(res.status_code, 403)

        self.client.force_authenticate(self.staff)
        with mock.patch.object(spark_engine._ENGINE_SESSION, 'post') as post:
            res = self.client.post(ADMIN_URL, {}, format='json')
            self.assertEqual(res.status_code, 404)
            res = self.client.post(
                '/api/v1/admin/spark/v0/models', {}, format='json')
            self.assertEqual(res.status_code, 404)
            post.assert_not_called()

    def test_post_rejects_non_families_paths_and_bad_json(self):
        self.client.force_authenticate(self.staff)
        with mock.patch.object(spark_engine._ENGINE_SESSION, 'post') as post:
            res = self.client.post(ADMIN_URL, {}, format='json')
            self.assertEqual(res.status_code, 404)
            res = self.client.post(
                '/api/v1/admin/spark/v0/families/config',
                'not-json', content_type='application/json')
            self.assertEqual(res.status_code, 400)
            post.assert_not_called()

    def test_post_denies_non_staff(self):
        self.client.force_authenticate(self.user)
        res = self.client.post(
            '/api/v1/admin/spark/v0/families/proposals', {}, format='json')
        self.assertEqual(res.status_code, 403)

    def test_usage_get_mints_admin_usage_scope(self):
        """SP-USAGE-01: /v0/admin/usage/* forwards with admin:usage."""
        self.client.force_authenticate(self.staff)
        captured = {}

        def fake_get(url, **kwargs):
            captured['url'] = url
            captured['headers'] = kwargs['headers']
            return _upstream_ok(b'{"summary": {"requests": 3}}')

        with mock.patch.object(spark_engine._ENGINE_SESSION, 'get',
                               side_effect=fake_get), \
                mock.patch(
                    'notifications.events.publisher.EventPublisher.publish'
                ) as publish:
            res = self.client.get(
                '/api/v1/admin/spark/v0/usage/summary')

        self.assertEqual(res.status_code, 200)
        self.assertEqual(captured['url'],
                         'http://engine.test:3100/v0/admin/usage/summary')
        meta = _decode_meta(captured['headers'])
        self.assertEqual(meta['admin']['aud'], 'spark-admin')
        self.assertEqual(meta['admin']['scope'], 'admin:read admin:usage')
        self.assertNotIn('delegation', meta)
        kwargs = publish.call_args.kwargs
        self.assertEqual(kwargs['metadata']['endpoint'],
                         'v0/admin/usage/summary')

    def test_usage_paths_stay_get_only(self):
        """Usage accounting is read-only — POST is confined to families/."""
        self.client.force_authenticate(self.staff)
        with mock.patch.object(spark_engine._ENGINE_SESSION, 'post') as post:
            res = self.client.post(
                '/api/v1/admin/spark/v0/usage/summary',
                {}, format='json')
            self.assertEqual(res.status_code, 404)
            post.assert_not_called()

    def test_user_proxy_refuses_admin_paths(self):
        """The catch-all user proxy must never forward /v0/admin/*."""
        view = spark_engine.SparkEngineProxyView()
        request = SimpleNamespace(method='GET', path='admin/catalogue')
        with mock.patch.object(spark_engine, '_engine_enabled',
                               return_value=True):
            res = view._handle(request, 'admin/catalogue')
        self.assertEqual(res.status_code, 403)

    def test_user_proxy_still_allows_ordinary_paths(self):
        view = spark_engine.SparkEngineProxyView()
        request = SimpleNamespace(method='GET', headers={})
        with mock.patch.object(spark_engine, '_engine_enabled',
                               return_value=True), \
                mock.patch.object(
                    spark_engine.SparkEngineProxyView, '_upstream_path',
                    return_value='v0/models'), \
                mock.patch.object(
                    spark_engine.SparkEngineProxyView, '_proxy_json',
                    return_value='ok') as proxied:
            res = view._handle(request, 'models')
        self.assertEqual(res, 'ok')
        proxied.assert_called_once()
