"""
SP-RI04-D stage-level retrieval benchmark.

Measures the SAME retrieval variants as ``rag_i02a_eval`` but decomposes
each call into pipeline stages (authorization/scope, discovery signals,
query embedding, lexical leg, semantic leg, fusion, expansion, coverage,
evidence serialization) with wall-time AND database-time attribution,
plus embedding-call counts. Used to investigate the RAG-I02-A latency
report (lexical p95 ~1.9s despite no embeddings being required).

Run from repo root:

  DB_NAME=pwaninet_spri04d DB_HOST=127.0.0.1 DB_USER=postgres DB_PASSWORD=postgres \
  PWANIMATE_SELFHOSTED_EMBEDDINGS_URL=http://127.0.0.1:18100/v1/embeddings \
  /home/zayne/projects/pwaninet/.venv/bin/python manage.py sp_ri04d_bench \
      --queries-dir docs/implementation/rag-i02-a/experiments \
      --split dev --variants hybrid --out /tmp/stage_dev.json
"""

import importlib.util
import json
import math
import os
import statistics
import time
from collections import defaultdict

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.core.management.base import BaseCommand
from django.db import connection

from documents.models import Document

User = get_user_model()

VARIANTS = {
    'legacy':        {'engine': 'legacy', 'mode': 'hybrid'},
    'lexical':       {'engine': 'hybrid', 'mode': 'lexical', 'doc_first': True},
    'lexical_cf':    {'engine': 'hybrid', 'mode': 'lexical', 'doc_first': False},
    'semantic':      {'engine': 'hybrid', 'mode': 'semantic', 'doc_first': False},
    'semantic_df':   {'engine': 'hybrid', 'mode': 'semantic', 'doc_first': True},
    'hybrid':        {'engine': 'hybrid', 'mode': 'hybrid', 'doc_first': True},
    'hybrid_corpus': {'engine': 'hybrid', 'mode': 'hybrid', 'doc_first': False},
    'hybrid_expand': {'engine': 'hybrid', 'mode': 'hybrid', 'doc_first': True,
                      'expand': True},
}

PRINCIPALS = {
    'anon': AnonymousUser(),
    'student_a': 'rag_i02a_student_a',
    'student_b': 'rag_i02a_student_b',
    'student_c': 'rag_i02a_student_c',
    'owner': 'rag_i02a_owner',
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


def _percentile(values, p):
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, max(0, int(math.ceil(p / 100 * len(s))) - 1))
    return round(s[idx], 2)


class StageProbe:
    """Context manager: times a stage and attributes DB time/query count."""

    def __init__(self, recorder, name):
        self.recorder = recorder
        self.name = name

    def __enter__(self):
        self.recorder._mark(self.name, 'enter')
        return self

    def __exit__(self, *exc):
        self.recorder._mark(self.name, 'exit')
        return False


