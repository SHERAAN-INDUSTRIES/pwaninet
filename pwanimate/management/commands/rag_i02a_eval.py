"""
RAG-I02-A retrieval evaluation command.

Runs the retrieval-variant matrix against the seeded RAG-R04-compatible
synthetic corpus and computes the same metric family as the frozen
RAG-R04 baseline (doc recall/precision @k, pass recall, MRR, nDCG@10)
plus latency percentiles and per-category breakdowns.

Usage (repo root):
  DB_HOST=127.0.0.1 DB_NAME=pwaninet_ragi02a DB_USER=postgres DB_PASSWORD=postgres \
  PWANIMATE_SELFHOSTED_EMBEDDINGS_URL=http://127.0.0.1:18100/v1/embeddings \
  venv/bin/python manage.py rag_i02a_eval \
      --queries-dir docs/implementation/rag-i02-a/experiments \
      --split all --out docs/implementation/rag-i02-a/results/eval_results.json
"""

import importlib.util
import json
import math
import os
import statistics
import sys
import time
from collections import defaultdict

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.core.management.base import BaseCommand

from documents.models import Document

User = get_user_model()

VARIANTS = {
    'legacy':        {'engine': 'legacy', 'mode': 'hybrid'},
    'lexical':       {'engine': 'hybrid', 'mode': 'lexical', 'doc_first': False},
    'semantic':      {'engine': 'hybrid', 'mode': 'semantic', 'doc_first': False},
    'hybrid':        {'engine': 'hybrid', 'mode': 'hybrid'},
    'hybrid_corpus': {'engine': 'hybrid', 'mode': 'hybrid', 'doc_first': False},
    'hybrid_expand': {'engine': 'hybrid', 'mode': 'hybrid', 'expand': True},
}

PRINCIPALS = {
    'anon': AnonymousUser(),
    'student_a': 'rag_i02a_student_a',
    'student_b': 'rag_i02a_student_b',
    'student_c': 'rag_i02a_student_c',
    'owner': 'rag_i02a_owner',
    # RAG-R04 query-file aliases → this environment's seeded users
    'rag_r04_student_a': 'rag_i02a_student_a',
    'rag_r04_student_b': 'rag_i02a_student_b',
    'rag_r04_student_c': 'rag_i02a_student_c',
    'rag_r04_owner': 'rag_i02a_owner',
}


def _load_queries(queries_dir):
    path = os.path.join(queries_dir, 'queries.py')
    spec = importlib.util.spec_from_file_location('rag_r04_queries', path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.Q


def _ndcg_at_k(rels, k):
    dcg = sum(rel / math.log2(i + 2) for i, rel in enumerate(rels[:k]))
    ideal = sorted(rels, reverse=True)
    idcg = sum(rel / math.log2(i + 2) for i, rel in enumerate(ideal[:k]))
    return dcg / idcg if idcg else 0.0


def _percentile(values, p):
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, max(0, int(math.ceil(p / 100 * len(s))) - 1))
    return round(s[idx], 2)


