# Spark memory architecture audit (M0)

**Date:** 19 November 2026
**Repository:** `/home/zayne/projects/pwaninet`
**Revision audited:** `9764857` (`2026-11-17T20:17:04+03:00`, "Polished Vasto UI")
**Scope:** Spark inside Vasto/PwaniNet only. Vasto Workspaces and Zane are out of scope.
**Mode:** audit only. No application code, migration, configuration, or data was changed. No commit or push was made.

The working tree had 149 unrelated modified files at audit time (mostly academic-workspace templates and `AGENTS.md`). `git status --short` reported **no modifications** to any memory-relevant file under `pwanimate/models.py`, `pwanimate/services/`, `pwanimate/api/`, `pwanimate/tools/`, `pwanimate/context/`, `pwanimate/ai/providers/`, `pwanimate/migrations/0039_memory_enabled_by_default.py`, `pwanimate/templates/pwanimate/settings/`, `static/js/pwanimate/pwanimate-chat.js`, `static/js/spark-study-desk.js`, or `tests/spark_memory/`. The evidence below therefore describes the checked-in code at `9764857`.

Companion documents:

- [Failure analysis](MEMORY_FAILURE_ANALYSIS.md)
- [Test report](MEMORY_TEST_REPORT.md)
- [Implementation plan](MEMORY_IMPLEMENTATION_PLAN.md)

---

## 1. Verdict

**Memory health: amber / at risk. The core is real, but the product contract is not yet true.**

The owner-approved personal-fact store is well built for a first phase: it is owner-scoped, versioned, approval-gated, auditable, durable across conversation deletion, and protected by transaction locks and an outbox. The dedicated suite exercises those properties and most of them pass on both SQLite and PostgreSQL.

The defects are at the boundaries:

1. **Consent is inverted.** Memory is enabled by default in the model and migration `0039` re-enabled untouched users. Two tests that encode the intended "off by default" contract fail on both databases. The settings copy still says "Off by default".
2. **Saved memory can fail to reach the model.** The OpenRouter, Groq, Gemini, and compatible adapters gate context injection on a field list that omits `conversation_memory` and `academic_unit_context`. A conversational turn whose only context is memory is silently sent without it.
3. **There is no episodic memory.** Digests are a legacy dead table, `StudyMemoryService.refresh` is a no-op returning `False`, the message-embedding task is a no-op, and no code reads digests. Cross-conversation recall is fact-based only.
4. **"Semantic" retrieval is lexical in practice.** The vector path is off by default, no code writes `SparkPersonalMemory.embedding`, there is no pgvector index, and the live database has zero embedded personal facts.
5. **Academic memory works, but attribution is brittle.** Detection is anchored regex plus a hand-maintained topic list, eligibility depends on current term dates and semester binding, and a cancelled consent suppresses re-proposal for the rest of that conversation.

This is not a failed subsystem. It is a sound owner-approved fact store with an overstated product surface. The highest-value repair is to make consent truthful and make approved memory reliably arrive at the model before adding capability.

---

## 2. Scope and method

### 2.1 In scope

- `pwanimate` chat, memory, academic-continuity, dispatch, provider-adapter, context, and settings code.
- Spark memory frontend in `static/js/pwanimate/pwanimate-chat.js` and `static/js/spark-study-desk.js`.
- Migrations that define the memory consent and schema baseline.
- `tests/spark_memory/`, `tests/spark_r4/`, `tests/sals_wp3/`, `tests/sals_academic_continuity/`, `tests/sals_03_wp1/`, `tests/sals_03_wp2/`.
- Read-only aggregate queries against the repository's configured development database.

### 2.2 Out of scope

- Vasto Workspaces, Zane, and non-Spark product domains.
- Production-user incident records, private memory text, and private conversation text. Only aggregate counts were read.
- Deployed feature flags, production infrastructure, real provider calls, and real-device browser behaviour.

### 2.3 Method

1. Static trace of every write, read, consent, deletion, retry, and injection path.
2. Disposable test runs with the repository's SQLite memory settings and its disposable PostgreSQL/pgvector runner.
3. Read-only aggregate queries for current state (no fact text inspected).
4. Three focused runtime probes (context gate, lexical overlap, preference phrasing) recorded in the test report.
5. Cross-check of tests against the behaviour they claim to prove.

### 2.4 Evidence limits

