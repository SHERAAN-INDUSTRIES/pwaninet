# Spark memory implementation plan (M1–M7)

**Date:** 19 November 2026
**Repository:** `/home/zayne/projects/pwaninet`
**Revision audited:** `9764857`
**Scope:** Spark inside Vasto/PwaniNet only. Vasto Workspaces and Zane are out of scope.
**Status:** plan only. No milestone has been started. No code, migration, or configuration was changed.

This plan repairs the findings in [MEMORY_FAILURE_ANALYSIS.md](MEMORY_FAILURE_ANALYSIS.md) and preserves the architecture described in [MEMORY_ARCHITECTURE_AUDIT.md](MEMORY_ARCHITECTURE_AUDIT.md). It reuses the existing Django app, PostgreSQL/pgvector, Celery, embedding providers, and agent runtime. It introduces no new memory database, vector store, orchestration framework, or external service.

Companion documents:

- [Architecture audit](MEMORY_ARCHITECTURE_AUDIT.md)
- [Failure analysis](MEMORY_FAILURE_ANALYSIS.md)
- [Test report](MEMORY_TEST_REPORT.md)

---

## 1. Planning principles

1. **Truth before capability.** A smaller system that does what it says is better than a larger system that overclaims. Consent and delivery come before semantic search or episodic memory.
2. **Repair before rewrite.** The owner-approved fact store, outbox, academic records, and approval state machine are sound. Most work is validation, a narrow repair, or a missing edge.
3. **No silent failure.** Every new path must have a visible status, a log line, or a test. Memory must never fail chat, but it must not fail invisibly either.
4. **Consent is data, not copy.** A default, a migration, and a UI string must agree. Tests must encode the agreement.
5. **Bounded and owner-scoped.** Every read stays owner-scoped, every write stays approval-gated or explicitly opted in, and every query stays inside the existing token/time budgets.
6. **No new infrastructure.** Use PostgreSQL/pgvector, Celery, the existing embedding factory, and the existing gateway.

---

## 2. Milestone overview

| Milestone | Theme | Findings | Size | Depends on | Can run in parallel with |
|---|---|---|---|---|---|
| **M1** | Consent truth and memory delivery | MF-01, MF-02 | S | — | — |
| **M2** | Personal memory retrieval quality | MF-04, MF-09 | M | M1 | M4, M5 |
| **M3** | Episodic continuity decision and delivery | MF-03 | M/L | M1 | M2, M4 |
| **M4** | Academic attribution and consent lifecycle | MF-07 | M | M1 | M2, M5 |
| **M5** | Proposal UX and consent clarity | MF-05, MF-06 | S/M | M1 | M2, M4 |
| **M6** | Durable runtime semantics and operations | MF-08, MF-10 | S/M | M1 | M2, M4 |
| **M7** | Hardening, staging verification, rollout | Cross-cutting | M | M1–M6 | — |

**Recommended first milestone:** M1 only. It is small, it removes the two failing tests, it fixes the most serious trust defect, and it makes saved memory actually reach the model. Do not bundle M2–M6 into M1.

---

## 3. Existing capabilities: validate, repair, or build

