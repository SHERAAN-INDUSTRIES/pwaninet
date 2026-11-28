"""JSON API surface for the React search experience.

These endpoints expose the same UnifiedSearchService data and visibility rules
as the Django HTML search pages, in a structured contract for the React client.
"""
import logging

from django.core.cache import cache
from django.http import JsonResponse
from django.views.decorators.http import require_GET, require_POST

from .services.unified_search_service import UnifiedSearchService
from .views import _json_results, _search_json_payload, _search_user, _viewer_engagement

logger = logging.getLogger(__name__)

_EMPTY_RESULTS = {'people': [], 'documents': [], 'posts': [], 'groups': []}


@require_GET
def search_results(request):
    """GET /api/v1/search/?q=&tab=&page= — structured unified search results."""
    return JsonResponse(_search_json_payload(request, page_size=15))


@require_GET
def search_suggest(request):
    """GET /api/v1/search/suggest/?q= — grouped live-search suggestions."""
    query = request.GET.get('q', '').strip()
    if len(query) < 2:
        return JsonResponse({
            'version': 1,
            'query': query,
            'counts': {'all': 0},
            'results': dict(_EMPTY_RESULTS),
        })
    user = _search_user(request)
    cache_key = f"search_suggest_json:{query.lower()}:{user.id if user else 'anon'}"
    cached = cache.get(cache_key)
    if cached is not None:
        return JsonResponse(cached)
    try:
        service = UnifiedSearchService()
        data = service.search(query=query, active_tab='all', user=user, page=1, page_size=3)
        following_ids, _ = _viewer_engagement(user, data)
        payload = {
            'version': 1,
            'query': query,
            'counts': {'all': data['counts']['all']},
            'results': _json_results(data['results'], user, following_ids),
        }
    except Exception:
        logger.exception('search suggest api failed for query %r', query)
        payload = {
            'version': 1,
            'query': query,
            'counts': {'all': 0},
            'results': dict(_EMPTY_RESULTS),
        }
    cache.set(cache_key, payload, 60)
    return JsonResponse(payload)


@require_POST
def clear_recent(request):
    """POST /api/v1/search/clear-recent/ — clear session recent searches."""
    if hasattr(request, 'session'):
        request.session['global_recent_searches'] = []
    return JsonResponse({'cleared': True, 'recent_searches': []})
