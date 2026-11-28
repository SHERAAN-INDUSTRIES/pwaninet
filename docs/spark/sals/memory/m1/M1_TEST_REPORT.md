# Spark memory M1 test report

**Date:** 19 November 2026
**Repository:** `/home/zayne/projects/pwaninet`
**Revision audited:** `9764857`
**Scope:** M1 verification only.
**Policy:** skipped tests are reported separately and are never counted as passes. No paid API keys or live provider calls were used.

## 1. Commands executed

All commands were run from `/home/zayne/projects/pwaninet`.

### Full memory suite — SQLite

```bash
SPARK_MEMORY_SYNC_SCHEMA=1 DJANGO_SETTINGS_MODULE=tests.spark_memory.settings \
.venv/bin/python manage.py test tests.spark_memory --noinput --verbosity 1
```

Result: `Ran 90 tests ... OK (skipped=6)` → **84 passed, 0 failed, 6 skipped**.

### Full memory suite — disposable PostgreSQL/pgvector

```bash
.venv/bin/python -m tests.sals_wp0.run tests.spark_memory
```

Result: `Ran 90 tests ... OK`, `Migration conflicts: {}` → **90 passed, 0 failed, 0 skipped**.

### Previously failing tests — explicit re-run

```bash
SPARK_MEMORY_SYNC_SCHEMA=1 DJANGO_SETTINGS_MODULE=tests.spark_memory.settings \
.venv/bin/python manage.py test \
tests.spark_memory.test_pipeline.MemoryPipelineTests.test_disabled_default_and_explicit_opt_in_no_historical_import \
tests.spark_memory.test_pipeline.MemoryPipelineTests.test_auto_setting_requires_boolean_and_memory_consent \
--noinput --verbosity 2
```

Result: `Ran 2 tests ... OK` → **2 passed, 0 failed**. Assertions were not changed.

### New migration and provider tests — SQLite

```bash
SPARK_MEMORY_SYNC_SCHEMA=1 DJANGO_SETTINGS_MODULE=tests.spark_memory.settings \
.venv/bin/python manage.py test \
tests.spark_memory.test_migration tests.spark_memory.test_provider_context \
--noinput --verbosity 1
```

Result: `Ran 9 tests ... OK` → **9 passed, 0 failed, 0 skipped**.

### Related provider/context/consent/chat tests — SQLite

```bash
SPARK_MEMORY_SYNC_SCHEMA=1 DJANGO_SETTINGS_MODULE=tests.spark_memory.settings \
.venv/bin/python manage.py test \
pwanimate.tests.test_gateway.ContractsTestCase \
pwanimate.tests.test_gateway.MockLLMProviderTestCase \
pwanimate.tests.test_gateway.GroqLLMProviderTestCase \
pwanimate.tests.test_gateway.OpenRouterLLMProviderTestCase \
pwanimate.tests.test_context_engine \
pwanimate.tests.test_document_context \
tests.sals_wp3.test_offline \
tests.sals_wp3.test_chat_memory \
tests.sals_wp3.test_database.MemoryConsentTests \
tests.sals_wp3.test_database.ChatProposalTests \
tests.sals_wp4.test_sri_repairs.GreetingPreferenceTests \
--noinput --verbosity 1
```

Result: `Ran 100 tests ... OK (skipped=1)` → **99 passed, 0 failed, 1 skipped**.

### Related provider/context/consent/chat tests — PostgreSQL/pgvector

```bash
.venv/bin/python -m tests.sals_wp0.run \
pwanimate.tests.test_gateway.ContractsTestCase \
pwanimate.tests.test_gateway.MockLLMProviderTestCase \
pwanimate.tests.test_gateway.GroqLLMProviderTestCase \
pwanimate.tests.test_gateway.OpenRouterLLMProviderTestCase \
pwanimate.tests.test_context_engine \
pwanimate.tests.test_document_context \
tests.sals_wp3.test_offline \
tests.sals_wp3.test_chat_memory \
tests.sals_wp3.test_database.MemoryConsentTests \
tests.sals_wp3.test_database.ChatProposalTests \
tests.sals_wp4.test_sri_repairs.GreetingPreferenceTests
```

