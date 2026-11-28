# Spark memory test report (M0)

**Date:** 19 November 2026
**Repository:** `/home/zayne/projects/pwaninet`
**Revision:** `9764857` (`2026-11-17T20:17:04+03:00`)
**Purpose:** record exactly what was executed against Spark memory, what passed, what failed, what was skipped, and what the results do and do not prove.

No unexecuted test is reported as passed. Live browser, device, provider, and deployed-flag behaviour was not exercised and is marked **unverified**.

Companion documents:

- [Architecture audit](MEMORY_ARCHITECTURE_AUDIT.md)
- [Failure analysis](MEMORY_FAILURE_ANALYSIS.md)
- [Implementation plan](MEMORY_IMPLEMENTATION_PLAN.md)

---

## 1. Environment

| Item | Value |
|---|---|
| Host | Linux |
| Working directory | `/home/zayne/projects/pwaninet` |
| Python | 3.14.8 (`.venv/bin/python`) |
| Django | 6.1.2 |
| Node | v24.19.0 |
| SQLite settings | `tests.spark_memory.settings` |
| SQLite schema mode | `SPARK_MEMORY_SYNC_SCHEMA=1` |
| PostgreSQL runner | `python -m tests.sals_wp0.run` |
| PostgreSQL image | `pgvector/pgvector:pg15` (disposable container per run) |
| Frontend test | `node tests/spark/memory-approval.cjs` |
| Live DB | repository default settings (`pwaninet.settings.local`), read-only aggregates |

The WP0 runner strips inherited credentials and settings, starts a fresh `pgvector/pgvector:pg15` container on a random local port with a tmpfs data directory, creates an isolated role/database, and destroys the container afterward (`tests/sals_wp0/run.py:1-80`). It does not reuse the application, local, or production database.

---

## 2. Result summary

| # | Suite | Tests | Passed | Failed | Skipped | Result | Proves |
|---|---|---:|---:|---:|---:|---|---|
| 1 | `tests.spark_memory` on SQLite | 82 | 74 | 2 | 6 | **FAIL** | Core memory logic, except the two consent assertions |
| 2 | `tests.spark_memory` on PostgreSQL/pgvector | 82 | 80 | 2 | 0 | **FAIL** | Same failures; PostgreSQL-only concurrency/migration tests executed |
| 3 | `tests.sals_wp3.test_chat_memory` + `tests.spark_r4.test_recall_tools` | 30 | 29 | 0 | 1 | **PASS** | Chat memory integration and recall tool contracts |
| 4 | `tests.sals_academic_continuity` + `tests.sals_03_wp1` + `tests.sals_03_wp2` | 175 | 160 | 0 | 15 | **PASS** | Academic continuity, consent, mastery evidence |
| 5 | `node tests/spark/memory-approval.cjs` | 1 contract | 1 | 0 | 0 | **PASS** | Approval DOM contract (not live browser) |

**Overall:** the memory subsystem is testable and mostly healthy, but the suite is correctly red on the consent contract. A red suite is the expected outcome while MF-01 is unfixed.

Note on suite 2: the WP0 runner raises `RuntimeError: Isolated tests failed` when Django reports failures. The nonzero exit is caused by the two test failures, not by infrastructure. The container, migration check, and database probe succeeded.

---

## 3. Exact commands

### 3.1 SQLite memory suite

```bash
cd /home/zayne/projects/pwaninet
SPARK_MEMORY_SYNC_SCHEMA=1 \
DJANGO_SETTINGS_MODULE=tests.spark_memory.settings \
.venv/bin/python manage.py test tests.spark_memory \
  --noinput --verbosity 2
```

Observed tail:

```text
FAIL: test_auto_setting_requires_boolean_and_memory_consent
AssertionError: 200 != 400

FAIL: test_disabled_default_and_explicit_opt_in_no_historical_import
AssertionError: True is not false

Ran 82 tests in 25.948s

FAILED (failures=2, skipped=6)
```

Skipped tests (SQLite cannot exercise real row locks or the real migration path):

- `test_concurrent_dispatch_claim_and_duplicate_delivery`
- `test_revocation_serializes_with_fact_commit`
- `test_competing_preference_approvals_leave_one_current_value`
- `test_concurrent_redeliveries_commit_one_receipt_and_one_fact`
- `test_deletion_and_delayed_extraction_do_not_resurrect_topic`
- `test_revocation_and_extraction_leave_no_approved_topic`

### 3.2 PostgreSQL/pgvector memory suite

```bash
cd /home/zayne/projects/pwaninet
.venv/bin/python -m tests.sals_wp0.run tests.spark_memory
```

Observed tail:

```text
FAIL: test_disabled_default_and_explicit_opt_in_no_historical_import
AssertionError: True is not false

Ran 82 tests in 41.244s

FAILED (failures=2)
Isolated tests failed
```

Observed pre-run checks:

```text
PASS independent connections, conflicting row lock, commit visibility, rollback
Migration conflicts: {}
Found 82 test(s).
```

Because Django reports zero skips here, the six PostgreSQL-only concurrency/migration tests ran. Their passing is meaningful evidence that the row-lock and receipt design works on the target database engine.

### 3.3 Chat memory and recall tools

```bash
cd /home/zayne/projects/pwaninet
SPARK_MEMORY_SYNC_SCHEMA=1 \
DJANGO_SETTINGS_MODULE=tests.spark_memory.settings \
.venv/bin/python manage.py test \
  tests.sals_wp3.test_chat_memory \
  tests.spark_r4.test_recall_tools \
  --noinput --verbosity 1
```

Observed:

```text
Ran 30 tests in 5.114s

OK (skipped=1)
```

### 3.4 Academic continuity suites

```bash
cd /home/zayne/projects/pwaninet
SPARK_MEMORY_SYNC_SCHEMA=1 \
DJANGO_SETTINGS_MODULE=tests.spark_memory.settings \
.venv/bin/python manage.py test \
  tests.sals_academic_continuity \
  tests.sals_03_wp1 \
  tests.sals_03_wp2 \
  --noinput --verbosity 1
```

Observed:

```text
Found 175 test(s).

Ran 175 tests

OK (skipped=15)
```

The output also included local timing probes (`ACADEMIC_LOCAL_MS`, `WP2_LOCAL_BASELINE`), which are benchmarks, not pass/fail assertions.

### 3.5 Frontend approval contract

```bash
cd /home/zayne/projects/pwaninet
node tests/spark/memory-approval.cjs
```

Observed:

```text
PASS memory approval DOM: approve/reject/edit, repeated clicks, stale error, reload conversation scope, disable, opaque theme token
```

This is a DOM contract test, not a live browser or device test.

### 3.6 Read-only live aggregates

```bash
cd /home/zayne/projects/pwaninet
.venv/bin/python manage.py shell -c "
from django.db.models import Count
from pwanimate.models import (SparkMemoryPreference, SparkPersonalMemory,
  SparkMemoryExtraction, SparkConversationDigest, SparkUnitLearningRecord,
  SparkUnitActivity, SparkMemoryDispatch)
print('prefs', SparkMemoryPreference.objects.count())
print('prefs_enabled', SparkMemoryPreference.objects.filter(enabled=True).count())
print('auto_on', SparkMemoryPreference.objects.filter(automatic_extraction=True).count())
print('facts', dict(SparkPersonalMemory.objects.values_list('status').annotate(n=Count('id'))))
print('embedded', SparkPersonalMemory.objects.exclude(embedding=None).count())
print('receipts', SparkMemoryExtraction.objects.count())
print('digests', SparkConversationDigest.objects.count())
print('academic_records', SparkUnitLearningRecord.objects.count())
print('unit_activity', SparkUnitActivity.objects.count())
print('dispatch', dict(SparkMemoryDispatch.objects.values_list('status').annotate(n=Count('id'))))
"
```

Observed:

```text
prefs 8
prefs_enabled 8
auto_on 2
facts {'approved': 1}
embedded 0
receipts 38
digests 44
academic_records 4
unit_activity 1
dispatch {'completed': 26, 'dispatched': 2, 'pending': 1}
```

No fact text, conversation text, or user identity was read. This is state observation, not a test. Migration `0039_memory_enabled_by_default` is present in `django_migrations`, so the observed enabled rows are consistent with the applied migration, not a pre-migration database.

Stale dispatch detail (read-only):

```text
dispatched attempts 1 lease 2026-11-13 23:43:46+00:00 created 2026-11-13 23:38:46+00:00
dispatched attempts 1 lease 2026-11-13 23:45:07+00:00 created 2026-11-13 23:40:07+00:00
pending    attempts 0 lease None                      created 2026-11-14 00:21:32+00:00
now 2026-11-19 07:50:53+00:00
```

This is an operational observation consistent with beat/worker not running in that environment.

---

## 4. Failure detail

### 4.1 `test_disabled_default_and_explicit_opt_in_no_historical_import`

**File:** `tests/spark_memory/test_pipeline.py:57-66`
**Assertion:** `self.assertFalse(pref.enabled)` at `:61`
**Actual:** `True is not false`
**Databases:** SQLite and PostgreSQL

