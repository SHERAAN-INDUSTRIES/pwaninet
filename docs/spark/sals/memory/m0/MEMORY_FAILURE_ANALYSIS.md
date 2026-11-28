# Spark memory failure analysis (M0)

**Date:** 19 November 2026
**Repository:** `/home/zayne/projects/pwaninet`
**Revision audited:** `9764857`
**Scope:** Spark inside Vasto/PwaniNet only. Audit only; no fixes applied.

This document lists confirmed defects and material risks in the Spark memory system. Each finding has a stable ID, severity, observed behaviour, root cause or explicit hypothesis, file/line evidence, reproduction, impact, correction, and verification.

Companion documents:

- [Architecture audit](MEMORY_ARCHITECTURE_AUDIT.md)
- [Test report](MEMORY_TEST_REPORT.md)
- [Implementation plan](MEMORY_IMPLEMENTATION_PLAN.md)

---

## 0. Summary

| ID | Severity | Finding | Status | Tests affected |
|---|---|---|---|---|
| MF-01 | **Critical** | Memory consent defaults to ON and migration `0039` opted in untouched users | Confirmed | 2 failures on SQLite and PostgreSQL |
| MF-02 | **High** | OpenRouter/Groq/Gemini/compatible adapters drop memory-only context | Confirmed by source + gate probe | No existing test |
| MF-03 | **High** | Episodic/continuity memory is not implemented; digests are dead | Confirmed | No existing test |
| MF-04 | **High** | Semantic/vector retrieval is not operational; no embedding write path or index | Confirmed | No existing test |
| MF-05 | **Medium** | Chat proposal outcomes are silent; rate limit is over-broad | Confirmed by source | No existing test |
| MF-06 | **Medium** | Auto-extracted academic facts are approved without per-fact review, contradicting settings copy | Confirmed | Partial |
| MF-07 | **Medium** | Academic attribution and consent lifecycle are brittle and fail silently | Confirmed / some hypotheses | Academic suite passes narrow cases |
| MF-08 | **Low** | Durable run resume refreshes memory instead of replaying the snapshot | Confirmed by source | Test asserts refresh |
| MF-09 | **Low** | No pgvector index on `SparkPersonalMemory.embedding` | Confirmed | No existing test |
| MF-10 | **Low** | Extraction durability depends on Celery beat; stale jobs observed | Confirmed observation | Dispatch suite passes; ops unverified |

**Recommended first repair:** MF-01 and MF-02. Both are small, high-impact, and gate user trust. Neither requires a new framework or database.

---

## MF-01 — Memory is enabled by default, including for users who never consented

**Severity:** Critical
**Status:** Confirmed (source, migration, live data, failing tests)
**Area:** Consent and privacy

### Observed behaviour

- A newly created `SparkMemoryPreference` has `enabled=True` (`pwanimate/models.py:1157`).
- `consent_version` also defaults to `1` (`models.py:1159`), so `enabled()` returns true immediately (`pwanimate/services/personal_memory.py:24-25`).
- Migration `0039_memory_enabled_by_default` changes the defaults and updates rows that were still at the historical implicit default to `enabled=True, consent_version=1` (`pwanimate/migrations/0039_memory_enabled_by_default.py:9-13`, `:23-31`).
- Merely opening settings or sending a chat creates the preference through `get_or_create` (`personal_memory.py:61-63`; `tools/domain/memory.py:58`; `api/study_assistant.py:18-21`), so the default becomes the effective consent state.
- The live development database had **8 of 8** preference rows enabled.
- Two tests that encode the intended contract fail on both SQLite and PostgreSQL:
  - `test_disabled_default_and_explicit_opt_in_no_historical_import` — `AssertionError: True is not false` at `tests/spark_memory/test_pipeline.py:61`.
  - `test_auto_setting_requires_boolean_and_memory_consent` — expected `400`, got `200` at `tests/spark_memory/test_pipeline.py:435`.

### Root cause

This is deliberate, not accidental. The migration comment says untouched rows are "switched to memory-on so important conversations can be captured by default" (`0039:6-8`). The implementation therefore prioritises capture over explicit consent.

The contradiction is systemic:

| Artifact | Claim |
|---|---|
| `study_content.html:8`, `:38` | "Off by default. Spark only reuses facts you individually approve" |
| `academic_memory_consent.html:3` | "Off by default. Enable memory first..." |
| `test_pipeline.py:57-61` | Default must be disabled |
| `test_pipeline.py:431-438` | Automatic extraction must fail with 400 while memory is off |
| `models.py:1157` | Default is enabled |
| `0039:9-13` | Untouched users are enabled |

