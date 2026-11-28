"""JSON CSRF-failure responses for API paths; HTML default elsewhere.

Django's CsrfViewMiddleware delegates rejected requests to CSRF_FAILURE_VIEW.
The default view renders a technical 403 HTML page, which is wrong for the
/api/ surface consumed by the React client (and would look like an HTML
protocol failure rather than a structured CSRF rejection). This view returns
a stable JSON error for /api/ paths and delegates to Django's default for
everything else, so legacy pages are unaffected.
"""
from django.http import JsonResponse
from django.views.csrf import csrf_failure as default_csrf_failure
from django.views.defaults import page_not_found, permission_denied


def csrf_failure(request, reason=''):
    if request.path.startswith('/api/'):
        response = JsonResponse({
            'error': {
                'code': 'csrf_failed',
                'message': 'CSRF token missing or invalid.',
            }
        }, status=403)
        response['Cache-Control'] = 'private, no-store'
        return response
    return default_csrf_failure(request, reason=reason)


def _api_error(request, code, message, status):
    response = JsonResponse({
        'error': {'code': code, 'message': message}
    }, status=status)
    response['Cache-Control'] = 'private, no-store'
    return response


def not_found(request, exception=None):
    """handler404 — JSON for /api/ paths, Django default HTML elsewhere.

    Without this, an unmatched /api/* route returns Django's technical 404
    HTML page, which JSON API clients cannot parse.
    """
    if request.path.startswith('/api/'):
        return _api_error(request, 'not_found', 'Resource not found.', 404)
    return page_not_found(request, exception)


def permission_denied_error(request, exception=None):
    """handler403 — JSON for /api/ paths, Django default HTML elsewhere."""
    if request.path.startswith('/api/'):
        return _api_error(
            request, 'permission_denied', 'You do not have permission.', 403)
    return permission_denied(request, exception)
