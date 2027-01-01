# Spark × VVL Document Intelligence — Implementation Plan

**Status:** Plan only. No implementation, migration, frontend, branch, service, deployment, or hosted-environment changes are made by this document. Implementation requires explicit approval after review.

**Audit input:** [`docs/vvl/SPARK-VVL-DOCUMENT-INTELLIGENCE-AUDIT.md`](./SPARK-VVL-DOCUMENT-INTELLIGENCE-AUDIT.md).

**Evidence convention used throughout:**

- **Verified** — confirmed in current source at the cited path/function/route/test, or in the audit's previously recorded live evidence. Live database and services were not re-queried while preparing this plan.
- **Proposed** — target behavior to implement; not present today unless stated otherwise.
- **Assumption to validate** — depends on deployment data, product policy, provider access, or an integration that must be confirmed before it is relied on.

## Repository state at planning time (read-only snapshot)

| Repository | Branch / HEAD | Pre-existing dirty or untracked work to preserve |
|---|---|---|
| `/home/zayne/projects/pwaninet` | `main` / `626245b` | Modified: `docs/recommendations/vrea-01/VREA-01-RANKING-SPEC.md`, `pwanimate/api/views.py`, `pwanimate/orchestrator/types.py`. Untracked: `docs/vvl/SPARK-VVL-DOCUMENT-INTELLIGENCE-AUDIT.md` (and this plan file). |
| `/home/zayne/projects/Spark/Spark-main` | `main` / `860ab63` | Modified: `packages/harness/results/benchmark-latest.json`, `packages/providers/src/conversations.ts`, `packages/runtime/src/gateway.ts`. Untracked: `packages/config/src/pwaninet.code-workspace`, `tests/sp-plan-01-block-persistence.test.ts`. |
| `/home/zayne/projects/vasto-frontend-main` | `feat/vrea-01-wp-a-events` / `b92c9fa` | Modified: `ops/hosted-dev/nginx.conf.template`, `scripts/hosted-dev.py`. Untracked: `Dev_assets/vvl-book-paper-components/`, `docs/vvl/vvl-book-paper-migration-plan.md`. **Devin owns Vasto frontend; this plan makes no frontend changes and assigns no frontend implementation.** |

The existing dirty work is not part of this plan. Implementation must preserve it and re-read the dirty files before editing (especially Spark `packages/providers/src/conversations.ts` and `packages/runtime/src/gateway.ts`).

---

## 1. Executive recommendation

**Recommendation (Proposed): adopt one conversational path — native Spark Engine — with clear authority boundaries.**

- **VVL Django is the authority** for identity context, document access, publication/moderation decisions, catalogue metadata, immutable document versions, canonical structure, structure-quality manifests, and persisted summaries. All subjects are resolved through VVL for the delegated user; Spark never invents its own access policy.
- **Native Spark Engine is the sole document-intelligence orchestrator.** It receives runs through the existing `/api/spark/engine/v0/*` HTTP surface, owns conversation/run state, selected-document context, query planning, retrieval ranking, citation assembly, and model prompting. It validates every selected context and model request through VVL before reading indexed evidence.
- **Spark's VVL ingest package owns the vector/chunk index** (`vvl.chunks`, `vvl.index_versions`) and executes **hard-scoped retrieval in SQL**. VVL remains the source of truth for who may read which version and for structural bounds; Spark executes only against the VVL-validated allowlist and scope. VVL does not take ownership of pgvector queries, and Spark does not duplicate VVL authorization rules.
- **Use a small model-facing tool surface** plus internal services. Do not expose a catalogue of document tools or keep two document-intelligence paths alive.

### 1.1 Capability surface decision

| Name | Where implemented | Model-facing? | Purpose | Milestone |
|---|---|---|---|---|
| `vvl.catalogue.search` | VVL Django HTTP capability `POST /api/v1/vvl/spark/capabilities/vvl.catalogue.search/`; Spark runtime tool adapter | Yes | Authoritative catalogue search/browse with filters, stable cursor pagination, and visibility/publication enforcement. Not vector search. | M1 |
| `vvl.documents.resolve_scope` | VVL Django internal capability (same endpoint family, delegated-user only) | No | Validate requested documents/versions/scopes for the caller; return normalized hard bounds, allowed version IDs, and structure-manifest status; fail closed when scope cannot be validated. | M1 |
| `vvl.documents.retrieve` | Spark runtime tool + Spark internal retrieval service using `packages/vvl-ingest/src/retrieval.ts`; authorization/scope from VVL | Yes | Evidence retrieval over selected documents, explicit authorized documents, or the caller's authorized corpus, with hard SQL constraints and coverage/gap reporting. This is Spark-owned; it is **not** a served VVL HTTP capability (Verified: `documents.retrieve` currently returns `unsupported_capability`). | M1 |
| `vvl.documents.summarize` | VVL Django capability + persisted summary service/worker; Spark runtime tool adapter/events | Yes | Version-specific, coverage-aware summaries for document/chapter/section scopes, backed by immutable summary artifacts. | M3 |
| Internal document comparison service | Spark runtime orchestration service (no new model-facing tool initially) | No | Balanced multi-document evidence collection and structured comparison, using the retrieval/summary services with VVL validation. | M4 |
| `web.search` | Spark runtime tool calling an internal external-research service (M5 wraps/ports existing `pwanimate/web_search` provider code; see §5.6) | Yes | External web research with clearly separated external provenance and citations. | M5 |
| Selected-document context | Server-side run/conversation state carried on `/api/spark/engine/v0/runs` | No | User/server-controlled selection of documents and scope; model cannot set or broaden it. | M1 |

**Naming decision (Proposed):** new capabilities use the explicit `vvl.*` prefix to distinguish them from the existing unprefixed `documents.*` compatibility capabilities and the legacy/fixture `vasto.documents.*` tools. Existing `documents.resolve`, `documents.list`, and `documents.authorized_versions` stay backward-compatible during migration. The new names must be added to capability-scope resolution and rejected for indexer credentials; only delegated-user requests may call catalogue, scope resolution, and summarization. Existing `core.discover` / `core.resolve` / `core.retrieve` document tools are hidden from the connected live registry after the native `vvl.*` path passes acceptance, not deleted on day one.

### 1.2 Legacy path disposition

- **Reuse selectively (Verified existing pieces):** the pwanimate `/api/spark/engine/v0/*` proxy and delegated-identity bridge; `VvlAccessPolicy` primitives; VVL canonical schemas/immutable version model; Spark's ingestion/index/retrieval foundation and evidence contracts; existing web-search provider/router in `pwanimate/web_search/`; old tests and fixtures as behavioral input.
- **Bridge temporarily:** the pwanimate engine proxy continues forwarding native engine requests and injecting authenticated preferences. It is transport/auth infrastructure, not document-intelligence authority. Legacy pwanimate document chat (`pwanimate/api/views.py`, `DocumentTurnContext`, `document_summary.py`) is not called for native runs and is not extended.
- **Retire (Proposed):** legacy pwanimate document orchestration and duplicate document-intelligence tools after native parity: disable VVL-document preflight in the legacy chat path behind a server flag, hide legacy `core.*` document tools from the connected live runtime, and stop routing selected VVL documents into `context_resources` on the legacy pwanimate route. Keep the proxy route. The known legacy preflight defect at `pwanimate/api/views.py` (`documents[0].document.academic_units`) is contained by not routing VVL documents there; it need not be expanded or redesigned as part of the target path.
- **No second long-term path:** Spark's existing `vvlDocumentFragments()` automatic hook is replaced by the explicit selected-context/retrieval pipeline in M1; it is not maintained alongside the new path.

### 1.3 Evidence basis for the recommendation

- **Verified:** native connected live registry in `packages/runtime/src/runtime.ts` registers core/academic/bridge tools, while VVL retrieval is an automatic pre-model hook (`vvlDocumentFragments()`); VVL exposes only list/resolve/authorized-versions-like capabilities and rejects `documents.retrieve` (`vvl/api/capabilities.py`); Vasto `engine-bridge.ts` rejects attachments and does not send selected context; Spark admission reads only `input`, `client_request_id`, `conv_id` (`packages/streaming/src/sse.ts`).
- **Proposed:** authority split, `vvl.*` surface, fail-closed selected context and structural coupling, and one native path as described above.
- **Assumptions to validate:** (a) delegated-user reachability from Spark gateway/runtime to VVL is already sufficient for all new calls (same VvlApiClient path used for allowlists); (b) Vasto (Devin) will add selected-context sending/rendering per the contract in §4.9; (c) VVL and Spark Postgres schemas/roles can be migrated additively; (d) product accepts fail-closed behavior for chapter/section requests on unvalidated docs until M2 repairs them.

---

## 2. Verified current state and implications

### 2.1 Authorization and publication consistency — verified gaps

| Surface / function | Verified current behavior | Risk / implication |
|---|---|---|
| `vvl/access.py::can_read` | Public visibility is readable without requiring moderation approval for non-owners (owner, public, unlisted/share_ref, restricted/private grants considered). | Pending/unapproved public submissions can leak through metadata and delegated artifact paths even though delivery gate blocks bytes. |
| `vvl/access.py::iter_retrievable_versions` | Requires READY + approved public for public versions; handles grants/owner/moderation. | Correct allowlist semantics exist but are separate from `can_read`; surfaces drift. |
| `vvl/access.py::can_index` | Only checks `spark_eligible` and READY. | Indexer canonical artifact access is broader than the ingestion gate. |
| `vvl/access.py::indexing_eligible` | Requires READY + spark_eligible + not deleted + not quarantined/removed + public approved. | The strict gate exists but is not used consistently by the canonical artifact view. |
| `vvl/api/web.py` list/detail | Use `can_read` without `_publication_gate`; delivery/preview use `_delivery_decision` + `_publication_gate` (owner exception, uniform 404). | List/detail can reveal public-pending docs; inconsistent results across endpoints. |
| `vvl/api/artifacts.py` canonical artifact | Delegated path uses `can_read` without publication gate; indexer path uses `can_index`; READY check for some paths occurs after auth. | Canonical content may be fetched for unapproved public or ineligible indexer cases; status differences can act as an oracle. |
| `vvl/api/capabilities.py::_cap_documents_list` | Applies `qs.order_by('-updated_at')[:limit]` before auth filtering; no filters; `next_cursor: None`. | Page under-fill and unsafe extrapolation; lacks needed catalogue filters and pagination. |
| `vvl/api/capabilities.py` dispatch | `documents.resolve`, `documents.list`, `documents.authorized_versions` implemented; `documents.retrieve` returns `invalid_request`/`unsupported_capability`. | Retrieval is Spark-owned; new capability names and scopes are required. |
| `vvl/api/permissions.py` | `CAPABILITY_SCOPES` maps only unprefixed `documents.*` to `documents:read`; delegated or indexer service auth; `INDEXER_CAPABILITIES` includes existing `documents.*`. | New `vvl.*` capabilities must be explicitly mapped/restricted; do not accidentally give indexers catalogue/summary access. |

### 2.2 Catalogue and document metadata — verified gaps

- **Verified:** `VvlDocument.kind` is free text with no enforced choices; `VvlDocument.metadata` is unstructured JSON; `VvlMetadataAssertion` stores unverified candidates; `VvlDocument` indexes only `(status, visibility)` (`vvl/models.py`). Upload input allows `book`, `textbook`, `past_paper`, `exam`, `cat`, `assignment`, `notes`, `research`, `slides`, `paper`, `other` (`vvl/api/web.py` `UPLOAD_KINDS`), while Spark `packages/contracts/src/documents.ts` `DocumentKindSchema` allows only `textbook`, `paper`, `notes`, `problem_set`, `syllabus`, `reference`, `other`. There is no material-type, category, author, or institution query API in `vvl/api/capabilities.py`.
- **Proposed:** a canonical catalogue projection with an explicit material-type enum, normalized author/institution/category fields and provenance, and cursor search implemented after authorization/publication filtering. Do not silently reinterpret existing `kind`; backfill explicitly and surface `unknown`/`other` honestly.
- **Assumption to validate:** existing metadata quality is sparse (audit found many records classified `unknown`/empty), so automatic classification must not be presented as verified fact without a provenance state.

### 2.3 Selected context, transport, and conversation state — verified gaps

- **Verified in Vasto (read-only):** `src/features/spark/engine-bridge.ts` throws `"Attachments are not supported by the Spark engine yet."`; `admitRun` sends only `input`, `conv_id`, `model`, `family`, `client_request_id`; base `/api/spark/engine` comes from `src/features/spark-engine/api.ts`; `src/features/spark/spark-page.tsx` builds `context_resources` only in the legacy body path (~line 3645). Frontend behavior is cited only as contract context.
- **Verified in pwanimate:** `pwanimate/api/spark_engine.py::_run_body_with_preferences` forwards `POST v0/runs` and regenerate bodies, injecting `preferences`; raw fields pass through. Legacy preflight in `pwanimate/api/views.py` dereferences `documents[0].document.academic_units` and assumes integer PKs (legacy-only defect).
- **Verified in Spark:** `packages/streaming/src/sse.ts::createRun` reads only `input`, `client_request_id`, `conv_id`; `packages/runtime/src/gateway.ts::admitExtras` accepts model/family/preferences/persona/continuity and has no selected-document field; `packages/providers/src/conversations.ts` stores the conversation as JSON in SQLite `payload` (`user_version=1`, 2 MiB payload guard) with `Conversation.version = 1` and no selected-context field. Existing dirty edits in `conversations.ts` and `gateway.ts` must be preserved.
- **Proposed:** extend admission/run state/conversation payload with an optional validated selected-context array; preserve backward compatibility for requests without it; no SQLite DDL is required for an optional field inside the JSON payload, but serialization/validation/limits and tests are required.
- **Assumption to validate:** no other conversation persistence backend is used in the target deployment (if one exists, mirror the optional field there).

### 2.4 Structure, retrieval, and context injection — verified gaps