- Static source inspection proves code paths, not deployed configuration.
- A passing test proves the tested branch on the tested database, not live provider or browser behaviour.
- No memory feature flag, Celery worker, Celery beat process, or production database was exercised.
- Live browser and device UI behaviour is **unverified**.
- Real LLM/provider behaviour is **unverified**.

---

## 3. System context

Spark memory is not a separate service or database. It reuses the existing Django app, PostgreSQL/pgvector, Celery, conversation tables, enrollment tables, and the AI gateway.

```mermaid
flowchart TD
  U["Student chat / settings"] --> API["pwanimate API<br/>chat, MemoryView, academic actions"]
  API --> PROP["Deterministic preference proposal<br/>tools/domain/memory.py"]
  API --> UNIT["Academic detection and consent<br/>services/unit_learning.py"]
  API --> CONV["Conversation persistence<br/>services/conversation.py"]
  CONV --> OUT["Durable outbox<br/>SparkMemoryDispatch"]
  OUT --> WORK["Celery docs_queue"]
  WORK --> EXT["PersistentMemoryService.extract"]
  PROP --> FACT["SparkPersonalMemory<br/>owner-approved facts"]
  EXT --> FACT
  UNIT --> ACAD["SparkUnitLearningRecord / Activity<br/>TeachingTurn / ConceptEvidence"]
  FACT --> RET["PersistentMemoryService.retrieve"]
  ACAD --> ACTX["UnitLearningService.safe_context"]
  RET --> CTX["ContextPackage"]
  ACTX --> CTX
  CTX --> GW["AI gateway"]
  GW --> P1["OpenRouter"]
  GW --> P2["Groq / compatible"]
  GW --> P3["Gemini"]
  GW --> P4["Cloudflare / mock"]
```

### 3.1 Key components

| Component | Responsibility | Entry point |
|---|---|---|
| Chat turn | Persists user/assistant messages, proposes preferences, retrieves memory | `pwanimate/api/views.py` chat flow |
| Personal memory service | Consent, propose, approve, edit, revoke, delete, recall | `pwanimate/services/personal_memory.py` |
| Persistent memory service | Extraction grammar, lexical/vector retrieval, ranking, budget | `pwanimate/services/persistent_memory.py` |
| Durable dispatch | Outbox, lease, retry, recovery, receipt | `pwanimate/services/memory_dispatch.py` |
| Academic continuity | Enrollment eligibility, consent, activities, context | `pwanimate/services/unit_learning.py` |
| Context formatting | Untrusted XML blocks for memory and academic records | `pwanimate/context/types.py` |
| Provider adapters | Convert `ContextPackage` into provider messages | `pwanimate/ai/providers/*.py` |
| Settings UI | Enable/disable, automatic extraction, approve/edit/delete | `pwanimate/templates/pwanimate/settings/partials/study_content.html`, `static/js/spark-study-desk.js` |
| Chat approval UI | Pending proposal cards and notices | `static/js/pwanimate/pwanimate-chat.js` |

---

## 4. Memory taxonomy

Spark uses one physical fact table for personal and academic self-report facts, and separate academic models for learning records, activities, teaching turns, and concept evidence. "Episodic" exists as a category label but not as a working memory system.

### 4.1 Owner-approved personal facts

**Model:** `SparkPersonalMemory` (`pwanimate/models.py:1495`).

| Property | Implementation | Evidence |
|---|---|---|
| Ownership | `user` FK, all reads filtered by owner | `models.py:1498`; `personal_memory.py:101-107`, `170-182` |
| Text bound | 1–1000 characters, normalised whitespace | `personal_memory.py:97`, `100` |
| Status | `proposed`, `approved`, `rejected`, `revoked`, `superseded` | `models.py:1501-1504` |
| Category | `semantic`, `episodic`, `learning` | `models.py:1505-1506` |
| Version | Optimistic concurrency on edit/approve | `models.py:1516`; `personal_memory.py:122` |
| Active uniqueness | Unique `(user, fingerprint)` where approved and non-empty | `models.py:1526-1527` |
| Source durability | `source_message` and `source_conversation` use `SET_NULL` | `models.py:1512`, `1519` |
| Embedding | 768-dim `VectorField`, nullable | `models.py:1514` |
| Consent revision | Fact records the preference revision at creation | `models.py:1517`; `personal_memory.py:113` |

State transitions:

```text
propose -> proposed
proposed --approve--> approved
proposed --reject--> rejected (text cleared)
approved --revoke--> revoked
approved --supersede--> superseded
any --delete--> deleted
edit(approved) -> proposed, fingerprint/embedding cleared, approval required again
```

