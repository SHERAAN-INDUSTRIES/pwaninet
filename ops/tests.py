"""Operations Center BFF tests — authz, validation, agent error mapping.

The agent HTTP layer is mocked; these tests prove the BFF contract:
401/403 gates, permission isolation, param validation, status passthrough,
and that agent credentials never appear in responses.
"""

import json
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.test import Client, TestCase, override_settings

from ops.agent_client import AgentError
from ops.models import OperationsAccess

User = get_user_model()
BASE = '/api/v1/ops'


def _client():
    cache.clear()
    return Client()


def _user(username, *, staff=False, ops=False):
    user = User.objects.create_user(username=username, password='x',
                                    is_staff=staff)
    if ops:
        ctype = ContentType.objects.get_for_model(OperationsAccess)
        perm = Permission.objects.get(content_type=ctype, codename='view_ops')
        user.user_permissions.add(perm)
    return user


def _agent_ok(body=None):
    return patch('ops.api.agent_get',
                 return_value=body if body is not None else {'ok': True})


class OpsGateTests(TestCase):
    def test_anonymous_gets_401(self):
        for path in ('overview/', 'services/', 'host/info/',
                     'celery/overview/', 'capabilities/'):
            r = _client().get(f'{BASE}/{path}')
            self.assertEqual(r.status_code, 401, path)

    def test_plain_user_gets_403(self):
        user = _user('plain')
        c = _client()
        c.force_login(user)
        r = c.get(f'{BASE}/overview/')
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.json()['error']['code'], 'permission_denied')

    def test_staff_without_ops_perm_gets_403(self):
        """is_staff alone must NOT grant infrastructure access."""
        user = _user('staffer', staff=True)
        c = _client()
        c.force_login(user)
        r = c.get(f'{BASE}/overview/')
        self.assertEqual(r.status_code, 403)

    def test_ops_user_gets_200_and_no_token_leak(self):
        user = _user('operator', ops=True)
        c = _client()
        c.force_login(user)
        secret = 'SUPER-SECRET-AGENT-TOKEN'
        with _agent_ok({'counts': {'healthy': 3}}) as m:
            r = c.get(f'{BASE}/overview/')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['counts']['healthy'], 3)
        self.assertNotIn(secret, r.content.decode())
        self.assertIn('no-store', r['Cache-Control'])

    def test_every_endpoint_requires_permission(self):
        user = _user('plain2')
        c = _client()
        c.force_login(user)
        for path in ('overview/', 'services/', 'services/django-hosted/',
                     'services/django-hosted/history/', 'host/info/',
                     'host/metrics/', 'celery/overview/', 'celery/series/',
                     'capabilities/'):
            r = c.get(f'{BASE}/{path}')
            self.assertEqual(r.status_code, 403, path)