- **Verified canonical/chunk foundation:** `vvl/schemas/vvl-canonical-1.0.schema.json` defines document/pages/elements/sections/extraction quality; `vvl/pipeline/structure.py` is heuristic; VVL migrations exist `0001_initial.py` through `0005_alter_vvldocument_moderation_state.py`; no summary artifact kind exists in `VvlDerivedArtifact.Kind`. Spark Postgres migrations `infra/migrations/0004_vvl_ingest.sql`, `0005_vvl_index.sql`, `0006_vvl_chunk_structure.sql`, `0007_vvl_control.sql` create `vvl.index_versions` and `vvl.chunks` with `chapter_number`, `region_kind`, `region_key`, `chapter_label`, `section_ids`, `page_number`, `page_end`, `page_numbers`, embedding vector/HNSW, and active-index constraints.
- **Verified retrieval behavior (`packages/vvl-ingest/src/retrieval.ts`):** `VvlSearchOptions` supports only `limit`, `documentVersionId`, `indexVersionId`, and `allowedDocumentVersionIds`; allowlist SQL is present in the branches. There is no chapter/section/page/region hard filter. Structural intent is handled by JS reranking (`chapterMatch +0.12`, `chapterMismatch -0.08`, conclusion/backmatter adjustments), `BREAKDOWN_RE` (matches only phrases like each/all chapters/breakdown), and supplemental/breakdown query branches; these are score/ranking heuristics, not hard constraints.
- **Verified runtime behavior (`packages/runtime/src/runtime.ts`):** connectedLive registry registers `registerCoreTools`, `registerAcademicTools`, and `registerSparkBridgeTools`; legacy `core.discover`/`core.resolve`/`core.retrieve` live in `packages/runtime/src/sara.ts`; fixture `vasto.documents.*` tools live in `packages/tools/src/adapters.ts` (`vasto.documents.search`, `list`, `passages`) and are not the live path. `vvlDocumentFragments()` uses only the last query, recomputes VVL allowlist per call, min score 0.55, limit 5/cap 10, structural regex raises limit to at least 6, truncates fragments to 2,400 chars, and context assembly swallows retrieval errors. There is no selected-document contract, no per-document quotas, no hard structural gate, and no model-callable VVL retrieval service.
- **Verified comparison/summary/web state:** legacy `pwanimate/orchestrator/document_context.py` and `pwanimate/services/document_summary.py` are legacy-only and context-limited; no VVL summarization model/service exists; `pwanimate/web_search/{providers,router,types,config}.py` and `pwanimate/tools/domain/web_search.py` implement web search for legacy only; no web search tool exists in the connected Spark registry.
- **Audit live evidence (not re-queried during planning):** the audit recorded concrete corpus failures (for example, structurally incomplete extraction for several documents, mislabeled conclusion as chapter, summaries covering only a handful of unique chapters, and unscoped summary leakage across books). These remain planning drivers; implementation must revalidate current corpus state read-only before executing M2.
- **Proposed:** add VVL structure manifests and fail-closed scope resolution; add per-document hard SQL filters to every retrieval branch; replace automatic fragment injection with explicit retrieval tools and selected-context enforcement; add VVL summaries/comparison/web in later milestones.
- **Assumptions to validate:** (a) a small M1 structure manifest validator can separate reliable chapter structure from unreliable docs without full M2 reprocessing; if not, chapter/section scope must stay disabled for all unvalidated versions until M2; (b) chunk metadata columns are populated consistently for active indexes; (c) live pgvector/embedding infrastructure is available in the target environment.

### 2.5 Test status at planning time (do not overstate)

- **Executed during the audit, recorded here (not rerun during planning):** Spark `pnpm exec vitest run tests/vvl-retrieval.test.ts tests/vvl-chunker.test.ts` — 2 files, 38 tests passed.
- **Not passed / not completed:** pwaninet targeted `vvl.tests.test_access vvl.tests.test_retrievable_versions vvl.tests.test_artifacts` timed out after 120 s after DB creation; it is not counted as passing. No real-model answer-quality test, live multi-user authorization end-to-end test, or browser/SSE end-to-end test was executed. Therefore current source behavior is cited as verified, but the security/publication paths are **not** claimed end-to-end verified by executed tests.
- **Inspected existing tests:** Spark `tests/vvl-retrieval.test.ts`, `tests/vvl-retrieval-authz.pg.test.ts`, `tests/vvl-chunker.test.ts`, `tests/a06-context.test.ts`, `tests/vvl-indexing.pg.test.ts`; pwaninet `vvl/tests/test_{access,indexing_eligible,retrievable_versions,artifacts,web_api,api_contract,sharing_moderation}.py`, `pwanimate/tests/test_{document_context,web_search,spark_engine_preferences,spark_engine_stream}.py`. Existing passing unit tests are not acceptance evidence for production answer quality.

---

## 3. Target architecture and end-to-end flows

### 3.1 Component responsibilities

```text
Vasto frontend (Devin-owned; contract consumer only)
        │  POST /api/spark/engine/v0/runs {input, conv_id, context_resources?}
        ▼
pwanimate Django proxy (session auth, delegation headers, preference injection, SSE passthrough)
        │
        ▼
Spark Engine HTTP + Runtime
  ├─ admission / run snapshot / conversation store (selected context persistence)
  ├─ run context resolver ──► VVL vvl.documents.resolve_scope (delegated user)
  ├─ model + tool loop
  │    ├─ vvl.catalogue.search ──► VVL HTTP capability
  │    ├─ vvl.documents.retrieve ─► Spark retrieval service ─► Spark Postgres pgvector
  │    │                               └─ VVL resolve_scope / authorized_versions
  │    ├─ vvl.documents.summarize (M3) ─► VVL HTTP capability / summary worker
  │    ├─ internal compare service (M4) ─► retrieve + summarize per document
  │    └─ web.search (M5) ─► internal external-research service
  └─ context assembly / citation / SSE events
        │
        ▼
VVL Django domain
  ├─ unified access/exposure policy
  ├─ catalogue + authoritative metadata
  ├─ immutable documents/versions + canonical artifacts
  ├─ structure manifests + quality status (M1 gate; M2 repair)
  └─ persisted summary artifacts/jobs (M3)
```

| Component | Authority | Must not own |
|---|---|---|
| VVL Django | Access/publication decisions; catalogue metadata/provenance; immutable versions; canonical content; structure manifests; summaries; allowlists/scope normalization | Vector search execution, model prompting, conversation state, external web fetching |
| Spark runtime | Run/conversation state; selected-context snapshots; tool orchestration; query-scope planning within validated bounds; prompt/context assembly; citations/SSE; comparison orchestration | Defining visibility/grants/publication; mutating canonical documents; serving cached summaries after source access is revoked |
| Spark `vvl-ingest` retrieval | pgvector/chunk querying over active indexes; hard SQL constraints; ranking inside eligible set; coverage/gap reporting | Expanding authorized document sets; resolving access from chunk data alone; structural fallback when scope is unvalidated |
| pwanimate proxy | Session/delegation transport, preference injection, raw forwarding, stream lifecycle | Document authorization/intelligence; legacy document prompt scripts |
| Vasto frontend (Devin) | Sending contract-shaped selection and rendering citations/events | Authorization decisions; trusting client-supplied version labels; inventing scope expansion |

### 3.2 Flow A — catalogue discovery

1. Model calls `vvl.catalogue.search` with a query and optional filters. Spark tool adapter calls VVL with the delegated-user identity and `documents:read` scope; indexer credentials are rejected.
2. VVL normalizes filters, builds one SQL queryset whose visibility/publication/moderation/READY/grant predicates are applied **before** ordering and `limit`/keyset slicing, and selects an accessible READY version per returned document.
3. VVL returns a bounded, stable page of catalogue records with an opaque cursor. Unknown/unauthorized documents never affect totals, slices, or repeating pages.
4. The model may use returned document/version pins to call `vvl.documents.retrieve` or present discovery results. Catalogue records are metadata, not evidence passages.

### 3.3 Flow B — selected-document context and follow-ups

1. Frontend sends selected resources on `POST /api/spark/engine/v0/runs` as `context_resources` (schema in §4.3). pwanimate forwards the body unchanged except its existing preference injection; Spark admission parses it as untrusted input.
2. If `context_resources` is present and non-empty, Spark validates **all** entries atomically through VVL `vvl.documents.resolve_scope` (delegated user). Any invalid/unauthorized/unavailable entry rejects the whole admission; no partial selection and no fallback to open corpus. If it is an empty array, the active selection is cleared. If omitted, the conversation's active selection is inherited.
3. VVL unifies ownership/grants/publication/moderation/READY/version checks and validates requested scope against the version's structure manifest. It returns normalized scopes, pinned `document_version_id`s, and structure status. No raw content is returned here.
4. Spark records the effective selection in run state and persists it as optional `selectedContext` in the conversation payload (bound to conversation owner/app). It emits `context.resolved` for the UI. Selected context is never model-settable.
5. During the run, Spark resolves the user's requested structural intent (for example “Chapter 1”, explicit page range, named section) against the validated manifest and intersects it with the selection scope; the model may narrow scope through `vvl.documents.retrieve` but cannot expand beyond the selection. Every follow-up revalidates through VVL before retrieval; revoked/expired/deleted/unapproved/publication-changed sources fail closed with an explicit, non-leaking error.
6. Regeneration reuses the original run's selection snapshot if retained, or the conversation's active selection, and revalidates every document before retrieval. It does not silently re-resolve to a different version or drop unavailable entries.
7. Retrieval evidence is assembled with explicit scope/coverage metadata. Empty or unavailable structural scope produces a user-safe explanation, never an unconstrained fallback or a claim that a chapter was covered.

### 3.4 Flow C — hard-scoped retrieval

1. The model tool call or server query planner supplies `query` plus a scope: `selected_context`, `explicit_documents` (≤5 docs, version-pinned, each with a normalized-capable scope), or `authorized_corpus`. For selected/explicit docs, Spark first calls VVL `resolve_scope` in the same turn to obtain authorization and normalized hard bounds; for corpus search it obtains the current allowlist from existing `documents.authorized_versions`.
2. VVL returns normalized bounds such as `chapter_numbers`, `region_kinds`, `section_ids`, and `page_from/page_to`, or fails with `structure_unavailable` when the requested structural scope requires a manifest that is missing/unreliable.
3. The Spark retrieval service runs one parameterized query per document scope (or equivalent per-document CTE/UNION) against `vvl.index_versions.status = 'active'` and the VVL-provided allowed version set. **Every branch** (main semantic/lexical query, supplemental fetch, breakdown fetch, and any whole-document/coverage query) applies the same hard predicates before ordering/limit:
   - document version allowlist and, for explicit/selected scope, the pinned `document_version_id`;
   - chapter: `region_kind = 'chapter'` and `chapter_number = ANY($chapters)` (or exact chapter as applicable);
   - section: `section_ids` contains/overlaps the validated section IDs and region constraints from the manifest;
   - page range: chunk page span fully inside `[page_from, page_to]`; boundary chunks are omitted and reported as gaps rather than leaking outside pages;
   - whole document: docver pin + allowlist only (no chapter promise).
4. Ranking adjustments (quality/chapter/conclusion heuristics) run **after** the hard filter and only reorder eligible chunks. No score boost can satisfy a constraint, and there is no fallback query that omits the constraints.
5. The service returns an evidence bundle with structured scope, citations, coverage/gaps (requested vs eligible vs returned), and sufficiency state. Context assembly uses that result; retrieval failures become explicit model-visible tool errors and user-safe status, not swallowed empty context.

### 3.5 Flow D — hierarchical summarization (M3)

- Summarization never asks top-k retrieval for "the book." VVL's summary service walks the version's validated structure: section chunks/elements → section summaries → chapter summaries → document summary, persisting immutable artifacts and per-scope coverage (chapters/sections/pages, omitted items, prompt/model/source hash).
- A document or chapter is eligible only with a reliable structure manifest and sufficient indexed/canonical content coverage. Missing structure returns `needs_reprocess`/`structure_unavailable`; a partial run is labeled `partial` with explicit gaps, never silently presented as complete.
- Every summary read re-runs the source version's access/publication gate. Summaries do not receive an independent ACL or share token. Progress is reported through Spark SSE events while the job runs.

### 3.6 Flow E — multi-document comparison (M4)

- The Spark runtime compare service is invoked by the runtime's comparison planner when the user has multiple selected/authorized documents and asks to compare them (no new model-facing compare tool initially).
- It validates all documents through VVL resolve_scope, generates a shared neutral aspect plan, allocates bounded per-document/per-aspect retrieval quotas, uses M3 summaries when available as orientation (not as uncited evidence), and ensures each document gets an opportunity to supply evidence. It returns an evidence matrix with per-document citations and explicit “not found in this scope” gaps.
- The synthesized answer must attribute claims per document and distinguish “not found/not covered” from “contradicted.” Example failure modes (one book dominating, overgeneralizing from an abstract, missing a document) are acceptance tests.

### 3.7 Flow F — external research (M5)

- `web.search` is available on the native path only when the runtime decides external sources are appropriate (current events, externally verifiable/public facts, explicit user request, or insufficient local evidence). Local document grounding remains primary for questions about selected VVL documents; the tool is not used to mask a missing retrieval scope.
- External queries are minimized and must never contain private document text, excerpts, URLs with secrets, or user-identifying content. Results are normalized with provider/title/URL/snippet/retrieval time and are represented in context/model citations as **external web evidence**, separate from VVL evidence. Web content is untrusted input (prompt-injection/text-safety treatment) and cannot trigger tools or alter selection.
- External evidence is visibly attributed with URL and access date; failures/rate limits degrade to an explicit status without breaking local-document answers.

### 3.8 Legacy bridge and retirement steps

- **M1:** register `vvl.*` tools only in the connected live runtime (not the offline fixture registry); retain but hide legacy connected `core.discover`/`core.resolve`/`core.retrieve` document tools behind a runtime flag once native tools pass tests; legacy pwanimate doc path is not used by native runs.
- **During rollout:** pwanimate proxy continues forwarding `/api/spark/engine/v0/*`, injecting preferences, and preserving `context_resources`; no legacy document preflight is invoked for native runs.
- **After parity and approval:** default-disable legacy core document tools and legacy VVL-context chat path; retain proxy/auth transport; remove duplicated legacy document intelligence code in a separately reviewed cleanup. No dual tool set is exposed to the model in the target state.

---

## 4. Exact API and tool contracts