### Reproduction

```bash
cd /home/zayne/projects/pwaninet
SPARK_MEMORY_SYNC_SCHEMA=1 DJANGO_SETTINGS_MODULE=tests.spark_memory.settings \
  .venv/bin/python manage.py test \
  tests.spark_memory.test_pipeline.MemoryPipelineTests.test_disabled_default_and_explicit_opt_in_no_historical_import \
  tests.spark_memory.test_pipeline.MemoryPipelineTests.test_auto_setting_requires_boolean_and_memory_consent \
  --noinput --verbosity 2
```

Expected: 2 tests pass. Actual: both fail with the assertions above.

Read-only live check:

```bash
.venv/bin/python manage.py shell -c "
from pwanimate.models import SparkMemoryPreference as P
print(P.objects.count(), P.objects.filter(enabled=True).count())
"
```

Observed: `8 8`.

### Impact

- Users who never opted in are treated as consented. That is a privacy and consent-contract failure, and potentially a regulatory issue depending on jurisdiction and policy.
- Preference proposals can be created for those users, and approved facts may already exist.
- Automatic extraction remains off until explicitly enabled, which limits the blast radius, but the base memory toggle is already on.
- The settings page tells the user the opposite of the truth, so the UI cannot be trusted as a consent record.
- Two tests fail, so CI cannot be green without either fixing the behaviour or weakening the tests. Weakening the tests would hide the defect.

### Correction

1. Decide the product policy explicitly. The requirement in this audit is **disabled by default**.
2. Change `SparkMemoryPreference.enabled` default to `False` and `consent_version` default to `0` (or a version that does not satisfy `enabled()`).
3. Add a corrective data migration for rows enabled implicitly by `0039`. A safe discriminator is `enabled=True, revision=0` (explicit toggles increment `revision`), optionally also requiring `automatic_extraction=False` and no approved facts. Do **not** silently disable users who explicitly enabled memory.
4. Keep `set_enabled` as the only path that grants consent; it already increments `revision`.
5. Update the settings copy only after the behaviour is true, or make the copy dynamic.
6. Add a migration test proving explicit choices survive and implicit choices are restored.

**Owner blocker:** re-opting-out existing users is a product/legal decision. Engineering can implement it, but cannot choose it unilaterally.

### Verification

- The two failing tests pass on SQLite and PostgreSQL.
- A new user created through chat or settings has `enabled=False`.
- `PATCH {'automatic_extraction': true}` returns `400` until `enabled` is explicitly set.
- A migration test covers implicit versus explicit rows.
- No approved fact is created for a non-consenting user.

---

## MF-02 — Memory-only context is not injected by the main provider adapters

**Severity:** High
**Status:** Confirmed by source and a runtime gate probe; live provider payload not executed
**Area:** Retrieval delivery

### Observed behaviour

`ContextPackage.has_content()` correctly returns true when only `conversation_memory` or `academic_unit_context` is present (`pwanimate/context/types.py:565-578`).

The OpenRouter, Groq, and Gemini adapters do not call `has_content()`. They gate context injection on a narrower list:

- `pwanimate/ai/providers/openrouter.py:304-311`
- `pwanimate/ai/providers/groq.py:338-345`
- `pwanimate/ai/providers/gemini.py:303-310`

The gate is:

```python
if request.context and (
    request.context.items or
    request.context.explicit_resources or
    request.context.retrieved_context or
    getattr(request.context, "user_context", None) or
    getattr(request.context, "student_context", None)
):
```

`conversation_memory`, `academic_unit_context`, `conversation`, `study_context_block`, `attachment_context`, and `tool_results` are omitted. `CompatibleLLMProvider` reuses `GroqLLMProvider._build_payload` (`compatible.py:100-102`), so it inherits the same gate.

The conversational orchestration path constructs a context package with memory only when there is no user context (`orchestrator/service.py:1565-1575`). That is exactly the case the gate drops.

### Runtime probe

Executed on 19 November 2026:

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

This proves the mismatch without making a provider call.

### Root cause

The gate enumerates a subset of context fields and was not updated when `conversation_memory` and `academic_unit_context` were added to `ContextPackage`. `has_content()` was not adopted by these adapters. Cloudflare already uses `format_context_text()` whenever context exists (`cloudflare.py:142-151`), so the correct pattern is present elsewhere in the codebase.

### Impact