| Capability | Action | Why | Evidence |
|---|---|---|---|
| Owner-scoped fact store | **Validate only** | Correct owner filters, versioning, uniqueness, and deletion behaviour | `models.py:1495-1530`; `personal_memory.py:101-167`; isolation tests pass |
| Approval/edit/revoke/delete state machine | **Validate only** | Consent revision, optimistic version, re-approval on edit all work | `personal_memory.py:115-167`; pipeline tests pass |
| Consent service (`enabled`, `set_enabled`, `set_automatic`) | **Repair default/migration** | Logic is correct; defaults and migration are wrong | `models.py:1157`; `0039:9-13`; failing tests |
| Durable outbox and receipts | **Validate only; repair ops** | Leases, retries, receipts, and crash recovery are tested; beat dependency is unmonitored | `memory_dispatch.py`; dispatch tests pass; MF-10 |
| Context formatting and injection defence | **Validate only** | Escaped, bounded, untrusted XML; no system promotion | `context/types.py:507-532`; injection test passes |
| Provider context delivery | **Repair** | Three adapters use a stale field gate | `openrouter.py:305`; `groq.py:339`; `gemini.py:304` |
| Lexical retrieval | **Validate; improve** | Bounded and safe, but no paraphrase/synonym support | `persistent_memory.py:143-157` |
| Vector retrieval | **Repair or de-scope** | No embedding write path, no index, zero live embeddings | `persistent_memory.py:161-177`; `personal_memory.py:133`, `:163`; MF-04 |
| Academic learning records and mastery evidence | **Validate only** | Immutable records, verified-evidence gate, read-only projections | `models.py:1551-1619`; `mastery_models.py:106-127`; academic suites pass |
| Academic detection/attribution | **Repair** | Anchored regex, exact lexicon, brittle eligibility and consent lifecycle | `unit_learning.py:17`, `:32-36`, `:111-117`, `:352` |
| Proposal generation | **Validate; repair rate limit and phrasing** | Deterministic and non-blocking, but narrow phrasing and over-broad limit | `tools/domain/memory.py:22-73` |
| Chat approval UI | **Validate; repair status handling** | Cards work; chat response statuses are not consumed | `pwanimate-chat.js:1023-1024`, `:8197-8247` |
| Settings UI | **Repair copy/state** | Works, but copy contradicts automatic approval and default | `study_content.html:8`, `:38`; `academic_memory_consent.html:3` |
| Episodic continuity | **Build or remove claim** | No working digest read/write path | `study_memory.py:44-53`; `tasks/conversation_memory.py:16-18`; MF-03 |
| Run snapshots | **Repair semantics** | Memory is recomputed on resume, not replayed | `agent_execution.py:187-190`; MF-08 |

---

## 4. M1 — Consent truth and memory delivery

**Goal:** a new user is genuinely opted out, and an approved fact that is retrieved is actually sent to the model.

**Findings:** MF-01 (Critical), MF-02 (High).

**Why first:** these are the two defects that make the product untrustworthy even when everything else works. Both are small and independently testable. M1 also turns the red suite green without weakening a test.

### 4.1 Work packages

#### M1.1 — Restore disabled-by-default consent

- Change `SparkMemoryPreference.enabled` default to `False` and `consent_version` default to `0` in `models.py` and a new migration.
- Add a corrective data migration for rows implicitly enabled by `0039`. Candidate discriminator: `enabled=True, revision=0` (explicit toggles increment `revision`). Confirm with the owner before running.
- Do not touch rows with `revision > 0`; those are explicit choices.
- Keep `set_enabled` as the only grant path.
- Align settings copy with the actual behaviour; if the copy is dynamic, render the real state.
- Preserve automatic extraction as a second explicit opt-in requiring `enabled(pref)`.

**Reuse:** existing preference model, `set_enabled`, `enabled()`, migration style.

**Do not:** add a new consent table, a new settings service, or a new feature flag for consent.

#### M1.2 — Deliver memory-only context

- Replace the field gate in `openrouter.py`, `groq.py`, and `gemini.py` with `request.context.has_content()`.
- Confirm `CompatibleLLMProvider` inherits the fix through `GroqLLMProvider._build_payload`; add an explicit test.
- Leave `cloudflare.py` as is; it already formats whenever context exists.
- Keep the untrusted-data wrapper, escaping, and last-user-message placement unchanged.

**Reuse:** `ContextPackage.has_content()` (`context/types.py:565-578`), existing `format_context_text()`.

**Do not:** move memory into the system prompt, add a new context block format, or bypass escaping.

### 4.2 Tests

| Test | Assertion |
|---|---|
| `test_disabled_default...` | Passes unchanged; new user has `enabled=False` |
| `test_auto_setting...` | Passes unchanged; automatic extraction returns `400` until opt-in |
| New migration test | Explicit pre-`0039` disable survives; implicit enable is restored |
| New provider payload test (×4) | `ContextPackage(conversation_memory=[...])` produces `<conversation_memory>` in the payload |
| New academic-only payload test | `academic_unit_context` is delivered on a conversational turn |
| Existing context tests | No regression for documents, resources, or no-context turns |

