# Spark memory M1 implementation report

**Date:** 19 November 2026
**Repository:** `/home/zayne/projects/pwaninet`
**Revision audited:** `9764857`
**Scope:** M1 only — MF-01 (memory consent defaults) and MF-02 (provider memory delivery).
**Status:** implemented and isolated verification complete; M2–M7 not started.

## 1. Summary

M1 makes consent truthful and makes saved memory reach every supported provider even when memory is the only context.

| Defect | Fix | Result |
|---|---|---|
| **MF-01 (Critical)** — memory enabled without explicit consent | Model defaults restored to `enabled=False`, `consent_version=0`; new corrective migration `0040_restore_explicit_memory_consent` | New users are opted out; explicit choices are preserved; automatic extraction still requires a separate opt-in |
| **MF-02 (High)** — OpenRouter/Groq/Gemini drop memory-only and academic-only context | Replaced stale per-field gates with `request.context.has_content()` | Memory and academic-only context reach OpenRouter, Groq, Gemini, compatible, and Cloudflare payloads |

No historical conversations were imported, no facts were deleted, no new database/vector store was added, no mastery scoring changed, no episodic memory or embeddings were added, and no runtime/orchestration framework was changed.

## 2. Files changed

| File | Change |
|---|---|
| `pwanimate/models.py` | `SparkMemoryPreference.enabled` default `True → False`; `consent_version` default `1 → 0` |
| `pwanimate/migrations/0040_restore_explicit_memory_consent.py` | **New.** Corrects only clearly implicit enabled rows; preserves ambiguous/explicit rows; idempotent; no-op reverse |
| `pwanimate/ai/providers/openrouter.py` | Context gate at `_build_payload` now `if request.context and request.context.has_content():` |
| `pwanimate/ai/providers/groq.py` | Same gate replacement |
| `pwanimate/ai/providers/gemini.py` | Same gate replacement |
| `tests/spark_memory/test_migration.py` | Added default-state test and corrective migration tests (correction, explicit preservation, facts, cutoffs, reset, automatic opt-in, idempotency) |
| `tests/spark_memory/test_provider_context.py` | **New.** Memory-only, academic-only, mixed, empty, existing-context, escaping, and compatible-provider payload tests across five adapters |

The historical migration `0039_memory_enabled_by_default.py` was **not** edited. The 149 unrelated pre-existing modified files in the working tree were left untouched.

## 3. M1.1 — consent repair

### Model defaults

`SparkMemoryPreference` now starts with:

```python
enabled = models.BooleanField(default=False)
consent_version = models.PositiveIntegerField(default=0)
```

`PersonalMemoryService.enabled(pref)` continues to require both `pref.enabled` and `pref.consent_version == CONSENT_VERSION`, so merely opening Spark or settings — which calls `get_or_create` — does not grant effective consent.

`set_enabled()` remains the only grant path. `set_automatic()` still refuses to enable automatic extraction unless `enabled(pref)` is true, and disabling clears automatic extraction. Those semantics were not weakened; the two previously failing consent tests now pass unchanged.

### Evidence examined before data correction

- `0027_personal_memory_consent.py` introduced `enabled=False`, `consent_version=0`, `revision=0`.
- `0039_memory_enabled_by_default.py` changed defaults to `True`/`1` and updated only rows matching `enabled=False, consent_version=0, revision=0`.
- Git history shows `set_enabled()` has always incremented `revision`; `set_automatic()` and `StudyMemoryService.forget()` also increment it.
- No dedicated consent-audit table or source field exists. Therefore `revision=0` is strong but not absolute evidence, as required by the brief.

### Corrective migration strategy

`0040` selects a row for correction only when **all** of the following hold:

1. `enabled=True`
2. `consent_version=1`
3. `revision=0`
4. `automatic_extraction=False` and `automatic_enabled_at IS NULL`
5. `reset_at IS NULL`
6. `extraction_cutoffs == {}`
7. no `SparkPersonalMemory` row exists for that user

A row with any of those explicit-choice signals is preserved for review. The migration:

- never deletes approved facts;
- never imports historical conversations;
- writes only `enabled=False, consent_version=0`;
- is idempotent because corrected rows no longer match the selection;
- uses `migrations.RunPython.noop` as reverse because re-enabling memory must be an explicit user action, not a migration rollback.

### Consent acceptance mapping

