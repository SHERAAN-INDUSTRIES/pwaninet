"""WP2.2 isolation guards — reuses the shared WP2.x guard with WP2.2 names."""
from tests.wp2_1.isolation import guards as _guards


def guards(port):
    return _guards(port, db_name='wp2_2', db_user='wp2_2', label='WP2.2')