### 4.3 Acceptance

- New user created through chat or settings has memory disabled.
- Automatic extraction cannot be enabled while memory is disabled.
- A memory-only conversational turn includes the memory block in OpenRouter, Groq, Gemini, and compatible payloads.
- The two failing tests pass on SQLite and PostgreSQL.
- No unrelated test changes.
- No data migration runs without owner approval.

### 4.4 Risks and mitigation

| Risk | Mitigation |
|---|---|
| A blanket re-disable removes an explicit user choice | Use `revision=0` discriminator; dry-run the count; require owner sign-off |
| Consent copy and behavior drift again | Add a template/API consistency test |
| Provider payload snapshots change | Update snapshots deliberately; assert only the memory block |
| A provider ignores the last-user-message injection | Keep one test per adapter, not one shared test |

---

## 5. M2 — Personal memory retrieval quality

**Goal:** retrieval finds relevant facts beyond exact token overlap, or the product stops calling it semantic.

**Findings:** MF-04 (High), MF-09 (Low).

**Depends on:** M1 (consent and delivery).

### 5.1 Decision required

Choose one path before coding:

**Path A — make vector retrieval real (recommended if semantic recall is a product requirement):**

1. Write embeddings on approval and automatic extraction using the existing factory; store `embedding_model`.
2. Add an idempotent backfill task for approved facts.
3. Add a vendor-guarded HNSW index on `embedding` after data exists.
4. Add an evaluation set of paraphrases/synonyms and a recall threshold.
5. Enable `SPARK_MEMORY_VECTOR_RETRIEVAL` only after the threshold is met.

**Path B — stay lexical and be explicit (lower cost, lower risk):**

1. Keep lexical retrieval.
2. Add stemming, singular/plural normalization, and a small synonym map for academic vocabulary.
3. Rename "semantic" in UI/docs where it implies vector search.
4. Remove or clearly mark the unused vector flag and embedding column as reserved.

### 5.2 Work packages (Path A)

- M2.1 Embedding write on `approve` and on automatic `extract`; failure must not block approval.
- M2.2 Backfill management command/task, bounded and idempotent.
- M2.3 pgvector index migration, PostgreSQL-only.
- M2.4 Evaluation harness and threshold.
- M2.5 Flag rollout and fallback to lexical on any error.

### 5.3 Tests and acceptance

| Test | Assertion |
|---|---|
| Approval writes embedding | Fact has non-null embedding and model after approve |
| Provider failure | Fact remains approved; retrieval falls back to lexical |
| Backfill | Existing approved facts gain embeddings; rerun is idempotent |
| Paraphrase recall | Evaluation set meets the agreed recall threshold |
| Index plan | `EXPLAIN` uses the vector index on PostgreSQL |
| SQLite | Index migration is skipped cleanly |

**Acceptance:** a saved fact about "integration by parts" is recalled for "antiderivatives" (or the team explicitly accepts lexical-only and updates the claim). No retrieval error reaches chat.

### 5.4 Risks

- Embedding provider cost/latency. Mitigate with batch backfill and bounded timeouts.
- Index build on a large table. Mitigate with `CREATE INDEX CONCURRENTLY` and a maintenance window.
- Silent fallback hides quality problems. Mitigate with metrics and a sampled evaluation.

---

## 6. M3 — Episodic continuity decision and delivery

**Goal:** either implement bounded episodic memory or remove the claim.

**Findings:** MF-03 (High).

**Depends on:** M1. Product decision required before engineering.

### 6.1 Decision required

**Option A — implement:**

- Generate a bounded digest on conversation close or after N turns.
- Store topic, summary, next step, and a source message ID.
- Require explicit consent (reuse the personal memory toggle or a separate opt-in).
- Read the digest in `welcome` and recent-learning recall.
- Add retention/expiry and a deletion path.
- Do not store raw transcripts.