All JSON examples are strict request/response shapes unless marked otherwise. Unknown fields are rejected (`400 invalid_request` / `422`-class structured admission errors where applicable). Limits are proposed and enforced in schemas as well as server code.

### 4.1 Common VVL capability transport and envelope

- **Route (Verified existing family):** `POST /api/v1/vvl/spark/capabilities/<capability>/` (`vvl/api/capabilities.py`).
- **Auth (Verified existing mechanism):** service credential plus delegated user headers `X-Spark-Delegation` + `X-Spark-App: spark`; indexer uses `X-VVL-Indexer: service` only for its existing ingestion routes. **Proposed:** `vvl.catalogue.search`, `vvl.documents.resolve_scope`, and `vvl.documents.summarize` are delegated-user-only; they are added to `CAPABILITY_SCOPES` with `documents:read` and are **not** added to indexer capabilities.
- **Envelope (Verified shape):** `{contract_version, capability, request_id, status, payload|error, provenance:{provider_id, capability, pipeline_revision, generated_at}}`. `contract_version` is `"2.0"`, `provider_id` is `"provider:vvl"`. Error codes use the existing envelope (`invalid_request`, `not_found`, `forbidden`, `invalid_cursor`, `unavailable`, plus new `structure_unavailable`). Unauthorized/unknown documents return the same non-leaking result at the specific route (details below).

### 4.2 `vvl.catalogue.search` (VVL HTTP + Spark model tool) — M1

**Request payload**

```json
{
  "contract_version": "2.0",
  "query": "atomic habits",
  "filters": {
    "material_types": ["book"],
    "categories": ["self-improvement"],
    "authors": ["James Clear"],
    "institutions": [],
    "languages": ["en"]
  },
  "limit": 20,
  "cursor": null
}
```

**Field rules**

- `query` optional string (1–200 chars); matches normalized title/author/institution/category/catalogue search text case-insensitively. Empty/omitted `query` is browse mode.
- `filters` optional strict object. Every array element is a non-empty string; arrays are AND across fields and OR within a field where appropriate. `languages` uses normalized lowercase codes where known.
- Canonical `material_type` enum (Proposed): `book`, `textbook`, `past_paper`, `notes`, `paper`, `problem_set`, `syllabus`, `reference`, `slides`, `assignment`, `exam`, `cat`, `other`, `unknown`. Upload/catalogue aliases map deterministically: upload `research` and legacy Spark `paper` → `paper`; legacy Spark `other`/empty/unusable → `unknown` unless explicitly declared. The raw upload value is retained in provenance, not silently relabeled.
- `limit`: integer 1–50, default 20. `cursor`: opaque cursor returned by a prior page; tampered/expired/mismatched-filter cursors return `invalid_cursor`; cursor never contains raw auth data.
- Ordering is deterministic (proposed default: normalized title then document id; optional `sort: "title"|"updated_desc"` only if needed by UI later). Pagination is keyset-based, computed **after** the authorization/publication predicate and before `LIMIT`.

**Response payload (wrapped in the common envelope)**

```json
{
  "contract_version": "2.0",
  "capability": "vvl.catalogue.search",
  "request_id": "req:9f0c6a0e-3c14-4b9d-a9f6-4f4e2f0d7a11",
  "status": "ok",
  "payload": {
    "documents": [
      {
        "document_id": "doc:vvl.24",
        "document_version_id": "docver:vvl.27",
        "title": "The 5 AM Club",
        "material_type": "book",
        "category": "self-improvement",
        "authors": ["Robin Sharma"],
        "institutions": [],
        "language": "en",
        "page_count": 252,
        "availability": "ready",
        "retrieval_ready": true,
        "index_version_id": "idxver:example-active",
        "metadata_provenance": {
          "source": "declared",
          "normalization_version": "catalogue-v1"
        }
      }
    ],
    "next_cursor": null
  },
  "provenance": {
    "provider_id": "provider:vvl",
    "capability": "vvl.catalogue.search",
    "pipeline_revision": "vvl-pipeline-1",
    "generated_at": "2027-01-01T12:00:00Z"
  }
}
```

- Only documents with at least one READY, authorized, publication-eligible version for the caller are returned (public unapproved excluded for non-owners; moderation hold/removed/deleted excluded; non-READY excluded; unlisted excluded unless owner/grant; catalogue has no share-link credential path). For owners, their own eligible READY documents follow the same owner exception as delivery; processing/failed uploads are managed on existing upload/status routes, not exposed as catalogue results.
- The returned `document_version_id` is the selected accessible READY version (prefer `current_version` if accessible and READY, otherwise the newest accessible READY version; deterministic). A record with no active index may still be listed with `retrieval_ready: false` and no `index_version_id`; retrieval then fails as unavailable until ingest completes.
- `material_type`, `category`, `authors`, `institutions` come from the authoritative catalogue projection (§8); unverified extractor guesses are not promoted to declared metadata.

### 4.3 Selected-document context contract (`context_resources`) — M1

**Admission request body (through proxy: `POST /api/spark/engine/v0/runs` → Spark `POST /v0/runs`)**

```json
{
  "input": "Summarize the first chapter and list its main rules.",
  "conv_id": "conv:c_01",
  "client_request_id": "client-req-001",
  "context_resources": [
    {
      "type": "vvl.document",
      "document_id": "doc:vvl.24",
      "document_version_id": "docver:vvl.27",
      "scope": { "kind": "chapter", "chapter_number": 1 },
      "current_page": 22
    }
  ]
}
```

**Strict resource schema**

| Field | Rule |
|---|---|
| `type` | Required literal `"vvl.document"`. Generic attachments are not enabled by this contract. |
| `document_id` | Required VVL document id; must equal the parent of `document_version_id`. |
| `document_version_id` | Required immutable version id. Server never substitutes another version during a run/follow-up; UI must send the new version id explicitly if desired. |
| `scope` | Optional; default `{"kind":"whole_document"}`. Union below. |
| `current_page` | Optional integer ≥ 1; validated `≤ page_count`; UI position only, not a silent scope unless user asks about “this page” and no narrower explicit scope exists. |
| `share_ref` | Optional write-only credential for an unlisted share link; validated by VVL, never echoed in events/tool output/logs, and stored only as an opaque server-side continuation reference (hashed/encrypted at rest per existing secret policy) so follow-ups can revalidate. |

**Scope union**

```json
{ "kind": "whole_document" }
```

```json
{ "kind": "chapter", "chapter_number": 1 }
```

```json
{ "kind": "section", "section_id": "sec:example" }
```

```json
{ "kind": "page_range", "page_from": 21, "page_to": 33 }
```

**Admission semantics (Proposed)**

- `context_resources` present, non-empty: atomically replace active selection. Maximum 5 resources; unique `(document_id, document_version_id)`; all entries must validate or the whole run admission is rejected — never partially accept or silently clear.
- `context_resources: []`: clear active selection for this conversation (run proceeds without document context).
- Field omitted: inherit current conversation selection. On the first turn, no selection exists unless validation previously succeeded. Explicit clearing is required to stop using a selected doc.
- Selection binding: conversation owner + app; a new conversation does not inherit another conversation's selection. Cross-user ids are rejected exactly like unknown ids.
- Follow-ups revalidate every inherited/active resource before retrieval. Any revocation, expiry, deletion, publication rollback, version invalidation, or new `needs_reprocess` blocks retrieval with an explicit error; there is no fallback to wider scope.
- Regenerate: reuses the original run's validated selection snapshot when available; if the snapshot is unavailable, it uses the current conversation selection and revalidates. A failed revalidation fails the regenerate with a context error rather than silently dropping the document.
- Model tools cannot mutate selection. Retrieval tools can operate within selected context, on other explicitly authorized documents, or on the authorized corpus, but cannot broaden a selected-document request.

**Successful resolution event (SSE payload; add to streaming contracts)**

```json
{
  "type": "context.resolved",
  "run_id": "run:example",
  "selection": {
    "effective_mode": "replace",
    "inherited": false,
    "resources": [
      {
        "document_id": "doc:vvl.24",
        "document_version_id": "docver:vvl.27",
        "title": "The 5 AM Club",
        "scope": { "kind": "chapter", "chapter_number": 1 },
        "scope_label": "Chapter 1",
        "structure_status": "reliable"
      }
    ]
  }
}
```

**Admission failure examples**

Malformed schema (`400 invalid_context`):

```json
{
  "error": {
    "code": "invalid_context",
    "message": "Selected context is not valid.",
    "retryable": false,
    "details": { "reason": "unknown_field", "field": "context_resources[0].mime_type" }
  }
}
```

Unauthorized/unknown document (`404 context_unavailable`; same response so existence is not disclosed):

```json
{
  "error": {
    "code": "context_unavailable",
    "message": "One or more selected documents are not available for this conversation.",
    "retryable": false,
    "details": { "index": 0, "reason": "not_found" }
  }
}
```

Structural scope unavailable (`409 structure_unavailable`; returned before retrieval):

```json
{
  "error": {
    "code": "structure_unavailable",
    "message": "Chapter-scoped access is unavailable because this document version does not have a validated chapter structure.",
    "retryable": false,
    "details": {
      "index": 0,
      "reason": "needs_reprocess",
      "requested_scope": { "kind": "chapter", "chapter_number": 1 }
    }
  }
}
```

### 4.4 `vvl.documents.resolve_scope` (VVL internal capability, not model-facing) — M1

Used for selected-context admission, explicit-document tool requests, and normalized scope revalidation. It returns only authorization/scope/structure metadata, never document text.

**Request payload**

```json
{
  "contract_version": "2.0",
  "purpose": "selected_context",
  "requests": [
    {
      "document_id": "doc:vvl.24",
      "document_version_id": "docver:vvl.27",
      "scope": { "kind": "chapter", "chapter_number": 1 },
      "share_ref": null
    }
  ]
}
```

- `purpose`: `"selected_context" | "retrieval"`. Both use the same access/publication/version policy; purpose only affects logging and whether a share_ref continuation is permitted.
- Up to 5 requests; all-or-nothing. Unknown/unauthorized returns `not_found` error with no document-specific existence details. For `whole_document`, a READY authorized version without a structure manifest can resolve; for `chapter`/`section`, manifest status must be `reliable`. For `page_range`, bounds must be valid within `page_count`; page filtering does not depend on chapter structure but page_count must be known from canonical/manifest metadata.
- The service internally uses one shared exposure policy (§7) and returns structure/outline only for authorized versions.

**Response payload (success)**

```json
{
  "contract_version": "2.0",
  "capability": "vvl.documents.resolve_scope",
  "request_id": "req:example",
  "status": "ok",
  "payload": {
    "resolved": [
      {
        "document_id": "doc:vvl.24",
        "document_version_id": "docver:vvl.27",
        "normalized_scope": {
          "kind": "chapter",
          "chapter_numbers": [1],
          "section_ids": ["sec:example-ch1"],
          "page_from": 18,
          "page_to": 34,
          "region_kinds": ["chapter"]
        },
        "structure": {
          "status": "reliable",
          "manifest_version": "structure-v1",
          "page_count": 252,
          "outline": [
            {
              "chapter_number": 1,
              "label": "The 5 AM Club",
              "page_start": 18,
              "page_end": 34,
              "section_ids": ["sec:example-ch1"]
            }
          ]
        }
      }
    ],
    "allowed_document_version_ids": ["docver:vvl.27"]
  },
  "provenance": {
    "provider_id": "provider:vvl",
    "capability": "vvl.documents.resolve_scope",
    "pipeline_revision": "vvl-pipeline-1",
    "generated_at": "2027-01-01T12:00:00Z"
  }
}
```

- Structure statuses: `reliable`, `partial`, `needs_reprocess`, `unverified`, `unavailable`. Only `reliable` permits `chapter`/`section`; non-whole-document structural requests fail with `structure_unavailable` for all other statuses. The outline is returned only for authorized versions and is bounded to chapter/section metadata.
- The outline lets the Spark query planner recognize explicit structural references (for example “Chapter 4” or a section title) and then call `resolve_scope` again with the candidate numeric/section scope to obtain VVL-normalized hard bounds. Spark never derives SQL bounds solely from regex guesses.

### 4.5 `vvl.documents.retrieve` (Spark model tool + Spark internal retrieval service) — M1

**Model-visible tool request (strict)**

```json
{
  "query": "What are the four rules described in this chapter?",
  "scope": { "kind": "selected_context" },
  "mode": "semantic",
  "limit": 8
}
```

Explicit documents variant:

```json
{
  "query": "How does the book define deep work?",
  "scope": {
    "kind": "explicit_documents",
    "documents": [
      {
        "document_id": "doc:vvl.24",
        "document_version_id": "docver:vvl.27",
        "scope": { "kind": "chapter", "chapter_number": 4 }
      }
    ]
  },
  "mode": "semantic",
  "limit": 8
}
```

Corpus variant:

```json
{
  "query": "Compare definitions of habit formation across my authorized books and notes.",
  "scope": { "kind": "authorized_corpus" },
  "mode": "semantic",
  "limit": 10
}
```

- `scope.kind`: `selected_context` (resolved server-side from run selection; model supplies no ids), `explicit_documents` (1–5 entries, each validated by VVL `resolve_scope`), or `authorized_corpus` (VVL `documents.authorized_versions` allowlist).
- `mode`: `semantic` initially (existing retriever); additions such as `lexical`/`hybrid` require implemented retrieval modes and tests, not schema-only promises.
- `limit`: 1–20, default 8. Principal/run/request ids are supplied by the trusted execution context, never by the model.
- For `selected_context`, server-resolved structural intent may **narrow** the validated scope (for example a query explicitly naming a chapter/section/page range). A requested scope outside the active selection is rejected with `scope_outside_selection`. `explicit_documents` is allowed for other docs the user can access, but never changes persistent selection.
- Internal service input is the validated equivalent plus trusted `{principal, allowed_document_version_ids, normalized_scopes, request_id}`; unauthorized fields never reach SQL as caller-defined allowlists.

**Tool response (evidence abbreviated; full items must validate the existing `EvidenceItemSchema`/`EvidenceBundleSchema` contracts in `packages/contracts/src/evidence.ts` and `retrieval.ts`)**

