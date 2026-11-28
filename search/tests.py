import json
from django.test import SimpleTestCase, RequestFactory
from django.contrib.auth.models import AnonymousUser
from django.urls import reverse
from unittest.mock import patch, MagicMock
from search.views import search_suggest_view, unified_search_view


class SearchViewsTestCase(SimpleTestCase):
    def setUp(self):
        self.factory = RequestFactory()

    def test_search_suggest_short_query(self):
        request = self.factory.get(reverse('search:search_suggest'), {'q': 'a'})
        request.user = AnonymousUser()
        response = search_suggest_view(request)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"")

    def test_search_suggest_empty_query(self):
        request = self.factory.get(reverse('search:search_suggest'), {'q': ''})
        request.user = AnonymousUser()
        response = search_suggest_view(request)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"")

    @patch('search.views.cache')
    @patch('search.views.UnifiedSearchService')
    def test_search_suggest_success(self, MockSearchService, mock_cache):
        mock_cache.get.return_value = None
        mock_instance = MockSearchService.return_value
        mock_instance.search.return_value = {
            'results': {'people': [], 'documents': [], 'posts': [], 'groups': []},
            'counts': {'all': 0, 'people': 0, 'documents': 0, 'posts': 0, 'groups': 0},
        }
        request = self.factory.get(reverse('search:search_suggest'), {'q': 'pwani'})
        request.user = AnonymousUser()
        response = search_suggest_view(request)
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'No results found', response.content)

    @patch('search.views.cache')
    @patch('search.views.UnifiedSearchService')
    @patch('search.views.logger')
    def test_search_suggest_exception_logged_and_handled_safely(self, mock_logger, MockSearchService, mock_cache):
        mock_cache.get.return_value = None
        mock_instance = MockSearchService.return_value
        mock_instance.search.side_effect = RuntimeError("Simulated search failure")

        request = self.factory.get(reverse('search:search_suggest'), {'q': 'crashme'})
        request.user = AnonymousUser()
        response = search_suggest_view(request)

        # Must not raise 500; must return empty 200 string
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"")
        # Must log with exc_info=True
        mock_logger.error.assert_called_once()
        args, kwargs = mock_logger.error.call_args
        self.assertIn("crashme", args[1])
        self.assertTrue(kwargs.get('exc_info'))

    @patch('search.views.search_suggest_view')
    def test_unified_search_guard_for_dropdown_target(self, mock_suggest_view):
        mock_suggest_view.return_value = "suggest_response"
        request = self.factory.get(
            reverse('search:unified_search'),
            {'q': 'test'},
            HTTP_HX_REQUEST='true',
            HTTP_HX_TARGET='search-dropdown-results'
        )
        request.user = AnonymousUser()
        response = unified_search_view(request)
        mock_suggest_view.assert_called_once_with(request)
        self.assertEqual(response, "suggest_response")


class SearchJsonContractTestCase(SimpleTestCase):
    """JSON contract used by the React search surfaces (Accept: application/json
    on /search/ and the /api/v1/search/ endpoints)."""

    def setUp(self):
        self.factory = RequestFactory()
        self.service_data = {
            'query': 'pwani',
            'active_tab': 'all',
            'counts': {'all': 1, 'people': 1, 'documents': 0, 'posts': 0, 'groups': 0},
            'results': {
                'people': [{
                    'id': 7, 'type': 'person', 'title': 'Test User',
                    'subtitle': '@testuser', 'username': 'testuser',
                    'avatar_url': '/static/images/default-avatar.png',
                    'headline': '', 'global_role': 'NORMAL',
                    'detail_url': '/users/user/testuser/',
                    'relevance_rank': 1.0, 'obj': object(),
                }],
                'documents': [],
                'posts': [],
                'groups': [],
            },
            'pagination': {
                'page': 1, 'page_size': 15, 'total_pages': 1,
                'has_next': False, 'has_previous': False, 'total_count': 1,
            },
        }

    def _request(self, path, params, **extra):
        request = self.factory.get(path, params, **extra)
        request.user = AnonymousUser()
        request.session = {}
        return request

    @patch('posts.api_home.serialize_post')
    @patch('search.views.UnifiedSearchService')
    def test_unified_search_json_branch_returns_contract(self, MockService, mock_serialize):
        MockService.return_value.search.return_value = self.service_data
        request = self._request(
            reverse('search:unified_search'), {'q': 'pwani', 'tab': 'all'},
            HTTP_ACCEPT='application/json')
        response = unified_search_view(request)
        self.assertEqual(response.status_code, 200)
        body = json.loads(response.content)
        self.assertEqual(body['version'], 1)
        self.assertEqual(body['query'], 'pwani')
        self.assertEqual(body['active_tab'], 'all')
        self.assertEqual(body['counts']['people'], 1)
        person = body['results']['people'][0]
        self.assertNotIn('obj', person)
        self.assertEqual(person['username'], 'testuser')
        self.assertFalse(person['is_following'])
        for key in ('pagination', 'did_you_mean', 'recent_searches',
                    'following_ids', 'liked_post_ids'):
            self.assertIn(key, body)

    @patch('posts.api_home.serialize_post')
    @patch('search.views.UnifiedSearchService')
    def test_api_results_endpoint_returns_contract(self, MockService, mock_serialize):
        from search.api import search_results
        MockService.return_value.search.return_value = self.service_data
        MockService.return_value.get_document_did_you_mean.return_value = None
        request = self._request('/api/v1/search/', {'q': 'pwani'})
        response = search_results(request)
        self.assertEqual(response.status_code, 200)
        body = json.loads(response.content)
        self.assertEqual(body['version'], 1)
        self.assertEqual(body['results']['people'][0]['title'], 'Test User')
        self.assertNotIn('obj', body['results']['people'][0])

    @patch('posts.api_home.serialize_post')
    @patch('search.api.UnifiedSearchService')
    def test_api_suggest_groups_results_and_min_length(self, MockService, mock_serialize):
        from search.api import search_suggest
        MockService.return_value.search.return_value = self.service_data
        request = self._request('/api/v1/search/suggest/', {'q': 'p'})
        response = search_suggest(request)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.content)['counts']['all'], 0)
        MockService.return_value.search.assert_not_called()

        request = self._request('/api/v1/search/suggest/', {'q': 'pwani'})
        with patch('search.api.cache') as mock_cache:
            mock_cache.get.return_value = None
            response = search_suggest(request)
        self.assertEqual(response.status_code, 200)
        body = json.loads(response.content)
        self.assertEqual(body['counts']['all'], 1)
        self.assertEqual(body['results']['people'][0]['username'], 'testuser')

    def test_api_clear_recent(self):
        from search.api import clear_recent
        request = self.factory.post('/api/v1/search/clear-recent/')
        request.user = AnonymousUser()
        request.session = {'global_recent_searches': ['abc']}
        response = clear_recent(request)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.content)['recent_searches'], [])
        self.assertEqual(request.session['global_recent_searches'], [])