The transition logic is in `PersonalMemoryService.change` (`personal_memory.py:115-167`) and is serialised by `select_for_update` on the preference row (`:119-120`).

### 4.2 Automatically extracted academic self-reports

**Same model, different writer:** `PersistentMemoryService.extract` (`pwanimate/services/persistent_memory.py:218-272`).

- Requires `enabled(pref)` **and** `pref.automatic_extraction` **and** an exact consent revision **and** a non-null `automatic_enabled_at` (`persistent_memory.py:224-227`).
- Only processes explicit first-person academic statements from a fixed topic vocabulary (`persistent_memory.py:1-7`, `TOPICS` at `:25-33`).
- Stores facts with `status='approved'`, `automatic=True`, `purpose='academic_learning'` (`persistent_memory.py:260-264`). There is no per-fact approval for these rows.
- Supersedes older automatic facts with the same `memory_key` (`persistent_memory.py:265-269`).
- Refuses to overwrite an owner correction (`:250-252`) or resurrect a revoked/rejected topic (`:253-255`).
- Uses a durable receipt per source message (`SparkMemoryExtraction`, `models.py:1533`).

This is an explicitly opt-in academic self-report channel, but the settings copy says "Spark only reuses facts you individually approve" (`study_content.html:8`, `:38`). That statement is false whenever automatic extraction is on. See MF-06.

### 4.3 Academic learning records

Academic memory is independent of personal-memory consent (`models.py:1542` comment).

| Model | Purpose | Evidence |
|---|---|---|
| `SparkAcademicTrackingPreference` | `ask` / `automatic` / `disabled`, revisioned | `models.py:1541-1549` |
| `SparkUnitLearningRecord` | Immutable snapshot of a real enrollment + term | `models.py:1551-1585` |
| `SparkUnitActivity` | Consented, attributed study/difficulty/self-report span | `models.py:1588-1619` |
| `SparkTeachingState` / `SparkTeachingTurn` | Teaching session continuity | `pwanimate/teaching_models.py:11`, `:44` |
| `SparkUnitConcept` / `SparkConceptEvidence` | Concept mastery with evidence verification | `pwanimate/mastery_models.py:15`, `:106-127` |

Only `evidence.verification='verified'` may move mastery. Self-reports are not assessed mastery. This separation is sound.

Academic retrieval is query/unit-scoped, not transcript-wide: `UnitLearningService.context_for_query` returns named units, a resolved recent-learning unit, or a clarification request, and never performs broad transcript recall (`unit_learning.py:429-478`).

### 4.4 Episodic / continuity memory

**Status: not implemented.**

| Claimed capability | Reality | Evidence |
|---|---|---|
| Conversation digests | `SparkConversationDigest` exists, but no code creates or reads it; it is only deleted on forget | `models.py:1166-1173`; `study_memory.py:56-67`; repository-wide grep finds no read path |
| Welcome continuity | Returns a generic greeting and `memory=False` | `study_memory.py:51-53`; `api/study_assistant.py:101-106` |
| Transcript embedding | Celery task is a permanent no-op | `tasks/conversation_memory.py:16-18` |
| Raw transcript recall | Deliberately disabled | `api/study_assistant.py:33-35` (`raw_conversation_recall_enabled: False`) |
| "What did we do last time" | Works only for approved facts and authorized academic records, via `is_recent_learning_recall` and unit context | `services/recall_intent.py`; `persistent_memory.py:147-155`; `unit_learning.py:445-456` |

The live development database had 44 digest rows, but no current code path writes new ones. Even the `spark_memory` backfill management command is inert because it calls `StudyMemoryService.refresh`, which returns `False` (`pwanimate/management/commands/spark_memory.py:16-20`; `study_memory.py:44-48`). See MF-03.

---

## 5. Write paths

### 5.1 Deterministic chat preference proposal

On every chat turn, before the orchestrator runs, the API calls `propose_from_message` (`api/views.py:753-758`). It does not depend on LLM tool selection.

`tools/domain/memory.py`:

- Six allowlisted preferences only: concise/detailed, bullet points/paragraphs, English/Kiswahili (`:11-17`).
- `stated_preference` requires the message to start with `I prefer`, `I would prefer`, `please use`, `use`, or `keep`, then parses `and`-separated clauses (`:22-45`).
- Rejects conflicting pairs and more than two new preferences.
- Rechecks owner, source message role, feature flag, enabled consent, duplicate/rejected state, and rate limit under a row lock (`:53-76`).
- Rate limit: no other fact created in the last 24 hours, and at most two facts total from the same source (`:69-73`).
- Creates a `proposed` fact only. It never approves.

