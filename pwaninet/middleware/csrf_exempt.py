"""
CSRF Exempt Middleware
Exempt API endpoints from CSRF verification in local development.
This is a development-only convenience - production should use proper CSRF handling.
"""
from django.utils.deprecation import MiddlewareMixin


class CSRFExemptMiddleware(MiddlewareMixin):
    """
    Exempt API endpoints from CSRF verification in local development.
    This is a development-only convenience - production should use proper CSRF handling.
    """
    def process_request(self, request):
        # The versioned session auth contract requires CSRF in every environment.
        if request.path_info.startswith('/api/v1/auth/'):
            return
        if request.path.startswith('/api/'):
            setattr(request, '_dont_enforce_csrf_checks', True)