**Option B — remove the claim (recommended for the near term):**

- Mark `SparkConversationDigest` deprecated or delete it in a migration.
- Remove `memory` from `welcome` or always return `False` with a truthful explanation.
- Update copy to say Spark remembers approved facts and academic records, not conversations.
- Keep raw transcript recall disabled.

### 6.2 Tests and acceptance

| Test | Assertion |
|---|---|
| Digest lifecycle (Option A) | Create, read, delete, expire; no digest without consent |
| Welcome continuity (Option A) | Returning user sees only bounded, consented prior work |
| No raw transcript (both) | No code path reads message text for recall |
| Claim consistency (Option B) | No API/UI promises episodic memory |
| Forget all | Digest removed; welcome no longer references it |

**Acceptance:** the product claim and the tested behaviour match. If Option B, no dead digest code remains in a recall path.

### 6.3 Risks

- Digest generation may require an LLM call, adding cost and latency. Prefer an extractive summary or reuse an existing bounded summarizer.
- Retention and privacy review are required before storing summaries.
- A digest can become stale or wrong. Show it as a hint, not a fact.

---

## 7. M4 — Academic attribution and consent lifecycle

**Goal:** a valid enrolled student gets academic memory for natural requests, and a failure has a visible reason.

**Findings:** MF-07 (Medium).

**Depends on:** M1.

### 7.1 Work packages

- M4.1 Replace the single anchored `MEANINGFUL` regex with clause-level intent detection; keep the conservative allowlist.
- M4.2 Normalize topic matching (case, singular/plural, token boundaries); add missing variants such as "equation of a plane".
- M4.3 Add eligibility reason codes: `no_enrollment`, `inactive_unit`, `inactive_term`, `semester_mismatch`, `no_topic`, `ambiguous_unit`, `consent_declined`, `consent_expired`.
- M4.4 Improve consent lifecycle: allow re-ask after decline when the student explicitly asks again or starts a new conversation; consider a longer TTL or a "remember this choice" option.
- M4.5 Broaden recent-learning recall cues, or route ambiguous recall through the existing clarification flow.
- M4.6 Add a debug log or internal diagnostic endpoint for reason codes (owner-scoped, no private text).

**Reuse:** `UnitLearningService`, `PendingAction`, `ActionService`, existing clarification flow, existing consent model.

### 7.2 Tests

| Test | Coverage |
|---|---|
| Detection table | At least 20 natural phrasings across mathematics, programming, and theory |
| Lexicon | Singular/plural and common variants |
| Eligibility matrix | Missing dates, inactive term, semester mismatch, valid enrollment |
| Consent lifecycle | Decline, explicit re-ask, new conversation, expiry, automatic mode |
| Ambiguity | Two matched units return a clarification, not silent amnesia |
| Recall cues | Common paraphrases resolve or clarify |

### 7.3 Acceptance

- Natural phrasing used by students is recognized at an agreed rate.
- Every ineligible enrollment produces a reason code in logs.
- A declined consent can be revisited without a code change.
- No false attribution across units or terms.
- Academic suites remain green.

### 7.4 Risks

- Broader detection increases false positives. Mitigate with subject+topic agreement and a conservative confidence threshold.
- Production term dates may be wrong. Mitigate with diagnostics and an owner-facing data-quality check.
- More consent prompts can annoy users. Mitigate with clear copy and a "don't ask again" option that is reversible in settings.

---

## 8. M5 — Proposal UX and consent clarity

**Goal:** a user who states a preference gets a clear outcome, and the settings copy matches what the system actually stores.

**Findings:** MF-05 (Medium), MF-06 (Medium).

**Depends on:** M1. Can run in parallel with M2/M4.

### 8.1 Work packages