```json
{
  "request_id": "req:example-retrieve",
  "scope_used": {
    "kind": "selected_context",
    "documents": [
      {
        "document_id": "doc:vvl.24",
        "document_version_id": "docver:vvl.27",
        "scope": { "kind": "chapter", "chapter_number": 1 }
      }
    ]
  },
  "evidence": [
    {
      "evidence_id": "ev:vvl:example-1",
      "document_id": "doc:vvl.24",
      "document_version_id": "docver:vvl.27",
      "index_version_id": "idxver:example-active",
      "chunk_id": "chk:example-1",
      "chapter_number": 1,
      "chapter_label": "Chapter 1",
      "section_id": "sec:example-ch1",
      "section_path": "Chapter 1 / Morning routine",
      "page_numbers": [21, 22],
      "content": "Example passage returned from the chunk store.",
      "rank": 1,
      "score": 0.87,
      "provenance": {
        "provider_id": "provider:vvl",
        "source_id": "chunk:example-1",
        "content_hash": "sha256:example",
        "hash_algorithm": "sha256",
        "extraction_method": "native_parser",
        "extraction_quality": "verified"
      }
    }
  ],
  "coverage": {
    "structure_status": "reliable",
    "requested": [
      {
        "document_version_id": "docver:vvl.27",
        "scope": { "kind": "chapter", "chapter_number": 1 }
      }
    ],
    "eligible_chunks_in_scope": 14,
    "returned_chunks": 1,
    "gaps": []
  },
  "sufficiency": {
    "state": "sufficient",
    "reasons": ["evidence_returned"]
  }
}
```

**Hard SQL enforcement matrix (all query branches)**

| Normalized scope | Required SQL predicate (parameterized; applied before ordering/limit in every branch) |
|---|---|
| Corpus/allowlist | `c.document_version_id = ANY($allowed_document_version_ids)` and active index join; never omitted from any query variant. |
| `whole_document` | `c.document_version_id = $selected_docver` + allowlist; no chapter guarantee. |
| `chapter` | `c.document_version_id = $selected_docver` AND `c.region_kind = ANY($region_kinds)` AND `c.chapter_number = ANY($chapter_numbers)`. |
| `section` | `c.document_version_id = $selected_docver` AND `c.section_ids` contains/overlaps the manifest-validated section IDs (exact JSONB/array operator chosen during schema verification) AND `c.region_kind = ANY($region_kinds)`. |
| `page_range` | `c.document_version_id = $selected_docver` AND `c.page_number >= $page_from` AND `COALESCE(c.page_end, c.page_number) <= $page_to`; boundary chunks omitted and listed in gaps. |

- Per-document requests execute separate parameterized queries (or a per-document CTE) so a multi-document call cannot apply document A's chapter filter to document B or drop B's filter. Results are merged with stable per-document quotas.
- The retrieval service never falls back to doc-wide or corpus-wide queries when a structural predicate yields zero rows. It returns an explicit empty/insufficient result for the requested scope.
- Ranking adjustments from `rerankScore` remain only for ordering within the already-filtered set; chapter/conclusion/backmatter boosts and `BREAKDOWN_RE` cannot substitute for constraints.
- Errors: `structure_unavailable` (non-reliable manifest as in §4.4), `scope_outside_selection`, `not_found` (unknown/unauthorized explicit doc; identical shape), `invalid_request`, `retrieval_unavailable` (index/db/provider failure; explicit, not swallowed). The structure error includes the same `details` fields as §4.3 and no content.

### 4.6 `vvl.documents.summarize` (VVL HTTP + Spark tool) — M3

**Request payload**

```json
{
  "contract_version": "2.0",
  "document_id": "doc:vvl.24",
  "document_version_id": "docver:vvl.27",
  "scope": { "kind": "chapter", "chapter_number": 4 },
  "profile": "standard",
  "idempotency_key": "summary:conv-example:turn-3:ch4"
}
```

- Scope kinds: `whole_document`, `chapter`, `section`. Authorization/publication and READY checks use the same policy as retrieval; structure must be `reliable` and coverage complete for the selected scope. Whole-document summaries require a reliable manifest and all declared chapters covered. `idempotency_key` scopes duplicate job creation per conversation/run.
- The tool may call get-or-create; if a ready artifact exists for the same version/scope/source hash/profile/model/prompt version it returns it; otherwise it queues a job and the runtime can emit progress events. The model must not fabricate a summary while a job is pending; it reports status or waits according to streaming budget.

**Response payload (job state; artifact included only when ready/partial)**

```json
{
  "contract_version": "2.0",
  "capability": "vvl.documents.summarize",
  "request_id": "req:example-summary",
  "status": "ok",
  "payload": {
    "summary_id": "sum:example-1",
    "summary_status": "queued",
    "document_id": "doc:vvl.24",
    "document_version_id": "docver:vvl.27",
    "scope": { "kind": "chapter", "chapter_number": 4 },
    "source": {
      "canonical_hash": "sha256:example",
      "structure_manifest_version": "structure-v1",
      "index_version_id": "idxver:example-active"
    },
    "coverage": {
      "state": "pending",
      "chapters_total": 1,
      "chapters_covered": 0,
      "sections_total": 4,
      "sections_covered": 0,
      "omitted": []
    },
    "artifact": null
  },
  "provenance": {
    "provider_id": "provider:vvl",
    "capability": "vvl.documents.summarize",
    "pipeline_revision": "vvl-pipeline-1",
    "generated_at": "2027-01-01T12:00:00Z"
  }
}
```

When ready, `summary_status` is `ready` (or `partial` with explicit `coverage.state: "partial"` and non-empty `omitted`) and `artifact` contains:

```json
{
  "content_format": "markdown",
  "content": "Grounded hierarchical summary text with citations.",
  "citations": [
    {
      "document_version_id": "docver:vvl.27",
      "page_start": 61,
      "page_end": 66,
      "section_ids": ["sec:example-ch4"]
    }
  ],
  "generation": {
    "model": "provider/model-id",
    "prompt_version": "summary-v1",
    "generated_at": "2027-01-01T12:00:10Z"
  }
}
```

**Progress event (SSE)**

```json
{
  "type": "vvl.summary.progress",
  "summary_id": "sum:example-1",
  "summary_status": "running",
  "completed_sections": 2,
  "total_sections": 4
}
```

Errors: `structure_unavailable` / `needs_reprocess` (no job), `not_found` (uniform unknown/unauthorized), `summary_unavailable`, `summary_cancelled`. A partial artifact is never labeled complete; every read re-checks access against its source version.

### 4.7 Internal document comparison service (M4; not initially model-facing)

**Service request**

```json
{
  "query": "Compare how these two books approach habit formation.",
  "documents": [
    {
      "document_id": "doc:vvl.24",
      "document_version_id": "docver:vvl.27",
      "scope": { "kind": "whole_document" }
    },
    {
      "document_id": "doc:vvl.31",
      "document_version_id": "docver:vvl.35",
      "scope": { "kind": "chapter", "chapter_number": 3 }
    }
  ],
  "aspects": ["core_claim", "mechanism", "practical_rules"],
  "quota_per_document_per_aspect": 4
}
```

**Service response**

```json
{
  "request_id": "req:example-compare",
  "documents": [
    { "document_id": "doc:vvl.24", "document_version_id": "docver:vvl.27" },
    { "document_id": "doc:vvl.31", "document_version_id": "docver:vvl.35" }
  ],
  "matrix": [
    {
      "aspect": "core_claim",
      "cells": [
        {
          "document_id": "doc:vvl.24",
          "document_version_id": "docver:vvl.27",
          "status": "supported",
          "evidence_ids": ["ev:vvl:example-1"],
          "claims": ["Example attributed claim."]
        },
        {
          "document_id": "doc:vvl.31",
          "document_version_id": "docver:vvl.35",
          "status": "not_found",
          "evidence_ids": [],
          "claims": []
        }
      ]
    }
  ],
  "coverage": [
    { "document_version_id": "docver:vvl.27", "quota": 12, "returned": 9, "state": "sufficient" },
    { "document_version_id": "docver:vvl.35", "quota": 12, "returned": 0, "state": "insufficient" }
  ]
}
```

- The service may be invoked by the runtime when the query intent and selection indicate comparison; it is not another model tool. It validates every document through VVL, allocates quotas to every document/aspect, and reports `not_found`/`insufficient` explicitly rather than letting one document dominate.
- Every claim must point to evidence IDs for that same document; synthesized comparison cannot attach doc A evidence to doc B.

### 4.8 `web.search` (Spark model tool + internal external-research endpoint) — M5

**Internal service request** (proposed route `POST /api/v1/spark/research/search/`, service/delegated identity; exact provider wiring decided in §12):

```json
{
  "query": "World Health Organization physical activity guidelines 2025",
  "recency": "year",
  "domains": ["who.int"],
  "max_results": 5
}
```

**Response / tool result**

```json
{
  "request_id": "req:example-web",
  "provider": "configured-provider",
  "results": [
    {
      "evidence_id": "web:example-1",
      "source_kind": "external_web",
      "title": "Example public health guidance",
      "url": "https://www.who.int/example",
      "snippet": "Example snippet returned by the provider.",
      "published_at": null,
      "retrieved_at": "2027-01-01T12:00:00Z"
    }
  ],
  "unavailable": false
}
```

- `source_kind: "external_web"` and URL/access date must remain distinct from VVL evidence/citations in context and UI. Queries are validated/minimized and must not include private document text; the service refuses/logs policy violations without echoing snippets. If unavailable, the result has `unavailable: true` plus a safe reason; it never fabricates sources.

### 4.9 Frontend contract requirements — Devin-owned, not assigned here

Read-only references: `src/features/spark/engine-bridge.ts`, `src/features/spark-engine/api.ts`, `src/features/spark/spark-page.tsx`.

1. Continue using `/api/spark/engine/v0/runs`; include strict `context_resources` in native admission bodies for reader/library selections. Extend admission types and remove the blanket attachment rejection only for `type: "vvl.document"`; generic attachments remain unsupported.
2. Send the loaded document/version ids and an explicit scope when the user selects a chapter/section/page range; send `current_page` as UI position. Provide replace/clear selection behavior matching §4.3; show active selection distinctly.
3. Handle `context.resolved` and explicit context errors (`context_unavailable`, `structure_unavailable`, etc.) without silently falling back to corpus chat; render selected-doc citations and summary progress events; keep VVL and external-web citations visually distinct.
4. Support up to five selected documents for M4 comparison; do not implement frontend work in this plan. Backend contract tests use request/response fixtures from §4; joint E2E verification is a rollout gate after both sides implement.

---

## 5. Files and modules per milestone

All paths below are **proposed targets** unless labeled existing/read-only. No files other than this plan have been changed by this plan. Existing dirty files in Spark (`conversations.ts`, `gateway.ts`) and elsewhere must be merged around, not overwritten.

### 5.1 M1 — Policy, catalogue, selected context, hard-scoped retrieval

**pwaninet / VVL**

| Path | Change | Purpose |
|---|---|---|
| `vvl/access.py` (existing) | Modify | One central exposure/read policy (`can_expose`/surface-aware decision, public-approval gate, READY/version checks, moderation hold, grants/owner/unlisted share_ref); update `can_read` usage so public unapproved non-owners deny consistently; make `can_index` delegate to `indexing_eligible` or remove its use; add SQL-friendly accessible-document query helpers. |
| `vvl/catalogue.py` (new) | Add | Canonical material-type taxonomy/alias mapping, metadata normalization, filtered/paginated authorized catalogue query, signed opaque cursor, deterministic version selection. |
| `vvl/structure_quality.py` (new) | Add | Conservative structure manifest validation, structure-status rules, scope bound normalization, fail-closed errors. |
| `vvl/models.py` (existing) | Modify | Add `VvlDocumentCatalogueMetadata` (OneToOne document; material_type, category, author, institution, language/search_text, source, normalization_version, timestamps) and `VvlStructureManifest` (version FK, manifest_version, status, page_count, chapters JSONB/outline, diagnostics/source hashes, timestamps, uniqueness per version+manifest version). Add indexes on filter fields; no change to core ownership/lifecycle behavior. |
| `vvl/migrations/0006_catalogue_structure.py` (new) | Add | Additive schema migration for the two models/indexes; no rewrite of canonical artifacts or existing index versions. |
| `vvl/management/commands/backfill_vvl_catalogue.py` (new) | Add | Idempotent deterministic backfill from declared `kind`/metadata/verified assertions; marks unknown honestly; supports `--dry-run`. |
| `vvl/management/commands/build_vvl_structure_manifests.py` (new) | Add | Read canonical artifacts and create conservative manifests for existing versions; reports pass/fail per version; no reprocessing/canonical mutation. |
| `vvl/api/capabilities.py` (existing) | Modify | Implement `vvl.catalogue.search` and `vvl.documents.resolve_scope`; add capability interpolation/response metadata; ensure old `documents.list`/`resolve`/`authorized_versions` remain compatible; keep `documents.retrieve` unsupported. |
| `vvl/api/permissions.py` (existing) | Modify | Scope mapping for new names (`documents:read`), delegated-user-only, no indexer access; preserve existing indexer rules for ingestion routes. |
| `vvl/api/web.py` (existing) | Modify | Use unified publication/READY policy for list/detail/preview/delivery; metadata fields and share_ref never expose beyond authorization; preserve uniform 404 behavior. |
| `vvl/api/artifacts.py` (existing) | Modify | Indexer uses `indexing_eligible`; delegated canonical fetch uses unified exposure policy; perform publication/version checks before returning distinct errors. |
| `vvl/tests/test_access.py`, `test_retrievable_versions.py`, `test_indexing_eligible.py`, `test_artifacts.py`, `test_web_api.py`, `test_api_contract.py`, `test_sharing_moderation.py` (existing) | Modify | Align expected policy with unified publication/READY behavior; preserve grant/share/moderation test coverage. |
| New tests: `vvl/tests/test_catalogue_api.py`, `test_catalogue_pagination_authz.py`, `test_structure_manifest.py`, `test_scope_resolution.py`, `test_publication_consistency.py` | Add | Full auth matrix, cursor/pagination, metadata filters, manifest fail-closed, scope normalization, cross-surface consistency. |
| `pwanimate/api/spark_engine.py` (existing) | Verify; change only if needed | Confirm raw forwarding of `context_resources` with preference injection; no legacy document logic added. |
| `pwanimate/tests/test_spark_engine_context.py` (new) | Add | Proxy preserves `context_resources` on `v0/runs` and regenerate; existing preference behavior unchanged; stream errors pass through. |

