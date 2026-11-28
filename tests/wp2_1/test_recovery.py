"""WP2.1 authentication-recovery hardening tests.

Covers the atomic rate limiter on the recovery identify endpoint. Account
enumeration responses are a documented product decision (see
SECURITY_FINDINGS_REVALIDATION.md) and are intentionally not asserted here.
Run only via the disposable WP2.1 runner:
    .venv/bin/python -m tests.wp2_1.run tests.wp2_1.test_recovery
"""
import threading

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, TestCase

User = get_user_model()

RECOVERY_URL = '/users/password_reset/'


class RecoveryRateLimitTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = Client()

    def test_eleventh_attempt_is_rejected(self):
        statuses = []
        for _ in range(11):
            response = self.client.post(RECOVERY_URL, {'username': 'nobody-here'})
            statuses.append(response.status_code)
        self.assertEqual(statuses[-1], 429)
        self.assertTrue(all(s in (200, 302, 429) for s in statuses))

    def test_rate_limit_is_per_ip_window(self):
        cache.clear()
        for _ in range(10):
            self.client.post(RECOVERY_URL, {'username': 'nobody-here'})
        # A different client IP gets a fresh budget.
        other = Client(HTTP_X_FORWARDED_FOR='203.0.113.9')
        response = other.post(RECOVERY_URL, {'username': 'nobody-here'})
        self.assertNotEqual(response.status_code, 429)

    def test_concurrent_attempts_do_not_lose_counts(self):
        """Atomic increment: parallel hits must all be counted."""
        cache.clear()
        barrier = threading.Barrier(8)
        results = []

        def hit():
            barrier.wait()
            client = Client(HTTP_X_FORWARDED_FOR='198.51.100.23')
            response = client.post(RECOVERY_URL, {'username': 'nobody-here'})
            results.append(response.status_code)

        threads = [threading.Thread(target=hit) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        counted = cache.get('vasto:ratelimit:pwidentify:198.51.100.23', 0)
        self.assertEqual(counted, 8, f'lost rate-limit increments: counter={counted}')