class Recorder:
    """Monkeypatch-based stage timer. Patches are module-level so call-site
    attribute lookups pick them up."""

    def __init__(self):
        self.stages = defaultdict(list)   # name -> [{ms, db_ms, nq}]
        self.embed_calls = []
        self._patches = []
        self._stack = []

    # -- DB position tracking -------------------------------------------
    def _mark(self, name, ev):
        now = time.perf_counter()
        if ev == 'enter':
            self._stack.append((name, now, self._db_pos()))
        else:
            # pop matching (innermost first)
            for i in range(len(self._stack) - 1, -1, -1):
                if self._stack[i][0] == name:
                    _, t0, db0 = self._stack.pop(i)
                    ms = (now - t0) * 1000.0
                    db_ms, nq = self._db_delta(db0)
                    self.stages[name].append(
                        {'ms': round(ms, 2), 'db_ms': round(db_ms, 2),
                         'nq': nq})
                    return

    def _db_pos(self):
        try:
            return len(connection.queries)
        except Exception:
            return 0

    def _db_delta(self, pos0):
        try:
            qs = connection.queries
            new = qs[pos0:] if len(qs) >= pos0 else []
            return (sum(float(q.get('time', 0.0)) * 1000.0 for q in new),
                    len(new))
        except Exception:
            return 0.0, 0

    # -- patching ---------------------------------------------------------
    def wrap(self, obj, attr, stage):
        orig = getattr(obj, attr)
        rec = self

        def timed(*a, **kw):
            with StageProbe(rec, stage):
                return orig(*a, **kw)

        setattr(obj, attr, timed)
        self._patches.append((obj, attr, orig))

    def wrap_attr(self, obj, attr, stage):
        """Wrap a bound method on an instance (e.g. service._coverage_for)."""
        orig = getattr(obj, attr)
        rec = self

        def timed(*a, **kw):
            with StageProbe(rec, stage):
                return orig(*a, **kw)

        setattr(obj, attr, timed)
        self._patches.append((obj, attr, orig))

    def install(self):
        from pwanimate.retrieval.hybrid import (discovery as disc_mod,
                                                expansion as exp_mod,
                                                fusion as fus_mod,
                                                legs as legs_mod,
                                                scope as scope_mod,
                                                service as svc_mod)
        from pwanimate.retrieval.services import (document_retrieval as doc_mod,
                                                  unified_retrieval as uni_mod)
        from pwanimate.retrieval.adapters import pwaninet_search as search_mod

        H = svc_mod.HybridRetrievalService
        D = doc_mod.DocumentSemanticRetrievalService

        # Hybrid pipeline stages
        self.wrap(scope_mod, 'resolve_retrieval_scope', 'scope_resolution')
        self.wrap(H, '_discovery_signals', 'discovery_signals')
        self.wrap(disc_mod, 'discover_documents', 'discovery_rank')
        self.wrap(legs_mod, 'semantic_leg', 'semantic_leg_db')
        self.wrap(legs_mod, 'lexical_leg', 'lexical_leg_db')
        self.wrap(fus_mod, 'rrf_fuse', 'fusion_rrf')
        self.wrap(fus_mod, 'dedupe_and_bound', 'fusion_bound')
        self.wrap(exp_mod, 'expand_around', 'expansion')
        self.wrap(H, '_coverage_for', 'coverage_lookup')
        # Only _chunk_to_result: _to_result delegates to it, so wrapping both
        # would double-count every formatted hit.
        self.wrap(H, '_chunk_to_result', 'evidence_serialization')

        # Legacy semantic path stages
        self.wrap(D, 'retrieve', 'legacy_semantic_total')
        self.wrap(D, 'build_candidate_queryset', 'legacy_candidate_qs')
        self.wrap(D, '_cached_student_academic_sets', 'legacy_academic_sets')
        self.wrap(D, '_title_token_frequency', 'legacy_title_tokens')
        self.wrap(D, '_format_chunk_result', 'legacy_format_chunk')
        self.wrap(D, 'retrieve_lexical_chunks', 'legacy_lexical_chunks')
        self.wrap(search_mod.pwaninetSearchAdapter,
                  'search_documents_lexical', 'legacy_lexical_adapter')
        self.wrap(uni_mod.UnifiedRetrievalService, 'retrieve',
                  'legacy_orchestrator_total')

        # Embedding provider — count every call regardless of path.
        from pwanimate.ai.embeddings import selfhosted as sh_mod
        orig_eq = sh_mod.SelfHostedEmbeddingProvider.embed_query
        rec = self

        def timed_embed_query(self_p, text, *a, **kw):
            t0 = time.perf_counter()
            try:
                return orig_eq(self_p, text, *a, **kw)
            finally:
                rec.embed_calls.append(
                    round((time.perf_counter() - t0) * 1000.0, 2))

        sh_mod.SelfHostedEmbeddingProvider.embed_query = timed_embed_query
        self._patches.append((sh_mod.SelfHostedEmbeddingProvider,
                              'embed_query', orig_eq))

        # Gemini/other providers: wrap embed_query generically too.
        try:
            from pwanimate.ai.embeddings import gemini as gem_mod
            if hasattr(gem_mod, 'GeminiEmbeddingProvider'):
                gorig = gem_mod.GeminiEmbeddingProvider.embed_query

                def timed_gemini(self_p, text, *a, **kw):
                    t0 = time.perf_counter()
                    try:
                        return gorig(self_p, text, *a, **kw)
                    finally:
                        rec.embed_calls.append(
                            round((time.perf_counter() - t0) * 1000.0, 2))

                gem_mod.GeminiEmbeddingProvider.embed_query = timed_gemini
                self._patches.append((gem_mod.GeminiEmbeddingProvider,
                                      'embed_query', gorig))
        except Exception:
            pass

    def uninstall(self):
        for obj, attr, orig in reversed(self._patches):
            try:
                setattr(obj, attr, orig)
            except Exception:
                pass
        self._patches = []

    def reset_query(self):
        self.embed_calls = []

    def snapshot(self):
        return {k: list(v) for k, v in self.stages.items()}, list(self.embed_calls)

    def clear(self):
        self.stages.clear()
        self.embed_calls = []


