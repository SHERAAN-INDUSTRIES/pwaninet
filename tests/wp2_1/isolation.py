"""Process-scoped guards for disposable WP2.x suites; installed before Django setup by run.py."""
import socket
from contextlib import ExitStack, contextmanager
from unittest.mock import patch

import psycopg2
from psycopg2.extensions import make_dsn, parse_dsn

_DB_NAME = 'wp2_1'
_DB_USER = 'wp2_1'


@contextmanager
def guards(port, db_name=_DB_NAME, db_user=_DB_USER, label='WP2.1'):
    original_connect = socket.socket.connect
    original_pg = psycopg2.connect

    def pg_connect(dsn=None, **kwargs):
        extras = {k: kwargs[k] for k in ('connection_factory', 'cursor_factory', 'async_', 'async') if k in kwargs}
        options = {k: v for k, v in kwargs.items() if k not in extras}
        params = parse_dsn(make_dsn(dsn, **options))
        if (params.get('host') != '127.0.0.1' or params.get('port') != str(port)
                or params.get('user') != db_user
                or params.get('dbname') not in {db_name, 'test_' + db_name, 'postgres'}
                or any(k in params for k in ('service', 'hostaddr', 'passfile'))):
            raise RuntimeError(f'{label} blocked non-disposable libpq connection')
        return original_pg(**params, **extras)

    def connect(sock, address):
        if not (isinstance(address, tuple) and address[:2] == ('127.0.0.1', port)):
            raise RuntimeError(f'{label} blocked external socket')
        return original_connect(sock, address)

    with ExitStack() as stack:
        stack.enter_context(patch('psycopg2.connect', pg_connect))
        stack.enter_context(patch('socket.socket.connect', connect))
        stack.enter_context(patch('socket.socket.connect_ex', side_effect=RuntimeError(f'{label} blocked connect_ex')))
        stack.enter_context(patch('socket.socket.sendto', side_effect=RuntimeError(f'{label} blocked datagram')))
        stack.enter_context(patch('requests.sessions.Session.request', side_effect=RuntimeError(f'{label} blocked HTTP')))
        stack.enter_context(patch('celery.app.task.Task.apply_async', side_effect=RuntimeError(f'{label} blocked task dispatch')))
        stack.enter_context(patch('celery.app.base.Celery.send_task', side_effect=RuntimeError(f'{label} blocked send_task')))
        stack.enter_context(patch('dotenv.load_dotenv', return_value=False))
        yield
