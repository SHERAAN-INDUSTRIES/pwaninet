"""WP-F2.8 lifecycle reconciliation audit.

Read-only by default: compares Django document/version lifecycle and
eligibility against the Spark ``vvl.*`` schema (ingestion ledger, index
versions, suppression watermarks) and reports drift. ``--repair``
re-publishes current Django truth through the outbox/event plane —
never writes Spark tables directly.

Spark DSN resolution order: ``--spark-dsn`` → ``VVL_SPARK_DSN`` →
``SPARK_DATABASE_URL`` env. The audit requires a reachable Spark DB;
without one it exits non-zero rather than reporting false-clean.
"""

import json
import os

from django.core.management.base import BaseCommand, CommandError

from vvl.reconcile_lifecycle import (SparkUnavailable, audit_lifecycle,
                                     repair_findings)


class Command(BaseCommand):
    help = ('Audit Django↔Spark VVL lifecycle consistency (WP-F2.8). '
            'Read-only unless --repair is passed.')

    def add_arguments(self, parser):
        parser.add_argument('--spark-dsn', default='',
                            help='libpq DSN for the Spark database '
                                 '(vvl.* schema).')
        parser.add_argument('--repair', action='store_true',
                            help='Re-emit Django truth via the outbox for '
                                 'repairable drift (idempotent, '
                                 'event-plane only — never direct Spark '
                                 'writes).')
        parser.add_argument('--limit', type=int, default=200,
                            help='Max docvers repaired per run.')
        parser.add_argument('--json', action='store_true',
                            help='Machine-readable output.')

    def handle(self, *args, **options):
        dsn = (options['spark_dsn']
               or os.environ.get('VVL_SPARK_DSN', '')
               or os.environ.get('SPARK_DATABASE_URL', ''))
        try:
            report = audit_lifecycle(spark_dsn=dsn)
        except SparkUnavailable as exc:
            raise CommandError(f'Spark audit unavailable: {exc}')

        if options['repair'] and report['findings']:
            report['repair'] = repair_findings(
                report['findings'], limit=options['limit'])

        if options['json']:
            self.stdout.write(json.dumps(report, indent=2, default=str))
        else:
            self.stdout.write(
                f"audit {report['generated_at']}: "
                f"{report['django_versions']} django versions, "
                f"{report['spark_active_indexes']} active indexes, "
                f"{len(report['findings'])} findings "
                f"{report['summary'] or '{}'}")
            for f in report['findings']:
                self.stdout.write(
                    f"  [{f['kind']}] {f['document_version_id']} "
                    f"{json.dumps(f['detail'], default=str)[:200]}")
            if 'repair' in report:
                self.stdout.write(f"repair: {report['repair']}")
        if report['findings']:
            raise SystemExit(1)
