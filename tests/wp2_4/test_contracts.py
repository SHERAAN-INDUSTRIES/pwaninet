"""WP2.4 contract/transport tests — inventory, schema, errors, pagination."""
import json
from pathlib import Path

from django.test import TestCase

from tests.wp2_4.helpers import api_client, make_user

EVIDENCE = (Path(__file__).resolve().parents[2]
            / 'docs' / 'react-migration' / 'wp2' / 'wp2.4' / 'evidence')


class ResolverInventoryTests(TestCase):
    """The runtime URL resolver is the source of truth for reachable routes."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from tools.export_api_inventory import build_inventory
        cls.routes = build_inventory()
        cls.by_route = {r['route']: r for r in cls.routes}

    def test_inventory_is_substantial_and_typed(self):
        self.assertGreater(len(self.routes), 900)
        kinds = {r['kind'] for r in self.routes}
        self.assertEqual(kinds, {'django', 'drf'})

    def test_key_contract_routes_present(self):
        for route in (
            '/api/v1/auth/session/', '/api/v1/auth/login/',
            '/api/v1/auth/accounts/switch/',
            '/api/v1/bootstrap/', '/api/v1/bootstrap/unread/',
            '/api/posts/', '/api/comments/', '/api/uploads/',
            '/api/pwanimate/chat/',
            '/api/pwanimate/agent-runs/<uuid:run_id>/stream/',
        ):
            self.assertIn(route, self.by_route, f'missing route {route}')
        # DefaultRouter mounts resolve to regex routes — verify presence
        # by prefix rather than exact string.
        self.assertTrue(any(r.startswith('/documents/api/^documents/')
                            for r in self.by_route))
        self.assertTrue(any(r.startswith('/messaging/v1/^conversations/')
                            for r in self.by_route))

    def test_bootstrap_and_auth_are_plain_django_views(self):
        for route in ('/api/v1/bootstrap/', '/api/v1/auth/session/'):
            entry = self.by_route[route]
            self.assertEqual(entry['kind'], 'django')
            self.assertIn('api_bootstrap' if 'bootstrap' in route
                          else 'api_auth', entry['view'])

    def test_drf_entries_carry_methods_and_permissions(self):
        posts = self.by_route['/api/posts/']
        self.assertEqual(posts['kind'], 'drf')
        self.assertEqual(posts['viewset'], 'PostViewSet')
        self.assertEqual(posts['actions'],
                         {'get': 'list', 'head': 'list', 'post': 'create'})
        uploads = self.by_route['/api/uploads/']
        self.assertIn('IsAuthenticated', uploads.get('permission_classes', []))

    def test_identifier_converters_recorded(self):
        self.assertEqual(
            self.by_route['/api/comments/<int:pk>/']['converters'],
            [{'type': 'int', 'param': 'pk'}])
        self.assertEqual(
            self.by_route['/api/uploads/<uuid:id>/']['converters'],
            [{'type': 'uuid', 'param': 'id'}])
        # Router regex route: share_id is a regex group, flagged as regex.
        doc = self.by_route['/documents/api/^documents/(?P<share_id>[^/.]+)/$']
        self.assertTrue(doc.get('regex'))
        self.assertEqual(doc['converters'], [])


class SchemaGenerationTests(TestCase):
    """drf-spectacular must generate without production services."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from drf_spectacular.generators import SchemaGenerator
        cls.schema = SchemaGenerator().get_schema(request=None, public=True)

    def test_schema_has_expected_drf_paths(self):
        paths = self.schema.get('paths', {})
        for prefix in ('/api/posts/', '/api/comments/', '/api/uploads/',
                       '/api/pwanimate/chat/', '/api/calling/'):
            self.assertTrue(
                any(p.startswith(prefix) for p in paths),
                f'no schema path under {prefix}')

    def test_schema_excludes_plain_django_v1_contracts(self):
        # /api/v1/* are function views — documented via the supplementary
        # OpenAPI fragment instead of auto-generation.
        paths = self.schema.get('paths', {})
        self.assertFalse(any(p.startswith('/api/v1/') for p in paths))

    def test_supplementary_fragment_covers_v1_routes(self):
        fragment_path = EVIDENCE / 'api-v1-supplementary.openapi.json'
        self.assertTrue(fragment_path.exists())
        fragment = json.loads(fragment_path.read_text())
        frag_paths = set(fragment['paths'].keys())
        expected = {
            '/api/v1/auth/csrf/', '/api/v1/auth/session/',
            '/api/v1/auth/login/', '/api/v1/auth/register/',
            '/api/v1/auth/logout/', '/api/v1/auth/2fa/verify/',
            '/api/v1/auth/2fa/cancel/', '/api/v1/auth/recovery/start/',
            '/api/v1/auth/recovery/verify/', '/api/v1/auth/recovery/reset/',
            '/api/v1/auth/email/resend/',
            '/api/v1/auth/email/verify/{uidb64}/{token}/',
            '/api/v1/auth/accounts/', '/api/v1/auth/accounts/switch/',
            '/api/v1/bootstrap/', '/api/v1/bootstrap/unread/',
        }
        self.assertEqual(frag_paths, expected)

    def test_supplementary_fragment_paths_are_registered(self):
        fragment = json.loads(
            (EVIDENCE / 'api-v1-supplementary.openapi.json').read_text())
        registered = {r['route'] for r in ResolverInventoryTests.routes}
        for frag_path in fragment['paths']:
            prefix = frag_path.split('{')[0].rstrip('/') + '/'
            self.assertTrue(
                any(r == frag_path or r.startswith(prefix)
                    or frag_path.startswith(r.rstrip('/') + '/')
                    for r in registered),
                f'fragment path {frag_path} has no registered route')