### 5.2 Manual proposal

`MemoryView.post` (`api/study_assistant.py:39-46`) accepts 1–1000 characters, an optional owned source message, and a category. It enters the same state machine. The settings form uses this path (`spark-study-desk.js:20-78`). It is disabled in the UI when memory is off (`spark-study-desk.js:63`).

### 5.3 Automatic extraction

`ConversationService.persist_user_message` schedules the legacy embedding task after commit and calls academic processing synchronously (`conversation.py:222-233`). Assistant completion schedules extraction (`conversation.py` queue path; `persistent_memory.py:273-280`).

The durable path is:

1. `schedule(message, revision)` creates or reuses `SparkMemoryDispatch` (`memory_dispatch.py:29-90`).
2. `dispatch(job_id)` claims the row under `select_for_update`, increments attempts, sets a 300-second lease and claim token, then publishes to `docs_queue` (`memory_dispatch.py:107-142`).
3. `process(job_id, token)` verifies the token and lease, marks `processing`, and calls `PersistentMemoryService.extract` inside a transaction (`memory_dispatch.py:144-183`).
4. Receipt, facts, and completion commit together. A crash rolls all back (`memory_dispatch.py:167-174`).
5. `recover()` re-dispatches due pending jobs and expired leases; Celery beat runs it every 60 seconds (`memory_dispatch.py:186-197`; `pwaninet/settings/base.py:516-522`).

### 5.4 Academic tracking

`UnitLearningService.process_message` detects eligible enrollments, checks independent tracking consent, proposes `PendingAction.ACTION_TRACK_UNIT`, and on approval creates a learning record and activity (`unit_learning.py:314-377`). Pending consent expires after 15 minutes (`actions.py:44`, `:139`).

---

## 6. Read paths

### 6.1 Personal fact retrieval

`ConversationMemoryService.search` delegates to `PersonalMemoryService.recall` (`conversation_memory.py:29-42`), which delegates to `PersistentMemoryService.retrieve` for non-empty queries (`personal_memory.py:170-173`).

`PersistentMemoryService.retrieve` (`persistent_memory.py:100-122`) and `_retrieve` (`:123-205`):

1. Requires an authenticated user and enabled consent (`:129-131`).
2. Requires non-empty query terms or a recent-learning cue (`:132-136`).
3. Caps results at 12 and token budget at 600 by default (`:137-141`).
4. Searches only `status='approved'` facts for that owner (`:142`).
5. Builds up to 16 `text__icontains` predicates (`:143-146`), returning at most 200 rows (`:157`).
6. Optionally merges vector matches when `SPARK_MEMORY_VECTOR_RETRIEVAL=True` (`:161-177`).
7. Ranks by 70% term overlap, 15% importance, 10% confidence, 5% freshness (`:178-190`).
8. Applies a token budget and records `last_accessed_at` (`:190-205`).
9. Catches all failures and returns `[]`; retrieval never breaks chat (`:117-121`).

Recent-learning queries bypass lexical matching and use saved learning/academic facts ordered by source or creation time (`:147-155`).

### 6.2 Academic context retrieval

`UnitLearningService.safe_context` wraps `context_for_query` and returns `[]` on error (`unit_learning.py:475-478`). It requires an academic tracking preference that is not `disabled`, selects only named or resolved units, caps records at 100, caps selected units at 3, and marks projections `read_only` (`unit_learning.py:433-474`).

### 6.3 Context formatting

`ContextPackage.format_context_text` emits:

- `<conversation_memory>` with an explicit untrusted-data warning and escaped content (`context/types.py:507-523`).
- `<academic_unit_records>` with escaped bounded JSON and an explicit untrusted-data warning (`context/types.py:525-532`).
- Other blocks (study context, explicit resources, retrieved context, attachments) in priority order.

Memory is injected into the **last user message**, not the system instruction. The system prompt treats it as untrusted evidence. This is the correct trust boundary.

### 6.4 Provider injection

`ContextPackage.has_content()` correctly returns true when only memory or academic context exists (`context/types.py:565-578`).