- M5.1 Consume `memory_proposal_status` in the chat completion handler; pass it to `refreshMemoryProposals` with the conversation ID.
- M5.2 Render the existing notice labels for `rate_limited`, `memory_disabled`, `already_pending`, `already_approved`, `unavailable`, and `feature_disabled`.
- M5.3 Scope the rate limit to proposal attempts: `automatic=False`, non-rejected/non-revoked, preferably a dedicated attempt timestamp. Do not count automatic academic facts.
- M5.4 Broaden `stated_preference` carefully for natural phrasing.
- M5.5 Fix the settings copy for automatic academic facts; add an `Automatic` badge and a review/revoke affordance.
- M5.6 Make the memory toggle state truthful and accessible (label, status text, disabled automatic toggle).

**Reuse:** existing `_memoryProposalNotice`, existing labels, existing approval cards, existing settings JS.

### 8.2 Tests

| Test | Assertion |
|---|---|
| Chat status notice | `rate_limited` renders a visible notice after a normal chat turn |
| Rate-limit isolation | Automatic academic fact does not block a preference proposal |
| Rejection isolation | Rejected fact does not block a different preference |
| Phrasing table | "Can you keep answers concise?" is eligible |
| Copy consistency | Settings text matches automatic-approval behaviour |
| Accessibility | Toggle has a name, state, and status message |

### 8.3 Acceptance

- No proposal outcome is silent except `ineligible` (which should also be logged at debug level).
- A user can tell why no proposal appeared.
- Automatic facts are visibly distinct from individually approved facts.
- The frontend contract test covers chat completion, not only study PATCH.

### 8.4 Risks

- More notices could clutter chat. Mitigate with a compact, dismissible block and only one notice per turn.
- Broader phrasing could propose unwanted facts. Keep the allowlist and explicit-statement requirement.

---

## 9. M6 — Durable runtime semantics and operations

**Goal:** resume behaviour is explicit, and stalled extraction is visible to operators.

**Findings:** MF-08 (Low), MF-10 (Low).

**Depends on:** M1. Can run in parallel with M2/M4/M5.

### 9.1 Work packages

- M6.1 Decide run semantics: **replay** the snapshot or **refresh** current memory. Document the choice in code and tests.
- M6.2 If replay: use snapshot memory when `execution_boundary_id` is present; recompute only for a new turn.
- M6.3 If refresh: mark the field as a cache, record `memory_refreshed_at`, and document non-determinism.
- M6.4 Add dispatch metrics: age and count by status, recovery counts, retry reasons.
- M6.5 Add an alert threshold for stale `pending`/`dispatched` jobs (e.g. 15 minutes).
- M6.6 Add a beat-registration smoke test and a deployment runbook note.
- M6.7 Keep the `spark_memory_dispatch` management command as the manual drain tool.

**Reuse:** `SparkMemoryDispatch`, `recover()`, Celery beat schedule, management command.

### 9.2 Tests

| Test | Assertion |
|---|---|
| Resume contract | Changing memory between pause and resume produces the documented result |
| Stale job metric | A job older than the threshold is reported |
| Recovery drain | `recover()` drains a seeded backlog |
| Beat registration | The recovery task is present in `CELERY_BEAT_SCHEDULE` |

### 9.3 Acceptance

- A paused run's memory behaviour is documented and tested.
- Operators can see queue age and retry reasons.
- A beat outage is detected before users report missing memory.
- No new queue or broker.

### 9.4 Risks

- Changing resume semantics can alter in-flight runs. Gate behind a version/flag and roll out carefully.
- Metrics add noise. Keep them aggregate and owner-free.

---

## 10. M7 — Hardening, staging verification, and rollout

**Goal:** prove the repaired system in a realistic environment and make rollout reversible.

**Depends on:** M1–M6.

### 10.1 Work packages

- M7.1 Staging end-to-end: browser/device chat, proposal, approve, edit, revoke, forget, settings.
- M7.2 Live provider verification for OpenRouter, Groq, Gemini, and compatible paths with a memory-only turn.
- M7.3 Feature-flag audit: proposals, vector, automatic extraction, academic tracking.
- M7.4 Load/performance check for retrieval and dispatch at realistic fact counts.
- M7.5 Privacy review: consent text, retention, deletion, digest scope, embedding storage.
- M7.6 Observability: dashboards, alerts, reason-code logs, no private text in logs.
- M7.7 Documentation: runbook, consent model, retrieval limits, known limitations.
- M7.8 Rollout plan: migrate, canary, monitor, rollback.