- On a pure conversational turn with saved memory but no documents, retrieved context is silently omitted. Spark can answer "I don't remember" while the fact was successfully retrieved.
- The same applies to academic unit context on conversational turns.
- The failure is invisible: no exception, no log, and the orchestrator's diagnostics can still report memory as present.
- The bug affects the main OpenRouter/Groq/Gemini paths, which are the primary configured adapters. Cloudflare and mock are unaffected.

### Correction

1. Replace the per-field gate in each adapter with `request.context.has_content()`.
2. Add a provider-payload unit test per adapter: build `ContextPackage(conversation_memory=[...])`, call the payload builder, and assert `<conversation_memory>` appears in the outgoing message.
3. Add the same test for `academic_unit_context` only.
4. Keep the untrusted-data wrapper and escaping unchanged.

### Verification

- Each adapter payload contains `<conversation_memory>` when memory is the only context.
- No context means no block.
- Existing document/retrieval tests still pass.
- A regression test fails on the old gate and passes on `has_content()`.

---

## MF-03 — Episodic/continuity memory is not implemented; digest data is dead

**Severity:** High
**Status:** Confirmed (source and live data)
**Area:** Capability gap

### Observed behaviour

- `StudyMemoryService.refresh` immediately returns `False` and explicitly quarantines raw transcript summaries (`pwanimate/services/study_memory.py:44-48`).
- `StudyMemoryService.welcome` returns a generic greeting with `memory: False` (`study_memory.py:50-53`).
- The legacy `embed_message` task is a permanent no-op returning `personal_fact_approval_required` (`pwanimate/tasks/conversation_memory.py:16-18`).
- `SparkConversationDigest` exists (`models.py:1166-1173`) but repository-wide grep finds no read path. It is only deleted on forget (`study_memory.py:66`).
- The live development database has 44 digest rows. No new digest is written: the `spark_memory` backfill command calls `StudyMemoryService.refresh`, which always returns `False` (`pwanimate/management/commands/spark_memory.py:16-20`).
- `raw_conversation_recall_enabled` is hard-coded `False` in the API (`api/study_assistant.py:33-35`).

### Root cause

The product pivoted to approved-fact memory and deliberately disabled transcript summaries and embeddings. The digest model and welcome endpoint were left in place, which makes the system look like it has episodic memory when it does not.

### Reproduction

```bash
grep -RN "SparkConversationDigest.objects" pwanimate --include=*.py
```

Observed references: only the delete in `study_memory.py:66` and tests. No `create`, `get`, `filter`, or serialization for recall.

```bash
.venv/bin/python manage.py shell -c "
from pwanimate.models import SparkConversationDigest as D
print('digests', D.objects.count())
"
```

Observed: 44.

### Impact

- "What did we do last time?" works only if it resolves to approved facts or an authorized academic record. It does not recall the previous conversation as an episode.
- Welcoming a returning user cannot reference prior work except through those same facts.
- The presence of a digest model and a welcome `memory` field implies a capability that is absent. This is a product-truth problem, not just a missing feature.
- Tests do not cover digest creation or recall, so the gap is invisible in CI.

### Correction

Choose one:

**Option A — implement episodic memory (recommended only if the product needs it):**
- Generate a bounded digest on conversation close or after N turns, with explicit consent and a retention policy.
- Read the digest in `welcome` and recent-learning recall.
- Add a deletion/expiry path and tests.
- Do not store raw transcripts.

**Option B — remove the claim (lower risk for M1/M2):**
- Delete or clearly mark `SparkConversationDigest` as deprecated.
- Remove `memory` from the welcome payload or always return `False` with a truthful explanation.
- Update copy to say Spark remembers approved facts and academic records, not conversations.

### Verification

- Option A: digest lifecycle tests (create, read, delete, expiry, consent off).
- Option B: no code path references digests; API contract and UI copy match reality.
- Either way, a user-visible statement about "previous conversations" is backed by a tested path.

---

## MF-04 — Semantic/vector retrieval is not operational

**Severity:** High
**Status:** Confirmed
**Area:** Retrieval quality

### Observed behaviour

- Lexical retrieval uses `text__icontains` over up to 16 query terms and 200 rows (`pwanimate/services/persistent_memory.py:143-157`).
- The vector branch is behind `SPARK_MEMORY_VECTOR_RETRIEVAL`, default `False` (`persistent_memory.py:161`).
- The vector branch requires `embedding_model=provider.get_model_name()` and `embedding__isnull=False` (`:168`).
- No code writes `SparkPersonalMemory.embedding`. The only assignments clear it:
  - `pwanimate/services/personal_memory.py:133` (edit)
  - `pwanimate/services/personal_memory.py:163` (revoke)