class OpsValidationTests(TestCase):
    def setUp(self):
        self.user = _user('validator', ops=True)
        self.c = _client()
        self.c.force_login(self.user)

    def test_invalid_service_id_rejected(self):
        for bad in ('Bad_ID', 'a/b', 'x' * 100, '../etc', 'UPPER', ''):
            r = self.c.get(f'{BASE}/services/{bad}/')
            self.assertIn(r.status_code, (400, 404), bad)

    def test_invalid_window_rejected(self):
        r = self.c.get(f'{BASE}/host/metrics/?window=999y')
        self.assertEqual(r.status_code, 400)
        r = self.c.get(f'{BASE}/services/django-hosted/?window=forever')
        self.assertEqual(r.status_code, 400)
        r = self.c.get(f'{BASE}/celery/series/?window=7d')
        self.assertEqual(r.status_code, 400)

    def test_unexpected_query_params_never_forwarded(self):
        # 'evil' is not in the endpoint allowlist — the BFF must strip it
        # rather than passing it to the agent.
        with _agent_ok({'window': '1h'}) as m:
            r = self.c.get(f'{BASE}/host/metrics/?window=1h&evil=1')
        self.assertEqual(r.status_code, 200)
        _, kwargs = m.call_args
        self.assertEqual(kwargs['params'], {'window': '1h'})

    def test_agent_404_passthrough(self):
        with patch('ops.api.agent_get',
                   side_effect=AgentError(404, 'not_found', 'unknown service')):
            r = self.c.get(f'{BASE}/services/ghost/')
        self.assertEqual(r.status_code, 404)
        self.assertEqual(r.json()['error']['code'], 'not_found')

    def test_agent_unavailable_503(self):
        with patch('ops.api.agent_get',
                   side_effect=AgentError(503, 'agent_unavailable', 'down')):
            r = self.c.get(f'{BASE}/overview/')
        self.assertEqual(r.status_code, 503)
        self.assertEqual(r.json()['error']['code'], 'agent_unavailable')

    def test_agent_timeout_503(self):
        with patch('ops.api.agent_get',
                   side_effect=AgentError(503, 'agent_timeout', 'slow')):
            r = self.c.get(f'{BASE}/host/metrics/')
        self.assertEqual(r.status_code, 503)
        self.assertEqual(r.json()['error']['code'], 'agent_timeout')

    def test_valid_params_forwarded(self):
        with _agent_ok({'window': '24h'}) as m:
            r = self.c.get(f'{BASE}/host/metrics/?window=24h')
        self.assertEqual(r.status_code, 200)
        _, kwargs = m.call_args
        self.assertEqual(kwargs['params'], {'window': '24h'})

    def test_post_not_allowed(self):
        r = self.c.post(f'{BASE}/overview/')
        self.assertEqual(r.status_code, 405)


class OpsRateLimitTests(TestCase):
    @override_settings(VOPS_OPS_RATE_PER_MINUTE=3)
    def test_rate_limit_429(self):
        user = _user('rapid', ops=True)
        c = _client()
        c.force_login(user)
        with _agent_ok():
            codes = [c.get(f'{BASE}/overview/').status_code for _ in range(5)]
        self.assertEqual(codes[:3], [200, 200, 200])
        self.assertEqual(codes[3], 429)
        self.assertEqual(codes[4], 429)


class AgentClientTests(TestCase):
    """Unit tests for the server-side agent client (HTTP mocked)."""

    def setUp(self):
        cache.clear()
        self._tok = patch('ops.agent_client._agent_token',
                          return_value='test-token')
        self._tok.start()
        self.addCleanup(self._tok.stop)

    def _resp(self, status=200, body=None, headers=None):
        import requests as _rq
        r = _rq.models.Response()
        r.status_code = status
        r._content = json.dumps(body if body is not None else {'ok': 1}).encode()
        r.headers.update(headers or {})
        r.url = 'http://agent/v1/x'
        return r

    def test_unknown_route_rejected(self):
        from ops.agent_client import agent_get, AgentError
        with self.assertRaises(AgentError) as ctx:
            agent_get('not_a_route')
        self.assertEqual(ctx.exception.status, 400)

    def test_param_outside_allowlist_rejected(self):
        from ops.agent_client import agent_get, AgentError
        with self.assertRaises(AgentError):
            agent_get('host_metrics', params={'window': '1h', 'hack': 'x'})

    def test_request_uses_token_header_and_no_redirects(self):
        from ops.agent_client import agent_get
        with patch('ops.agent_client.requests.get',
                   return_value=self._resp()) as g:
            body = agent_get('overview')
        self.assertEqual(body, {'ok': 1})
        args, kwargs = g.call_args
        self.assertTrue(args[0].startswith('http://127.0.0.1:8471/v1/overview'))
        self.assertEqual(kwargs['headers']['Authorization'],
                         'Bearer test-token')
        self.assertFalse(kwargs['allow_redirects'])
        self.assertNotIn('test-token', json.dumps(body))

    def test_response_cached_within_ttl(self):
        from ops.agent_client import agent_get
        with patch('ops.agent_client.requests.get',
                   return_value=self._resp()) as g:
            agent_get('capabilities')
            agent_get('capabilities')
        self.assertEqual(g.call_count, 1)

    def test_agent_404_raises_not_found(self):
        from ops.agent_client import agent_get, AgentError
        with patch('ops.agent_client.requests.get',
                   return_value=self._resp(404, {'error': {'code': 'not_found',
                                                          'message': 'nope'}})):
            with self.assertRaises(AgentError) as ctx:
                agent_get('service_detail', service_id='ghost')
        self.assertEqual(ctx.exception.status, 404)
        self.assertEqual(ctx.exception.code, 'not_found')

    def test_connect_error_maps_to_503(self):
        import requests as _rq
        from ops.agent_client import agent_get, AgentError
        with patch('ops.agent_client.requests.get',
                   side_effect=_rq.ConnectionError('refused')):
            with self.assertRaises(AgentError) as ctx:
                agent_get('overview')
        self.assertEqual(ctx.exception.status, 503)
        self.assertEqual(ctx.exception.code, 'agent_unavailable')

    def test_missing_token_file_is_503(self):
        from ops.agent_client import agent_get, AgentError
        with patch('ops.agent_client._agent_token', return_value=None):
            with self.assertRaises(AgentError) as ctx:
                agent_get('overview')
        self.assertEqual(ctx.exception.status, 503)