The OpenRouter, Groq, and Gemini adapters do **not** use `has_content()`. They gate on `items`, `explicit_resources`, `retrieved_context`, `user_context`, and `student_context` only:

- `pwanimate/ai/providers/openrouter.py:304-311`
- `pwanimate/ai/providers/groq.py:338-345`
- `pwanimate/ai/providers/gemini.py:303-310`

`CompatibleLLMProvider` reuses `GroqLLMProvider._build_payload` (`compatible.py:100-102`), so the same omission applies. Cloudflare uses `format_context_text()` whenever a context object exists and is not affected (`cloudflare.py:142-151`).

A pure conversational turn constructs a context package with memory only (`orchestrator/service.py:1565-1575`). On those turns, the three adapters drop memory. See MF-02.

---

## 7. Consent and owner control

### 7.1 Consent model

`SparkMemoryPreference` (`models.py:1155-1163`) stores:

- `enabled` — BooleanField, **default `True`** (`:1157`).
- `consent_version` — default `1` (`:1159`).
- `revision` — monotonic invalidation counter.
- `reset_at` — forget cutoff.
- `automatic_extraction` — default `False`.
- `automatic_enabled_at` — set only on explicit opt-in.
- `extraction_cutoffs` — per-topic deletion tombstones.

`enabled(pref)` requires both `enabled` and `consent_version == CONSENT_VERSION` (`personal_memory.py:24-25`).

### 7.2 Intended versus actual default

| Source | Says |
|---|---|
| Settings template | "Off by default" (`study_content.html:8`, `:38`) |
| Academic consent template | "Off by default" (`academic_memory_consent.html:3`) |
| Test contract | `assertFalse(pref.enabled)` after first use (`tests/spark_memory/test_pipeline.py:57-61`) |
| Test contract | Automatic extraction must return 400 when memory is off (`test_pipeline.py:431-438`) |
| Model | `enabled = BooleanField(default=True)` (`models.py:1157`) |
| Migration 0039 | Changes default to `True`, sets `consent_version=1`, and enables untouched rows (`0039_memory_enabled_by_default.py:9-13`, `:23-31`) |

The migration is explicit about its intent: "switched to memory-on so important conversations can be captured by default" (`0039:6-8`). That is a product decision that contradicts the consent contract encoded in tests and UI copy. Migration `0039_memory_enabled_by_default` is applied in the observed database (`django_migrations` contains it). See MF-01.

### 7.3 Owner controls

| Control | Path | Verified behaviour |
|---|---|---|
| Enable/disable | `PATCH /api/pwanimate/memory/` → `set_enabled` | Boolean validated; disabling clears automatic extraction; revision increments (`personal_memory.py:66-79`) |
| Automatic extraction | `PATCH` → `set_automatic` | Boolean validated; requires `enabled(pref)` (`personal_memory.py:81-92`) |
| Approve/reject | `PATCH` with `fact_id`, `action`, `version` | Consent revision and optimistic version checked (`personal_memory.py:135-160`) |
| Edit | `PATCH action=edit` | Text normalised; status returns to `proposed`; fingerprint/embedding cleared (`:125-134`) |
| Revoke | `PATCH action=revoke` | Status revoked; embedding cleared (`:161-163`) |
| Delete fact | `PATCH action=delete` or `DELETE /memory/<id>/` | Owner-scoped; academic topic tombstone recorded (`:34-51`, `:123-124`) |
| Forget all | `DELETE /api/pwanimate/memory/` | Deletes all personal facts, digests, and message embeddings; keeps transcripts and academic records (`study_memory.py:56-67`; `study_assistant.py:65-67`) |

### 7.4 Consent invalidation

- Disabling increments `revision` and clears automatic extraction, invalidating queued jobs (`personal_memory.py:66-79`; `persistent_memory.py:226`).
- Editing an approved fact returns it to `proposed`, requiring fresh approval (`personal_memory.py:125-134`).
- Deleting an academic topic records a cutoff so older queued work cannot resurrect it (`personal_memory.py:34-51`; `persistent_memory.py:243-245`).
- Forgetting bumps `reset_at` and revision, deletes facts/digests/embeddings, and blocks older source messages (`study_memory.py:56-67`; `persistent_memory.py:234-235`).

---

## 8. Runtime durability and runs

### 8.1 Durable extraction