- No task, management command, or migration backfills it.
- There is no pgvector index on `SparkPersonalMemory.embedding` (`models.py:1514`, index list at `:1524`).
- The live database has **0** embedded personal facts.

Therefore, even if the flag were enabled, the vector branch would return zero candidates. The system is lexical-only in practice.

### Runtime probe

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

A saved fact about "integration by parts" is not recalled for "antiderivatives" without a semantic embedding or synonym expansion.

### Root cause

The vector branch exists without a corresponding write path. The flag is off, so the gap is dormant. Tests cover token budget and fallback, not semantic recall.

### Impact

- Paraphrases, synonyms, and conceptual queries miss approved facts.
- The "semantic" category is a label; it does not provide semantic search.
- Users may conclude memory is broken even when retrieval ran correctly.
- Enabling the flag without a write path or index would create a false sense of capability and a sequential scan.

### Correction

1. Add an embedding write path on approval and automatic extraction. Use the existing embedding provider factory, store `embedding_model`, and handle provider failure without blocking approval.
2. Add a bounded, idempotent backfill task for existing approved facts.
3. Add a vendor-guarded pgvector index (HNSW or IVFFlat) after data exists. See MF-09.
4. Add an evaluation set of paraphrases and synonyms; require a minimum recall improvement before enabling the flag.
5. Until then, either remove the vector flag from the settings surface or label retrieval as keyword-based.

### Verification

- Approving a fact populates an embedding and model name.
- A paraphrase query returns the fact via vector distance.
- Failure to embed does not lose the fact or break approval.
- The index is present on PostgreSQL and skipped on SQLite.
- Recall evaluation meets the agreed threshold.

---

## MF-05 — Chat proposal outcomes are silent and the rate limit is over-broad

**Severity:** Medium
**Status:** Confirmed by source; browser behaviour not exercised
**Area:** Consent UX and proposal reliability

### Observed behaviour

The chat API returns `memory_proposal_status` in the response (`api/views.py:1023`). The chat frontend only reads `memory_proposal_status` from a **study-session PATCH** response:

```javascript
// static/js/pwanimate/pwanimate-chat.js:1023-1024
if (data.memory_proposal_status) {
    this._memoryProposalNotice = {...data.memory_proposal_status, conversationId:this.conversationId};
}
```

A repository-wide grep finds no other consumer of the chat response field. `refreshMemoryProposals` (`pwanimate-chat.js:8197-8247`) renders pending facts and a notice, but the notice object is only populated from the study PATCH path. Therefore, statuses such as `rate_limited`, `memory_disabled`, `already_approved`, and `unavailable` are not shown after a normal chat turn.

Pending proposal cards can still appear because `refreshConversationsList` calls `refreshMemoryProposals` (`:8506-8508`), and that function fetches proposals directly. But a suppressed proposal has no card and no notice.

The rate limit itself is over-broad (`tools/domain/memory.py:69-73`):

```python
recent = SparkPersonalMemory.objects.filter(user=user, created_at__gte=timezone.now()-timedelta(days=1))
if recent.exclude(source_message_id=source.pk).exists() or recent.count() >= 2:
    return ToolResult.ok({'proposed':False,'status':'rate_limited'})
```

It counts **all** facts created in the last 24 hours, regardless of:

- status (`rejected`, `revoked`, `superseded` all count),
- origin (`automatic=True` academic facts count),
- purpose (`academic_learning` and `personalization` both count).

So a student who enables automatic academic memory and studies will have their explicit preference request silently rate-limited by automatic facts. A rejected proposal also blocks new proposals for a day.

`stated_preference` is also narrow (`tools/domain/memory.py:22-45`). It requires a leading `I prefer` / `I would prefer` / `please use` / `use` / `keep`. Natural requests such as "Can you keep answers concise?" do not match.

### Runtime probe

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

### Root cause

The chat response field was added server-side without a matching client handler; the study-session PATCH handler was reused. The rate limit was written as a simple "any recent fact" guard rather than a proposal-attempt guard.

### Impact

- A user explicitly states a preference and sees no proposal and no explanation. The system appears to ignore them.
- A legitimate proposal can be suppressed by unrelated automatic academic facts.
- A rejection is treated as a rate-limit event, which is confusing.
- Support cannot distinguish "not eligible" from "rate limited" from "already approved" without server logs.

### Correction

