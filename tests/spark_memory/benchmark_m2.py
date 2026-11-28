"""Deterministic M2 retrieval benchmark.

Runs against a disposable SQLite schema (SPARK_MEMORY_SYNC_SCHEMA=1). The
real-embedding run uses the configured self-hosted/local provider; the
concept-provider run is plumbing-only and is reported separately. The script
never enables memory for real users outside the disposable DB and never
imports conversation history.

Usage:
  SPARK_MEMORY_SYNC_SCHEMA=1 DJANGO_SETTINGS_MODULE=tests.spark_memory.settings \
    .venv/bin/python -m tests.spark_memory.benchmark_m2 --provider selfhosted
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import time
from dataclasses import dataclass, field
from pathlib import Path

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'tests.spark_memory.settings')
os.environ.setdefault('SPARK_MEMORY_SYNC_SCHEMA', '1')

import django  # noqa: E402

django.setup()

from django.contrib.auth import get_user_model  # noqa: E402
from django.core.management import call_command  # noqa: E402
from django.db import connection  # noqa: E402
from django.test.utils import setup_test_environment  # noqa: E402

from pwanimate.models import SparkPersonalMemory  # noqa: E402
from pwanimate.services.memory_embeddings import MemoryEmbeddingService  # noqa: E402
from pwanimate.services.personal_memory import PersonalMemoryService as Personal  # noqa: E402
from pwanimate.services.persistent_memory import PersistentMemoryService as Memory  # noqa: E402
from tests.spark_memory.semantic_provider import ConceptEmbeddingProvider  # noqa: E402


@dataclass
class Case:
    name: str
    query: str
    relevant: set[str]
    irrelevant: set[str] = field(default_factory=set)
    mode: str = 'hybrid'
    expect_empty: bool = False
    kind: str = 'general'


def build_dataset():
    User = get_user_model()
    owner = User.objects.create_user(username='bench-owner')
    other = User.objects.create_user(username='bench-other')
    newcomer = User.objects.create_user(username='bench-newcomer')
    Personal.set_enabled(owner, True)
    Personal.set_enabled(other, True)
    Personal.set_enabled(newcomer, True)

    def add(user, text, **kwargs):
        return SparkPersonalMemory.objects.create(user=user, status='approved', text=text, **kwargs)

    facts = {}
    facts['ibp'] = add(owner, 'Student reports difficulty with integration by parts (calculus).',
                       category='learning', memory_key='ability:integration by parts')
    facts['sub'] = add(owner, 'Student reports understanding substitution (calculus).',
                       category='learning', memory_key='ability:substitution')
    facts['matrices'] = add(owner, 'Student is studying matrices and determinants (linear algebra).',
                            category='semantic', memory_key='semantic:matrices')
    facts['thermo'] = add(owner, 'Student is studying thermodynamics (physics).',
                          category='semantic', memory_key='semantic:thermodynamics')
    facts['recursion'] = add(owner, 'Student reports difficulty with recursion (computer science).',
                             category='learning', memory_key='ability:recursion')
    facts['probability'] = add(owner, 'Student is studying probability and statistics (mathematics).',
                               category='semantic', memory_key='semantic:probability')
    facts['pref_len'] = add(owner, 'Preferred response length: concise.',
                            category='semantic', memory_key='preference:length', purpose='personalization')
    facts['pref_fmt'] = add(owner, 'Preferred response format: bullet points.',
                            category='semantic', memory_key='preference:format', purpose='personalization')
    facts['id'] = add(owner, 'Student ID is STA 2100.',
                      category='semantic', memory_key='semantic:student-id')
    facts['old'] = add(owner, 'Student reports difficulty with limits (calculus).',
                       category='learning', memory_key='ability:limits')
    facts['revoked'] = add(owner, 'Student reports difficulty with organic chemistry (chemistry).',
                           category='learning', memory_key='ability:organic chemistry')
    facts['deleted'] = add(owner, 'Student reports difficulty with genetics (biology).',
                           category='learning', memory_key='ability:genetics')
    # Conflicting/outdated: supersede old limits fact.
    replacement = add(owner, 'Student reports understanding limits (calculus).',
                      category='learning', memory_key='ability:limits')
    facts['old'].status = 'superseded'
    facts['old'].superseded_by = replacement
    facts['old'].save(update_fields=['status', 'superseded_by', 'updated_at'])
    facts['limits_new'] = replacement
    # Revoked and deleted must never be retrieved.
    Personal.change(owner, facts['revoked'].pk, 'revoke', facts['revoked'].version)
    Personal.delete(owner, facts['deleted'].pk)
    facts['other_ibp'] = add(other, 'Student reports difficulty with integration by parts (calculus).',
                             category='learning', memory_key='ability:integration by parts')

    # Missing embedding case: keep this approved but do not embed it.
    facts['missing_embed'] = add(owner, 'Student reports difficulty with quantum entanglement (physics).',
                                 category='learning', memory_key='ability:quantum entanglement')

    # Cases
    cases = [
        Case('exact_ibp', 'integration by parts', {facts['ibp'].pk},
             irrelevant={facts['matrices'].pk, facts['thermo'].pk}, kind='exact'),
        Case('paraphrase_ibp', 'help me with antiderivatives', {facts['ibp'].pk},
             irrelevant={facts['thermo'].pk, facts['matrices'].pk}, kind='paraphrase'),
        Case('synonym_matrices', 'linear algebra matrices', {facts['matrices'].pk},
             irrelevant={facts['ibp'].pk}, kind='synonym'),
        Case('exact_recursion', 'recursion difficulty', {facts['recursion'].pk},
             irrelevant={facts['thermo'].pk}, kind='exact'),
        Case('paraphrase_recursion', 'I struggle with recursive functions', {facts['recursion'].pk},
             irrelevant={facts['probability'].pk}, kind='paraphrase'),
        Case('synonym_probability', 'statistics and probability', {facts['probability'].pk},
             irrelevant={facts['recursion'].pk}, kind='synonym'),
        Case('irrelevant_weather', 'What is the weather today?', set(),
             irrelevant={facts['ibp'].pk, facts['matrices'].pk, facts['thermo'].pk},
             expect_empty=True, kind='irrelevant'),
        Case('irrelevant_music', 'Play some music', set(),
             irrelevant={facts['ibp'].pk, facts['pref_len'].pk},
             expect_empty=True, kind='irrelevant'),
        Case('conflicting_limits', 'limits in calculus', {facts['limits_new'].pk},
             irrelevant={facts['old'].pk}, kind='conflicting'),
        Case('revoked_hidden', 'organic chemistry', set(),
             irrelevant={facts['revoked'].pk}, expect_empty=True, kind='revoked'),
        Case('deleted_hidden', 'genetics', set(),
             irrelevant={facts['deleted'].pk}, expect_empty=True, kind='deleted'),
        Case('explicit_recall', 'What do you remember about me?', set(),
             irrelevant={facts['revoked'].pk, facts['old'].pk, facts['other_ibp'].pk},
             kind='explicit_recall'),
        Case('preference_query', 'What are my preferences?', {facts['pref_len'].pk, facts['pref_fmt'].pk},
             irrelevant={facts['ibp'].pk}, kind='preference'),
        Case('identifier', 'STA2100', {facts['id'].pk},
             irrelevant={facts['ibp'].pk}, kind='identifier'),
        Case('multiuser_isolation', 'integration by parts', {facts['ibp'].pk},
             irrelevant={facts['other_ibp'].pk}, kind='multiuser'),
        Case('missing_embedding_fallback', 'quantum entanglement', {facts['missing_embed'].pk},
             irrelevant={facts['ibp'].pk}, kind='missing_embedding'),
        Case('no_memory_user', 'integration by parts', set(),
             irrelevant={facts['ibp'].pk}, expect_empty=True, kind='no_memory'),
    ]
    return {
        'owner': owner,
        'other': other,
        'newcomer': newcomer,
        'facts': facts,
        'replacement': replacement,
        'cases': cases,
    }


def embed_dataset(provider_name):
    # Embed everything eligible except the missing-embedding case.
    qs = SparkPersonalMemory.objects.filter(status='approved').exclude(
        memory_key='ability:quantum entanglement')
    for fact in qs:
        result = MemoryEmbeddingService.embed_fact(fact.pk, fact.version, provider_name=provider_name)
        if result.get('status') not in {'embedded', 'up_to_date'}:
            raise RuntimeError(f'Embedding failed for {fact.pk}: {result}')


def measure_case(case, *, owner, newcomer):
    user = newcomer if case.kind == 'no_memory' else owner
    start = time.perf_counter()
    rows = Memory.retrieve(user, case.query, limit=5, mode=case.mode)
    latency_ms = (time.perf_counter() - start) * 1000
    ids = [str(row['memory_id']) for row in rows]
    relevant_set = {str(x) for x in case.relevant}
    irrelevant_set = {str(x) for x in case.irrelevant}
    relevant_hits = [i for i, rid in enumerate(ids, start=1) if rid in relevant_set]
    irrelevant_hits = [rid for rid in ids if rid in irrelevant_set]
    retrieved_relevant = {rid for rid in ids if rid in relevant_set}
    if relevant_set:
        recall = len(retrieved_relevant) / len(relevant_set)
        precision = (len(retrieved_relevant) / len(ids)) if ids else 0.0
        mrr = (1 / relevant_hits[0]) if relevant_hits else 0.0
    else:
        # No specific relevant set: expect_empty means we want no results;
        # otherwise we want some results and no irrelevant hits.
        if case.expect_empty:
            recall = 1.0 if not ids else 0.0
            precision = 1.0 if not ids else 0.0
            mrr = 1.0 if not ids else 0.0
        else:
            recall = 1.0 if ids else 0.0
            precision = 1.0 if (ids and not irrelevant_hits) else (0.0 if ids else 0.0)
            mrr = 1.0 if ids else 0.0
    fp = 1.0 if irrelevant_hits else 0.0
    return {
        'name': case.name,
        'kind': case.kind,
        'mode': case.mode,
        'query': case.query,
        'retrieved': [{'id': r['memory_id'], 'score': r['score'], 'match_type': r.get('match_type'),
                       'similarity': r.get('similarity'), 'content': r['content']} for r in rows],
        'retrieved_ids': ids,
        'relevant_ids': sorted(relevant_set),
        'irrelevant_ids': sorted(irrelevant_set),
        'irrelevant_hits': irrelevant_hits,
        'recall@5': round(recall, 4),
        'precision@5': round(precision, 4),
        'mrr': round(mrr, 4),
        'false_positive': fp,
        'latency_ms': round(latency_ms, 2),
        'passed_empty': (len(ids) == 0) if case.expect_empty else None,
    }


def relevant_hits_ids(ids, relevant):
    rel = {str(x) for x in relevant}
    return [rid for rid in ids if rid in rel]


def run_mode(cases, *, owner, newcomer, mode):
    results = []
    for case in cases:
        c = Case(**{**case.__dict__, 'mode': mode})
        if case.kind in {'explicit_recall', 'preference', 'identifier', 'missing_embedding_fallback', 'no_memory'} and mode == 'semantic':
            # Semantic-only mode is not the contract for explicit/structured/no-memory cases.
            continue
        if case.kind == 'missing_embedding_fallback' and mode == 'semantic':
            continue
        results.append(measure_case(c, owner=owner, newcomer=newcomer))
    return summarize(results)


def summarize(results):
    if not results:
        return {'results': [], 'summary': {}}
    recall = statistics.mean(r['recall@5'] for r in results)
    precision = statistics.mean(r['precision@5'] for r in results)
    mrr = statistics.mean(r['mrr'] for r in results)
    fp_rate = statistics.mean(r['false_positive'] for r in results)
    latency = statistics.mean(r['latency_ms'] for r in results)
    p95 = sorted(r['latency_ms'] for r in results)[max(0, int(len(results) * 0.95) - 1)]
    return {
        'results': results,
        'summary': {
            'cases': len(results),
            'recall@5': round(recall, 4),
            'precision@5': round(precision, 4),
            'mrr': round(mrr, 4),
            'false_positive_rate': round(fp_rate, 4),
            'avg_latency_ms': round(latency, 2),
            'p95_latency_ms': round(p95, 2),
        },
    }


def security_checks(dataset):
    owner = dataset['owner']
    other = dataset['other']
    facts = dataset['facts']
    checks = {}
    # Revoked/deleted/superseded/other-user must never appear.
    queries = ['organic chemistry', 'genetics', 'limits calculus', 'integration by parts']
    retrieved = set()
    for q in queries:
        for row in Memory.retrieve(owner, q, limit=12, mode='hybrid'):
            retrieved.add(row['memory_id'])
    checks['revoked_absent'] = str(facts['revoked'].pk) not in retrieved
    checks['deleted_absent'] = str(facts['deleted'].pk) not in retrieved
    checks['superseded_absent'] = str(facts['old'].pk) not in retrieved
    checks['other_user_absent'] = str(facts['other_ibp'].pk) not in retrieved
    checks['all_pass'] = all(checks.values())
    return checks


def run(provider_name, label):
    from django.test import override_settings
    from tests.spark_memory.runner import MemorySQLiteRunner
    runner = MemorySQLiteRunner(verbosity=0, interactive=False)
    old_config = runner.setup_databases()
    setup_test_environment()
    overrides = {
        'SPARK_MEMORY_EMBEDDINGS_ENABLED': True,
        'SPARK_MEMORY_VECTOR_RETRIEVAL': True,
        'SPARK_MEMORY_VECTOR_MIN_SIMILARITY': 0.76,
        'SPARK_MEMORY_VECTOR_SEMANTIC_ONLY_MIN_SIMILARITY': 0.82,
    }
    if provider_name in {'selfhosted', 'local'}:
        overrides['PWANIMATE_EMBEDDING_PROVIDER'] = 'selfhosted'
        overrides['PWANIMATE_SELFHOSTED_EMBEDDINGS_URL'] = os.environ.get(
            'PWANIMATE_SELFHOSTED_EMBEDDINGS_URL', 'http://127.0.0.1:18100/v1/embeddings')
        overrides['PWANIMATE_SELFHOSTED_EMBEDDINGS_MODEL'] = os.environ.get(
            'PWANIMATE_SELFHOSTED_EMBEDDINGS_MODEL', 'multilingual-e5-base')
        overrides['PWANIMATE_SELFHOSTED_EMBEDDINGS_TIMEOUT'] = int(os.environ.get(
            'PWANIMATE_SELFHOSTED_EMBEDDINGS_TIMEOUT', '30'))
        overrides['SPARK_MEMORY_VECTOR_PROVIDER_TIMEOUT'] = int(os.environ.get(
            'SPARK_MEMORY_VECTOR_PROVIDER_TIMEOUT', '30'))
    elif provider_name == 'mock':
        overrides['PWANIMATE_EMBEDDING_PROVIDER'] = 'mock'
    try:
        with override_settings(**overrides):
            dataset = build_dataset()
            if provider_name == 'concept':
                with patch_provider(ConceptEmbeddingProvider()):
                    embed_dataset(None)
                    sec = security_checks(dataset)
                    lexical = run_mode(dataset['cases'], owner=dataset['owner'], newcomer=dataset['newcomer'], mode='lexical')
                    semantic = run_mode(dataset['cases'], owner=dataset['owner'], newcomer=dataset['newcomer'], mode='semantic')
                    hybrid = run_mode(dataset['cases'], owner=dataset['owner'], newcomer=dataset['newcomer'], mode='hybrid')
            else:
                embed_dataset(provider_name)
                sec = security_checks(dataset)
                lexical = run_mode(dataset['cases'], owner=dataset['owner'], newcomer=dataset['newcomer'], mode='lexical')
                semantic = run_mode(dataset['cases'], owner=dataset['owner'], newcomer=dataset['newcomer'], mode='semantic')
                hybrid = run_mode(dataset['cases'], owner=dataset['owner'], newcomer=dataset['newcomer'], mode='hybrid')
        return {
            'label': label,
            'provider': provider_name,
            'security': sec,
            'lexical': lexical,
            'semantic': semantic,
            'hybrid': hybrid,
        }
    finally:
        from django.test.utils import teardown_test_environment
        teardown_test_environment()
        runner.teardown_databases(old_config)


class patch_provider:
    def __init__(self, provider):
        self.provider = provider
        self.patcher = None

    def __enter__(self):
        from unittest.mock import patch
        self.patcher = patch('pwanimate.ai.embeddings.factory.get_embedding_provider', return_value=self.provider)
        self.patcher.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.patcher.stop()
        return False


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--provider', default='selfhosted', help='selfhosted|mock|concept')
    parser.add_argument('--output', default=None)
    args = parser.parse_args()
    provider = args.provider
    label = 'real/self-hosted' if provider in {'selfhosted', 'local'} else ('mock' if provider == 'mock' else 'concept-plumbing')
    report = run(provider, label)
    text = json.dumps(report, indent=2)
    if args.output:
        Path(args.output).write_text(text)
    print(text)


if __name__ == '__main__':
    main()