The test creates a user who has never opted in, exercises the memory path, and asserts the preference remains disabled. It does not. The test then verifies that enabling memory and automatic extraction does not import historical messages.

**What this proves:** the implementation contradicts the intended disabled-by-default contract. It does **not** prove historical import occurs; that part of the test is not reached because the first assertion fails.

### 4.2 `test_auto_setting_requires_boolean_and_memory_consent`

**File:** `tests/spark_memory/test_pipeline.py:431-440`
**Assertion:** `PATCH {'automatic_extraction': True}` returns `400` while memory is off at `:435`
**Actual:** `200 != 400`
**Databases:** SQLite and PostgreSQL

The service logic would raise `ValueError` when memory is disabled (`personal_memory.py:87`). The test fails earlier because memory is already enabled by default, so the request legitimately returns `200`.

**What this proves:** the consent default, not the automatic-setting validation, is the root cause. The subsequent assertions in the test are not reached.

### 4.3 Why both failures share one cause

Both failures are downstream of `enabled=True` and `consent_version=1` defaults plus migration `0039`. Fixing MF-01 should turn both green without weakening the tests.

---

## 5. Focused runtime probes

These are direct Python probes, not part of the Django test runner. They were executed to confirm behavioural findings without modifying data.

### 5.1 Provider context gate (MF-02)

```bash
.venv/bin/python manage.py shell -c "
from pwanimate.context.types import ContextPackage
ctx = ContextPackage(query='what did we cover last time', conversation_memory=[{
  'content':'Preferred response length: concise.','scope':'personal','category':'semantic',
  'score':1,'message_id':None,'conversation_id':None,'created_at':'2026-11-01'}])
gate = bool(ctx.items or ctx.explicit_resources or ctx.retrieved_context or
            getattr(ctx,'user_context',None) or getattr(ctx,'student_context',None))
print('has_content=', ctx.has_content(), 'provider_gate=', gate,
      'formatted_has_memory=', '<conversation_memory>' in ctx.format_context_text())
"
```

Observed:

```text
has_content= True provider_gate= False formatted_has_memory= True
```

**Proves:** `ContextPackage` can format the memory block, and `has_content()` is true, while the adapter gate is false. The memory would be dropped by the gate. It does **not** execute a real provider call.

### 5.2 Lexical paraphrase gap (MF-04)

```bash
.venv/bin/python manage.py shell -c "
from pwanimate.services.persistent_memory import terms
q='I need help with antiderivatives'
f='I struggle with integration by parts.'
print('query', sorted(terms(q)))
print('fact', sorted(terms(f)))
print('overlap', sorted(terms(q)&terms(f)))
"
```

Observed:

```text
query ['antiderivatives', 'help', 'need']
fact ['integration', 'parts']
overlap []
```

**Proves:** with lexical retrieval, a semantically related fact is not a candidate. It does **not** prove every paraphrase fails; it demonstrates the gap.

### 5.3 Preference phrasing (MF-05)

```bash
.venv/bin/python manage.py shell -c "
from pwanimate.tools.domain.memory import stated_preference
for s in ['I prefer concise answers.','Can you keep answers concise?','Please keep answers short.','I would prefer bullet points.']:
    print(repr(s), stated_preference(s,'concise'), stated_preference(s,'bullet points'))
"
```

Observed:

```text
'I prefer concise answers.' True False
'Can you keep answers concise?' False False
'Please keep answers short.' True False
'I would prefer bullet points.' False True
```

**Proves:** natural phrasings such as "Can you keep answers concise?" are not recognized as proposal-eligible. It does **not** test the full chat path.

---

## 6. What the passing tests prove

| Test group | Proves | Does not prove |
|---|---|---|
| `tests.spark_memory` (80/82 across both DBs) | Owner isolation, approval state machine, edit/revoke/delete, duplicate suppression, receipt fencing, retries, restart survival, token budget, injection escaping, source-conversation deletion survival, PostgreSQL row locks | Consent default, provider payload delivery, semantic recall, episodic recall, live browser |
| `tests.sals_wp3.test_chat_memory` | Chat memory integration contracts in the tested settings | Live provider routing or UI |
| `tests.spark_r4.test_recall_tools` | Recall tool shape, owner checks, academic read integration | Natural-language recall quality |
| Academic suites (175) | Enrollment eligibility, consent actions, activity attribution, mastery evidence, read-only academic context | Production term data, natural phrasing coverage |
| Frontend contract (1) | Approval DOM actions, repeated clicks, stale errors, conversation scoping, opaque theme token | Real browser rendering, accessibility, mobile, network failures |
| WP0 PostgreSQL runner | The suite runs on PostgreSQL 15 + pgvector with zero skips | Production database size, real concurrency load, index plans |