1. Consume `data.memory_proposal_status` in the chat completion handler and pass it to `refreshMemoryProposals` with the conversation ID.
2. Show the existing labels (`pwanimate-chat.js:8210-8216`) for every non-`ineligible` status, not only study PATCH.
3. Scope the rate limit to proposal attempts: `automatic=False`, status in `proposed/approved`, and preferably a dedicated attempt timestamp. Do not count rejected/revoked/superseded or automatic academic facts.
4. Consider resetting the window on an explicit user request, or allowing one proposal per source message with a global daily cap.
5. Broaden `stated_preference` carefully (e.g. "can you keep", "could you use", "I'd prefer") without opening the door to inferred or sensitive facts.

### Verification

- Chat completion with `rate_limited` renders a visible notice.
- Automatic academic facts do not block a preference proposal.
- A rejected fact does not block a new, different preference.
- The JS contract test covers the chat response path, not only the study PATCH path.

---

## MF-06 — Automatic academic facts are approved without per-fact review, while copy says otherwise

**Severity:** Medium
**Status:** Confirmed
**Area:** Consent semantics and copy

### Observed behaviour

When automatic extraction is enabled, `PersistentMemoryService.extract` creates facts with `status='approved'` and `automatic=True` (`pwanimate/services/persistent_memory.py:260-264`). There is no `proposed` stage and no per-fact approval.

The settings copy says:

- "Off by default. Spark only reuses facts you individually approve" (`study_content.html:8`, `:38`).
- "Personal facts still need individual approval" (`academic_memory_consent.html:3`).

The second sentence is narrowly true for personal facts. The first sentence is false for automatic academic facts, which are reused without individual approval.

### Root cause

The product distinguishes "personal facts" from "automatic academic self-reports", but the main memory card's copy does not. The implementation treats explicit opt-in to automatic academic memory as consent for all future academic self-report facts in the fixed vocabulary.

### Reproduction

```bash
grep -n "status='approved'" pwanimate/services/persistent_memory.py
grep -n "individually approve" pwanimate/templates/pwanimate/settings/partials/study_content.html
```

Observed: `persistent_memory.py:263` creates `status='approved'`; the template claims individual approval. A functional reproduction is to enable automatic extraction, submit an eligible statement, and query `SparkPersonalMemory.objects.filter(automatic=True).values('status')`; the row is `approved` with no proposal.

### Impact

- A user can reasonably believe every reused fact was individually approved. That is not true.
- Auto-approved facts are retrievable and can influence answers.
- The facts are labelled `academic_learning` and `automatic=True`, so provenance exists, but the UI does not surface that distinction in the main card.
- This is a trust/consent mismatch rather than a cross-user data leak.

### Correction

Choose one, and make the copy match:

**Option A — keep auto-approval, fix the copy:**
- State that automatic academic memory saves self-reported study goals/difficulties/completed topics without per-fact review, while personal facts still require approval.
- Show an `Automatic` badge and a review/revoke affordance in settings.
- Keep the fixed vocabulary and sensitivity limits.

**Option B — stage automatic facts as proposed:**
- Create them as `proposed` and require approval, which defeats much of the automation but matches the "individually approve" claim.
- Or auto-approve only a narrow allowlist and propose the rest.

### Verification

- A template/API test asserts the copy matches the behaviour.
- An automatic fact is visibly marked in settings.
- The consent page explains the difference before the toggle is enabled.
- No copy claims individual approval for facts that are auto-approved.

---

## MF-07 — Academic attribution and consent lifecycle are brittle

**Severity:** Medium
**Status:** Confirmed for the regex/lexicon/lifecycle behaviour; production term-data impact is a hypothesis
**Area:** Academic memory

### Observed behaviour

Academic memory is a separate, well-structured subsystem, but activation depends on several narrow conditions that fail silently.

| Sub-issue | Evidence | Effect |
|---|---|---|
| Anchored "meaningful request" regex | `unit_learning.py:17` | "Help with eigenvalues" does not match because the pattern requires `help me`, not `help with`. "What's an eigenvalue?" misses `what is/are` because of the apostrophe. |
| Subject/topic lexicon is exact and singular/plural inconsistent | `unit_learning.py:32-36` | "equation of a plane" is absent while "equations of planes" and "plane equations" are present. |
| Eligibility requires an active term with dates and a matching semester | `unit_learning.py:111-117` | Missing/incorrect `Semester.start_date`/`end_date`, or a user semester mismatch, makes every enrollment ineligible. |
| Cancelled consent suppresses re-proposal in the same conversation | `unit_learning.py:352` | A student who declines once cannot be asked again in that conversation, even after changing their mind. |
| Pending consent expires after 15 minutes | `actions.py:44`, `:139` | A student who does not act within 15 minutes loses the proposal; the next turn may re-propose, but the UX is brittle. |
| Recent-learning cue is `fullmatch` | `services/recall_intent.py` | "remind me what we covered yesterday" does not match; only the exact listed phrasings do. |
| Context selection can return a clarification request | `unit_learning.py:462-466` | With multiple matching units, memory is withheld until the student disambiguates. This is correct, but easy to mistake for amnesia. |