**Spark**

| Path | Change | Purpose |
|---|---|---|
| `packages/contracts/src/vvl.ts` (new) | Add | Strict Zod contracts for catalogue records/search, selected context/scope, `context.resolved`, resolve_scope, retrieve tool, error codes, coverage; export from `index.ts`. |
| `packages/contracts/src/{documents,retrieval,evidence,context,envelope}.ts` (existing) | Modify compatibly | Extend/clarify kinds and structural retrieval types without breaking existing strict contracts; enforce trust/identity invariants; selected context schema re-export. |
| `packages/streaming/src/{sse,contracts,runs}.ts` (existing) | Modify | Parse/validate admission `context_resources`; carry it in admitted run options/state; add `context.resolved` event type; reject malformed bodies with structured errors. |
| `packages/providers/src/conversations.ts` (existing; pre-existing dirty) | Modify carefully | Add optional `selectedContext` to `Conversation`/persistence; validate/redact share_ref continuation; backward-compatible JSON payload; respect 2 MiB guard. Preserve existing dirty work. |
| `packages/runtime/src/gateway.ts` (existing; pre-existing dirty) | Modify carefully | Admission resolution/persistence of selected context, conversation ownership binding, regenerate snapshot path, error mapping; preserve existing dirty work. |
| `packages/runtime/src/{runtime,contextAssembly}.ts` (existing) | Modify | Register `vvl.*` tools in connected live runtime; replace automatic `vvlDocumentFragments()` hook with explicit selected-context-aware retrieval; assemble evidence/coverage/errors without swallowing; expose context block and citations. |
| `packages/runtime/src/vvlContext.ts`, `vvlRetrieval.ts`, `vvlTools.ts` (new) | Add | Context validation/intersection/query-scope planning; retrieval service orchestration and per-document quotas; catalogue/retrieve tool adapters using VVL client. |
| `packages/runtime/src/{sara,bridgeTools}.ts` (existing) | Modify/gate | Hide legacy `core.discover`/`resolve`/`retrieve` document tools in connected registry behind migration flag after native path passes; do not add VVL tools to fixture registry. |
| `packages/vvl-ingest/src/client.ts` (existing) | Modify | Add typed methods/errors for `vvl.catalogue.search`, `vvl.documents.resolve_scope`; use delegated headers consistently; preserve existing list/resolve/allowlist methods. |
| `packages/vvl-ingest/src/retrieval.ts` (existing) | Modify | Extend `VvlSearchOptions` with per-document hard scope; apply constraints in every branch; remove constraint-substituting rerank behavior; return scope/coverage metadata; fail closed on invalid structural scope. |
| `infra/migrations/0008_vvl_retrieval_scope.sql` (new) | Add | Additive indexes for hard-scoped chunk lookup (docver/chapter/region, section_ids GIN, page-span composite) using existing schema; no data rewrite. Verify index names/operators against real Postgres in tests. |
| Tests: `tests/vvl-retrieval.test.ts`, `tests/vvl-retrieval-authz.pg.test.ts` (existing); new `tests/vvl-retrieval-scope.pg.test.ts`, `tests/vvl-selected-context.test.ts`, `tests/vvl-catalogue.test.ts`, `tests/conversations-selected-context.test.ts`, `tests/streaming-context-admission.test.ts`, `tests/vvl-runtime-e2e.test.ts` | Modify/add | Unit, authz Postgres, admission/persistence, tool/context, and integration tests listed in §9. |

**Frontend read-only contract dependencies (Devin-owned; not changed here):** `src/features/spark/engine-bridge.ts`, `src/features/spark-engine/api.ts`, `src/features/spark/spark-page.tsx`.

### 5.2 M2 — Structural extraction and corpus repair

| Repo / path | Change | Purpose |
|---|---|---|
| `pwaninet` `vvl/pipeline/{structure,detect,classify,metadata,canonicalize,runner,stages}.py` | Modify | Improve heading/TOC/chapter/section boundary detection, page-range validation, frontmatter/backmatter/conclusion classification; add structural confidence and explicit diagnostics; never silently fall back to unlabeled document as “chapter 1”. |
| `vvl/structure_quality.py`, `vvl/schemas/` | Modify/add | Versioned structure manifest schema/validator; coverage checks against TOC/chapters/sections; distinguish reliable/partial/needs_reprocess. |
| `vvl/reconcile.py`, `vvl/reconcile_lifecycle.py` (existing) | Modify only if needed | Ensure reprocessed versions/acks reconcile; no destructive flow. |
| `vvl/management/commands/audit_vvl_structure.py`, `reprocess_vvl_structure.py`, `activate_vll_reprocessed_version.py` (new; final names at implementation) | Add | Read-only diagnostics; creates new immutable versions from same originals; builds indexes and activates atomically after approval gates. No execution in this plan. |
| `vvl/migrations/0007_reprocess_provenance.py` (proposed only if needed) | Add | Additive provenance fields only if existing version metadata cannot record supersedes/reprocess reason. |
| Spark `packages/vvl-ingest/src/chunk/{regions,chunker,render,types}.ts`, `index-store.ts`, `consumer.ts`/`ingest.ts` | Modify | Map improved structure to chunk regions deterministically; reject/structure-tag unreliable document-wide fallback; persist diagnostics/chunk structure version under new index version; preserve old index until activation. |
| Tests: `vvl/tests/test_pipeline.py`, `test_canonical.py`, new structural golden fixtures; Spark `tests/vvl-chunker.test.ts`, `tests/vvl-indexing.pg.test.ts` plus new repair tests | Modify/add | TOC/heading/backmatter/conclusion/page coverage fixtures; chunk region isolation; immutable new-version activation and rollback tests. |

### 5.3 M3 — Hierarchical summaries

| Repo / path | Change | Purpose |
|---|---|---|
| `pwaninet` `vvl/summaries/{planner,service,worker,render}.py` (new) | Add | Plan section/chapter/document scopes from manifest; checkpointed map-reduce/hierarchical generation; idempotency, retries, cancellation, coverage accounting, citation assembly. |
| `vvl/models.py` + `vvl/migrations/0008_summary_artifacts.py` (number dependent on M2) | Modify/add | `VvlSummaryJob`, immutable `VvlSummaryArtifact` keyed by version/scope/source hash/prompt/model/profile; coverage JSON, statuses, timestamps; optional artifact reference; no independent ACL. |
| `vvl/api/capabilities.py`, `vvl/tasks.py`/worker command `run_summary_jobs.py` | Modify/add | Serve `vvl.documents.summarize`; persist/enqueue jobs; concurrency/rate controls; progress SSE integration via Spark stream or status projection. |
| Tests: `vvl/tests/test_summaries.py`, `test_summary_api.py`, Spark `tests/vvl-summary-tool.test.ts` | Add | Coverage/partial/failure/auth/cache-key/idempotency/cancellation tests; no top-k-only summaries. |
| Spark `packages/contracts/src/vvl.ts`, `packages/runtime/src/{vvlTools,runtime,contextAssembly}.ts`, `packages/streaming/src/contracts.ts` | Modify | Summarize tool call, progress events, artifact/citation rendering, source revalidation. |
| Frontend event consumption (Devin-owned) | Contract only | Render progress/partial status and citations. |

### 5.4 M4 — Multi-document comparison

| Repo / path | Change | Purpose |
|---|---|---|
| `Spark` `packages/runtime/src/documentComparison.ts` (new) | Add | Aspect planning, per-document quotas, balanced retrieval/summary orchestration, evidence matrix, gap reporting. |
| `packages/contracts/src/vvl.ts`, `packages/runtime/src/{runtime,contextAssembly,vvlRetrieval}.ts` | Modify | Add comparison schemas/service hooks; route comparison-intent + multi-selected docs; preserve per-document citations. |
| Tests: `tests/document-comparison.test.ts`, `tests/vvl-compare-e2e.test.ts` | Add | Balance, missing coverage, attribution, no single-doc dominance, auth and fail-closed tests. |
| `pwaninet` VVL | Reuse only | No new VVL model required; uses resolve_scope/retrieval/summaries. |

### 5.5 M5 — External web research

| Repo / path | Change | Purpose |
|---|---|---|
| `pwaninet` `pwanimate/api/research.py` (new), `pwanimate/api/urls.py` | Add | Authenticated internal external-search endpoint wrapping existing `pwanimate/web_search` provider/router; request policy/minimization/redaction; rate limits; no legacy chat coupling. |
| `pwanimate/web_search/{router,providers,types,config,exceptions}.py` (existing) | Reuse/refactor minimally | Normalized results/providers; timeouts/errors; config via env; optional extraction to neutral service after M5. |
| Tests: `pwanimate/tests/test_research_api.py`, extension of `test_web_search.py` | Add/modify | Auth, provider mocking, timeouts, query redaction, no private text. |
| `Spark` `packages/contracts/src/vvl.ts` (or new `web.ts`), `packages/runtime/src/webResearch.ts`, `packages/runtime/src/{vvlTools,runtime,contextAssembly}.ts` | Add/modify | `web.search` tool and triggers, distinct external evidence/citations, prompt-injection/untrusted-source handling, graceful degradation. |
| Tests: `tests/web-research.test.ts`, `tests/web-research-policy.test.ts` | Add | Tool policy, privacy, citation separation, failure modes, injection fixtures. |
| Frontend (Devin-owned) | Contract only | Distinct external-web citations/URLs/access dates. |

---

## 6. Dependency order and sequencing

### 6.1 M1 internal order (must preserve this dependency order)

```text
M1.A Unified access/publication/version policy + indexer gate
  ├─► M1.B Authoritative catalogue metadata + migration/backfill + catalogue capability
  └─► M1.C Selected-context contract + transport/admission + Run/conversation persistence
          │
          ▼
      M1.D VVL structure manifests + resolve_scope + hard-scoped retrieval SQL/tool/context
          │
          ▼
      M1.E Cross-surface integration, E2E answer-quality tests, rollout flags
```

1. **M1.A (blocker for everything):** unify `vvl/access.py` and all existing surfaces (`web.py`, `artifacts.py`, `capabilities.py`, `permissions.py`); add policy tests. Do not layer new endpoints on inconsistent auth.
2. **M1.B (depends on A):** catalogue projection/migration/backfill, taxonomy, authorized query/cursor, capability + tool adapter. No model-facing tool is enabled until the auth-before-pagination tests pass.
3. **M1.C (depends on A; merges after B):** selected-context contract in contracts/streaming/providers/gateway; proxy pass-through test; persistence and revalidation; frontend contract published to Devin (not implemented here).
4. **M1.D (depends on A, C, and VVL structure manifest component; uses B identifiers):** manifest validator/backfill, `resolve_scope`, fail-closed structure gate, hard SQL in all retrieval branches, runtime tool registration, replay/context assembly. `vvl.documents.retrieve` is not enabled until M1.D Postgres authz/scope tests pass.
5. **M1.E:** contract/integration/E2E evaluation; default-enable native selected-context path behind flags; hide legacy doc tools after parity. M1 is not accepted on unit tests alone.

### 6.2 Cross-milestone dependencies

```text
M1 ──► M2 (requires M1.A, M1.D; manifests/reprocessing rely on safe auth/scope)
M1 + M2 ──► M3 (summaries require reliable manifests and M1 policy/retrieval/tools)
M1 ──► M4 (comparison requires M1.C/M1.D; benefits from M2/M3 but can begin after M1)
M1 ──► M5 (web tool needs native runtime/tool loop; can run in parallel with M2/M3 after M1 base)
```

- Do not start M2 reprocessing until M1.A authorization/isolation and M1.D fail-closed gate are merged and tested; reprocessing must never expose unapproved content or bypass publication gates.
- Do not start M3 summarization before manifests are trusted; a summary over unreliable structure would recreate the current failure mode with more confidence.
- M4 can start after M1 using retrieval alone; it must integrate M3 summaries only as orientation and must not require them for correctness.
- M5 is independent of M2–M4 technically but must ship only after native tool/turn loop and external-evidence contracts are in place; no private document text may cross to external providers.

---

## 7. Security and authorization design

### 7.1 Unified policy model (Proposed, grounded in Verified existing helpers)

Implement one centralized exposure decision in `vvl/access.py` with explicit surface parameter (`management`, `catalogue`, `delivery`, `retrieval`, `summary`) rather than independent booleans. Common preconditions and ordered rules:

1. **Document lifecycle:** deleted document denies all content/catalogue/retrieval/summary access. Removed/quarantined moderation denies catalogue/retrieval/summary/content exposure to all users (owners retain status visibility on explicit owner management/status routes, not content/catalogue/Spark tools). *Owner quarantine access policy should be confirmed in approval decisions (§12).*
2. **Version eligibility:** identifier must belong to the document; deleted/revoked/unpublished versions deny; non-READY versions deny catalogue/retrieval/summary/delivery for non-owners. Non-owner preview/delivery/canonical also requires READY; owner's processing status remains on authenticated management routes.
3. **Moderation/publication:** if visibility is `public`, `moderation_state` must be `approved` for non-owners. Public unapproved/rejected is denied for non-owners even if the user has a grant or share_ref (matching existing `_publication_gate`); owner may inspect own pending item in management views, but model-facing catalogue/retrieval/summary treat unapproved public as not eligible for non-owner. Never leak it via list/detail/search/count/cursor.
4. **Owner:** owner may access non-deleted own eligible versions per surface; owner exception does not grant access to another user's private/public-pending content or bypass readiness for model-facing retrieval/summary/catalogue.
5. **Grants:** active, unexpired, unrevoked explicit `VvlAccessGrant` matching subject (`user`, real `group`; `institution` remains fail-closed per existing F-02 behavior) and version (global grant or exact version) with sufficient permission. Grants do not override public-unapproved moderation gate.
6. **Visibility:** `public` follows rule 3; `unlisted` is readable only via owner/grant or valid `share_ref` possession (credential validated constant-time; redacted; catalog search excludes credential-only results); `restricted` requires grants (institution stays fail-closed); `private` requires owner/grant.
7. **Purpose/indexer:** `indexing_eligible` (READY + spark_eligible + not deleted + not quarantined/removed + public approved) remains the single indexer/ingestion predicate. `artifacts.py` and any canonical consumer call it; no `can_index` weaker shortcut. The per-user `documents.authorized_versions` allowlist continues to use retrieval policy.

