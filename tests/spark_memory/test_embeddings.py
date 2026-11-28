"""M2 embedding lifecycle, backfill and race tests.

The deterministic concept provider is test-only. It proves plumbing and
threshold behavior; the real semantic-quality benchmark lives in
``benchmark_m2.py`` and uses the configured self-hosted model.
"""

import threading
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import close_old_connections, connection
from django.test import TestCase, TransactionTestCase, override_settings

from pwanimate.models import (
    PwanimateConversation, PwanimateMessage, SparkMemoryPreference, SparkPersonalMemory,
)
from pwanimate.services.memory_embeddings import MemoryEmbeddingService
from pwanimate.services.personal_memory import PersonalMemoryService as Personal
from pwanimate.services.persistent_memory import PersistentMemoryService as Memory
from tests.spark_memory.semantic_provider import ConceptEmbeddingProvider


class CountingProvider(ConceptEmbeddingProvider):
    def __init__(self):
        self.embed_calls = 0

    def embed_texts(self, texts, task_type='RETRIEVAL_DOCUMENT'):
        self.embed_calls += 1
        return super().embed_texts(texts, task_type)


class SmallDimensionProvider(ConceptEmbeddingProvider):
    dimensions = 1024


class EmbeddingLifecycleTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username='embedding-owner')
        Personal.set_enabled(self.user, True)
        self.conversation = PwanimateConversation.objects.create(user=self.user)

    def fact(self, text='Student struggles with integration by parts.', status='approved'):
        return SparkPersonalMemory.objects.create(
            user=self.user, text=text, status=status, category='learning')

    def test_embed_fact_writes_model_dimensions_and_source_version(self):
        fact = self.fact()
        with patch('pwanimate.ai.embeddings.factory.get_embedding_provider',
                   return_value=ConceptEmbeddingProvider()):
            result = MemoryEmbeddingService.embed_fact(fact.pk, fact.version)
        self.assertEqual(result['status'], 'embedded')
        fact.refresh_from_db()
        self.assertIsNotNone(fact.embedding)
        self.assertEqual(fact.embedding_model, 'test-concept-768')
        self.assertEqual(fact.embedding_dimensions, 768)
        self.assertEqual(fact.embedding_source_version, fact.version)
        self.assertIsNotNone(fact.embedding_updated_at)

    def test_embed_fact_is_idempotent_and_skips_provider_when_current(self):
        fact = self.fact()
        provider = CountingProvider()
        with patch('pwanimate.ai.embeddings.factory.get_embedding_provider', return_value=provider):
            first = MemoryEmbeddingService.embed_fact(fact.pk, fact.version)
            second = MemoryEmbeddingService.embed_fact(fact.pk, fact.version)
        self.assertEqual(first['status'], 'embedded')
        self.assertEqual(second['status'], 'up_to_date')
        self.assertEqual(provider.embed_calls, 1)

    def test_stale_task_cannot_overwrite_newer_revision(self):
        fact = self.fact('I struggle with calculus.')
        old_version = fact.version
        Personal.change(self.user, fact.pk, 'edit', fact.version, 'I understand calculus.')
        Personal.change(self.user, fact.pk, 'approve', 2)
        fact.refresh_from_db()
        with patch('pwanimate.ai.embeddings.factory.get_embedding_provider',
                   return_value=ConceptEmbeddingProvider()):
            result = MemoryEmbeddingService.embed_fact(fact.pk, old_version)
        self.assertEqual(result['status'], 'stale')
        fact.refresh_from_db()
        self.assertIsNone(fact.embedding)
        with patch('pwanimate.ai.embeddings.factory.get_embedding_provider',
                   return_value=ConceptEmbeddingProvider()):
            result = MemoryEmbeddingService.embed_fact(fact.pk, fact.version)
        self.assertEqual(result['status'], 'embedded')

    def test_revoked_consent_blocks_embedding(self):
        fact = self.fact()
        Personal.set_enabled(self.user, False)
        with patch('pwanimate.ai.embeddings.factory.get_embedding_provider',
                   return_value=ConceptEmbeddingProvider()):
            result = MemoryEmbeddingService.embed_fact(fact.pk, fact.version)
        self.assertEqual(result['status'], 'consent_revoked')
        fact.refresh_from_db()
        self.assertIsNone(fact.embedding)

    def test_revoked_and_deleted_facts_are_ineligible(self):
        fact = self.fact()
        Personal.change(self.user, fact.pk, 'revoke', fact.version)
        with patch('pwanimate.ai.embeddings.factory.get_embedding_provider',
                   return_value=ConceptEmbeddingProvider()):
            self.assertEqual(MemoryEmbeddingService.embed_fact(fact.pk, fact.version)['status'],
                             'ineligible')
        Personal.delete(self.user, fact.pk)
        with patch('pwanimate.ai.embeddings.factory.get_embedding_provider',
                   return_value=ConceptEmbeddingProvider()):
            self.assertEqual(MemoryEmbeddingService.embed_fact(fact.pk, fact.version)['status'],
                             'missing')

    def test_provider_failure_leaves_fact_approved_and_lexically_retrievable(self):
        fact = self.fact('I struggle with calculus.')
        with patch('pwanimate.ai.embeddings.factory.get_embedding_provider',
                   side_effect=RuntimeError('offline')):
            result = MemoryEmbeddingService.embed_fact(fact.pk, fact.version)
        self.assertEqual(result['status'], 'provider_error')
        fact.refresh_from_db()
        self.assertEqual(fact.status, 'approved')
        self.assertIsNone(fact.embedding)
        self.assertTrue(Memory.retrieve(self.user, 'calculus'))

    def test_unsupported_dimensions_are_never_mixed(self):
        fact = self.fact()
        with patch('pwanimate.ai.embeddings.factory.get_embedding_provider',
                   return_value=SmallDimensionProvider()):
            result = MemoryEmbeddingService.embed_fact(fact.pk, fact.version)
        self.assertEqual(result['status'], 'dimension_unsupported')
        fact.refresh_from_db()
        self.assertIsNone(fact.embedding)

    def test_edit_revoke_and_supersede_clear_embedding_fields(self):
        fact = self.fact('Preferred response length: concise.')
        with patch('pwanimate.ai.embeddings.factory.get_embedding_provider',
                   return_value=ConceptEmbeddingProvider()):
            MemoryEmbeddingService.embed_fact(fact.pk, fact.version)
        Personal.change(self.user, fact.pk, 'edit', fact.version, 'Preferred response length: detailed.')
        fact.refresh_from_db()
        self.assertIsNone(fact.embedding)
        self.assertEqual(fact.embedding_model, '')
        self.assertEqual(fact.embedding_dimensions, 0)
        self.assertEqual(fact.embedding_source_version, 0)
        self.assertIsNone(fact.embedding_updated_at)

        Personal.change(self.user, fact.pk, 'approve', 2)
        fact.refresh_from_db()
        with patch('pwanimate.ai.embeddings.factory.get_embedding_provider',
                   return_value=ConceptEmbeddingProvider()):
            MemoryEmbeddingService.embed_fact(fact.pk, fact.version)
        fact.refresh_from_db()
        self.assertIsNotNone(fact.embedding)
        replacement = Personal.propose(self.user, 'Preferred response length: concise.')
        Personal.change(self.user, replacement.pk, 'approve', replacement.version)
        fact.refresh_from_db()
        self.assertEqual(fact.status, 'superseded')
        self.assertIsNone(fact.embedding)

    def test_approval_queues_embedding_only_after_commit(self):
        fact = Personal.propose(self.user, 'Preferred response length: concise.')
        with override_settings(SPARK_MEMORY_EMBEDDINGS_ENABLED=True), patch(
                'pwanimate.tasks.memory_embeddings.embed_personal_memory.delay') as delay:
            with self.captureOnCommitCallbacks(execute=False) as callbacks:
                Personal.change(self.user, fact.pk, 'approve', fact.version)
            delay.assert_not_called()
            for callback in callbacks:
                callback()
            delay.assert_called_once()
            self.assertEqual(delay.call_args.args[0], str(fact.pk))

    def test_automatic_extraction_queues_embedding_after_commit(self):
        pref = Personal.set_automatic(self.user, True)
        source = PwanimateMessage.objects.create(
            conversation=self.conversation, role='user', content='I struggle with calculus.')
        answer = PwanimateMessage.objects.create(
            conversation=self.conversation, role='assistant', content='Practise')
        with override_settings(SPARK_MEMORY_EMBEDDINGS_ENABLED=True), patch(
                'pwanimate.tasks.memory_embeddings.embed_personal_memory.delay') as delay:
            with self.captureOnCommitCallbacks(execute=False) as callbacks:
                Memory.extract(answer.pk, pref.revision)
            delay.assert_not_called()
            for callback in callbacks:
                callback()
            self.assertEqual(delay.call_count, 1)
            self.assertEqual(SparkPersonalMemory.objects.filter(user=self.user).count(), 1)


class BackfillTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username='backfill-owner')
        self.other = get_user_model().objects.create_user(username='backfill-other')
        Personal.set_enabled(self.user, True)
        Personal.set_enabled(self.other, True)

    def fact(self, user, text, status='approved'):
        return SparkPersonalMemory.objects.create(user=user, text=text, status=status)

    def test_backfill_is_batched_idempotent_and_resumable(self):
        facts = [self.fact(self.user, f'Student studies topic {index}.') for index in range(5)]
        provider = CountingProvider()
        with patch('pwanimate.ai.embeddings.factory.get_embedding_provider', return_value=provider):
            first = MemoryEmbeddingService.backfill(batch_size=2)
            second = MemoryEmbeddingService.backfill(batch_size=2)
        self.assertEqual(first['embedded'], 5)
        self.assertEqual(second['embedded'], 0)
        self.assertEqual(second['scanned'], 0)
        self.assertEqual(provider.embed_calls, 3)  # 2 + 2 + 1, then no work.
        for fact in facts:
            fact.refresh_from_db()
            self.assertIsNotNone(fact.embedding)
            self.assertEqual(fact.embedding_source_version, fact.version)

    def test_backfill_limit_and_dry_run(self):
        for index in range(4):
            self.fact(self.user, f'Student studies topic {index}.')
        with patch('pwanimate.ai.embeddings.factory.get_embedding_provider',
                   return_value=CountingProvider()):
            dry = MemoryEmbeddingService.backfill(dry_run=True)
            self.assertEqual(dry['scanned'], 4)
            self.assertEqual(dry['embedded'], 0)
            limited = MemoryEmbeddingService.backfill(limit=2, batch_size=2)
        self.assertEqual(limited['embedded'], 2)
        self.assertEqual(SparkPersonalMemory.objects.filter(
            user=self.user, embedding__isnull=False).count(), 2)

    def test_backfill_skips_disabled_users_and_unapproved_facts(self):
        Personal.set_enabled(self.other, False)
        eligible = self.fact(self.user, 'Student studies calculus.')
        self.fact(self.other, 'Student studies physics.')
        self.fact(self.user, 'Student studies chemistry.', status='proposed')
        with patch('pwanimate.ai.embeddings.factory.get_embedding_provider',
                   return_value=CountingProvider()):
            summary = MemoryEmbeddingService.backfill()
        self.assertEqual(summary['embedded'], 1)
        eligible.refresh_from_db()
        self.assertIsNotNone(eligible.embedding)
        self.assertFalse(SparkMemoryPreference.objects.get(user=self.other).enabled)

    def test_backfill_reruns_when_model_or_source_version_changes(self):
        fact = self.fact(self.user, 'Student studies calculus.')
        with patch('pwanimate.ai.embeddings.factory.get_embedding_provider',
                   return_value=ConceptEmbeddingProvider()):
            MemoryEmbeddingService.backfill()
        fact.refresh_from_db()
        fact.embedding_model = 'old-model'
        fact.save(update_fields=['embedding_model'])
        with patch('pwanimate.ai.embeddings.factory.get_embedding_provider',
                   return_value=ConceptEmbeddingProvider()):
            summary = MemoryEmbeddingService.backfill()
        self.assertEqual(summary['embedded'], 1)
        fact.refresh_from_db()
        self.assertEqual(fact.embedding_model, 'test-concept-768')

    def test_backfill_provider_failure_resumes_before_failed_batch(self):
        facts = sorted(
            [self.fact(self.user, f'Student studies topic {index}.') for index in range(3)],
            key=lambda fact: str(fact.pk),
        )

        class FailingProvider(ConceptEmbeddingProvider):
            def __init__(self):
                self.calls = 0

            def embed_texts(self, texts, task_type='RETRIEVAL_DOCUMENT'):
                self.calls += 1
                if self.calls == 2:
                    raise RuntimeError('offline')
                return super().embed_texts(texts, task_type)

        provider = FailingProvider()
        with patch('pwanimate.ai.embeddings.factory.get_embedding_provider', return_value=provider):
            summary = MemoryEmbeddingService.backfill(batch_size=1)
        self.assertEqual(summary['status'], 'provider_failure')
        self.assertEqual(summary['embedded'], 1)
        self.assertEqual(summary['next_start_after'], str(facts[0].pk))
        facts[1].refresh_from_db()
        self.assertIsNone(facts[1].embedding)


class EmbeddingTaskTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username='embedding-task')
        Personal.set_enabled(self.user, True)
        self.fact = SparkPersonalMemory.objects.create(
            user=self.user, text='Student studies calculus.', status='approved')

    def test_task_returns_service_result(self):
        from pwanimate.tasks.memory_embeddings import embed_personal_memory
        with patch('pwanimate.ai.embeddings.factory.get_embedding_provider',
                   return_value=ConceptEmbeddingProvider()):
            result = embed_personal_memory.run(str(self.fact.pk), self.fact.version)
        self.assertEqual(result['status'], 'embedded')

    def test_task_retries_transient_provider_failure(self):
        from pwanimate.tasks.memory_embeddings import embed_personal_memory
        with patch.object(MemoryEmbeddingService, 'embed_fact',
                          return_value={'status': 'provider_failure', 'retry': True}), patch.object(
                embed_personal_memory, 'retry', side_effect=RuntimeError('retry')) as retry:
            with self.assertRaises(RuntimeError):
                embed_personal_memory.run(str(self.fact.pk), self.fact.version)
        retry.assert_called_once()


@override_settings(SPARK_MEMORY_EMBEDDINGS_ENABLED=True)
class EmbeddingConcurrencyTests(TransactionTestCase):
    """PostgreSQL row locks; SQLite concurrency is not a supported claim."""

    def setUp(self):
        if connection.vendor != 'postgresql':
            self.skipTest('Requires PostgreSQL row locks')
        self.user = get_user_model().objects.create_user(username='embedding-race')
        Personal.set_enabled(self.user, True)

    def race(self, *operations):
        barrier, errors = threading.Barrier(len(operations)), []

        def call(operation):
            close_old_connections()
            try:
                barrier.wait(timeout=5)
                operation()
            except Exception as exc:
                errors.append(exc)
            finally:
                close_old_connections()

        threads = [threading.Thread(target=call, args=(operation,)) for operation in operations]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(15)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual(errors, [])

    def test_two_workers_embed_one_fact_without_conflict(self):
        fact = SparkPersonalMemory.objects.create(
            user=self.user, text='Student studies calculus.', status='approved')
        with patch('pwanimate.ai.embeddings.factory.get_embedding_provider',
                   return_value=ConceptEmbeddingProvider()):
            self.race(
                lambda: MemoryEmbeddingService.embed_fact(fact.pk, fact.version),
                lambda: MemoryEmbeddingService.embed_fact(fact.pk, fact.version),
            )
        fact.refresh_from_db()
        self.assertIsNotNone(fact.embedding)
        self.assertEqual(fact.embedding_source_version, fact.version)

    def test_revocation_during_embedding_never_leaves_a_vector(self):
        fact = SparkPersonalMemory.objects.create(
            user=self.user, text='Student studies calculus.', status='approved')
        entered = threading.Event()

        class SlowProvider(ConceptEmbeddingProvider):
            def embed_texts(self, texts, task_type='RETRIEVAL_DOCUMENT'):
                entered.set()
                # Give the revoke transaction time to commit.
                import time
                time.sleep(0.3)
                return super().embed_texts(texts, task_type)

        def embed():
            MemoryEmbeddingService.embed_fact(fact.pk, fact.version)

        def revoke():
            entered.wait(timeout=5)
            Personal.change(self.user, fact.pk, 'revoke', fact.version)

        with patch('pwanimate.ai.embeddings.factory.get_embedding_provider',
                   return_value=SlowProvider()):
            self.race(embed, revoke)
        fact.refresh_from_db()
        self.assertEqual(fact.status, 'revoked')
        self.assertIsNone(fact.embedding)

    def test_disable_consent_during_embedding_never_leaves_a_vector(self):
        fact = SparkPersonalMemory.objects.create(
            user=self.user, text='Student studies calculus.', status='approved')
        entered = threading.Event()

        class SlowProvider(ConceptEmbeddingProvider):
            def embed_texts(self, texts, task_type='RETRIEVAL_DOCUMENT'):
                entered.set()
                import time
                time.sleep(0.3)
                return super().embed_texts(texts, task_type)

        def embed():
            MemoryEmbeddingService.embed_fact(fact.pk, fact.version)

        def disable():
            entered.wait(timeout=5)
            Personal.set_enabled(self.user, False)

        with patch('pwanimate.ai.embeddings.factory.get_embedding_provider',
                   return_value=SlowProvider()):
            self.race(embed, disable)
        fact.refresh_from_db()
        self.assertIsNone(fact.embedding)
