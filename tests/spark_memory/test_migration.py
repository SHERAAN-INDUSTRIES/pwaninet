"""Apply the real new migration to the pre-phase-1 memory schema.

This exercises 0029, without pretending SQLite can run legacy PostgreSQL
trigram migrations elsewhere in the project.
"""
from django.contrib.auth import get_user_model
from django.db import connection
from django.db.migrations.loader import MigrationLoader
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.utils import timezone

from pwanimate.models import SparkMemoryExtraction, SparkMemoryPreference, SparkPersonalMemory


class PhaseOneMigrationTests(TransactionTestCase):
    def test_upgrade_preserves_approved_facts_and_requires_automatic_opt_in(self):
        owner = get_user_model().objects.create_user(username='migration-owner')
        with override_settings(MIGRATION_MODULES={}):
            loader = MigrationLoader(None)
        state = loader.project_state([('pwanimate', '0028_alter_sparkagentinteraction_input_type')])
        old_pref = state.apps.get_model('pwanimate', 'SparkMemoryPreference')
        old_fact = state.apps.get_model('pwanimate', 'SparkPersonalMemory')
        # All other current application tables already exist in the test DB.
        with connection.schema_editor() as editor:
            editor.delete_model(SparkMemoryExtraction)
            editor.delete_model(SparkPersonalMemory)
            editor.delete_model(SparkMemoryPreference)
            editor.create_model(old_pref)
            editor.create_model(old_fact)
        old_pref.objects.create(user_id=owner.pk, enabled=True, consent_version=1)
        before = old_fact.objects.create(user_id=owner.pk, text='I prefer concise explanations', status='approved')
        # Apply the phase-1 migrations and the M2 embedding-field migration so
        # the live schema matches the current model when this test finishes.
        for name in ['0029_persistent_memory_phase1', '0030_memory_extraction_cutoffs',
                     '0041_spark_memory_embedding_lifecycle']:
            migration = loader.get_migration('pwanimate', name)
            with connection.schema_editor() as editor:
                state = migration.apply(state, editor)
        after = SparkPersonalMemory.objects.get(pk=before.pk)
        self.assertEqual(after.text, before.text)
        self.assertEqual(after.status, 'approved')
        self.assertEqual(after.category, 'semantic')
        pref = SparkMemoryPreference.objects.get(user=owner)
        self.assertFalse(pref.automatic_extraction)
        self.assertIsNone(pref.automatic_enabled_at)
        self.assertEqual(pref.extraction_cutoffs, {})
        self.assertEqual(SparkMemoryExtraction.objects.count(), 0)


class ConsentDefaultTests(SimpleTestCase):
    def test_new_preference_starts_disabled(self):
        pref = SparkMemoryPreference()
        self.assertIs(pref.enabled, False)
        self.assertEqual(pref.consent_version, 0)
        self.assertEqual(pref.revision, 0)


class RestoreExplicitConsentMigrationTests(TransactionTestCase):
    def setUp(self):
        User = get_user_model()
        self.implicit = User.objects.create_user(username='consent-implicit')
        self.explicit = User.objects.create_user(username='consent-explicit')
        self.automatic = User.objects.create_user(username='consent-automatic')
        self.with_fact = User.objects.create_user(username='consent-fact')
        self.with_cutoff = User.objects.create_user(username='consent-cutoff')
        self.reset = User.objects.create_user(username='consent-reset')

    def _create_pref(self, user, **values):
        defaults = {
            'enabled': True,
            'consent_version': 1,
            'revision': 0,
            'automatic_extraction': False,
            'automatic_enabled_at': None,
            'reset_at': None,
            'extraction_cutoffs': {},
        }
        defaults.update(values)
        return SparkMemoryPreference.objects.create(user=user, **defaults)

    def _apply_migration(self, state):
        with override_settings(MIGRATION_MODULES={}):
            loader = MigrationLoader(None)
        migration = loader.get_migration(
            'pwanimate', '0040_restore_explicit_memory_consent'
        )
        with connection.schema_editor() as editor:
            return migration.apply(state, editor)

    def test_corrects_only_clearly_implicit_rows_and_is_idempotent(self):
        with override_settings(MIGRATION_MODULES={}):
            loader = MigrationLoader(None)
        state = loader.project_state(
            [('pwanimate', '0039_memory_enabled_by_default')]
        )

        implicit = self._create_pref(self.implicit)
        explicit = self._create_pref(self.explicit, revision=1)
        automatic = self._create_pref(
            self.automatic,
            revision=1,
            automatic_extraction=True,
            automatic_enabled_at=timezone.now(),
        )
        with_fact = self._create_pref(self.with_fact)
        SparkPersonalMemory.objects.create(
            user=self.with_fact,
            text='I prefer concise explanations',
            status='approved',
        )
        with_cutoff = self._create_pref(
            self.with_cutoff,
            extraction_cutoffs={'calculus': timezone.now().isoformat()},
        )
        reset = self._create_pref(self.reset, reset_at=timezone.now())

        state = self._apply_migration(state)

        implicit.refresh_from_db()
        self.assertIs(implicit.enabled, False)
        self.assertEqual(implicit.consent_version, 0)
        self.assertEqual(implicit.revision, 0)

        for preserved in (explicit, automatic, with_fact, with_cutoff, reset):
            preserved.refresh_from_db()
            self.assertIs(preserved.enabled, True)
            self.assertEqual(preserved.consent_version, 1)

        # Applying the same migration again must not re-enable or rewrite rows.
        state = self._apply_migration(state)
        implicit.refresh_from_db()
        explicit.refresh_from_db()
        self.assertIs(implicit.enabled, False)
        self.assertEqual(implicit.consent_version, 0)
        self.assertIs(explicit.enabled, True)
        self.assertEqual(explicit.consent_version, 1)