### 7.2 Security invariants and threat handling

- **No existence oracle:** unknown vs unauthorized document/version returns identical non-leaking errors (`not_found` / uniform `context_unavailable` indexing, no doc id echo where not caller-supplied); authorization/publication filtering occurs before pagination/count/coverage slicing. Avoid distinct timing/status behavior (perform checks before READY/index-state decisions; tests cover status independence).
- **Server-side validation:** selected context, scope, document ids, versions, chapter/section numbers, page bounds, filters, cursor, and tool args are validated against strict schemas and VVL records. Client/model-supplied IDs never become SQL allowlists or authorization claims.
- **Hard constraints before ranking:** allowlist and structural scope predicates appear in every retrieval SQL branch before ordering/limit. Score boosts cannot satisfy or remove constraints. Structure unavailable fails closed; there is no unscoped fallback for selected document queries. The old swallowed-error fragment hook is removed from the native path.
- **Revocation/change timing:** selection is revalidated per run/follow-up/regenerate; retrieval re-resolves authorization each tool call. Cached summaries are re-gated against source version every read; no separate summary ACL. No cross-conversation selection sharing; conversation owner/app binding enforced on load/save.
- **Share_ref:** treated as a credential; never logged, never echoed in `context.resolved`/tool output/citations, never included in cursors; storage/token handling reviewed in implementation; unlisted docs are not catalogue-discoverable without credential; direct resolve semantics preserved.
- **Prompt/data trust:** retrieved document text, metadata, web snippets, and model tool outputs are untrusted data (prompt-injection resistant system framing; no tool authority from text). Citation/provenance fields come from server records; fabricated internal IDs are never shown to users (existing runtime prompt already instructs human-readable citations; retain).
- **External research (M5):** never send private VVL text, credentials, share_refs, or confidential queries to web providers; enforce query minimization/policy, provider allowlist/domain filters as configured, timeouts/rate limits, output sanitization, and explicit source separation. Logs redact sensitive query payloads.
- **Logging/observability:** structured events for policy decision category (not content), selected-context validation result, retrieval scope/counts, structural gate outcome, summary coverage, comparison quotas, web source kind; no raw share_ref or private document text in logs.
- **Authorization test matrix (must be implemented and executed):** owner, non-owner, user grant, group grant (member/non-member), expired grant, revoked grant, version-scoped grant matching/mismatching, institutional fail-closed, public approved/unapproved, owner viewing own pending, public rejected, unlisted without/with share_ref, restricted, private ownerless, deleted doc, deleted/revoked/unpublished/non-ready version, quarantined/removed, cross-user and cross-conversation access, indexer eligibility, delegated token wrong app/scope. Assert across catalogue, detail/list, preview/delivery, canonical artifact, resolve_scope, retrieval tool, summary tool/read. Executed test status must be reported separately from inspection; do not claim security verified until these pass in the target environment.

---

## 8. Schema, migrations, and backfills

All database changes are **additive/backward-compatible** and are not executed by this plan. Migration filenames are proposed; final numbering must be checked against the branch at implementation time (existing VVL migrations end at `0005_alter_vvldocument_moderation_state.py`; Spark migrations end at `0007_vvl_control.sql` in the inspected tree).

### 8.1 VVL (Django/Postgres)

**M1 migration `vvl/migrations/0006_catalogue_structure.py` (proposed):**

- `VvlDocumentCatalogueMetadata` (OneToOne to `VvlDocument`, `on_delete=CASCADE`):
  - `material_type`: CharField(32, choices=canonical enum), default `unknown`, indexed.
  - `category`: CharField(128, blank=True), indexed.
  - `author`: CharField(512, blank=True), indexed (display/search column; multi-author text preserved).
  - `institution`: CharField(256, blank=True), indexed.
  - `language`: CharField(16, blank=True), indexed.
  - `search_text`: TextField(blank=True) — lowercase normalized concatenation of title/author/institution/category/description for query matching; not authorization data.
  - `metadata_source`: CharField choices `declared`, `verified_assertion`, `backfill`, `unknown`; `normalization_version`: CharField; `created_at`/`updated_at`.
  - Composite index `(material_type, category)` and appropriate indexes for filters; optional trigram index only if `pg_trgm` extension is approved/available (otherwise M1 uses indexed equality + `icontains` on the small catalogue). No new extension dependency is assumed.
- `VvlStructureManifest`:
  - `version` FK to `VvlDocumentVersion`; `manifest_version` CharField (for example `structure-v1`); `canonical_hash` CharField; `status` CharField choices `reliable|partial|needs_reprocess|unverified|unavailable`; `page_count` PositiveIntegerField nullable; `chapters` JSONField list of `{chapter_number,label,page_start,page_end,section_ids}`; `diagnostics` JSONField; `created_at`; optional `is_current` with a conditional unique constraint per version. Only manifests matching the version's current canonical hash are eligible.
  - Indexes on `(version, is_current/created_at)` and `status`; no changes to `VvlDocument`/`VvlDocumentVersion` ownership fields.
- No changes to existing access-grant schema; no cursor table is required (opaque HMAC-signed/JSON cursor using a deployment secret, versioned and filter-bound; secret in environment/Django settings, not in source).

**M2 migration (proposed `0007_reprocess_provenance.py`, only if needed):** add optional reprocessing provenance fields or use existing version metadata if it already records source/change reason. Never mutate old canonical rows/hashes.

**M3 migration (proposed `0008_summary_artifacts.py`, number contingent on M2):**

- `VvlSummaryJob`: id/summary id, source version FK, scope kind/scope key, status `queued|running|ready|partial|failed|cancelled`, idempotency key, source canonical hash, manifest version, model/prompt/profile versions, coverage JSON, error, timestamps; unique/idempotent constraint for active job per version/scope/idempotency key; index `(source_version, status)`.
- `VvlSummaryArtifact`: immutable summary id/reference, source version FK, scope fields, source hash, manifest version, prompt/model/profile, coverage JSON, content/artifact storage reference, citations JSON, created_at; unique key on `(source_version, scope_kind, scope_key, source_hash, profile, prompt_version, model)` for cache/idempotency. Read authorization always joins/re-checks the source version; no ACL field.
- Optionally add a `summary` value to `VvlDerivedArtifact.Kind` if linking to the existing artifact store is preferable; the dedicated artifact table remains the authoritative summary record. No automatic sharing/publication of summaries.

**Backfills/commands (not executed now):**

- `backfill_vvl_catalogue --dry-run` → review counts/unknowns → apply idempotently. Deterministic mapping from declared upload `kind` and verified metadata/assertions; unverified extractor guesses remain `unknown` unless a documented approval rule promotes them. Do not silently map missing/empty `kind` to `book`.
- `build_vvl_structure_manifests --dry-run` → review per-version statuses (expected: some docs pass conservative checks, structurally broken docs become `needs_reprocess` and fail closed) → apply. This only writes manifests; it does not modify canonical documents or rebuild indexes.
- Backfills run in bounded batches/idempotently; they do not block uploads/reads. Existing metadata JSON is preserved.

### 8.2 Spark (Postgres VVL store)

**M1 migration `infra/migrations/0008_vvl_retrieval_scope.sql` (proposed):**

- Additive indexes only; no table/column rewrites. Verify exact operator classes against existing `vvl.chunks` types before merge (notably `section_ids` JSONB vs array):
  - `vvl_chunks_docver_region_chapter_idx` on `vvl.chunks (document_version_id, region_kind, chapter_number) WHERE embedding IS NOT NULL` for chapter/region hard filters.
  - GIN index on `section_ids` (`jsonb_path_ops` if JSONB, otherwise appropriate GIN opclass) for section containment.
  - `vvl_chunks_docver_pages_idx` on `(document_version_id, page_number, page_end)` for page-range containment; range query may still scan within a docver, which is bounded.
- Existing tables/constraints remain authoritative: `vvl.index_versions` with one active index per version, `vvl.chunks` `(index_version_id, chunk_index)` PK, HNSW embedding index, `spark_migrations` ledger (`packages/db/src/index.ts`). No data backfill is required; active chunks already carry structure columns from `0006_vvl_chunk_structure.sql`, but populated values must be validated. Missing/incorrect chunk structure for a manifest-claimed reliable chapter is treated as a coverage gap/needs-reprocess signal, never as license to drop the filter.
- Concurrent index creation (`CREATE INDEX CONCURRENTLY`) should be evaluated for production migration operation; follow the migration runner's transaction constraints (test runner applies each migration in a transaction, so split/decide operational path carefully).

**M2:** no mandatory schema change unless chunk diagnostics/quality columns are added; any such change goes in a new additive migration after `0008`. Index/version churn is data (new index versions), not in-place mutation.

**Conversation persistence (Spark SQLite `packages/providers/src/conversations.ts`):**

- Add optional `selectedContext` to `Conversation` JSON payload (and optional per-message/run snapshot metadata if needed for regenerate). Existing SQLite schema `conversations(id, owner, modified, revision, payload)` stores JSON; no SQL DDL is required for an optional payload field; keep backward-read compatibility with existing rows and preserve the existing 2 MiB payload cap. The `Conversation.version` remains compatible or is bumped only with an explicit read/upgrade path tested against pre-change fixtures.
- Run snapshots exist in run state/journal, not a new database table in M1; if a run journal persists messages, include validated selection snapshot (excluding raw `share_ref`) with the selection reference.

### 8.3 Configuration and feature flags (proposed)

- VVL: cursor signing secret/config; exposure-policy, catalogue-capability, resolve-scope, structure-gate flags default off until tests pass.
- Spark: flags for catalogue tool, selected context, hard scope, summaries, compare, web search; defaults off during rollout; one coherent live path enabled only after its acceptance gates.
- No production credentials/values are placed in the plan. Validate deployment config/auth header names against the target environment before implementation.

### 8.4 Migration/deployment implications

- Run Django migrations and Spark `spark_migrations` additively before enabling new code paths; roll back code/flags first, not destructive schema. Migrations must remain compatible with the previous app version (expand/contract; no column drops in this plan).
- Do not reprocess, re-embed, or rebuild any index as part of M1. M2 reprocessing is separately approved and uses new versions/index versions (§11).
- Cursor format/key rotation invalidates old cursors safely (`invalid_cursor`); clients restart pagination.

---

## 9. Test strategy and evidence discipline

### 9.1 Execution status carried from the audit (no plan-time re-execution)

| Item | Status | Interpretation |
|---|---|---|
| Spark `pnpm exec vitest run tests/vvl-retrieval.test.ts tests/vvl-chunker.test.ts` | **Executed during audit:** 2 files, 38 tests passed | Existing unit coverage only; not production answer quality or live auth E2E. |
| pwaninet targeted `vvl.tests.test_access vvl.tests.test_retrievable_versions vvl.tests.test_artifacts` | **Not passed:** timed out after 120 s after DB creation | Must not be reported as passing; investigate test runtime/database setup during implementation and require completion in CI. |
| Real model-answer E2E, live multi-user auth E2E, live SSE browser E2E | **Not executed** | Must be implemented and executed before claiming document-intelligence reliability/security verified. |
| Live corpus/retrieval probes | Recorded in audit only; not re-queried while planning | Revalidate current corpus read-only at start of implementation/M2. |

### 9.2 Test layers and required cases

1. **VVL policy unit + DB tests (`vvl/tests/`)**: full §7 matrix across catalogue, list/detail, preview/delivery, canonical artifact, resolve_scope, summary, retrieval allowlist; active/expired/revoked grants, group membership, version-scoped grants, unknown vs unauthorized equivalence, publication gate, moderation, deleted/non-ready/revoked versions, indexer vs delegated, share_ref redaction. Existing tests updated where policy is intentionally unified; no skipped security cases.
2. **Catalogue contract/pagination tests**: schema strictness/unknown fields, all filters and aliases, honest unknown type, deterministic ordering, mixed authorized/unauthorized datasets larger than a page (no under-fill caused by pre-auth slicing, no duplicates/omissions, no unauthorized count/length side channel), cursor tampering/filter mismatch/expiry, SQL query count/performance sanity, indexer token rejected.
3. **Selected-context contract + persistence + proxy tests**: proxy pass-through of `context_resources`; admission strict validation; max 5/duplicate rejection; replace/clear/inherit; atomic rejection; cross-user/cross-conversation isolation; follow-up persistence after process/store reopen; regenerate snapshot reuse and revalidation; revoked/expired/publication change/deleted doc denies; structure unavailable denies before retrieval; `share_ref` never appears in response/events/log fixtures; malformed/oversized payload rejects; no model tool can mutate selection.
4. **Hard-scoped retrieval Postgres tests (`tests/*pg.test.ts`)**: real Postgres/pgvector migrations; every retrieval branch (main, supplemental, breakdown, whole-doc, multi-doc) enforces allowlist + per-doc scope; chapter filter excludes other chapters and docs; section/page range strictness and boundary gaps; zero-result scope does not widen; structure gate fail-closed; `BREAKDOWN_RE`/score boosts cannot bypass constraints; active-index-only invariant; revoked version not returned after allowlist refresh.
5. **Runtime/context/citation tests**: connected registry exposes only intended `vvl.*` tools and hides legacy doc tools when flag active; selected-context block is server-authored; retrieval errors become explicit statuses not swallowed fragments; model tool results validate Zod schemas; citations carry document/version/page/section pins; token budgeting preserves coverage metadata; SSE event contract tests for `context.resolved` and summary progress.
6. **M2 structure tests**: golden fixtures for heading hierarchy, TOC mismatch, missing chapters, conclusion mislabeled as chapter, frontmatter/backmatter, page boundaries, multi-column/OCR-like noise; per-doc manifest status; chunk region assignment; immutable new-version activation; one-active-index and rollback tests; no canonical in-place mutation.
7. **M3 summary tests**: planning uses complete manifest; section→chapter→document checkpoints; failure/retry idempotency; cancellation; partial coverage honestly marked with omitted items; no top-k-only whole-book summary; cross-document evidence isolation; cache key changes with source hash/prompt/model; authorization re-check after source revocation/publication rollback; progress events; idempotency key behavior.
8. **M4 comparison tests**: multi-doc validation; funded quota per doc/aspect; one rich doc cannot starve another; missing coverage reported as gap/not_found; each claim cites evidence from its own doc; omitted scope boundaries respected; E2E quality rubric on two controlled documents.
9. **M5 web tests**: tool trigger policy; strict query sanitization/redaction (spy provider asserts no private doc text/share_ref/credentials); provider timeout/unavailable; result schema and URL/access date; distinct source kind/citations; prompt-injection fixture cannot alter tools/selection; rate-limit/caching behavior.
10. **Real model-answer end-to-end tests (required, staged/integration environment):** use deterministic fixtures plus real corpus docs whose structure gates pass, with trace inspection of tool calls/SQL scope and citations. Required scenarios:
    - catalogue: “show me books about self-improvement” returns the book, distinguishes past_paper/notes, respects material-type/author/institution filters and paging;
    - selected corpus: selected 5AM + “what does Chapter 1 say …” answers only from Chapter 1 with page citations, zero evidence from other chapters/books;
    - selected structural request where manifest is not reliable (`needs_reprocess`) returns explicit unavailable explanation, not a global doc answer;
    - selected private/unauthorized doc, revoked/expired follow-up, and public-pending non-owner are denied with non-leaking errors;
    - “summarize Chapter 4” covers all chapter sections; full-book summary covers all declared chapters with per-chapter coverage/citations (or honestly says partial), with no content from another book;
    - comparison of two selected docs covers both with balanced citations and flags absent evidence;
    - web research returns distinct external citations and sends no private text to provider.
    - Assert deterministic facts/citations/coverage from traces plus a recorded model-quality rubric; a passing model response alone does not excuse a scope/authorization trace violation.