---

## 7. Not executed / blocked

The following were **not** executed. They must not be cited as passing.

| Area | Status | Reason |
|---|---|---|
| Full browser E2E of chat + approval + settings | **Not executed / unverified** | No browser/device harness was run |
| Mobile/responsive behaviour | **Not executed / unverified** | No device run |
| Live OpenRouter/Groq/Gemini calls | **Not executed / unverified** | No provider credentials or network calls |
| Live Cloudflare/mock provider routing | **Not executed / unverified** | No deployed configuration |
| Deployed feature flags (`SPARK_MEMORY_PROPOSALS_ENABLED`, `SPARK_MEMORY_VECTOR_RETRIEVAL`) | **Not executed / unverified** | No staging/production config inspection |
| Production Celery beat/worker health | **Not executed / unverified** | Only development DB aggregates were read |
| Production preference/fact aggregates | **Not executed / unverified** | Only the configured development DB was read |
| Vector retrieval end-to-end | **Not executable** | Zero embedded facts and no embedding write path |
| Episodic recall | **Not executable** | No implementation |
| Full `tests.sals_wp0` default suite | **Not executed** | Only the `tests.spark_memory` label was run on PostgreSQL |
| Full project test suite | **Not executed** | Out of scope and too broad for this audit |
| Load/concurrency beyond the WP0 tests | **Not executed** | No load generator |
| Migration rollback/forward on a production-like copy | **Not executed** | No production-like copy available |
| Security review of admin/ops access | **Not executed** | Out of scope |
| Real-user incident review | **Not executed / unverified** | No incident data inspected |

---

## 8. Coverage gaps

These gaps correspond directly to findings in the failure analysis.

| Gap | Related finding | Needed test |
|---|---|---|
| No provider-payload assertion for memory-only context | MF-02 | Build a `ContextPackage` with only `conversation_memory`; assert `<conversation_memory>` in each adapter payload |
| No academic-only context injection test | MF-02 | Same for `academic_unit_context` |
| No digest lifecycle or welcome continuity test | MF-03 | Create/read/delete a digest; assert welcome reflects it only with consent |
| No embedding write/backfill test | MF-04 | Approve a fact; assert embedding and model are set; simulate provider failure |
| No paraphrase/synonym recall test | MF-04 | Fixed evaluation set with expected recalls |
| No chat proposal status consumer test | MF-05 | Chat completion with `rate_limited` renders a notice |
| No rate-limit pollution test | MF-05 | Automatic academic fact must not block a preference proposal |
| No copy/behaviour consistency test | MF-06 | Assert settings text matches automatic-approval behaviour |
| No natural-language academic detection table | MF-07 | At least 20 phrasings across subjects |
| No consent re-ask/expiry test | MF-07 | Decline, change mind, new conversation, expiry |
| No run replay-versus-refresh contract test | MF-08 | Change memory between pause and resume; assert chosen semantics |
| No index/query-plan test | MF-09 | `EXPLAIN` on PostgreSQL with embeddings |
| No beat-registration/smoke test | MF-10 | Assert recovery schedule is registered and stale jobs drain |

---

## 9. Reproducibility notes

- The SQLite suite creates and destroys an in-memory test database. It does not touch the application database.
- The PostgreSQL suite creates a disposable container with a tmpfs data directory and destroys it. It does not reuse the existing `pwaninet-db-1` or any local database.
- The live aggregate commands are read-only `SELECT COUNT`/`GROUP BY` queries. They do not print fact text or conversation text.
- The runtime probes construct in-memory objects only; they do not write rows.
- The frontend contract test loads the approval module in Node; it does not open a browser.
- The repository contained an unrelated `spark_vector_e2e` Docker container at audit time. It was not inspected, modified, or removed.

---

## 10. Bottom line

- **Executed:** SQLite memory — 82 tests, 74 passed, 2 failed, 6 skipped. PostgreSQL memory — 82 tests, 80 passed, 2 failed, 0 skipped. Chat/recall — 30 tests, 29 passed, 1 skipped. Academic — 175 tests, 160 passed, 15 skipped. Frontend approval contract — 1 passed.
- **Executed and failing:** exactly two consent assertions, on both databases, both explained by MF-01.
- **Executed and confirming defects:** the provider gate probe, the lexical overlap probe, and the preference phrasing probe.
- **Skipped, not passed:** the six SQLite-only skips are concurrency/migration tests that ran on PostgreSQL instead. The 15 academic skips and 1 chat/recall skip were not executed and are not evidence of success.
- **Not executed:** live browser, device, provider, deployed flags, production data, vector retrieval, and episodic recall. These remain unverified and must not be reported as working.