### 10.2 Acceptance gates

| Gate | Criterion |
|---|---|
| Functional | M1–M6 acceptance tests pass on SQLite and PostgreSQL |
| Browser | Staging desktop and mobile flows pass |
| Provider | Memory appears in each enabled provider payload and answer |
| Consent | New user is off; explicit enable works; disable/forget works |
| Reliability | No stalled dispatch beyond threshold in a 24-hour soak |
| Privacy | No raw transcript recall; no cross-user facts; logs contain no fact text |
| Rollback | Migration and feature flags can be reverted without data loss |

### 10.3 Risks

- Staging may not match production provider routing. Capture payload shapes, not just answers.
- Production data may reveal consent/migration edge cases. Dry-run the migration and sample counts.
- Browser tests can be flaky. Keep a small, stable happy-path suite and test edge cases at the API level.

---

## 11. Dependency and ordering matrix

| Milestone | Hard dependency | Soft dependency | Can ship independently? |
|---|---|---|---|
| M1 | — | — | Yes |
| M2 | M1 | M4 (academic vocabulary for eval) | Yes, behind a flag |
| M3 | M1 | M2 (if digest uses semantic recall) | Yes, as a claim correction |
| M4 | M1 | M5 (consent copy) | Yes |
| M5 | M1 | M4 (academic copy) | Yes |
| M6 | M1 | M7 (monitoring) | Yes |
| M7 | M1–M6 | — | No; it is the release gate |

**Recommended sequence:** M1 → (M2, M4, M5, M6 in parallel) → M3 decision/implementation → M7.

M3's **decision** should happen early even if implementation is later, because it determines whether the product copy and welcome API are truthful.

---

## 12. Cross-cutting test strategy

### 12.1 Test layers

| Layer | Purpose | Examples |
|---|---|---|
| Unit | Pure logic, no DB | `stated_preference`, `terms`, context gate, regex detection |
| Service | DB transactions, consent, state machine | approve/edit/revoke, extraction, eligibility |
| API | Owner isolation, status codes, payloads | `MemoryView`, chat response, settings PATCH |
| Provider payload | Context delivery | `<conversation_memory>` in each adapter |
| Frontend contract | DOM and status handling | approval cards, notices, toggles |
| Staging E2E | Real browser/device/provider | chat, approve, settings, memory answer |
| Operations | Beat, queue age, recovery | stale job alert, manual drain |

### 12.2 Required regression set

Add these to CI before M2:

```bash
# SQLite memory suite (must be green after M1)
SPARK_MEMORY_SYNC_SCHEMA=1 DJANGO_SETTINGS_MODULE=tests.spark_memory.settings \
  .venv/bin/python manage.py test tests.spark_memory --noinput

# PostgreSQL memory suite (must be green after M1)
.venv/bin/python -m tests.sals_wp0.run tests.spark_memory

# Chat and recall integration
SPARK_MEMORY_SYNC_SCHEMA=1 DJANGO_SETTINGS_MODULE=tests.spark_memory.settings \
  .venv/bin/python manage.py test tests.sals_wp3.test_chat_memory tests.spark_r4.test_recall_tools --noinput

# Academic continuity
SPARK_MEMORY_SYNC_SCHEMA=1 DJANGO_SETTINGS_MODULE=tests.spark_memory.settings \
  .venv/bin/python manage.py test tests.sals_academic_continuity tests.sals_03_wp1 tests.sals_03_wp2 --noinput

# Frontend approval contract
node tests/spark/memory-approval.cjs
```

Add new provider-payload tests to the memory suite. Do not rely on staging alone for context delivery.

### 12.3 Test data rules