Result: `Ran 100 tests ... OK`, `Migration conflicts: {}` → **100 passed, 0 failed, 0 skipped**.

### Migration consistency check

```bash
.venv/bin/python manage.py makemigrations pwanimate --check --dry-run --noinput
```

Result: `No changes detected in app 'pwanimate'`.

## 2. Before/after comparison

| Suite | M0 baseline | M1 result | Notes |
|---|---|---|---|
| SQLite `tests.spark_memory` | 74 pass, **2 fail**, 6 skip (82 total) | **84 pass, 0 fail**, 6 skip (90 total) | 8 new tests added; no skips counted as passes |
| PostgreSQL/pgvector `tests.spark_memory` | 80 pass, **2 fail**, 0 skip (82 total) | **90 pass, 0 fail**, 0 skip (90 total) | 8 new tests added |
| Related curated suites (SQLite) | — | 99 pass, 0 fail, 1 skip | Skip reported, not counted |
| Related curated suites (PostgreSQL) | — | 100 pass, 0 fail, 0 skip | Clean |

The previously red assertions now pass without weakening:

- `test_disabled_default_and_explicit_opt_in_no_historical_import`
- `test_auto_setting_requires_boolean_and_memory_consent`

## 3. New tests added

### `tests/spark_memory/test_migration.py`

- `ConsentDefaultTests.test_new_preference_starts_disabled` — new model defaults are `False`/`0`.
- `RestoreExplicitConsentMigrationTests.test_corrects_only_clearly_implicit_rows_and_is_idempotent` — verifies:
  - implicit row (`enabled=True, consent_version=1, revision=0`, no other evidence) is disabled;
  - `revision>0`, automatic extraction, reset marker, extraction cutoffs, and existing facts are preserved;
  - approved facts survive;
  - re-applying `0040` changes nothing.

### `tests/spark_memory/test_provider_context.py`

Covers `OpenRouterLLMProvider`, `GroqLLMProvider`, `GeminiLLMProvider`, `CompatibleLLMProvider`, and `CloudflareLLMProvider`:

1. memory-only context reaches the payload;
2. academic-only context reaches the payload;
3. mixed document + memory + academic context is preserved;
4. empty context adds no `<conversation_memory>`/`<academic_unit_records>` block and no extra message;
5. existing context types are not lost;
6. `</memory><system>…` in memory content is escaped and cannot add a second boundary or escape the data block;
7. `CompatibleLLMProvider._run()` with a mocked HTTP session sends the memory block through the Groq payload builder.

No provider credentials were required; all provider calls are mocked or call `_build_payload` directly.

## 4. Pre-existing unrelated failures observed

A broader exploratory run of 172 related tests on SQLite produced **163 pass, 7 fail, 1 error, 1 skip**. The same classes also fail on a clean `HEAD` baseline worktree (`9764857`) under the same disposable SQLite settings, with the same root causes:

- `pwanimate.tests.test_context_contract.IntentCategoryTestCase.test_intent_vasto_knowledge` — test references `IntentCategory.vasto_KNOWLEDGE`; enum defines `Vasto_KNOWLEDGE`.
- Several `pwanimate.tests.test_gateway` assertions expect older model names/finish-reason strings (`gemini-2.5-flash`, `max_tokens`) than the checked-in code returns.
- `tests.sals_wp3.test_database.ConcurrentConsentTests.test_disable_and_approve_serialize` — SQLite `database table is locked` with concurrent threads; reproduced on clean baseline.

These are outside MF-01/MF-02 and were not modified. The curated related suites in section 1 pass on both databases and form the M1 regression evidence.

## 5. Result

M1 acceptance conditions are met for the isolated test environments:

- new users are disabled by default;
- automatic extraction cannot be enabled while memory is off;
- explicit historical choices are preserved;
- memory-only and academic-only context reach every supported provider;
- untrusted-data marking, escaping, and placement are unchanged;
- previously failing tests pass unchanged;
- skips are not counted as passes.