11. **Regression/performance/operational tests**: migration apply/rollback rehearsal on staging copy; flag-off behavior identical to current native behavior except required policy fixes; catalogue and retrieval latency captured at target limits; logs omit sensitive data; alerting for structure gate failures/retrieval errors/summary job failures.

Unit tests passing are not acceptance for answer quality, and source inspection is not a substitute for executing these tests. Report inspected versus executed status explicitly for every gate.

---

## 10. Objective acceptance criteria

These are gating criteria, not aspirations. “Pass” means the named test class was executed in the stated environment with recorded results; inspected-only or skipped tests do not satisfy a gate. Criteria marked **frontend gate** depend on Devin-owned Vasto work and do not assign that work here.

### 10.1 M1 acceptance (must all pass before M1 is complete)

| ID | Acceptance criterion | Verification |
|---|---|---|
| AC-M1-01 | Unified access/publication/READY policy is enforced consistently on catalogue, web list/detail/preview/delivery, canonical artifacts, `resolve_scope`, retrieval, and summary surfaces. Non-owner public-unapproved, moderation-held, deleted/revoked/non-READY, and unauthorized private/grant cases are denied with non-leaking errors; indexer canonical access uses `indexing_eligible`. No surface uses `can_read` without the publication/version gate. | Executed pwaninet policy test matrix across all surfaces; SQL assertions for catalogue; canonical artifact tests; status/body equivalence for unknown vs unauthorized. |
| AC-M1-02 | `vvl.catalogue.search` supports query, material type, category, author, institution, language, and stable cursor pagination. Filtering/authorization happens before slicing, mixed-authorized datasets produce no unauthorized results/count leakage/duplicates/omissions, and cursor tampering/filter mismatch is rejected. Material types are honest (unknown not guessed as book). | `test_catalogue_api.py`, `test_catalogue_pagination_authz.py`, schema contract tests; synthetic >1-page mixed-auth fixture and authorized-query SQL tests. |
| AC-M1-03 | Selected context contract is implemented end-to-end through proxy/admission/runtime/conversation: strict schema; max 5 atomic resources; replace/clear/inherit semantics; version pin/ownership checks; per-follow-up and regenerate revalidation; cross-user/cross-conversation isolation; no silent fallback or partial selection; `share_ref` redaction; persistence survives restart; `context.resolved` event emitted. | Proxy test; streaming/admission/persistence tests; VVL resolve_scope tests; revocation and structure failure tests; contract fixtures shared with frontend. |
| AC-M1-04 | `vvl.documents.retrieve` enforces allowlist and every structural scope (chapter/section/page range/whole document) in SQL in every query branch, with per-document isolation. Chapter queries return 0 chunks outside the validated chapter/document; page-range queries return only fully-contained chunks; no boost can bypass constraints; structure-unavailable fails closed before retrieval; no silent global fallback. | Executed real Postgres/pgvector `vvl-retrieval-scope` tests covering every branch and multi-doc calls; deterministic seeded fixtures; fail-closed error assertions. |
| AC-M1-05 | Selected-document query for a structurally reliable document (fixture; and 5AM if its manifest validates) answers from the selected version/chapter only, with page/section citations and no evidence from another chapter/document; structural request on an unreliable/missing manifest yields explicit `structure_unavailable` (or user-safe equivalent) rather than an unscoped answer; retrieval/database failures are not silently swallowed. | Real model-answer E2E with trace inspection of VVL calls/tool args/SQL scope/citations plus rubric; deterministic evidence-set assertions; error-surface tests. |
| AC-M1-06 | Rollout flags default safely; native connected runtime exposes `vvl.catalogue.search` and `vvl.documents.retrieve` without legacy fixture tools; legacy document tools are hidden when native path is enabled; legacy pwanimate document preflight is not invoked for native selected-context runs; existing native no-selection chat remains functional under flag-off regression tests. | Registry tests, proxy tests, feature-flag integration tests, rollout checklist. |
| AC-M1-07 | Backfill/manifest commands are idempotent and dry-run reviewable; catalogue backfill is additive and preserves existing metadata; manifest backfill writes manifests only and never mutates canonical docs/indexes; migration and rollback rehearsal succeeds on a staging copy. | Command tests with repeat runs; migration apply/rollback rehearsal record; before/after row checks. |
| AC-M1-08 | **Frontend gate (Devin-owned):** Vasto sends contract-shaped selected context on the native route, handles resolved/error events/citations, and clears/replaces selection correctly. Backend must accept contract fixtures; full UI rollout waits for joint E2E. | Joint E2E record after frontend implementation; no frontend code is part of this plan. |

### 10.2 M2 acceptance

| ID | Acceptance criterion | Verification |
|---|---|---|
| AC-M2-01 | Every document claimed structurally repaired has a reviewed expected TOC/chapter inventory and achieves 100% detection/coverage of TOC-declared chapters, monotonic valid page spans, and correct classification of conclusion/frontmatter/backmatter (no chapter mislabel). At least 95% of non-furniture pages are attributed to a valid region or listed as explicit gaps; documented scan limitations may justify keeping a doc `needs_reprocess`, not silently lowering the gate for a doc claimed reliable. | Golden TOC fixtures plus read-only staging audit for the audit-identified affected docs (including Deep Work, Linear Algebra, Steve Jobs, The Hard Thing About Hard Things, Unplugged Alpha, Atomic Habits and any others reported by diagnostics); manifest/chunk coverage report. |
| AC-M2-02 | Audit-identified structural failures are resolved by new immutable versions and new index versions; old canonical/version/index rows are retained. Activation is atomic under the one-active-index constraint; public moderation/approval is not bypassed; rollback to the prior active index/version is tested. | Version/index lifecycle tests, Postgres activation tests, approval-rule tests; no in-place canonical/index mutation in audit logs. |
| AC-M2-03 | Documents not passing structural validation are marked `needs_reprocess`/`unverified` and fail closed for chapter/section scopes; no document uses document-wide fallback chunks to masquerade as valid chapters. | Negative fixtures and retrieval gate tests. |

### 10.3 M3 acceptance

| ID | Acceptance criterion | Verification |
|---|---|---|
| AC-M3-01 | Summary creation requires a reliable manifest and sufficient source coverage for the selected scope. A “complete” whole-book summary covers every declared chapter (coverage counters equal manifest totals, citations include evidence across every chapter); missing structure/coverage returns an explicit unavailable/partial result with omitted items. No top-k-only summary path exists. | Coverage unit tests; citation/coverage assertions; model-answer E2E for Chapter 4 and full book; cross-book contamination fixture. |
| AC-M3-02 | Summary artifacts are immutable and keyed by source hash, scope, manifest, prompt/model/profile; retries/idempotency do not duplicate or corrupt; cancellation works; partial/failed states are explicit. Every summary read re-checks source authorization/publication and cache lookup rejects stale source hashes. | Job/worker tests, auth/revocation tests, idempotency/retry/cancel tests, DB constraints. |
| AC-M3-03 | Summary tool/events work through Spark native path; progress events are accurate; summary citations are page/section-bound; no summary from another document or version appears in context. | Contract tests, streaming event tests, E2E trace assertions. |

### 10.4 M4 acceptance

| ID | Acceptance criterion | Verification |
|---|---|---|
| AC-M4-01 | Comparison validates 2–5 authorized documents via VVL, allocates equal per-document/per-aspect quotas, and reports coverage/insufficiency for every document. No single document can dominate evidence; if a document lacks evidence, its cell says not_found/insufficient rather than borrowing another document’s evidence. | Comparison service tests with adversarial corpus sizes; E2E on two controlled documents (including one sparse/out-of-scope doc); trace quota assertions. |
| AC-M4-02 | Every claim is attributed to evidence IDs from the same document; citations are visible per document; scope boundaries (e.g., chapter 3 only) are enforced. | Schema/attribution tests and E2E rubric; SQL hard-scope tests reused. |

### 10.5 M5 acceptance

| ID | Acceptance criterion | Verification |
|---|---|---|
| AC-M5-01 | `web.search` is available on the supported native engine path, is triggered only by defined policy/intents, and returns results with URL/access timestamp as `source_kind: external_web`, visibly distinct from VVL evidence. Provider failures/timeouts degrade gracefully without fabricated citations. | Tool policy tests, provider mock tests, E2E citation separation tests. |
| AC-M5-02 | External requests never contain private VVL document text, share_refs, credentials, or sensitive user data. Query minimization/redaction tests spy on the provider request body and fail on leakage; prompt-injection documents/results cannot trigger tools or change selection. | Security tests with spies and adversarial web/doc fixtures; log redaction checks. |

### 10.6 Global acceptance gates

- Executed (not merely inspected) unit, Postgres/pgvector integration, policy matrix, streaming/admission, and real model-answer E2E tests pass in the target environments; no open P0/P1 defects; pwaninet test suites complete within CI timeout rather than timing out.
- Only target native document-intelligence path is model-visible in the enabled configuration; legacy doc tools are hidden/contained; no frontend files changed by this plan or backend work.
- Observability exists for policy denials by category, context resolution, scope filters/coverage, structure gate outcomes, retrieval errors, summary coverage and failures, comparison quotas, and external calls (redacted). Baseline performance is recorded; proposed target: catalogue p95 ≤1.5 s for limit 50 on a 10k-document synthetic dataset and hard-scoped retrieval p95 no more than 250 ms over the same-limit baseline in the target environment.
- Rollback flags and migration rehearsal documented and verified; no destructive migrations; pre-existing dirty user work preserved.

---

## 11. Deployment, rollback, and reprocessing

### 11.1 Deployment sequence (proposed; requires separate operational approval)

1. **Read-only preflight:** verify current corpus/manifest status, migration heads, roles, index constraints, delegated-auth reachability, and existing dirty work; record baseline metrics and run current tests to establish a true baseline (do not rely only on inspection).
2. **VVL additive migration + backfills behind flags:** apply `0006`; run catalogue and manifest commands with `--dry-run`, review output, then apply idempotently; keep new capabilities disabled. Keep previous app version compatible; no canonical/index rebuild.
3. **Unified policy rollout:** deploy policy code with tests; enable enforcement after policy matrix passes. If staged, old and new endpoints must not diverge on publication/version decisions during the transition; monitor 403/404 distributions and catalogue results.
4. **Spark migration + code behind flags:** apply `0008` (evaluate concurrent index creation/operational transaction constraints; never drop/rewrite chunks); deploy contracts/runtime/admission/persistence code with tools and selected context disabled; verify registry has no unintended legacy tools.
5. **Enable VVL capabilities and catalogue for internal users:** validate contract fixtures with proxy; run Postgres hard-scope tests; enable `vvl.catalogue.search` and then selected context in a test cohort; verify `context.resolved`, persistence, revalidation, citation quality, and no scope leakage.
6. **Enable hard-scoped retrieval by default for the cohort:** verify error rate/latency/coverage; observe flags; then ramp. Hide legacy core document tools for the native cohort once native gates pass. Frontend joint E2E is a rollout gate owned by Devin's implementation, not executed by this plan.
7. **M2/M3/M4/M5** deploy independently under their own flags after their dependencies and approvals. M2 reprocessing is a separately approved operational job (§11.3); M3 summaries require reliable manifests; M5 endpoint remains off until provider/privacy policy is approved.

### 11.2 Rollback principles

- **Rollback code/flags first; keep additive schema:** M1 migrations are additive and safe to leave in place; never run destructive down-migrations on production. Cursor key rotation invalidates cursors safely.
- **Never roll back to an unsafe authorization state:** policy fixes for public-unapproved/metadata/canonical exposure stay enabled. If selected-context support must be disabled, stop accepting/sending selections and require clients to clear selection before disabling the handler; never re-enable unscoped retrieval for a request that carried a selected document. The fail-closed structure gate is not bypassed as a rollback shortcut.
- **Index/version rollback (M2):** old immutable version/canonical and old active index remain until the new one is verified and explicitly activated; keep them afterward for rollback audit. If the new active index causes regressions, an approved operator action can reactivate the prior index/version subject to its current moderation/publication eligibility; do not delete failed/new versions during rollback.
- **Feature shutdown:** catalogue/summary/compare/web tools can be disabled via flags with explicit unavailable errors; M3 artifacts remain immutable and access-gated when re-enabled; web provider credentials can be rotated/disabled independently.
- **Data repair:** any bad backfill is corrected by idempotent re-run or a forward corrective migration; preserve audit logs. No deletion of user content or index history without separate approval.