- Outbox model: `SparkMemoryDispatch` (`pwanimate/memory_dispatch_models.py`).
- Lease: 300 seconds (`memory_dispatch.py:15`).
- Max attempts: 8 (`:14`).
- Wake slots: at most 2 concurrent local wake attempts (`:16`).
- Recovery: expired leases and due pending jobs are re-dispatched (`:186-197`), scheduled by beat every 60 seconds (`settings/base.py:516-520`).
- Receipt: one `SparkMemoryExtraction` per source message commits with the facts (`models.py:1533-1539`; `persistent_memory.py:238-239`).

The dedicated dispatch suite covers duplicate scheduling, broker failure backoff, ambiguous publish ack, duplicate delivery, worker crash, processing failure rollback, disabled/revoked consent, deleted messages, wrong owner, cutoff preservation, and operator requeue (`tests/spark_memory/test_dispatch.py`). Those tests pass except where noted.

### 8.2 Agent-run snapshots

A durable run snapshot includes `conversation_memory` (`agent_runs.py:10-11`). On resume, `agent_execution` recomputes personal memory and academic context from the run's query rather than replaying the snapshot (`agent_execution.py:187-190`).

Consequences:

- A paused run sees memory as it exists at resume time, not as it existed when paused.
- A fact deleted or edited between pause and resume changes the continuation.
- The snapshot field is effectively a cache, not a replay contract.

Tests currently assert refresh after deletion (`test_pipeline.py:325`), so this is an intentional or at least accepted behaviour. It still makes continuation non-deterministic and should be an explicit decision, not an accident. See MF-08.

### 8.3 Observed dispatch state

Read-only aggregate on the configured development database on 19 November 2026:

| Status | Count | Observation |
|---|---:|---|
| `completed` | 26 | Normal |
| `dispatched` | 2 | Leases expired 2026-11-13 23:43 and 23:45; still not recovered |
| `pending` | 1 | Created 2026-11-14 00:21; never dispatched |

This is consistent with a development environment where Celery beat/worker was not running. The code path is present and tested; the operational dependency is real. See MF-10.

---

## 9. Data model inventory

| Model | File/line | Role | Deletion behaviour |
|---|---|---|---|
| `SparkMemoryPreference` | `models.py:1155` | Consent, revision, automatic flag, cutoffs | Cascade with user |
| `SparkPersonalMemory` | `models.py:1495` | Personal/academic facts | Cascade with user; source refs `SET_NULL` |
| `SparkMemoryExtraction` | `models.py:1533` | Durable receipt per source message | Cascade with messages |
| `SparkConversationDigest` | `models.py:1166` | Legacy continuity digest (dead) | Cascade with conversation |
| `SparkAcademicTrackingPreference` | `models.py:1541` | Academic recall/consent mode | Cascade with user |
| `SparkUnitLearningRecord` | `models.py:1551` | Immutable enrollment/term snapshot | `RESTRICT` on enrollment/unit/term |
| `SparkUnitActivity` | `models.py:1588` | Attributed study/self-report span | Cascade with record; source refs `SET_NULL` |
| `SparkTeachingState` / `SparkTeachingTurn` | `teaching_models.py:11`, `:44` | Teaching continuity and receipts | Session-scoped |
| `SparkUnitConcept` | `mastery_models.py:15` | Concept and mastery state | Unit/record scoped |
| `SparkConceptEvidence` | `mastery_models.py:106` | Verified/unverified evidence | Concept scoped |
| `SparkMemoryDispatch` | `memory_dispatch_models.py` | Durable outbox and lease | Message-scoped |

Index coverage for the fact table is `(user, status, -updated_at)` (`models.py:1524`). There is no index on `embedding` and no ANN index in any migration. See MF-09.

---

## 10. Observed live state

Read-only aggregate queries, configured development database, 19 November 2026. No fact text or conversation text was read.

| Metric | Value |
|---|---:|
| Memory preference rows | 8 |
| Enabled preferences | 8 (100%) |
| Automatic extraction enabled | 2 |
| Personal facts, approved | 1 |
| Personal facts, proposed/rejected/revoked/superseded | 0 |
| Personal facts with embedding | 0 |
| Extraction receipts | 38 |
| Conversation digests | 44 (legacy; no read path) |
| Academic learning records | 4 |
| Unit activities | 1 |
| Dispatch completed | 26 |
| Dispatch dispatched (expired lease) | 2 |
| Dispatch pending | 1 |

Interpretation:

- The consent default is not theoretical. Every preference row in the observed database is enabled.
- The vector path is not merely disabled; it has no data to search.
- Academic records exist, but the unit-activity volume is low, so academic recall is sparse.
- Dispatch has stale rows, consistent with beat/worker not running in this environment.

