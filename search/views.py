"""
Views for Unified Search in vasto.
Handles live typing suggestions dropdown and multi-tab dedicated search page.
"""

import logging
from django.shortcuts import render
from django.http import JsonResponse, HttpResponse
from django.core.cache import cache
from .services.unified_search_service import UnifiedSearchService

logger = logging.getLogger(__name__)

SEARCH_TABS = ('all', 'people', 'documents', 'posts', 'groups')


def _search_user(request):
    user = getattr(request, 'user', None)
    return user if user is not None and user.is_authenticated else None


def _search_tab(request):
    tab = request.GET.get('tab', 'all').strip().lower()
    return tab if tab in SEARCH_TABS else 'all'


def _search_page(request):
    try:
        return max(1, int(request.GET.get('page', 1)))
    except (ValueError, TypeError):
        return 1


def _viewer_engagement(user, data):
    """Following/liked id sets shared by the HTML and JSON search surfaces."""
    following_ids = set()
    liked_post_ids = set()
    if not user:
        return following_ids, liked_post_ids
    from users.models import Follow
    from posts.models import Like
    following_ids = set(Follow.objects.filter(follower=user).values_list('followed_id', flat=True))
    post_ids = [
        item['obj'].id if isinstance(item, dict) and 'obj' in item and item['obj'] else item.get('id')
        for item in data['results']['posts']
    ]
    post_ids = [pid for pid in post_ids if pid]
    if post_ids:
        for pid, sid in Like.objects.filter(user=user, post_id__in=post_ids).values_list('post_id', 'post__share_id'):
            liked_post_ids.add(pid)
            liked_post_ids.add(sid)
            liked_post_ids.add(str(sid))
    return following_ids, liked_post_ids


def _save_recent_search(request, query):
    if query and hasattr(request, 'session'):
        recent = request.session.get('global_recent_searches', [])
        if query in recent:
            recent.remove(query)
        recent.insert(0, query)
        request.session['global_recent_searches'] = recent[:8]


def _json_results(results, user, following_ids):
    """JSON-safe result payload: ORM objects are dropped, posts reuse the
    React feed serializer so cards receive the same contract as /api/v1/social/feed/."""
    from django.contrib.auth.models import AnonymousUser
    from posts import api_home
    viewer = user if user is not None else AnonymousUser()
    clean = {'people': [], 'documents': [], 'posts': [], 'groups': []}
    for person in results.get('people', []):
        item = {k: v for k, v in person.items() if k != 'obj'}
        item['is_following'] = person.get('id') in following_ids
        clean['people'].append(item)
    for document in results.get('documents', []):
        clean['documents'].append({k: v for k, v in document.items() if k != 'obj'})
    for post_item in results.get('posts', []):
        post = post_item.get('obj') if isinstance(post_item, dict) else None
        if post is None:
            continue
        try:
            clean['posts'].append(api_home.serialize_post(viewer, post))
        except Exception:
            logger.exception('search json: post serialization failed for %s', getattr(post, 'share_id', post_item.get('id')))
    for group in results.get('groups', []):
        clean['groups'].append({k: v for k, v in group.items() if k != 'obj'})
    return clean


def _search_json_payload(request, page_size):
    """Structured search contract consumed by the React search surfaces."""
    query = request.GET.get('q', '').strip()
    tab = _search_tab(request)
    page = _search_page(request)
    user = _search_user(request)
    service = UnifiedSearchService()
    data = service.search(query=query, active_tab=tab, user=user, page=page, page_size=page_size)
    following_ids, liked_post_ids = _viewer_engagement(user, data)
    _save_recent_search(request, query)
    recent_searches = request.session.get('global_recent_searches', []) if hasattr(request, 'session') else []
    did_you_mean = service.get_document_did_you_mean(query) if (query and tab == 'documents') else None
    return {
        'version': 1,
        'query': data['query'],
        'active_tab': data['active_tab'],
        'counts': data['counts'],
        'results': _json_results(data['results'], user, following_ids),
        'pagination': data['pagination'],
        'did_you_mean': did_you_mean,
        'recent_searches': list(recent_searches),
        'following_ids': sorted(following_ids),
        'liked_post_ids': sorted(str(pid) for pid in liked_post_ids),
    }


