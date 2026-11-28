"""WP2.4 isolation guards — reuses the shared WP2.x guard with WP2.4 names."""
from tests.wp2_1.isolation import guards as _guards


def guards(port):
    return _guards(port, db_name='wp2_4', db_user='wp2_4', label='WP2.4')
