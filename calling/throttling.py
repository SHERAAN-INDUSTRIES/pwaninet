"""Call-scoped throttles. Only call initiation is limited; hang-up, decline
and other recovery actions must always get through."""
from rest_framework.throttling import UserRateThrottle


class CallStartThrottle(UserRateThrottle):
    scope = 'call_start'
