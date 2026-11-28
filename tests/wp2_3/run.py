"""Run with .venv/bin/python -m tests.wp2_3.run. Never accepts a database URL."""
import json
import os
from pathlib import Path
import secrets
import subprocess
import tempfile
import time
import uuid


def main(test_labels=None):
    name = 'wp2-3-' + uuid.uuid4().hex
    password = secrets.token_hex(24)
    with tempfile.TemporaryDirectory(prefix='wp2-3-') as scratch:
        manifest = {'container': name, 'host': '127.0.0.1', 'database': 'wp2_3',
                    'user': 'wp2_3', 'password': password, 'scratch': scratch}
        created = False
        try:
            # No existing container, production compose, shared volume or network is reused.
            subprocess.run(['docker', 'run', '-d', '--name', name, '--label', 'wp2.3=true',
                '--network', 'bridge', '-p', '127.0.0.1::5432', '--tmpfs', '/var/lib/postgresql/data',
                '-e', 'POSTGRES_PASSWORD=' + password, 'pgvector/pgvector:pg15'], check=True,
                stdout=subprocess.DEVNULL)
            created = True
            manifest['port'] = int(subprocess.check_output(['docker','port',name,'5432/tcp'],text=True).strip().rsplit(':',1)[1])
            for _ in range(40):
                if subprocess.run(['docker','exec',name,'pg_isready','-U','postgres'],
                        stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode == 0: break
                time.sleep(.25)
            else: raise RuntimeError('Disposable database did not become ready')
            # Idempotent: the disposable container is ours alone, so retries
            # after a partial startup-phase failure can safely reset state.
            sql = ("DROP DATABASE IF EXISTS wp2_3;\nDROP ROLE IF EXISTS wp2_3;\n"
                   "CREATE ROLE wp2_3 LOGIN NOSUPERUSER CREATEDB PASSWORD '" + password + "';\n"
                   "CREATE DATABASE wp2_3 OWNER wp2_3;\n")
            for _ in range(40):
                if subprocess.run(['docker','exec','-i',name,'psql','-U','postgres','-v','ON_ERROR_STOP=1'],
                        input=sql,text=True,stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL).returncode == 0:
                    break
                time.sleep(.5)
            else:
                raise RuntimeError('Disposable database role/database setup failed')
            for _ in range(40):
                if subprocess.run(['docker','exec',name,'psql','-U','postgres','-d','template1','-v','ON_ERROR_STOP=1',
                                '-c','CREATE EXTENSION IF NOT EXISTS vector'],
                                stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode == 0:
                    break
                time.sleep(.5)
            else:
                raise RuntimeError('Disposable database vector extension setup failed')
            file = Path(scratch)/'manifest.json'; file.write_text(json.dumps(manifest));file.chmod(0o600)
            # Strip inherited credentials/settings before loading any app module.
            preserved = {k:v for k,v in os.environ.items() if k in {'PATH','LANG','LC_ALL','TZ','VASTO_HOME_BROWSER'}}
            os.environ.clear(); os.environ.update(preserved)
            os.environ.update(WP2_3_MANIFEST=str(file), DJANGO_SETTINGS_MODULE='tests.wp2_3.settings')
            from .isolation import guards
            with guards(manifest['port']):
                from tests.sals_wp0.probe import verify
                verify(manifest)
                import django
                django.setup()
                from django.db.migrations.loader import MigrationLoader
                from django.test.utils import get_runner
                from django.conf import settings
                loader = MigrationLoader(None)
                print('Migration conflicts:', loader.detect_conflicts())
                if loader.detect_conflicts(): raise RuntimeError('Conflicting migration leaves')
                # Async consumer tests leave connections open on sync-executor
                # threads; terminate stray backends before Django drops the DB.
                import psycopg2
                from django.db.backends.postgresql import creation as pg_creation
                original_destroy = pg_creation.DatabaseCreation._destroy_test_db
                def _destroy_with_terminate(self_, test_database_name, verbosity):
                    try:
                        return original_destroy(self_, test_database_name, verbosity)
                    except Exception:
                        term = psycopg2.connect(host='127.0.0.1', port=manifest['port'],
                            user='wp2_3', password=manifest['password'], dbname='postgres')
                        term.autocommit = True
                        with term.cursor() as cur:
                            cur.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                                        "WHERE datname=%s AND pid <> pg_backend_pid()",
                                        ['test_' + manifest['database']])
                        term.close()
                        return original_destroy(self_, test_database_name, verbosity)
                pg_creation.DatabaseCreation._destroy_test_db = _destroy_with_terminate
                # Django creates and migrates test_wp2_3, runs tests, and removes it.
                failures = get_runner(settings)(
                    verbosity=1, interactive=False).run_tests(test_labels or [
                    'tests.wp2_3'])
                if failures: raise RuntimeError('Isolated tests failed')
        finally:
            if created:
                subprocess.run(['docker','rm','-f',name],check=True,stdout=subprocess.DEVNULL)


if __name__ == '__main__':
    try:
        import argparse
        parser = argparse.ArgumentParser(description='Run WP2.3 security tests against disposable PostgreSQL/pgvector only.')
        parser.add_argument('test_labels', nargs='*', help='Optional Django test labels; defaults to the WP2.3 suite')
        args = parser.parse_args()
        main(args.test_labels)
    except subprocess.CalledProcessError as exc:
        raise SystemExit(f'WP2.3 subprocess failed (exit {exc.returncode}); no credentials printed') from None