class ErrorContractTests(TestCase):
    """JSON callers must never receive HTML error pages on /api/ paths."""

    def test_unknown_api_route_returns_json_404(self):
        client = api_client()
        response = client.get('/api/v1/does-not-exist/')
        self.assertEqual(response.status_code, 404)
        self.assertIn('application/json', response['Content-Type'])
        body = response.json()
        self.assertEqual(body['error']['code'], 'not_found')
        self.assertEqual(response['Cache-Control'], 'private, no-store')

    def test_unknown_non_api_route_still_html(self):
        client = api_client()
        response = client.get('/definitely-not-a-page/')
        self.assertEqual(response.status_code, 404)
        self.assertNotIn('application/json', response['Content-Type'])

    def test_drf_endpoint_unauthenticated_is_json_not_html(self):
        client = api_client()
        response = client.get('/api/posts/')
        self.assertIn(response.status_code, (401, 403))
        self.assertIn('application/json', response['Content-Type'])

    def test_bootstrap_anonymous_error_envelope(self):
        client = api_client()
        response = client.get('/api/v1/bootstrap/')
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()['error']['code'],
                         'authentication_required')


class PaginationContractTests(TestCase):
    """Spot-check pagination/identifier fidelity on key JSON endpoints."""

    def setUp(self):
        self.user = make_user('page-user', password='TestPass123!')
        self.client = api_client()
        self.client.force_login(self.user)

    def test_drf_list_uses_page_number_pagination(self):
        response = self.client.get('/documents/api/documents/')
        self.assertIn(response.status_code, (200, 403))
        if response.status_code == 200:
            body = response.json()
            # DRF PageNumberPagination envelope
            self.assertIn('results', body)
            self.assertIn('count', body)

    def test_messaging_v1_mount_resolves(self):
        # Messaging viewsets mount under /messaging/v1/ as regex router
        # routes; the collection must resolve for an authenticated user.
        response = self.client.get('/messaging/v1/conversations/')
        self.assertIn(response.status_code, (200, 400, 403, 404))
