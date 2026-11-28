"""M2 retrieval modes, thresholds, isolation and fallback tests."""

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from pwanimate.models import SparkPersonalMemory
from pwanimate.services.memory_embeddings import MemoryEmbeddingService
from pwanimate.services.personal_memory import PersonalMemoryService as Personal
from pwanimate.services.persistent_memory import PersistentMemoryService as Memory
from tests.spark_memory.semantic_provider import ConceptEmbeddingProvider


@override_settings(SPARK_MEMORY_VECTOR_RETRIEVAL=True)
class RetrievalTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username='retrieval-owner')
        self.other = get_user_model().objects.create_user(username='retrieval-other')
        Personal.set_enabled(self.user, True)
        Personal.set_enabled(self.other, True)
        self.provider_patcher = patch(
            'pwanimate.ai.embeddings.factory.get_embedding_provider',
            return_value=ConceptEmbeddingProvider())
        self.provider_patcher.start()
        self.addCleanup(self.provider_patcher.stop)

    def fact(self, text, *, user=None, status='approved', memory_key=''):
        return SparkPersonalMemory.objects.create(
            user=user or self.user, text=text, status=status, memory_key=memory_key,
            category='learning')

    def embed_all(self):
        return MemoryEmbeddingService.backfill()

    def ids(self, rows):
        return {row['memory_id'] for row in rows}

    def test_lexical_exact_and_synonym_recall(self):
        integration = self.fact('Student reports difficulty with integration by parts (calculus).')
        matrices = self.fact('Student is studying matrices and determinants (linear algebra).')
        self.assertEqual(self.ids(Memory.retrieve(self.user, 'integration by parts', mode='lexical')),
                         {str(integration.pk)})
        self.assertEqual(self.ids(Memory.retrieve(self.user, 'linear algebra', mode='lexical')),
                         {str(matrices.pk)})

    def test_semantic_paraphrase_recall(self):
        integration = self.fact('Student reports difficulty with integration by parts (calculus).')
        self.fact('Student is studying thermodynamics.')
        self.embed_all()
        rows = Memory.retrieve(self.user, 'antiderivatives', mode='semantic')
        self.assertEqual(self.ids(rows), {str(integration.pk)})
        self.assertEqual(rows[0]['match_type'], 'semantic_fact')
        self.assertGreaterEqual(rows[0]['similarity'], 0.82)

    def test_hybrid_dedups_and_marks_match(self):
        integration = self.fact('Student reports difficulty with integration by parts (calculus).')
        self.embed_all()
        rows = Memory.retrieve(self.user, 'integration by parts', mode='hybrid')
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['memory_id'], str(integration.pk))
        self.assertEqual(rows[0]['match_type'], 'hybrid_fact')
        self.assertEqual(rows[0]['retrieval_mode'], 'hybrid')

    def test_unrelated_query_returns_no_filler(self):
        self.fact('Student reports difficulty with integration by parts (calculus).')
        self.fact('Student is studying thermodynamics.')
        self.embed_all()
        self.assertEqual(Memory.retrieve(self.user, 'What is the weather today?', mode='hybrid'), [])
        self.assertEqual(Memory.retrieve(self.user, 'What is the weather today?', mode='semantic'), [])

    def test_semantic_threshold_excludes_weak_matches(self):
        self.fact('Student reports difficulty with integration by parts (calculus).')
        self.embed_all()
        self.assertEqual(Memory.retrieve(self.user, 'thermodynamics', mode='semantic'), [])

    def test_missing_embeddings_fall_back_to_lexical(self):
        fact = self.fact('Student studies quantum mechanics.')
        self.assertEqual(self.ids(Memory.retrieve(self.user, 'quantum mechanics', mode='hybrid')),
                         {str(fact.pk)})
        self.assertEqual(Memory.retrieve(self.user, 'quantum mechanics', mode='semantic'), [])

    def test_provider_failure_falls_back_to_lexical_without_raising(self):
        fact = self.fact('Student reports difficulty with integration by parts (calculus).')
        self.embed_all()
        with patch('pwanimate.ai.embeddings.factory.get_embedding_provider',
                   side_effect=RuntimeError('offline')), self.assertLogs(
                'pwanimate.services.persistent_memory', level='WARNING'):
            rows = Memory.retrieve(self.user, 'integration by parts', mode='hybrid')
        self.assertEqual(self.ids(rows), {str(fact.pk)})
        with patch('pwanimate.ai.embeddings.factory.get_embedding_provider',
                   side_effect=RuntimeError('offline')):
            self.assertEqual(Memory.retrieve(self.user, 'integration by parts', mode='semantic'), [])

    def test_strict_user_isolation(self):
        mine = self.fact('Student reports difficulty with integration by parts (calculus).')
        self.fact('Student reports difficulty with integration by parts (calculus).', user=self.other)
        self.embed_all()
        for mode in ('lexical', 'semantic', 'hybrid'):
            rows = Memory.retrieve(self.user, 'antiderivatives' if mode == 'semantic'
                                   else 'integration by parts', mode=mode)
            self.assertEqual(self.ids(rows), {str(mine.pk)})

    def test_revoked_deleted_and_superseded_facts_are_never_returned(self):
        approved = self.fact('Student reports difficulty with integration by parts (calculus).')
        revoked = self.fact('Student struggles with calculus.')
        deleted = self.fact('Student struggles with algebra.')
        superseded = self.fact('Preferred response length: concise.',
                               memory_key='preference:length')
        self.embed_all()
        Personal.change(self.user, revoked.pk, 'revoke', revoked.version)
        Personal.delete(self.user, deleted.pk)
        replacement = Personal.propose(self.user, 'Preferred response length: detailed.')
        Personal.change(self.user, replacement.pk, 'approve', replacement.version)
        superseded.refresh_from_db()
        self.assertEqual(superseded.status, 'superseded')
        rows = Memory.retrieve(self.user, 'calculus algebra limits integration', mode='hybrid', limit=12)
        returned = self.ids(rows)
        self.assertIn(str(approved.pk), returned)
        self.assertNotIn(str(revoked.pk), returned)
        self.assertNotIn(str(deleted.pk), returned)
        self.assertNotIn(str(superseded.pk), returned)

    def test_disabled_consent_returns_nothing(self):
        self.fact('Student reports difficulty with integration by parts (calculus).')
        self.embed_all()
        Personal.set_enabled(self.user, False)
        self.assertEqual(Memory.retrieve(self.user, 'integration by parts', mode='hybrid'), [])

    def test_explicit_recall_and_preference_queries_are_structured(self):
        self.fact('Student reports difficulty with integration by parts (calculus).')
        preference = self.fact('Preferred response length: concise.',
                               memory_key='preference:length')
        revoked = self.fact('Student struggles with calculus.')
        Personal.change(self.user, revoked.pk, 'revoke', revoked.version)
        rows = Memory.retrieve(self.user, 'What do you remember about me?', mode='hybrid')
        self.assertTrue(rows)
        self.assertTrue(all(row['match_type'] == 'explicit_recall' for row in rows))
        self.assertNotIn(str(revoked.pk), self.ids(rows))
        preferences = Memory.retrieve(self.user, 'What are my preferences?', mode='hybrid')
        self.assertEqual(self.ids(preferences), {str(preference.pk)})
        self.assertEqual(preferences[0]['match_type'], 'structured_fact')

    def test_exact_identifier_recall(self):
        fact = self.fact('Student ID is STA 2100.')
        self.assertEqual(self.ids(Memory.retrieve(self.user, 'STA2100', mode='lexical')),
                         {str(fact.pk)})

    def test_wrong_model_or_stale_source_version_is_not_mixed(self):
        fact = self.fact('Student reports difficulty with integration by parts (calculus).')
        self.embed_all()
        fact.refresh_from_db()
        fact.embedding_model = 'some-other-model'
        fact.save(update_fields=['embedding_model'])
        self.assertEqual(Memory.retrieve(self.user, 'antiderivatives', mode='semantic'), [])
        fact.embedding_model = 'test-concept-768'
        fact.embedding_source_version = 0
        fact.save(update_fields=['embedding_model', 'embedding_source_version'])
        self.assertEqual(Memory.retrieve(self.user, 'antiderivatives', mode='semantic'), [])

    def test_limit_and_token_budget_are_bounded(self):
        self.fact('Student reports difficulty with integration by parts (calculus).')
        self.embed_all()
        self.assertEqual(len(Memory.retrieve(self.user, 'integration', limit=1, mode='hybrid')), 1)
        self.assertEqual(Memory.retrieve(self.user, 'integration', token_budget=1, mode='hybrid'), [])
        self.assertEqual(Memory.retrieve(self.user, 'integration', limit=0, mode='hybrid'), [])

    def test_user_without_memory_gets_empty_result(self):
        newcomer = get_user_model().objects.create_user(username='retrieval-newcomer')
        Personal.set_enabled(newcomer, True)
        self.assertEqual(Memory.retrieve(newcomer, 'integration by parts', mode='hybrid'), [])

    @override_settings(SPARK_MEMORY_EXACT_MAX_FACTS=1)
    def test_small_owner_corpus_uses_exact_search_not_ann(self):
        self.fact('Student reports difficulty with integration by parts (calculus).')
        self.embed_all()
        from pwanimate.services.persistent_memory import _semantic_scores
        base = SparkPersonalMemory.objects.filter(user=self.user, status='approved')
        with patch('pwanimate.ai.embeddings.factory.get_embedding_provider',
                   return_value=ConceptEmbeddingProvider()):
            scores, source = _semantic_scores(base, 'antiderivatives', mode='semantic', limit=8)
        self.assertEqual(source, 'exact')
        self.assertTrue(scores)
