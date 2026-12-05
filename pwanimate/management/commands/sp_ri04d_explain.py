"""
SP-RI04-D query-plan capture.

Runs representative retrieval calls while recording every SQL statement
(text + params + wall time) via ``connection.execute_wrapper``, then emits
``EXPLAIN (ANALYZE, BUFFERS)`` plans for the statements that dominate
retrieval latency. Output is machine-readable JSON for the evaluation
deliverables.

Run from repo root:

  DB_NAME=pwaninet_spri04d DB_HOST=127.0.0.1 DB_USER=postgres DB_PASSWORD=postgres \
  PWANIMATE_SELFHOSTED_EMBEDDINGS_URL=http://127.0.0.1:18100/v1/embeddings \
  /home/zayne/projects/pwaninet/.venv/bin/python manage.py sp_ri04d_explain \
      --mode hybrid --queries 3 --out plans.json
"""

import json
import os
import time
from collections import defaultdict

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.core.management.base import BaseCommand
from django.db import connection

User = get_user_model()

QUERIES = [
    "What is a vector space and what axioms must it satisfy?",
    "Explain the rank-nullity theorem with an example",
    "How do you compute the determinant of a 3x3 matrix?",
    "State the Cauchy-Schwarz inequality for inner product spaces",
    "What is the difference between a basis and a spanning set?",
]


class SqlTap:
    """Records (sql, params, elapsed_ms) for every statement executed."""

    def __init__(self):
        self.rows = []

    def wrapper(self, execute, sql, params, many, context):
        t0 = time.perf_counter()
        try:
            return execute(sql, params, many, context)
        finally:
            self.rows.append({
                'sql': sql,
                'params': params if not many else '<many>',
                'ms': round((time.perf_counter() - t0) * 1000.0, 3),
            })


def _norm(sql):
    return ' '.join((sql or '').split())[:400]


class Command(BaseCommand):
    help = 'Capture SQL + EXPLAIN plans for retrieval pipeline stages'

    def add_arguments(self, parser):
        parser.add_argument('--mode', default='hybrid',
                            choices=['hybrid', 'lexical', 'semantic', 'legacy'])
        parser.add_argument('--doc-first', action='store_true', default=True)
        parser.add_argument('--queries', type=int, default=3)
        parser.add_argument('--user', default='rag_i02a_student_a')
        parser.add_argument('--limit', type=int, default=10)
        parser.add_argument('--out', default='')
        parser.add_argument('--top', type=int, default=20,
                            help='max distinct statements to EXPLAIN')

    def handle(self, *args, **opts):
        user = (AnonymousUser() if opts['user'] == 'anon'
                else User.objects.get(username=opts['user']))

        tap = SqlTap()
        mode = opts['mode']
        legacy = mode == 'legacy'

        # warm up provider/DNS once
        if mode in ('hybrid', 'semantic', 'lexical'):
            from pwanimate.retrieval.hybrid.service import HybridRetrievalService
            svc = HybridRetrievalService()
        else:
            svc = None

        with connection.execute_wrapper(tap.wrapper):
            for q in QUERIES[:opts['queries']]:
                if mode == 'legacy':
                    from django.conf import settings
                    old = getattr(settings, 'PWANIMATE_HYBRID_RETRIEVAL_ENABLED',
                                  True)
                    settings.PWANIMATE_HYBRID_RETRIEVAL_ENABLED = False
                    try:
                        from pwanimate.retrieval.types import (
                            RetrievalMode, RetrievalRequest)
                        from pwanimate.retrieval.services.unified_retrieval import (
                            UnifiedRetrievalService)
                        UnifiedRetrievalService().retrieve(RetrievalRequest(
                            query=q, user=user, mode=RetrievalMode.HYBRID,
                            limit=opts['limit']))
                    finally:
                        settings.PWANIMATE_HYBRID_RETRIEVAL_ENABLED = old
                else:
                    svc.retrieve(q, user, mode=mode, limit=opts['limit'],
                                 doc_first=opts['doc_first'])

        # Aggregate by normalized SQL; keep one full-length sample per group.
        agg = defaultdict(lambda: {'count': 0, 'total_ms': 0.0,
                                   'max_ms': 0.0, 'sample_params': None,
                                   'full_sql': ''})
        for r in tap.rows:
            key = _norm(r['sql'])
            a = agg[key]
            a['count'] += 1
            a['total_ms'] += r['ms']
            a['max_ms'] = max(a['max_ms'], r['ms'])
            if not a['full_sql']:
                a['full_sql'] = r['sql']
                a['sample_params'] = r['params']

        ranked = sorted(agg.items(), key=lambda kv: -kv[1]['total_ms'])
        out_rows = []
        explained = 0
        with connection.cursor() as cur:
            for _key, a in ranked:
                sql = a['full_sql']
                head = sql.lstrip()[:6].upper()
                if head not in ('SELECT', 'WITH'):
                    continue
                entry = {'sql': _norm(sql), 'count': a['count'],
                         'total_ms': round(a['total_ms'], 2),
                         'max_ms': round(a['max_ms'], 2)}
                if explained < opts['top']:
                    try:
                        params = (a['sample_params']
                                  if a['sample_params'] != '<many>' else None)
                        cur.execute(
                            'EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) ' + sql,
                            params)
                        plan = cur.fetchone()[0]
                        entry['plan'] = plan
                    except Exception as exc:  # noqa: BLE001
                        entry['plan_error'] = str(exc)[:300]
                    explained += 1
                out_rows.append(entry)

        result = {
            'mode': mode, 'user': opts['user'], 'queries': opts['queries'],
            'statements_executed': len(tap.rows),
            'distinct_statements': len(agg),
            'plans': out_rows,
        }
        text = json.dumps(result, indent=2, default=str)
        if opts['out']:
            os.makedirs(os.path.dirname(opts['out']) or '.', exist_ok=True)
            with open(opts['out'], 'w') as f:
                f.write(text)
            self.stdout.write(f'wrote {opts["out"]} '
                              f'({len(out_rows)} statements)')
        else:
            self.stdout.write(text)
