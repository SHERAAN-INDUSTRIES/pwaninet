"""WP2.3 isolation guards — reuses the shared WP2.x guard with WP2.3 names."""
from tests.wp2_1.isolation import guards as _guards


def guards(port):
    return _guards(port, db_name='wp2_3', db_user='wp2_3', label='WP2.3')