---

## 11. Capability matrix

Status meanings:

- **Implemented and validated** — executable logic exists and the focused tests pass.
- **Implemented, defective** — the mechanism exists but a verified defect breaks the contract.
- **Partial** — mechanism exists with material limitations.
- **Not implemented** — no working mechanism found.
- **Unverified at runtime** — code exists but live/browser/provider behaviour was not exercised.

| Capability | Status | Evidence | Limitation |
|---|---|---|---|
| Owner-scoped personal facts | Implemented and validated | `models.py:1495`; `personal_memory.py:101-113`; isolation tests | None found in scope |
| Per-fact approval | Implemented and validated | `personal_memory.py:115-167`; UI `pwanimate-chat.js:8244+`, settings `spark-study-desk.js:34-60` | Automatic academic facts bypass it by design |
| Edit/revoke/delete | Implemented and validated | `personal_memory.py:115-167`; `MemoryDetailView` | Edit requires re-approval (correct) |
| Consent off-by-default | **Implemented, defective** | `models.py:1157`; `0039:9-13`; failing tests | MF-01 |
| Explicit automatic opt-in | Implemented and validated | `personal_memory.py:81-92`; `persistent_memory.py:226` | Existing users already enabled by migration |
| Deterministic preference proposal | Implemented and validated | `views.py:753-758`; `tools/domain/memory.py` | Only six allowlisted phrases |
| Proposal rate limiting | Implemented, defective | `tools/domain/memory.py:69-73` | Counts automatic/rejected facts; silent |
| Cross-conversation personal recall | Implemented and validated (lexical) | `persistent_memory.py:100-205` | Paraphrase/synonym misses |
| Semantic/vector recall | **Not operational** | `persistent_memory.py:161-177`; no embedding write path; 0 embedded facts | MF-04 |
| Memory context formatting | Implemented and validated | `context/types.py:507-523` | Injected as untrusted user content (correct) |
| Provider injection | **Implemented, defective** | `openrouter.py:305`; `groq.py:339`; `gemini.py:304` | MF-02 |
| Episodic continuity | **Not implemented** | `study_memory.py:44-53`; `tasks/conversation_memory.py:16-18` | MF-03 |
| Academic learning records | Implemented and validated | `models.py:1551-1619`; academic suites | Sparse live data |
| Academic attribution | Partial | `unit_learning.py:17`, `:32-36`, `:111-117` | MF-07 |
| Academic consent lifecycle | Implemented, fragile | `actions.py:44`, `:139`; `unit_learning.py:352` | MF-07 |
| Durable extraction | Implemented and validated | `memory_dispatch.py`; dispatch suite | Depends on beat/worker (MF-10) |
| Run snapshot replay | Partial | `agent_runs.py:10-11`; `agent_execution.py:187-190` | MF-08 |
| Proposal feedback in chat | Partial | `views.py:1023`; `pwanimate-chat.js:1023-1024` | Chat statuses not consumed (MF-05) |
| Forget all | Implemented and validated | `study_memory.py:56-67` | Keeps transcripts and academic records by design |
| Injection defence | Implemented and validated | `context/types.py:508-523`; escaping | No system-prompt promotion |

---

## 12. Architectural gaps and limits

### 12.1 Consent is a data-state problem, not just a default

Changing the model default alone does not fix existing rows. Migration `0039` already enabled untouched users. A corrective migration must identify rows that were enabled implicitly (enabled with `revision=0`) and restore them to disabled, unless the product owner explicitly chooses an opt-in-by-default policy. This is a legal/product decision, not an engineering one. See the owner blockers in the implementation plan.

### 12.2 "Semantic memory" is a label, not a capability

There is no embedding write path for `SparkPersonalMemory`. `personal_memory.py:133` and `:163` only clear embeddings. No task or migration populates them. Enabling `SPARK_MEMORY_VECTOR_RETRIEVAL` would still return zero semantic candidates because the filter requires `embedding__isnull=False` (`persistent_memory.py:168`). Even with data, there is no ANN index, so the query would scan.

### 12.3 Memory delivery is provider-dependent

Retrieval and formatting can be correct while the adapter drops the context. This is invisible to the orchestrator because no error is raised. Any test that only checks `conversation_memory` on the request, not the provider payload, will pass while live chat forgets.

### 12.4 Episodic memory is absent, not merely limited