### 11.3 M2 reprocessing procedure (not executed in this plan)

1. Run read-only `audit_vvl_structure` over all versions; classify failing docs (missing chapters, mislabeled conclusion, document-wide fallback, bad page spans, missing manifest). Revalidate the audit's historical findings against the live corpus before acting.
2. For each approved candidate, create a **new immutable `VvlDocumentVersion`** from the same original files with recorded reprocess reason/pipeline revision/create metadata; do not edit or overwrite the old version/canonical rows. Re-run S0–S10 with the improved structure pipeline; write a new structure manifest linked to the new canonical hash.
3. **Moderation/publication:** for public documents, the existing active approved version remains live while the new version is processed; the new public version must go through the existing approval/publication workflow (no implicit carry-forward if policy requires review). Private/owner documents follow owner permissions; no visibility broadening. If approval fails, the new version is not exposed/activated.
4. Re-index the new version through the ingestion pipeline into a new `vvl.index_versions` row (`building`), with new chunks/embeddings. Validate chapter coverage, page mappings, hard-scope SQL tests, and manifest status; index activation occurs only after verification and approval. Existing active index stays active until then.
5. **Atomic activation:** under the one-active-index constraint, mark the new index active and update document current version/index pointers in a coordinated, tested transaction/operational sequence; record provenance mapping old→new. Leave old version/index as superseded/retained for rollback and audit. Rollback re-checks old eligibility and atomically reactivates if needed.
6. Run post-activation verification (catalogue counts, scoped retrieval for repaired chapters, no cross-doc leakage, summary eligibility) and update manifests. Durable, idempotent checkpoints allow resuming interrupted jobs without duplicate versions/indexes; rate-limit/shared-infra impact reviewed before execution.

### 11.4 Operational readiness

- Dashboards/alerts for migration failures, policy denial spikes, selected-context rejection reasons, retrieval empty/error spikes, structural gate blocks, summary job failures/coverage drops, comparison gaps, and external provider failures/leaks. Logs redact share_ref/private content/query bodies.
- Runbooks for disabling each tool flag, clearing conversation selection safely, rotating cursor/provider secrets, replaying failed backfills/reprocessing, and auditing provenance. No service restart/deployment/migration is performed as part of this plan.

---

## 12. Risks, unresolved questions, and decisions requiring approval

### 12.1 Risks and mitigations

| Risk | Impact | Mitigation / gate |
|---|---|---|
| Authorization logic remains split or regresses while M1 adds endpoints | Unapproved/private/deleted content leaks via metadata, artifacts, or a new surface | M1.A single policy first; cross-surface matrix tests; fail closed; no new capability until tests pass. Policy changes reviewed explicitly. |
| M1 structure manifest falsely marks incomplete extraction as reliable | Hard-scoped retrieval could claim to cover a chapter while missing content or mislabeling a conclusion | Conservative validator; golden negative fixtures; if status uncertain, `needs_reprocess` and chapter/section scope disabled. 5AM/repaired-doc acceptance is conditional on actual manifest validation, not audit assumptions. |
| Hard scope applied to some retrieval branches but omitted in supplemental/breakdown/multi-doc paths | Cross-chapter/document leakage persists despite tests on main path | Parameterized helper shared by every branch; real Postgres tests enumerate every mode; per-document CTE/query design; review checklist for any new retrieval branch. |
| Fail-closed behavior makes existing docs temporarily unusable for chapter-specific questions | Product/UX friction until M2 | Clear explicit errors + UI explanation; prioritize M2 for affected docs; do not silently fall back. Product approval of temporary limitation. |
| Selected context persisted or shared incorrectly across conversations/users; revoked docs remain usable | Privacy/authorization breach or stale answers | Owner/app binding; cross-conversation tests; revalidate every turn/regenerate; no share_ref in logs/events; storage security review; clearing semantics tested. |
| Unlisted `share_ref` continuation handling leaks credential or breaks legitimate link follow-ups | Privacy breach or broken share links | Write-only schema, constant-time validation, encrypted/hashed continuation reference; verify with security review and redaction tests. |
| Legacy pwanimate doc path or tools remain reachable alongside native path | Confusing behavior, old preflight crash, unscoped answers, bypass of new gates | Hide legacy tools behind flag for native cohort; disable legacy VVL-doc routing; no feature work in legacy path; one enabled model-visible path. |
| Summaries omit chapters or hallucinate while looking complete | High-trust false answers | Require reliable manifest/full coverage; hierarchical per-section/chapter coverage; partial labeling; citation verification; model-answer E2E and rubric. |
| Comparison lets a large document dominate or assigns evidence to wrong document | Misleading comparisons | Per-document quotas, neutral aspects, evidence IDs bound to docver, explicit gaps; adversarial tests. |
| Web search sends private document content or untrusted web text steers tools | Data leakage / prompt injection | Query minimization/redaction, provider-request spy tests, source-kind separation, untrusted-text framing, no tool authority from web content. |
| Live corpus/structure assumptions differ from audit or original files unavailable | M1/M2 acceptance cannot be reached for some docs | Read-only preflight before implementation; mark unrepairable docs needs_reprocess; do not lower correctness gates; separate product decision on those files. |
| Existing tests slow/time out; real answer quality untested | False confidence (“tests pass”) | Gate on executed test record; investigate timeout; add real model-answer E2E; report inspected vs executed honestly. |
| Migration/index locks or long backfills impact production | Availability regression | Additive migrations, bounded/idempotent backfills, dry runs, concurrent index evaluation, separate approval windows; no index rebuild in M1. |
| Pre-existing dirty Spark files conflict with planned edits | Lost user work or broken integration | Preserve and inspect diffs before editing `conversations.ts`/`gateway.ts`; coordinate edits around existing work; no resets/checkouts. |
| Frontend/backend contract drift | Selected context never reaches Spark or events misrender | Publish §4 contracts/fixtures; contract tests and joint E2E (Devin-owned); backend must not pretend frontend shipping is in scope. |
| Feature flag rollback re-exposes unscoped behavior | Rollback itself causes security regression | Rollback ladder in §11.2: policy fixes and fail-closed default remain; disable features with unavailable responses, not unsafe fallback. |

### 12.2 Assumptions to validate during approved implementation

| ID | Assumption | Validation / action if false |
|---|---|---|
| A1 | A conservative M1 manifest validator can identify reliable chapter structure for at least the controlled fixture and likely 5AM, while flagging incomplete docs. | Run `build_vvl_structure_manifests --dry-run` on the live corpus before enabling chapter scope; if validation is too permissive, keep all unvalidated docs fail-closed until M2 (or require stricter checks). |
| A2 | Delegated-user credentials available in Spark admission/runtime can call the new VVL capabilities for the same principal. | Integration test through pwanimate proxy → Spark → VVL in staging; inspect existing `VvlApiClient` delegation wiring. |
| A3 | Vasto/Devin can send selected context and render resolved/error/citation/summary events on the native engine route; generic attachments remain unsupported. | Joint contract fixture tests/E2E; timeline agreed with Devin; not implemented by this plan. |
| A4 | SQLite JSON conversation payload is the only persisted conversation store in target deployment; 2 MiB cap is sufficient for selected context metadata. | Search deployment configs/adapters; test backward compatibility and payload guard; add equivalent field/migration in any other store. |
| A5 | Existing active `vvl.chunks` rows for docs not yet repaired carry accurate `chapter_number`/`region_kind`/`section_ids`/page fields where manifests claim reliability. | Add preflight diagnostic comparing manifest chapters to active chunk coverage; mismatches disable structural scope / queue reprocess. |
| A6 | All primary source files/canonical artifacts needed for M2 reprocessing remain stored and accessible; OCR/service dependencies are available. | Read-only availability audit before scheduling M2; unrepairable docs remain needs_reprocess. |
| A7 | Postgres roles can add non-destructive indexes and (only if chosen) `pg_trgm`; M1 works without trigram extension via indexed filters/`icontains`. | Verify roles/extension policy in staging; do not make extension mandatory in M1. |
| A8 | Owner moderation/publication policy in §7 (owner exception for own pending in management; denial for quarantine/removed content in model-facing surfaces) matches product/legal expectations. | Explicit approval of §12.3 decision D3. |
| A9 | Catalogue metadata can be populated honestly from declared/verified sources; sparse/unknown records are acceptable for M1. | Dry-run backfill review; no promotion of unverified guesses; product accepts unknown visibility. |
| A10 | Web research provider credentials/policy and summary model/provider budgets/worker infrastructure are available in deployment and permitted for external data. | Confirm provider terms/privacy and cost limits before M3/M5 enablement. |
| A11 | Target performance can be met with existing Postgres/pgvector and VVL call latency within proposed budgets. | Benchmark on staging/synthetic dataset during M1; adjust limits/indexes only with measured results. |

### 12.3 Decisions requiring explicit user approval before implementation

1. **D1 — Target architecture:** approve native Spark Engine as the sole conversational document-intelligence path, with VVL Django as catalogue/authorization/version/structure/summary authority and Spark retaining pgvector retrieval execution. Approve temporary proxy bridge and retirement of legacy pwanimate document orchestration/tools (no dual path). *Recommended: approve as written.*
2. **D2 — Capability surface and naming:** approve model-facing `vvl.catalogue.search`, `vvl.documents.retrieve`, `vvl.documents.summarize`, plus internal `vvl.documents.resolve_scope`, internal Spark comparison service (M4), and `web.search` (M5). Confirm explicit `vvl.*` prefix and keeping old unprefixed capabilities only for compatibility. *Recommended: approve; alternative is unprefixed `documents.*` aliases, which increases contract ambiguity.*
3. **D3 — M1 access/publication policy specifics:** approve public-unapproved denied to non-owners across metadata/preview/delivery/artifacts/catalogue/retrieval/summary; READY required for model-facing catalogue/retrieval/summary and non-owner delivery/preview; indexer uses `indexing_eligible`; grants do not override public moderation; institution grants stay fail-closed. Confirm whether quarantined/removed content is denied to owners too on content surfaces (recommended: yes; owner retains status visibility only). *Recommended policy in §7.1.*
4. **D4 — Catalogue taxonomy and metadata source:** approve the canonical material-type enum, alias mapping (`research`→paper etc.), and rule that only declared/verified metadata promotes material type/author/institution/category; unknown remains honest. Approve dedicated catalogue metadata/manifest models and migration/backfill approach.
5. **D5 — Fail-closed structural rollout:** approve that chapter/section scope returns `structure_unavailable` for any version without a reliably validated manifest, including temporarily for docs that worked partially before; approve whether M2 must be completed for the flagship docs before selected chapter scope is broadly enabled. *Recommended: fail closed immediately; enable per-doc as manifests validate, schedule M2 for the corpus.*
6. **D6 — Selected-context semantics and retention:** approve atomic all-or-nothing selection (max 5), replace on non-empty, clear on empty, inherit when omitted, conversation owner/app binding, per-turn revalidation, regenerate snapshot reuse with revalidation, no silent fallback, and write-only `share_ref` continuation handling. Approve retention policy for persisted selection (recommended: until cleared or conversation deleted) and associated security handling.
7. **D7 — Frontend contract and coordination:** approve §4.3/§4.9 as the stable contract for Devin/Vasto (context resources, `context.resolved`, new errors, summary/citation events); no frontend work is assigned or performed by this plan.
8. **D8 — M2 reprocessing policy:** approve creating new immutable versions/index versions for structural repair, keeping old versions live until activation, requiring normal moderation/publication for public docs, atomic index activation, and operator-approved reprocessing schedule/candidate list. No reprocessing is authorized by approval of the plan alone; each batch requires its own go-ahead.
9. **D9 — M3 summary implementation choices:** approve persisted summary jobs/artifacts in VVL, hierarchical coverage-gated generation, model/provider, prompt profile, worker/queue/rate/cost limits, partial-coverage presentation, and artifact retention/caching policy. (M1 contracts only define structure; M3 implementation requires these choices.)
10. **D10 — M4 comparison behavior:** approve internal comparison service (not model-facing tool initially), aspect/quota policy, multi-doc selection UX dependency, and whether automatic compare intent vs explicit compare control triggers it.
11. **D11 — M5 external research:** approve provider selection/credentials, internal service placement (initially wrapping/refactoring `pwanimate/web_search` behind an authenticated endpoint), query privacy/minimization rules, rate/cost limits, caching, citation display, and explicit trigger policy.
12. **D12 — Deployment and performance gates:** approve feature-flag rollout cohort, migration/operation windows (including whether concurrent index creation/triggers/extensions are allowed), proposed performance targets in §10.6, and rollback ladder in §11.2.

### 12.4 Unresolved questions to resolve during approved implementation

- Which exact live document versions pass the conservative M1 structure manifest validation, and which need M2? (Requires read-only dry run after approval; audit live counts are not revalidated here.)
- Are original source files and required extraction/OCR services available for every audit-identified affected document, and which documents have authoritative TOC ground truth?
- What is the exact ownership/timeline for Vasto frontend changes (Devin) and joint E2E scheduling?
- Which summary model/provider, worker infrastructure, cost ceiling, and retention policy apply to M3?
- Which web search provider/credentials and data-processing terms apply to M5, and should the Python `pwanimate/web_search` module remain a service or be extracted into a neutral shared package later?
- Why did the targeted pwaninet Django tests time out during the audit (DB setup/runtime), and what CI configuration ensures the full suite runs reliably within budget?
- What exact owner-quarantine visibility policy and share_ref continuation retention/encryption policy does product/security approve?
- Should the existing legacy pwanimate preflight crash be given a minimal defensive guard during transition, or is disabling legacy VVL-document routing sufficient under the approved rollout? (Recommended: containment first; no legacy feature work.)

---

**Plan boundary:** This document is the complete implementation plan requested. No code, migration, test execution, branch/worktree change, commit, service restart, deployment, index rebuild, reprocessing, frontend change, or hosted-environment change has been made. Work should stop here and wait for explicit approval of the plan and the decisions in §12.3 before any implementation begins.