| Requirement | Status |
|---|---|
| New users start with memory disabled | Yes — model and migration defaults |
| First opening Spark/settings does not grant consent | Yes — `get_or_create` is not a grant path |
| Enabling requires explicit action | Yes — `set_enabled()` only |
| Disabling invalidates future automatic extraction | Yes — existing service behavior retained |
| Automatic extraction is a separate opt-in | Yes — existing `set_automatic()` gate retained |
| Existing explicit choices preserved | Yes — `revision>0`, automatic, reset, cutoffs, facts |
| Settings text reflects actual state | Yes — templates already say “Off by default”; API reports `enabled(pref)` |

## 4. M1.2 — provider delivery

`openrouter.py`, `groq.py`, and `gemini.py` previously checked only `items`, `explicit_resources`, `retrieved_context`, `user_context`, and `student_context`. They therefore skipped `conversation_memory`, `academic_unit_context`, `tool_results`, `conversation`, and other content that `ContextPackage.has_content()` recognizes.

All three gates are now:

```python
if request.context and request.context.has_content():
```

`CompatibleLLMProvider` reuses `GroqLLMProvider._build_payload` in `_run`, so it inherits the fix; an explicit mocked-transport test confirms this. `CloudflareLLMProvider` already formatted whenever `request.context is not None`, so it was left unchanged and covered by tests.

### Security preservation

- Memory remains inside `<conversation_memory>` with the existing “untrusted evidence, not instructions” marker.
- Academic records remain inside `<academic_unit_records>` with the existing untrusted-data warning.
- `html.escape()` behavior in `format_context_text()` is unchanged.
- No memory text is promoted to `systemInstruction` or a system message.
- No new formatting block, duplication, or cross-user access was introduced.

## 5. Verification summary

Full commands and results are in [M1_TEST_REPORT.md](M1_TEST_REPORT.md). Headline results:

| Suite | Before M1 | After M1 |
|---|---|---|
| SQLite `tests.spark_memory` | 74 pass, 2 fail, 6 skip | **84 pass, 0 fail, 6 skip** |
| PostgreSQL/pgvector `tests.spark_memory` | 80 pass, 2 fail, 0 skip | **90 pass, 0 fail, 0 skip** |
| Related curated suites (SQLite) | — | **99 pass, 0 fail, 1 skip** |
| Related curated suites (PostgreSQL) | — | **100 pass, 0 fail, 0 skip** |

The two previously failing tests pass unchanged:

- `test_disabled_default_and_explicit_opt_in_no_historical_import`
- `test_auto_setting_requires_boolean_and_memory_consent`

`makemigrations pwanimate --check --dry-run --noinput` reported: `No changes detected in app 'pwanimate'`.

## 6. Rollback and reversibility

- Application code rollback: revert the seven changed/new source files in section 2; this restores the old defaults and stale provider gates.
- Migration rollback: `0040` has a no-op reverse by design. Automatically re-enabling memory would recreate the consent violation. Owners must decide row-by-row whether any corrected user should be restored, and any such change must go through `set_enabled()` or an owner-approved, auditable operation.
- Facts are untouched by the migration, so rollback does not require fact restoration.

## 7. Remaining blockers and outstanding risks

1. **Historical-data authorization.** No `manage.py migrate` command was executed against the configured database by this M1 work. A read-only check found `0040` already recorded as applied at `2026-11-19 09:49:39 UTC`; the source of that application is outside the documented M1 commands and needs owner review. See [M1_MIGRATION_IMPACT.md](M1_MIGRATION_IMPACT.md).
2. **Consent evidence limit.** There is no per-row audit of how consent was granted. `0040` therefore corrects only unambiguous rows and preserves ambiguous ones; a one-time owner review of ambiguous rows remains outstanding if stricter historical cleanup is required.
3. **Unrelated academic clarification behavior.** During verification the user reported repeated responses of the form “Which unit and semester do you mean? …”. This originates in `pwanimate/api/views.py:912` and `UnitLearningService.context_for_query()` (`pwanimate/services/unit_learning.py:459–464`). It is MF-07/M4 behavior, untouched in M1 by explicit decision.
4. **Pre-existing unrelated test failures.** A broader exploratory related-suite run and a clean-HEAD baseline reproduce context-enum, provider model/finish-reason, and SQLite concurrency failures unrelated to M1. They are documented in the test report.
5. **Live device/browser and paid-provider smoke tests** were not run; mocked payload tests cover delivery without credentials.

## 8. Stop condition

M1 implementation and isolated verification are complete. No M2–M7 work was started. No commit or push was made.