- No production memory text in fixtures.
- No real user identity in snapshots.
- Use synthetic academic enrollments with explicit term dates.
- Use the mock embedding provider for unit tests.
- Keep PostgreSQL tests in the disposable WP0 runner.

---

## 13. Owner blockers

These decisions or access items cannot be resolved by engineering alone. Each one blocks a milestone.

| ID | Blocker | Blocks | Needed decision/access |
|---|---|---|---|
| OB-01 | Consent policy for existing users | M1 | Approve re-opting-out implicit rows, or explicitly accept opt-in-by-default and change the tests/copy |
| OB-02 | Whether automatic academic facts may be auto-approved | M5 / MF-06 | Keep auto-approval and fix copy, or stage facts for review |
| OB-03 | Episodic memory scope and retention | M3 | Implement bounded digests or remove the claim |
| OB-04 | Production/staging access | M7 | Provider keys, deployed flags, browser/device environment, beat metrics |
| OB-05 | Academic term-data quality | M4 | Confirm semester dates and enrollment binding for the target cohort |
| OB-06 | Privacy/legal review | M2/M3 | Approve embedding storage and any digest retention |
| OB-07 | Migration window and rollback authority | M1/M2 | Approval to run a data migration and an index build |
| OB-08 | Success thresholds | M2/M4 | Agree paraphrase-recall and natural-language detection targets |

---

## 14. Definition of done

A milestone is done only when:

1. The acceptance tests pass on SQLite and PostgreSQL (where applicable).
2. The change is owner-scoped and consent-gated.
3. The failure mode is visible in a status, log, or metric.
4. The UI copy matches the behaviour.
5. No unrelated subsystem is rewritten.
6. The rollback path is documented.
7. The change is reviewable as a small PR, not a mixed refactor.

For M1 specifically:

- `tests.spark_memory` is green on both databases with no test weakened.
- A new user is disabled by default.
- Automatic extraction requires an explicit enable.
- A memory-only turn reaches OpenRouter, Groq, Gemini, and compatible payloads.
- The settings page tells the truth.
- No production data is changed without owner approval.

---

## 15. Recommended M1 scope (decision)

**M1 = MF-01 + MF-02 only.**

In scope:

1. Correct the consent defaults and add a guarded corrective migration for implicitly enabled rows.
2. Align the settings copy with the real default.
3. Replace the stale provider field gate with `ContextPackage.has_content()` in OpenRouter, Groq, Gemini, and verify the compatible path.
4. Add the two regression tests (migration and provider payload) plus the existing failing tests.
5. Run the full memory suite on SQLite and PostgreSQL.

Out of scope for M1:

- Vector embeddings and indexes (M2).
- Episodic digests (M3).
- Academic detection changes (M4).
- New UI surfaces (M5).
- Resume semantics and metrics (M6).
- Staging rollout (M7).

**M1 exit criteria:** the suite is green, consent is truthful, and saved memory is delivered. Nothing else.

---

## 16. Rollout and rollback sketch

| Stage | Action | Rollback |
|---|---|---|
| 1 | Merge M1 code with the new default; run migration dry-run | Revert code; no data change yet |
| 2 | Apply the data migration to a staging copy; compare counts | Restore from the pre-migration snapshot |
| 3 | Deploy to staging; verify consent and provider payloads | Disable the feature flag; revert the migration with a reverse function |
| 4 | Canary a small production cohort; monitor proposal rates and error logs | Re-enable prior defaults for the cohort; keep facts intact |
| 5 | Full rollout after the acceptance gates | Reverse migration if consent policy changes |

The corrective consent migration should be reversible or accompanied by a documented restore procedure. It must not delete facts; it only changes consent state.

---

## 17. What this plan deliberately does not do

- It does not introduce a new memory database, vector database, graph store, or agent framework.
- It does not replace PostgreSQL, pgvector, Celery, or the existing embedding factory.
- It does not enable raw transcript recall.
- It does not import historical conversations into memory.
- It does not make memory a system instruction or tool authorization.
- It does not promise semantic or episodic capability before it is tested.
- It does not bundle unrelated UI or academic-workspace changes.