def _stage_summary(samples):
    """Aggregate [{ms,db_ms,nq}] -> p50/p95/mean + total db_ms/nq."""
    ms = [s['ms'] for s in samples]
    db = [s['db_ms'] for s in samples]
    nq = [s['nq'] for s in samples]
    return {
        'n': len(samples),
        'ms_p50': _percentile(ms, 50),
        'ms_p95': _percentile(ms, 95),
        'ms_mean': round(statistics.mean(ms), 2) if ms else 0.0,
        'db_ms_p50': _percentile(db, 50),
        'db_ms_p95': _percentile(db, 95),
        'db_ms_total': round(sum(db), 2),
        'nq_total': sum(nq),
        'nq_mean': round(statistics.mean(nq), 2) if nq else 0.0,
    }


class Command(BaseCommand):
    help = 'SP-RI04-D stage-level retrieval benchmark with DB attribution'

    def add_arguments(self, parser):
        parser.add_argument('--queries-dir',
                            default='docs/implementation/rag-i02-a/experiments')
        parser.add_argument('--split', default='dev',
                            choices=['dev', 'heldout', 'all'])
        parser.add_argument('--variants', default='hybrid')
        parser.add_argument('--limit', type=int, default=10)
        parser.add_argument('--out', default='')
        parser.add_argument('--queries', type=int, default=0)
        parser.add_argument('--warmup', type=int, default=3,
                            help='warmup queries per variant (excluded)')
        parser.add_argument('--flush-cache', action='store_true',
                            help='flush i03 cache keys between variants')

    def handle(self, *args, **opts):
        # Force query logging for DB-time attribution.
        connection.force_debug_cursor = True

        queries = _load_queries(opts['queries_dir'])
        if opts['split'] != 'all':
            queries = [q for q in queries if q['split'] == opts['split']]
        if opts['queries']:
            queries = queries[:opts['queries']]

        slug_to_pk = dict(Document.objects.filter(
            slug__startswith='rag-r04-').values_list('slug', 'pk'))
        users = {name: User.objects.get(username=u)
                 for name, u in PRINCIPALS.items() if isinstance(u, str)}

        variants = [v.strip() for v in opts['variants'].split(',') if v.strip()]
        out = {'queries_dir': opts['queries_dir'], 'split': opts['split'],
               'n_queries': len(queries), 'limit': opts['limit'],
               'variants': {}}

        rec = Recorder()
        rec.install()
        try:
            for vname in variants:
                spec = VARIANTS[vname]
                lat = []
                per_query = []
                stage_samples = defaultdict(list)
                embed_lat = []

                from pwanimate.retrieval.hybrid.service import (
                    HybridRetrievalService)
                from pwanimate.retrieval.services.unified_retrieval import (
                    UnifiedRetrievalService)
                hybrid_svc = HybridRetrievalService()
                legacy_svc = UnifiedRetrievalService()

                def run_one(q):
                    user = users.get(q['who'], AnonymousUser())
                    expected_pks = {slug_to_pk.get(d) for d in q['docs']}
                    expected_pks.discard(None)
                    secs = [s.lower() for s in (q.get('secs') or [])]

                    rec.reset_query()
                    # Keep the debug query log scoped to THIS query: Django
                    # truncates connection.queries at 9000 entries, which
                    # would corrupt positional DB attribution on long runs.
                    try:
                        connection.queries_log.clear()
                    except Exception:
                        pass
                    before = {k: len(v) for k, v in rec.stages.items()}
                    t0 = time.perf_counter()
                    try:
                        if spec['engine'] == 'legacy':
                            old = getattr(
                                settings, 'PWANIMATE_HYBRID_RETRIEVAL_ENABLED',
                                True)
                            settings.PWANIMATE_HYBRID_RETRIEVAL_ENABLED = False
                            try:
                                from pwanimate.retrieval.types import (
                                    RetrievalMode, RetrievalRequest)
                                resp = legacy_svc.retrieve(
                                    RetrievalRequest(
                                        query=q['q'], user=user,
                                        mode=RetrievalMode.HYBRID,
                                        limit=opts['limit']))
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

                    # harvest stage samples added during this query
                    for k, v in rec.stages.items():
                        stage_samples[k].extend(v[before.get(k, 0):])
                    embed_lat.extend(rec.embed_calls)
                    lat.append(elapsed)

                    doc_rel, pass_rel = [], []
                    for h in hits:
                        meta = getattr(h, 'metadata', {}) or {}
                        doc_rel.append(
                            1 if meta.get('document_id') in expected_pks else 0)
                        hay = ((meta.get('section_heading') or '') + ' ' +
                               (getattr(h, 'snippet', '') or '')[:400]).lower()
                        pass_rel.append(
                            1 if any(s and s in hay for s in secs) else 0)
                    per_query.append({
                        'q': q['q'], 'who': q['who'], 'split': q['split'],
                        'n_results': len(hits), 'doc_rel': doc_rel,
                        'pass_rel': pass_rel, 'latency_ms': round(elapsed, 2),
                    })

                # warmup (excluded from metrics)
                for q in queries[:opts['warmup']]:
                    run_one(q)
                if opts['flush_cache']:
                    try:
                        from django.core.cache import caches
                        caches['default'].delete_pattern('*i03:*')
                    except Exception as exc:  # noqa: BLE001
                        self.stderr.write(f'cache flush failed: {exc}')
                lat.clear()
                per_query.clear()
                stage_samples.clear()
                rec.stages.clear()
                rec.embed_calls.clear()

                for q in queries:
                    run_one(q)

                metrics = self._metrics(per_query, lat)
                metrics['stages'] = {k: _stage_summary(v)
                                     for k, v in sorted(stage_samples.items())}
                metrics['embed_calls_total'] = len(embed_lat)
                metrics['embed_ms_p50'] = _percentile(embed_lat, 50)
                metrics['embed_ms_p95'] = _percentile(embed_lat, 95)
                metrics['embed_ms_mean'] = (round(statistics.mean(embed_lat), 2)
                                            if embed_lat else 0.0)
                out['variants'][vname] = metrics
                self.stdout.write(
                    f"{vname}: total_p50={metrics['latency_p50_ms']}ms "
                    f"p95={metrics['latency_p95_ms']}ms "
                    f"embed_calls/q={metrics['embed_calls_total']/max(1,len(per_query)):.2f} "
                    f"embed_p50={metrics['embed_ms_p50']}ms")
        finally:
            rec.uninstall()

        if opts['out']:
            os.makedirs(os.path.dirname(opts['out']) or '.', exist_ok=True)
            with open(opts['out'], 'w') as f:
                json.dump(out, f, indent=2, default=str)
            self.stdout.write(f'wrote {opts["out"]}')
        else:
            self.stdout.write(json.dumps(out, indent=2, default=str))

    def _metrics(self, per_query, latencies):
        n = len(per_query)
        m = {'n': n}
        for k in (1, 3, 5, 10):
            m[f'doc_recall@{k}'] = round(
                sum(1 for pq in per_query
                    if any(pq['doc_rel'][:k])) / n, 4) if n else 0.0
            m[f'pass_recall@{k}'] = round(
                sum(1 for pq in per_query
                    if any(pq['pass_rel'][:k])) / n, 4) if n else 0.0
        rr, ndcg = [], []
        for pq in per_query:
            rel = pq['doc_rel']
            for i, r in enumerate(rel):
                if r:
                    rr.append(1.0 / (i + 1))
                    break
            else:
                rr.append(0.0)
            # nDCG over graded relevance: doc_rel + pass_rel as gains
            gains = rel + pq['pass_rel']
            dcg = sum(g / math.log2(i + 2) for i, g in enumerate(gains[:10]))
            ideal = sorted(gains, reverse=True)
            idcg = sum(g / math.log2(i + 2) for i, g in enumerate(ideal[:10]))
            ndcg.append(dcg / idcg if idcg else 0.0)
        m['mrr'] = round(sum(rr) / n, 4) if n else 0.0
        m['ndcg@10'] = round(sum(ndcg) / n, 4) if n else 0.0
        m['latency_p50_ms'] = _percentile(latencies, 50)
        m['latency_p95_ms'] = _percentile(latencies, 95)
        m['latency_p99_ms'] = _percentile(latencies, 99)
        m['latency_mean_ms'] = round(statistics.mean(latencies), 2) \
            if latencies else 0.0
        return m