def search_suggest_view(request):
    """
    Handle live typing suggestions for the navbar search dropdown.
    Returns floating preview results without affecting main feed or page layout.
    """
    query = request.GET.get('q', '').strip()
    if not query or len(query) < 2:
        return HttpResponse("", content_type="text/html")

    try:
        user = request.user if hasattr(request, 'user') and request.user.is_authenticated else None
        cache_key = f"search_suggest:{query.lower()}:{user.id if user else 'anon'}"
        cached_html = cache.get(cache_key)
        if cached_html is not None:
            return HttpResponse(cached_html, content_type="text/html")
        service = UnifiedSearchService()
        data = service.search(
            query=query,
            active_tab='all',
            user=user,
            page=1,
            page_size=3
        )

        following_ids = set()
        liked_post_ids = set()
        if user:
            from users.models import Follow
            from posts.models import Like
            following_ids = set(Follow.objects.filter(follower=user).values_list('followed_id', flat=True))
            post_ids = [
                item['obj'].id if isinstance(item, dict) and 'obj' in item and item['obj'] else item.get('id')
                for item in data['results']['posts']
            ]
            post_ids = [pid for pid in post_ids if pid]
            if post_ids:
                for pid, sid in Like.objects.filter(user=request.user, post_id__in=post_ids).values_list('post_id', 'post__share_id'):
                    liked_post_ids.add(pid)
                    liked_post_ids.add(sid)
                    liked_post_ids.add(str(sid))

        context = {
            'query': query,
            'results': data['results'],
            'counts': data['counts'],
            'following_ids': following_ids,
            'liked_post_ids': liked_post_ids,
        }
        response = render(request, 'search/partials/search_dropdown_results.html', context)
        cache.set(cache_key, response.content, 60)
        return response
    except Exception as e:
        logger.error("Error generating search suggestions for query '%s': %s", query, e, exc_info=True)
        return HttpResponse("", content_type="text/html")


def unified_search_view(request):
    """
    Handle dedicated multi-tab search results page and tab switching.
    Supports HTMX partial swaps (page navigation vs tab content) and full page loads.
    """
    # Guard against accidental targeting of search dropdown
    if request.headers.get('HX-Target') == 'search-dropdown-results':
        return search_suggest_view(request)

    # Return JSON if requested
    if 'application/json' in request.headers.get('Accept', ''):
        return JsonResponse(_search_json_payload(request, page_size=15))

    query = request.GET.get('q', '').strip()
    tab = _search_tab(request)
    page = _search_page(request)

    user = _search_user(request)
    service = UnifiedSearchService()
    data = service.search(
        query=query,
        active_tab=tab,
        user=user,
        page=page,
        page_size=15
    )

    following_ids, liked_post_ids = _viewer_engagement(user, data)
    unread_count = 0
    if user:
        try:
            from notifications.services.notification_service import get_cached_unread_count
            unread_count = get_cached_unread_count(user)
        except Exception:
            pass

    # Save search to session if query exists
    _save_recent_search(request, query)

    recent_searches = request.session.get('global_recent_searches', []) if hasattr(request, 'session') else []

    # Did you mean is scoped strictly to the documents tab
    did_you_mean = service.get_document_did_you_mean(query) if (query and tab == 'documents') else None

    context = {
        'query': data['query'],
        'active_tab': data['active_tab'],
        'counts': data['counts'],
        'results': data['results'],
        'pagination': data['pagination'],
        'following_ids': following_ids,
        'liked_post_ids': liked_post_ids,
        'unread_notifications_count': unread_count,
        'did_you_mean': did_you_mean,
        'recent_searches': recent_searches,
    }

    # HTMX tab content switch only
    if request.headers.get('HX-Target') == 'search-tab-content':
        return render(request, 'search/partials/tab_content.html', context)

    # HTMX full SPA page transition
    if request.headers.get('HX-Target') == 'page-content-target':
        return render(request, 'search/partials/search_navigation_partial.html', context)

    # Standard browser request or fallback HTMX
    if request.headers.get('HX-Request'):
        return render(request, 'search/partials/search_navigation_partial.html', context)

    return render(request, 'search/search_results.html', context)


def clear_recent_searches_view(request):
    """
    Clear global search recent searches from session.
    """
    request.session['global_recent_searches'] = []
    if request.headers.get('HX-Request'):
        return HttpResponse('<div id="search-recent-container"></div>')
    from django.shortcuts import redirect
    return redirect(request.META.get('HTTP_REFERER', '/search/'))

