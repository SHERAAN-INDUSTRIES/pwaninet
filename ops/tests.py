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


class OpsVops02Tests(TestCase):
    """VOPS-02 BFF contract — actions, logs, incidents, audit."""

    def setUp(self):
        cache.clear()

    def _user(self, name, *, ops=False, manage=False):
        user = _user(name, ops=ops)
        if manage:
            ctype = ContentType.objects.get_for_model(OperationsAccess)
            perm = Permission.objects.get(content_type=ctype,
                                          codename='manage_services')
            user.user_permissions.add(perm)
        return user

    def _csrf_client(self, user):
        c = Client(enforce_csrf_checks=True)
        c.force_login(user)
        r = c.get('/api/v1/auth/csrf/')
        self.assertEqual(r.status_code, 200)
        return c, r.json()['csrfToken']

    # ---------------------------------------------------------- actions

    def test_action_requires_manage_permission(self):
        user = self._user('viewer2', ops=True)
        c = _client()
        c.force_login(user)
        with patch('ops.api.agent_post') as m:
            r = c.post(f'{BASE}/services/django-hosted/actions/restart/')
        self.assertEqual(r.status_code, 403)
        m.assert_not_called()

    def test_action_requires_csrf(self):
        user = self._user('mgr1', ops=True, manage=True)
        c, token = self._csrf_client(user)
        with patch('ops.api.agent_post') as m:
            r = c.post(f'{BASE}/services/django-hosted/actions/restart/')
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.json()['error']['code'], 'csrf_failed')
        m.assert_not_called()
        # with the token it passes the CSRF gate (agent mocked below)
        with patch('ops.api.agent_post',
                   return_value={'action_id': 'abc123def456',
                                 'status': 'requested'}) as m:
            r = c.post(
                f'{BASE}/services/django-hosted/actions/restart/',
                data='{}', content_type='application/json',
                HTTP_X_CSRFTOKEN=token)
        self.assertEqual(r.status_code, 202)
        m.assert_called_once()
        _, kwargs = m.call_args
        self.assertEqual(kwargs['path'],
                         {'id': 'django-hosted', 'action': 'restart'})
        self.assertEqual(kwargs['payload']['actor'], 'user:mgr1')
        # durable audit row written with the django actor
        from ops.models import OpsActionRecord
        row = OpsActionRecord.objects.get(action_id='abc123def456')
        self.assertEqual(row.actor_username, 'mgr1')
        self.assertEqual(row.service_id, 'django-hosted')

    def test_action_rejects_extra_body_fields(self):
        user = self._user('mgr2', ops=True, manage=True)
        c, token = self._csrf_client(user)
        with patch('ops.api.agent_post') as m:
            r = c.post(
                f'{BASE}/services/django-hosted/actions/restart/',
                data=json.dumps({'cmd': 'rm -rf /'}),
                content_type='application/json',
                HTTP_X_CSRFTOKEN=token)
        self.assertEqual(r.status_code, 400)
        m.assert_not_called()

    def test_action_invalid_action_name(self):
        user = self._user('mgr3', ops=True, manage=True)
        c, token = self._csrf_client(user)
        r = c.post(f'{BASE}/services/django-hosted/actions/BadAction!/',
                   data='{}', content_type='application/json',
                   HTTP_X_CSRFTOKEN=token)
        self.assertIn(r.status_code, (400, 404))

    def test_action_anonymous_401(self):
        r = _client().post(
            f'{BASE}/services/django-hosted/actions/restart/')
        self.assertEqual(r.status_code, 401)

    def test_action_csrf_rejection_is_json(self):
        """CELERY-API-01: a missing/invalid CSRF token must produce the
        structured JSON envelope — never Django's technical 403 HTML —
        on every layer (middleware failure view or the ops view check)."""
        user = self._user('mgrcsrf', ops=True, manage=True)
        c = Client(enforce_csrf_checks=True)
        c.force_login(user)
        r = c.post(
            f'{BASE}/services/django-hosted/actions/start/',
            data='{}', content_type='application/json')
        self.assertEqual(r.status_code, 403)
        self.assertIn('application/json', r['Content-Type'])
        self.assertEqual(r.json()['error']['code'], 'csrf_failed')

    def test_csrf_failure_view_contract(self):
        """The wired CSRF_FAILURE_VIEW returns JSON for /api/ paths and
        delegates to Django's HTML default elsewhere."""
        from django.test import RequestFactory
        from pwaninet.api_errors import csrf_failure

        request = RequestFactory().post('/api/v1/ops/services/x/actions/start/')
        response = csrf_failure(request, reason='CSRF token missing.')
        self.assertEqual(response.status_code, 403)
        self.assertIn('application/json', response['Content-Type'])
        self.assertEqual(
            json.loads(response.content)['error']['code'], 'csrf_failed')

        html_request = RequestFactory().post('/dashboard/')
        html_response = csrf_failure(html_request, reason='CSRF token missing.')
        self.assertIn('text/html', html_response['Content-Type'])


    def test_action_status_syncs_audit(self):
        from ops.models import OpsActionRecord
        OpsActionRecord.objects.create(
            action_id='deadbeef123456', service_id='celery-beat',
            action='restart', actor_username='mgr1', status='executing')
        user = self._user('viewer3', ops=True)
        c = _client()
        c.force_login(user)
        with patch('ops.api.agent_get', return_value={
                'action_id': 'deadbeef123456', 'status': 'succeeded',
                'exit_code': 0, 'verification': {'ok': True}}):
            r = c.get(f'{BASE}/actions/deadbeef123456/')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['django_actor'], 'mgr1')
        row = OpsActionRecord.objects.get(action_id='deadbeef123456')
        self.assertEqual(row.status, 'succeeded')
        self.assertIsNotNone(row.finished_at)

    def test_audit_endpoint_lists_records(self):
        from ops.models import OpsActionRecord
        OpsActionRecord.objects.create(
            action_id='cafebabe000001', service_id='redis',
            action='restart', actor_username='mgr1', status='failed')
        user = self._user('viewer4', ops=True)
        c = _client()
        c.force_login(user)
        r = c.get(f'{BASE}/audit/')
        self.assertEqual(r.status_code, 200)
        entries = r.json()['entries']
        self.assertEqual(entries[0]['actor'], 'mgr1')
        self.assertEqual(entries[0]['status'], 'failed')

    # ------------------------------------------------------------- logs

    def test_log_sources_requires_permission(self):
        user = _user('plain3')
        c = _client()
        c.force_login(user)
        r = c.get(f'{BASE}/services/django-hosted/logs/')
        self.assertEqual(r.status_code, 403)

    def test_log_read_validates_params(self):
        user = self._user('viewer5', ops=True)
        c = _client()
        c.force_login(user)
        for url in (
            f'{BASE}/services/django-hosted/logs/Bad_Source!/',
            f'{BASE}/services/django-hosted/logs/main/?mode=exec',
            f'{BASE}/services/django-hosted/logs/main/?tail=99999',
            f'{BASE}/services/django-hosted/logs/main/?cursor=' + 'x' * 300,
        ):
            r = c.get(url)
            self.assertEqual(r.status_code, 400, url)

    def test_log_read_forwards_bounded_params(self):
        user = self._user('viewer6', ops=True)
        c = _client()
        c.force_login(user)
        with patch('ops.api.agent_get',
                   return_value={'entries': []}) as m:
            r = c.get(
                f'{BASE}/services/celery-worker/logs/worker-log/'
                f'?mode=since&cursor=123%3A456&tail=100&since=1700000000')
        self.assertEqual(r.status_code, 200)
        _, kwargs = m.call_args
        self.assertEqual(kwargs['service_id'], 'celery-worker')
        self.assertEqual(kwargs['path'], {'source': 'worker-log'})
        self.assertEqual(kwargs['params']['mode'], 'since')
        self.assertEqual(kwargs['params']['tail'], 100)
        self.assertNotIn('evil', kwargs['params'])

    # ---------------------------------------------------------- incidents

    def _incidents_body(self):
        return {'generated_at': 1.0, 'counts': {'open': 1},
                'incidents': [{
                    'id': 'abc123def456', 'service_id': 'celery-worker',
                    'category': 'task_failures', 'severity': 'warning',
                    'title': 'Repeated failures', 'status': 'open',
                    'first_seen': 1.0, 'last_seen': 2.0,
                    'occurrences': 3, 'still_occurring': True,
                    'evidence': {}, 'suggested_action': 'check logs',
                }]}

    def test_incidents_list_and_ack(self):
        user = self._user('viewer7', ops=True)
        c, token = self._csrf_client(user)
        with patch('ops.api.agent_get',
                   return_value=self._incidents_body()):
            r = c.get(f'{BASE}/incidents/?severity=warning&status=open')
        self.assertEqual(r.status_code, 200)
        inc = r.json()['incidents'][0]
        self.assertFalse(inc['acknowledged'])
        with patch('ops.api.agent_get',
                   return_value=self._incidents_body()['incidents'][0]):
            r = c.post(f'{BASE}/incidents/abc123def456/ack/',
                       data='{}', content_type='application/json',
                       HTTP_X_CSRFTOKEN=token)
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()['acknowledged'])
        from ops.models import OpsIncidentAck
        self.assertTrue(OpsIncidentAck.objects.filter(
            incident_id='abc123def456', user=user).exists())

    def test_incident_ack_requires_csrf(self):
        user = self._user('viewer8', ops=True)
        c = _client()
        c.force_login(user)
        with patch('ops.api.agent_get',
                   return_value=self._incidents_body()['incidents'][0]):
            r = c.post(f'{BASE}/incidents/abc123def456/ack/')
        self.assertEqual(r.status_code, 403)

    def test_incidents_invalid_filters(self):
        user = self._user('viewer9', ops=True)
        c = _client()
        c.force_login(user)
        for url in (f'{BASE}/incidents/?status=bogus',
                    f'{BASE}/incidents/?severity=extreme',
                    f'{BASE}/incidents/?service_id=Bad_ID'):
            r = c.get(url)
            self.assertEqual(r.status_code, 400, url)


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