### Root cause

The system uses deterministic, conservative rules to avoid false academic attribution. That is the right instinct, but the rules are maintained as one large regex and a hand-written lexicon, with no diagnostics when they fail. Eligibility has no user-visible reason code.

### Reproduction

Static:

```bash
grep -n "MEANINGFUL\|equations of planes\|def eligible\|status='cancelled'" \
  pwanimate/services/unit_learning.py
```

Runtime probes are possible with `UnitLearningService.detect` and a fixture enrollment, but no production enrollment data was modified or inspected. The regex/lexicon behaviour above is confirmed by reading the patterns; the term-date impact is a hypothesis for production.

### Impact

- A student with a valid enrollment can use Spark for a week and never see an academic memory proposal.
- Natural phrasing is missed.
- Declining once can permanently silence the feature for that conversation.
- Support cannot tell whether the cause is enrollment, term dates, subject mismatch, consent, or ambiguity.

### Correction

1. Replace the single anchored regex with clause-level intent detection and a small set of verb/request patterns; add table-driven tests with real student phrasings.
2. Normalise topic matching with case folding, singular/plural handling, and token boundaries; add "equation of a plane", "plane equation", and common variants.
3. Add a diagnostic reason code to detection (`no_enrollment`, `inactive_term`, `semester_mismatch`, `no_topic`, `ambiguous_unit`, `consent_declined`, `consent_expired`) and log it at debug level.
4. Allow re-proposal after a declined consent when the student explicitly asks about the unit again, or after a new conversation; keep a global suppression only for repeated declines.
5. Consider a longer consent TTL or a "remember this choice" option for the conversation.
6. Broaden `is_recent_learning_recall` to common paraphrases, or route ambiguous recall through the existing clarification flow.

### Verification

- Table-driven detection tests cover at least 20 natural phrasings.
- Eligibility tests cover missing dates, inactive term, semester mismatch, and valid enrollment.
- Consent tests cover decline, expiry, re-ask, and new conversation.
- A debug endpoint or log line explains why no academic context was returned.

---

## MF-08 — Durable run resume refreshes memory instead of replaying the snapshot

**Severity:** Low
**Status:** Confirmed by source
**Area:** Runtime determinism

### Observed behaviour

- `SNAPSHOT_FIELDS` includes `conversation_memory` (`pwanimate/services/agent_runs.py:10-11`).
- On resume, `agent_execution` recomputes personal memory and academic context from the run's query (`pwanimate/services/agent_execution.py:187-190`).
- The snapshot field is overwritten rather than used.

### Root cause

Resume was designed to refresh context so a paused run sees current facts. That is a reasonable product choice, but it is not documented and it makes the snapshot misleading.

### Reproduction

```bash
grep -n "conversation_memory" pwanimate/services/agent_runs.py pwanimate/services/agent_execution.py
SPARK_MEMORY_SYNC_SCHEMA=1 DJANGO_SETTINGS_MODULE=tests.spark_memory.settings \
  .venv/bin/python manage.py test \
  tests.spark_memory.test_pipeline.MemoryPipelineTests.test_existing_resume_executor_refreshes_snapshot_after_deletion \
  --noinput --verbosity 2
```

Observed: the test deletes a fact between pause and resume and asserts `request.conversation_memory == []`, proving the snapshot is refreshed rather than replayed.

### Impact

- A fact edited or deleted between pause and resume changes the continuation.
- Two resumes of the same run can produce different answers.
- The snapshot cannot be used for audit or replay.
- The existing test `test_existing_resume_executor_refreshes_snapshot_after_deletion` (`test_pipeline.py:325`) asserts refresh, so this is currently intentional.

### Correction

1. Decide the contract: **replay** (snapshot is authoritative) or **refresh** (current state is authoritative).
2. If replay: use `snapshot['conversation_memory']` and `snapshot['academic_unit_context']` when `execution_boundary_id` is present; recompute only for a new turn.
3. If refresh: rename the field to make it a cache, record a `memory_refreshed_at` timestamp, and document that resume is not deterministic.
4. Add a test that changes memory between pause and resume and asserts the chosen contract.

