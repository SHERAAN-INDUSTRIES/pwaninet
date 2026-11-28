"""WP2.1 production/local origin policy tests.

Loads real settings modules in subprocesses (no DB access) and asserts the
effective CORS/CSRF/WebSocket origin policy fails closed in production while
keeping deliberate local-development origins.
"""
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PYTHON = ROOT / 'venv' / 'bin' / 'python'
if not PYTHON.exists():
    PYTHON = Path(sys.executable)

LOOPBACK = {'localhost', '127.0.0.1', '0.0.0.0', '::1'}


def probe(settings_module, extra_env=None):
    env = {k: v for k, v in os.environ.items() if k in {'PATH', 'LANG', 'LC_ALL', 'TZ', 'HOME'}}
    env['DJANGO_SETTINGS_MODULE'] = settings_module
    env.update(extra_env or {})
    result = subprocess.run(
        [str(PYTHON), '-m', 'tests.wp2_1.origin_probe'],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
    if result.returncode != 0:
        raise AssertionError(f'{settings_module} probe failed:\n{result.stderr[-3000:]}')
    return json.loads(result.stdout.strip().splitlines()[-1])


def host_of(origin):
    """Extract a comparable host (without port) from an origin string."""
    from urllib.parse import urlparse
    host = urlparse(origin).hostname or ''
    return host.lower()


def is_web_origin(origin):
    """True for http(s) origins; capacitor:// and other schemes are native."""
    return origin.startswith(('http://', 'https://'))


class ProductionOriginPolicyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.settings = probe('pwaninet.settings.production', {
            'SECRET_KEY': 'probe-only', 'DB_PASSWORD': 'probe',
        })

    def test_no_tunnel_origins_in_production(self):
        for origin in self.settings['CSRF_TRUSTED_ORIGINS'] + self.settings['CORS_ALLOWED_ORIGINS']:
            self.assertNotIn('trycloudflare', origin)

    def test_no_loopback_origins_in_production(self):
        for origin in (self.settings['CSRF_TRUSTED_ORIGINS']
                       + self.settings['CORS_ALLOWED_ORIGINS']
                       + self.settings['WS_ALLOWED_ORIGINS']):
            # capacitor://localhost is the native WebView origin, not loopback.
            if is_web_origin(origin):
                self.assertNotIn(host_of(origin), LOOPBACK,
                                 f'loopback origin leaked into production: {origin}')

    def test_no_private_ip_cors_regexes_in_production(self):
        self.assertEqual(self.settings['CORS_ALLOWED_ORIGIN_REGEXES'], [])

    def test_production_keeps_first_party_and_native_origins(self):
        csrf = set(self.settings['CSRF_TRUSTED_ORIGINS'])
        self.assertIn('https://pwaninet.app', csrf)
        self.assertTrue(any(o.startswith('https://') and 'pwaninet.app' in o and '*' in o or '.pwaninet.app' in o
                            for o in csrf), 'wildcard pwaninet.app origin missing')
        self.assertIn('capacitor://localhost', csrf)
        cors = set(self.settings['CORS_ALLOWED_ORIGINS'])
        self.assertIn('https://pwaninet.app', cors)
        self.assertIn('capacitor://localhost', cors)

    def test_ws_origins_explicit_and_fail_closed(self):
        ws = self.settings['WS_ALLOWED_ORIGINS']
        self.assertTrue(ws, 'WS_ALLOWED_ORIGINS must be explicit in production')
        self.assertTrue(any('pwaninet.app' in o for o in ws))
        self.assertIn('capacitor://localhost', ws)
        for origin in ws:
            self.assertNotIn('trycloudflare', origin)
            if is_web_origin(origin):
                self.assertNotIn(host_of(origin), LOOPBACK)

    def test_cookie_flags_secure(self):
        self.assertTrue(self.settings['SESSION_COOKIE_SECURE'])
        self.assertTrue(self.settings['CSRF_COOKIE_SECURE'])
        self.assertEqual(self.settings['SESSION_COOKIE_SAMESITE'], 'Lax')
        self.assertEqual(self.settings['CSRF_COOKIE_SAMESITE'], 'Lax')

    def test_no_wildcard_credentialed_cors(self):
        self.assertFalse(self.settings['CORS_ALLOW_ALL_ORIGINS'])
        self.assertTrue(self.settings['CORS_ALLOW_CREDENTIALS'])
        for origin in self.settings['CORS_ALLOWED_ORIGINS']:
            self.assertNotEqual(origin, '*')


class LocalOriginPolicyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.settings = probe('pwaninet.settings.local', {'SECRET_KEY': 'probe-only'})

    def test_local_keeps_development_origins(self):
        csrf = ' '.join(self.settings['CSRF_TRUSTED_ORIGINS'])
        self.assertIn('trycloudflare', csrf)
        self.assertIn('localhost', csrf)
        self.assertTrue(self.settings['CORS_ALLOW_ALL_ORIGINS'])
        # Local WS policy must still be an explicit allowlist (never '*').
        for origin in self.settings['WS_ALLOWED_ORIGINS']:
            self.assertNotEqual(origin, '*')
        self.assertTrue(any('trycloudflare' in o for o in self.settings['WS_ALLOWED_ORIGINS']))


if __name__ == '__main__':
    unittest.main()