class Command(BaseCommand):
    help = 'Evaluate RAG-I02-A retrieval variants vs RAG-R04 metric format'

    def add_arguments(self, parser):
        parser.add_argument('--queries-dir', required=True)
        parser.add_argument('--split', default='all',
                            choices=['dev', 'heldout', 'all'])
        parser.add_argument('--variants', default='legacy,lexical,semantic,hybrid')
        parser.add_argument('--limit', type=int, default=10)
        parser.add_argument('--out', default='')
        parser.add_argument('--queries', type=int, default=0,
                            help='cap queries per split (0 = all)')

    def handle(self, *args, **opts):
        queries = _load_queries(opts['queries_dir'])
        if opts['split'] != 'all':
            queries = [q for q in queries if q['split'] == opts['split']]
        if opts['queries']:
            queries = queries[:opts['queries']]

        # slug -> pk map for relevance checks
        slug_to_pk = dict(Document.objects.filter(
            slug__startswith='rag-r04-').values_list('slug', 'pk'))
        users = {name: User.objects.get(username=u)
                 for name, u in PRINCIPALS.items() if isinstance(u, str)}

        variants = [v.strip() for v in opts['variants'].split(',') if v.strip()]
        results = {'variants': {}, 'queries_file': opts['queries_dir'],
                   'n_queries': len(queries), 'split': opts['split'],
                   'limit': opts['limit']}

        from pwanimate.retrieval.hybrid.service import HybridRetrievalService
        from pwanimate.retrieval.types import RetrievalRequest, RetrievalMode
        from pwanimate.retrieval.services.unified_retrieval import (
            UnifiedRetrievalService)

        hybrid_svc = HybridRetrievalService()
        legacy_svc = UnifiedRetrievalService()

        for vname in variants:
            spec = VARIANTS[vname]
            lat = []
            per_query = []
            for q in queries:
                user = users.get(q['who'], AnonymousUser())
                expected_pks = {slug_to_pk.get(d) for d in q['docs']}
                expected_pks.discard(None)
                secs = [s.lower() for s in (q.get('secs') or [])]

                t0 = time.perf_counter()
                try:
                    if spec['engine'] == 'legacy':
                        old = getattr(settings, 'PWANIMATE_HYBRID_RETRIEVAL_ENABLED', True)
                        settings.PWANIMATE_HYBRID_RETRIEVAL_ENABLED = False
                        try:
                            req = RetrievalRequest(
                                query=q['q'], user=user,
                                mode=RetrievalMode.HYBRID,
                                limit=opts['limit'])
                            resp = legacy_svc.retrieve(req)
                            hits = resp.results
                        finally:
                            settings.PWANIMATE_HYBRID_RETRIEVAL_ENABLED = old
                    else:
                        hres = hybrid_svc.retrieve(
                            q['q'], user, mode=spec['mode'],
                            limit=opts['limit'],
                            doc_first=spec.get('doc_first', True),
                            expand=spec.get('expand', False))
                        hits = hres.results
                except Exception as exc:  # noqa: BLE001
                    self.stderr.write(f'{vname} query failed: {exc}')
                    hits = []
                elapsed = (time.perf_counter() - t0) * 1000.0
                lat.append(elapsed)

                # relevance: doc-level + passage-level (section substring)
                doc_rel = []
                pass_rel = []
                for h in hits:
                    meta = getattr(h, 'metadata', {}) or {}
                    dpk = meta.get('document_id')
                    doc_rel.append(1 if dpk in expected_pks else 0)
                    heading = (meta.get('section_heading') or '').lower()
                    content = (getattr(h, 'snippet', '') or '').lower()
                    hay = heading + ' ' + content[:400]
                    pass_rel.append(
                        1 if any(s and s in hay for s in secs) else 0)

                per_query.append({
                    'q': q['q'], 'tag': q.get('tag', ''), 'who': q['who'],
                    'split': q['split'], 'n_results': len(hits),
                    'doc_rel': doc_rel, 'pass_rel': pass_rel,
                    'expected_docs': sorted(expected_pks),
                    'latency_ms': round(elapsed, 2),
                })

            results['variants'][vname] = self._metrics(per_query, lat)
            self.stdout.write(
                f"{vname}: mrr={results['variants'][vname]['mrr']:.4f} "
                f"docR@10={results['variants'][vname]['doc_recall@10']:.4f} "
                f"p50={results['variants'][vname]['latency_p50_ms']}ms")

        # per-category breakdown for the primary hybrid variant
        if 'hybrid' in results['variants']:
            results['by_tag'] = self._by_tag(per_query_all := None,
                                             queries, slug_to_pk,
                                             hybrid_svc, opts, users)

        out = json.dumps(results, indent=2, default=str)
        if opts['out']:
            os.makedirs(os.path.dirname(opts['out']) or '.', exist_ok=True)
            with open(opts['out'], 'w') as f:
                f.write(out)
            self.stdout.write(f'wrote {opts['out']}')
        else:
            self.stdout.write(out)

    def _metrics(self, per_query, latencies):
        n = len(per_query)
        m = {'n': n}
        for k in (1, 3, 5, 10):
            m[f'doc_recall@{k}'] = round(
                sum(1 for pq in per_query
                    if any(pq['doc_rel'][:k])) / n, 4) if n else 0.0
            m[f'doc_prec@{k}'] = round(
                sum(sum(pq['doc_rel'][:k]) for pq in per_query)
                / max(1, sum(min(k, pq['n_results']) for pq in per_query)), 4) \
                if n else 0.0
            m[f'pass_recall@{k}'] = round(
                sum(1 for pq in per_query
                    if any(pq['pass_rel'][:k])) / n, 4) if n else 0.0
        # MRR over doc relevance
        rr = []
        ndcg = []
        for pq in per_query:
            rel = pq['doc_rel']
            for i, r in enumerate(rel):
                if r:
                    rr.append(1.0 / (i + 1))
                    break
            else:
                rr.append(0.0)
            ndcg.append(_ndcg_at_k(rel + pq['pass_rel'], 10))
        m['mrr'] = round(sum(rr) / n, 4) if n else 0.0
        m['ndcg@10'] = round(sum(ndcg) / n, 4) if n else 0.0
        m['latency_p50_ms'] = _percentile(latencies, 50)
        m['latency_p95_ms'] = _percentile(latencies, 95)
        m['latency_p99_ms'] = _percentile(latencies, 99)
        m['latency_mean_ms'] = round(statistics.mean(latencies), 2) if latencies else 0.0
        return m

    def _by_tag(self, _unused, queries, slug_to_pk, hybrid_svc, opts, users):
        """Per-tag breakdown for the hybrid variant (doc_recall@10, mrr)."""
        by_tag = defaultdict(list)
        for q in queries:
            user = users.get(q['who'], AnonymousUser())
            expected_pks = {slug_to_pk.get(d) for d in q['docs']}
            expected_pks.discard(None)
            try:
                hres = hybrid_svc.retrieve(
                    q['q'], user, mode='hybrid', limit=opts['limit'])
                hits = hres.results
            except Exception:
                hits = []
            doc_rel = [1 if (getattr(h, 'metadata', {}) or {}).get('document_id')
                       in expected_pks else 0 for h in hits]
            by_tag[q.get('tag') or 'untagged'].append({'doc_rel': doc_rel})
        out = {}
        for tag, rows in by_tag.items():
            n = len(rows)
            out[tag] = {
                'n': n,
                'doc_recall@10': round(
                    sum(1 for r in rows if any(r['doc_rel'][:10])) / n, 4),
                'mrr': round(sum(
                    next((1.0 / (i + 1) for i, x in enumerate(r['doc_rel']) if x), 0.0)
                    for r in rows) / n, 4),
            }
        return out