### Verification

- A test proves the chosen behaviour.
- The snapshot contains enough information to explain what the model saw.
- Memory edits/deletions have the documented effect on a paused run.

---

## MF-09 — No pgvector index on `SparkPersonalMemory.embedding`

**Severity:** Low now; Medium if vector retrieval is enabled
**Status:** Confirmed
**Area:** Database performance

### Observed behaviour

`SparkPersonalMemory.embedding` is a 768-dim `VectorField` (`models.py:1514`). The only index is `(user, status, -updated_at)` (`models.py:1524`). No migration creates an HNSW or IVFFlat index for this table. The conversation-memory index in migration `0014` is for a different model (`pwanimate/migrations/0014_conversation_memory_and_turn_trace.py:33`).

### Root cause

Vector retrieval was never operational (MF-04), so the index was not needed. If the flag is enabled later, the query will scan approved facts for the user.

### Reproduction

```bash
grep -n "embedding" pwanimate/models.py | sed -n '1,12p'
grep -rn "HNSW\|IVFFlat\|vector_cosine_ops" pwanimate/migrations
```

Observed: the field is declared at `models.py:1514`, the only fact-table index is `spark_memory_owner_state` at `:1524`, and no migration contains a vector index.

### Impact

- Today: none, because there are zero embeddings and the flag is off.
- If enabled without an index: slow queries under load, especially for users with many facts.
- The existing `statement_timeout` (150 ms default, `persistent_memory.py:108-116`) may cause vector queries to fail and silently fall back to lexical, hiding the performance problem.

### Correction

- Add an HNSW index on `embedding` with `vector_cosine_ops` after embeddings exist, guarded by `connection.vendor == 'postgresql'`.
- Keep the index migration separate from the schema field migration.
- Benchmark with a realistic fact count before enabling the flag.
- Consider a partial index on approved facts if PostgreSQL supports the predicate cleanly.

### Verification

- `EXPLAIN` shows an index scan for the vector query.
- Query latency stays within the statement timeout at the expected scale.
- SQLite test settings skip the index cleanly.

---

## MF-10 — Extraction durability depends on Celery beat; stale jobs are observable

**Severity:** Low (operational)
**Status:** Confirmed observation; production impact unverified
**Area:** Operations

### Observed behaviour

- Recovery is a Celery beat task every 60 seconds (`pwaninet/settings/base.py:516-520`).
- `recover()` re-dispatches due pending jobs and expired leases (`memory_dispatch.py:186-197`).
- The live development database had:
  - 2 jobs in `dispatched` with leases expired on 2026-11-13 23:43 and 23:45;
  - 1 job in `pending` created 2026-11-14 00:21;
  - no recovery observed by 2026-11-19.

This is consistent with beat/worker not running in that environment. The outbox is durable, so facts are not lost, but extraction is stalled.

### Root cause

The design correctly separates durability from delivery, but the product has no health signal for stalled dispatch. Recovery only happens if beat runs and the `docs_queue` worker is available.

### Reproduction

```bash
.venv/bin/python manage.py shell -c "
from pwanimate.models import SparkMemoryDispatch as D
for j in D.objects.exclude(status='completed').order_by('created_at'):
    print(j.status, j.attempts, j.lease_until, j.created_at)
"
```

Observed on 19 November 2026: two `dispatched` jobs with leases from 13 November and one `pending` job from 14 November, none recovered. This is environment state, not a code-level failure.

### Impact

- In an environment without beat, memory extraction appears broken.
- In production, a beat outage would delay all extraction silently.
- A stuck `dispatched` job blocks that source message until recovery; the receipt prevents duplicate facts when it eventually runs.
- Operators have no dashboard or alert for queue age.

### Correction

1. Add a health check or metric for `SparkMemoryDispatch` age by status.
2. Alert when `pending` or `dispatched` exceeds a threshold (e.g. 15 minutes).
3. Document the beat/worker requirement in the deployment runbook.
4. Keep the management command `spark_memory_dispatch` as a manual recovery tool (`pwanimate/management/commands/spark_memory_dispatch.py`).
5. Add a test or smoke check that beat schedules are registered.

### Verification

- A stale-job metric is visible.
- Manual `recover()` drains the observed backlog.
- Beat is running in every environment that enables memory.
- Alerts fire in a staging outage drill.

---

## 11. Hypotheses and unconfirmed risks

