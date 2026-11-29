"""VCHAT-05B isolated test settings — dedicated test DB to avoid colliding
with concurrent test runs sharing test_pwaninet_db_agent."""
from pwaninet.settings.test_parallel import *  # noqa: F401,F403

DATABASES = {
    'default': {
        **DATABASES['default'],
        'TEST': {'NAME': 'test_pwaninet_db_vchat05b'},
    },
}