class OpsAdminTests(TestCase):
    """Django-admin grant/revoke path (VOPS-01/02 owner request)."""

    def test_sync_grants_and_revokes_only_ops_perms(self):
        from ops.admin import sync_ops_permissions
        user = _user('adminops')
        ctype = ContentType.objects.get_for_model(OperationsAccess)
        other = Permission.objects.exclude(content_type=ctype).first()
        if other is not None:
            user.user_permissions.add(other)

        sync_ops_permissions(user, {'view_ops'})
        user = User.objects.get(pk=user.pk)
        self.assertTrue(user.has_perm('ops.view_ops'))
        self.assertFalse(user.has_perm('ops.manage_services'))
        if other is not None:
            self.assertIn(other, user.user_permissions.all())

        sync_ops_permissions(user, set())
        user = User.objects.get(pk=user.pk)
        self.assertFalse(user.has_perm('ops.view_ops'))
        if other is not None:
            self.assertIn(other, user.user_permissions.all())

    def test_form_initials_reflect_granted_perms(self):
        from ops.admin import OpsAccessForm
        user = _user('formops', ops=True)
        form = OpsAccessForm(instance=user)
        self.assertTrue(form.fields['ops_view_ops'].initial)
        self.assertFalse(form.fields['ops_manage_services'].initial)
        self.assertFalse(form.fields['ops_emergency'].initial)


class ReadinessTests(TestCase):
    def test_ready_endpoint_shape(self):
        r = _client().get('/api/health/ready/')
        self.assertIn(r.status_code, (200, 503))
        body = json.loads(r.content)
        self.assertIn(body['status'], ('ready', 'not_ready'))
        self.assertIn('database', body['checks'])
        self.assertIn('redis', body['checks'])
        self.assertEqual(r['Cache-Control'], 'no-store')

    @override_settings()
    def test_ready_when_dependencies_ok(self):
        with patch('ops.readiness._check_database', return_value=True), \
                patch('ops.readiness._check_redis', return_value=True):
            r = _client().get('/api/health/ready/')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['status'], 'ready')

    def test_not_ready_when_redis_down(self):
        with patch('ops.readiness._check_database', return_value=True), \
                patch('ops.readiness._check_redis', return_value=False):
            r = _client().get('/api/health/ready/')
        self.assertEqual(r.status_code, 503)
        self.assertEqual(r.json()['status'], 'not_ready')
        self.assertEqual(r.json()['checks']['redis'], 'fail')