These are not confirmed defects. They are recorded so the next phase does not mistake absence of evidence for evidence of absence.

| ID | Hypothesis | Why unconfirmed | How to confirm |
|---|---|---|---|
| H-01 | Deployed `SPARK_MEMORY_PROPOSALS_ENABLED` may be `False`, making proposals unavailable regardless of code | No deployed flag inspection | Read staging/production settings or `/health` config |
| H-02 | Production preference rows may differ from the development snapshot | Only the configured dev DB was read | Run the same read-only aggregates in production with approval |
| H-03 | Live browser approval cards may behave differently from the JS contract test | No browser/device run | Playwright or manual staging test |
| H-04 | The chat path may usually include documents or user context, masking MF-02 | No live payload capture | Log provider payload shapes in staging |
| H-05 | Production semester dates may make academic eligibility correct | No production enrollment data inspected | Read-only eligibility diagnostics |
| H-06 | Some users may have explicitly enabled memory before `0039`, so a blanket re-disable would be wrong | No migration audit of revisions | Query `enabled=True, revision=0` versus `revision>0` |
| H-07 | Auto-extracted academic facts may be more common than the dev snapshot suggests | Only 1 approved fact in dev | Production aggregates by `automatic` |
| H-08 | Provider fallback order may avoid affected adapters in practice | No live provider routing data | Inspect routing and fallback configuration |

---

## 12. Validated controls (non-findings)

These areas were inspected and are working as intended in the tested scope. They should not be rewritten in M1.

| Control | Evidence | Test evidence |
|---|---|---|
| Owner isolation | Every fact query filters by user; source message owner checked | Memory API isolation tests pass |
| Per-fact approval | `proposed -> approved` requires consent revision and version | Pipeline tests pass |
| Edit requires re-approval | Edit clears fingerprint/embedding and returns to `proposed` | Pipeline tests pass |
| Revoke/delete | Status transitions and topic cutoff | Pipeline tests pass |
| Duplicate suppression | Fingerprint uniqueness and duplicate retry tests | Pipeline and dispatch tests pass |
| Out-of-order protection | Older delayed jobs cannot revert a newer correction | Dispatch tests pass |
| Conversation deletion survival | `SET_NULL` source refs; approved facts survive | `test_durable_facts_survive_source_conversation_deletion` passes |
| Restart survival | Fresh process retrieves from DB | `RestartTests` passes on SQLite and PostgreSQL |
| Consent invalidation | Disable/reset invalidates queued jobs | Pipeline and dispatch tests pass |
| Injection defence | Escaped XML, untrusted-data warning, no system promotion | `test_injection_is_escaped_and_never_promoted_to_system_instructions` passes |
| Token budget/fallback | Bounded results; retrieval failure returns `[]` | Pipeline tests pass |
| Academic record immutability | `clean()` prevents identity changes | Academic suites pass |
| Mastery evidence gate | Only verified evidence may move mastery | Academic suites pass |

---

## 13. Finding-to-test mapping

| Finding | Existing test | Gap |
|---|---|---|
| MF-01 | `test_disabled_default...`, `test_auto_setting...` | They fail; the suite is correctly red |
| MF-02 | None | No provider payload assertion for memory-only context |
| MF-03 | None | No digest lifecycle or welcome continuity test |
| MF-04 | Token budget/fallback tests | No paraphrase/synonym recall or embedding write test |
| MF-05 | None | No chat response status consumer test; no rate-limit pollution test |
| MF-06 | `test_memory_settings_render_separate_explicit_academic_consent` checks rendering, not semantics | No copy/behaviour consistency test |
| MF-07 | Academic suites cover narrow phrasings | No table-driven natural-language detection test |
| MF-08 | `test_existing_resume_executor_refreshes_snapshot_after_deletion` asserts refresh | No explicit contract test for replay versus refresh |
| MF-09 | None | No index/query-plan test |
| MF-10 | Dispatch suite covers recovery logic | No beat-registration or stale-age operational test |

---

## 14. Severity rationale

- **Critical:** violates consent for every user and is observable in live data; blocks a trustworthy launch.
- **High:** silently defeats a core capability (memory delivery, episodic recall, semantic recall) or makes a claimed feature non-functional.
- **Medium:** produces wrong or confusing user-visible behaviour, but does not leak data or break the core store.
- **Low:** performance, determinism, or operational risk that can be scheduled after the trust fixes.

No confirmed finding in this audit is a cross-user data leak. The most serious risk is **consent mismatch**, followed by **silent non-delivery**.