The digest table and welcome API suggest a continuity feature. In reality, the digest writer is disabled, the reader does not exist, and the embedding task is a no-op. A user asking "what did we do last time" is served by approved facts and academic records only. This is acceptable if the product says so; it is not acceptable to claim episodic memory.

### 12.5 Academic attribution is a vocabulary and lifecycle problem

Detection combines an anchored "meaningful request" regex (`unit_learning.py:17`), a subject/topic lexicon (`:20-70`), enrollment/term eligibility (`:111-117`), and per-conversation consent (`:348-356`). Each is a potential silent failure:

- "Help with eigenvalues" does not match because the pattern requires `help me`, not `help with`.
- "What's an eigenvalue?" misses the `what is/are` branch because of the apostrophe.
- The linear-algebra lexicon has "equations of planes" but not the singular "equation of a plane".
- A semester with missing/incorrect dates makes every enrollment ineligible.
- A cancelled consent suppresses re-proposal in that conversation forever.
- Pending consent expires after 15 minutes.
- `is_recent_learning_recall` is a `fullmatch`, so "remind me what we covered yesterday" does not qualify.

### 12.6 Retrieval bounds are reasonable but coarse

200 lexical rows, 16 terms, 12 results, 600 tokens, 70% term-overlap weight. This is safe and cheap, but it favours recency and exact tokens. There is no stemming, synonym expansion, phrase matching, or evaluation set. The acceptance test uses overlapping academic vocabulary, so it does not prove paraphrase recall.

### 12.7 Memory is per-turn, not per-run

Memory is recomputed on resume (`agent_execution.py:187-190`). A durable run does not have a frozen memory view. This is fine for a fresh turn, but it makes a paused run's continuation depend on later edits.

### 12.8 Operational dependency is invisible in the product

Extraction depends on Celery beat. If beat is down, jobs sit in `pending`/`dispatched` with no user-visible signal. The observed development database has exactly that state. The outbox is durable, so no data is lost, but "memory will appear later" has no bound.

---

## 13. Trust and privacy boundaries

| Boundary | Implementation | Assessment |
|---|---|---|
| Owner isolation | Every fact query filters `user=request.user`; source messages are owner-checked | Sound; covered by tests |
| Cross-conversation source | `source_conversation` `SET_NULL`; approved fact survives conversation deletion | Intentional; covered by tests |
| Raw transcript recall | Disabled in API, task, and retrieval | Sound; explicit |
| Memory as instructions | Escaped and wrapped as untrusted evidence; injected into user message | Sound |
| Academic records | Unit/term-scoped; read-only projections; write authorization checked separately | Sound |
| Automatic extraction sensitivity | Fixed academic vocabulary; no free-form personal facts | Conservative |
| Deletion | Fact delete, topic cutoff, reset revision, receipt fencing | Strong |
| Forget-all | Deletes facts/digests/embeddings, keeps transcripts and academic records | Documented in response payload |
| Admin/ops access | Not audited | Out of scope |

Residual privacy risk is not cross-user leakage; it is **consent mismatch**: users who never opted in have memory enabled, and auto-extracted academic facts are approved without individual review.

---

## 14. Verification status

| Area | Status | Basis |
|---|---|---|
| Source architecture | Verified | Static trace of all cited files |
| Consent default defect | Verified | Source + failing tests on SQLite and PostgreSQL |
| Provider injection defect | Verified | Source + runtime gate probe (`has_content=True`, provider gate `False`) |
| Lexical paraphrase miss | Verified | Runtime term-overlap probe (zero overlap) |
| Preference phrasing miss | Verified | Runtime `stated_preference` probe |
| Personal fact lifecycle | Verified | Dedicated tests pass |
| Isolation and deletion | Verified | Dedicated tests pass |
| Academic records | Verified | 175 academic tests pass |
| Durable dispatch | Verified in tests; ops unverified | Dispatch suite passes; live beat/worker not exercised |
| Vector retrieval | Not operational | Source + zero embedded rows |
| Episodic memory | Not implemented | Source + no read path |
| Live browser/device UI | **Unverified** | Not exercised |
| Live provider/LLM calls | **Unverified** | Not exercised |
| Deployed feature flags | **Unverified** | Not inspected |
| Production user incidents | **Unverified** | No incident data inspected |

See [MEMORY_TEST_REPORT.md](MEMORY_TEST_REPORT.md) for exact commands, outputs, failures, and coverage gaps.
