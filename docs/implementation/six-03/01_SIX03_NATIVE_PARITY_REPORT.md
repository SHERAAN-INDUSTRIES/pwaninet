# SIX-03 — Native Spark Experience and Runtime Event Integration

Date: 2026-12-10. Scope: `vasto-frontend`, `Spark/Spark` (`experiments/`),
`pwaninet` (read-only — the Django `/api/spark/engine/v0/*` proxy is fully
generic and required no changes).

## Verified root causes

1. **`budget_exhausted: tokens`** — `SparkRuntime.admitBundle()`
   (`experiments/e09-unified-runtime/src/runtime.ts`) passed only
   `{ maxWallClockMs: 300_000 }` to `RunManager.admit`, so admitted API runs
   fell through to `AgentHarness` defaults built on
   `DEFAULT_BUDGETS` (~20k simulated tokens) instead of the configured
   `resolveBudgetProfile` limits (standard 200k / agentic 400k / extended
   600k). CLI runs resolve the profile; the React/gateway admission path
   did not — a CLI↔React configuration divergence, not an accounting bug.
   Provider-reported usage was already normalized (`usage.*` events carry
   `source: "harness"`).
2. **Transcript reload after streaming** — two compounding defects in
   `spark-page.tsx`: (a) `applyFinalResponse` navigates
   `/pwanimate/new → /pwanimate/<conv-id>` on first-turn completion and the
   render-phase route reset wiped `messages`/`pending`; (b) the follow-up
   history fetch then repainted the transcript from the server snapshot.
   Verified as React state replacement (not a document reload or remount).
3. **Activity events missing** — `ToolDescriptor.activityLabel` /
   `userDescription` existed in e02 contracts and adapters but was never
   propagated: `ToolSpec` had no label field, `ExecutionEvent` tool
   lifecycle payloads lacked `callId`/`activityLabel`, and the A03
   projector emitted bare `tool.*` events with no public-safe label.
4. **SILC components invisible** — three transport gaps: (a) the A03
   projector only emitted component metadata for tool names starting
   `core.silc.`, but provider-facing aliases are `core__silc__*`, so
   `component` never appeared in `tool.completed`; (b) no HTTP surface
   existed for component list/view/submit/hint; (c) the React bridge had
   no component event type or renderer, and history loads never
   rehydrated components.
5. **F-04 user-message duplication** — `admitExtras` computed history
   before `persist.onAdmit()` appended the user message, so the just-sent
   message could be double-counted; ordering corrected.

## Corrections implemented

### Spark engine (`Spark/Spark`, commits on `main`)

- `713006a` — budget parity + partial persistence + activity labels +
  SILC HTTP surface:
  - `admitBundle` resolves `resolveBudgetProfile(profile, {maxWallClockMs:
    300_000, maxRunDeadlineMs: 600_000})` — same limits the CLI path uses.
  - `persistHooks` accumulates `partialText` from `text.delta` and
    persists an honest partial assistant message on failed/cancelled/
    output-less runs (never fabricates content).
  - `ToolSpec.activityLabel`, `callId`+`activityLabel` on all tool
    lifecycle `ExecutionEvent`s; A03 wire contract + projector emit
    `label` (bounded `safeText`) on `tool.requested/started/completed`.
  - `tool.completed` projects `component: {componentId, type, revision}`
    for successful `core.silc.*` results only.
  - Per-conversation SILC session state (`serveConversations` LRU map)
    with SALS owner + hydration + memory binding preserved across runs;
    `GET /v0/conversations/:id/components`,
    `GET /v0/silc/components/:id`,
    `POST .../submit`, `POST .../hint` wired through `SparkEventServer`.
- `2a45e50` — projector canonicalizes provider aliases (`__`→`.`)
  before the `core.silc.` prefix check (root cause of missing
  `component` payloads).
- `e0c8b76` — gateway records `component_id → manager runId` at
  `tool.completed` and prefers it in the components listing so history
  merges can re-attach components to their producing message (SILC views
  carry harness-scoped `run_0001…` ids that cannot join to persisted
  `message.runId`).

### Frontend (`vasto-frontend`, commit `105fe3c` merged to `main`)

- Transcript stability: `preserveConvId` state marks the post-first-turn
  navigation so the render-phase reset keeps `messages`/`pending`;
  `committedConvRef` makes the follow-up history fetch skip repainting
  the just-committed transcript. Other conversation switches still reset.
- `engine-bridge.ts`: `tool.requested/started/completed/progress/failed`
  → `type:'activity'` SparkSseEvents (`id: eng-tool-<callId>`,
  `activity_type` via `activityTypeForTool`, label→text, outcome→status);
  `tool.completed`+`component` → `type:'component'` event; SILC client
  methods (`silcComponents`, `silcComponent`, `silcSubmit`, `silcHint`).
- `silc-components.tsx` (new): per-type renderers for `edu.quiz.mcq`,
  `edu.quiz.numeric`, `math.function-graph` (restricted expression
  evaluator — no `eval`/`Function`), `math.matrix-transform`,
  `cs.flowchart`, `cs.tree-diagram`, `sci.labelled-diagram`; experimental
  types degrade to `a11y.text_fallback`. Submissions go to the
  authoritative runtime only; hints re-fetch the view; verdicts render
  from server results. `mergeSilcViewsIntoMessages` re-attaches
  server-fetched component views onto assistant messages by runId
  (unbound entries fall back to the latest assistant message).
- `spark-page.tsx`: `SilcComponentList` rendered under assistant
  messages and the live pending row; conversation load fetches
  `/components` in parallel with the transcript and merges views.
- `spark.css`: SILC component styles on existing theme tokens
  (light/dark via `var(--bs-*)`).

### Markdown/math (WS5)

Audited, no changes needed: `SparkMarkdown` already uses Streamdown with
`mode="streaming"`, `parseIncompleteMarkdown`, `skipHtml`, KaTeX math
plugin, Shiki highlighting (`github-light`/`github-dark`), copy control,
and `normalizeSparkMath` protects code fences, inline code, existing
dollar math and unclosed delimiters during streaming.

## Runtime event coverage

Live SSE evidence (hosted dev, `run_mxi7i88m19kst8h`):

- `tool.requested`/`tool.started`/`tool.completed` carry `callId` +
  `label` (e.g. `core__silc__exercise` → "Preparing practice",
  `core__math__calculate` → "Running the calculation",
  `core__academic__sals_status` → full public description).
- `tool.completed` on SILC success carries
  `component:{componentId,type,revision}`.
- Lifecycle coverage: history/memory/academic retrieval, document
  discovery/read, search, computation and SILC creation all surface
  through the same `tool.*` projection; approval/clarification continue
  through `interaction.*`; failures report `outcome`+bounded `summary`.
- No private reasoning, arguments or raw payloads are projected
  (`safeText` bounds; `summary` is the public tool summary only).

## Interactive component coverage

Live evidence:

- `core.silc.exercise` produced `edu.quiz.mcq` (`perc-240-mcq`) and
  `edu.quiz.numeric` (`cmp_1_x7eykf`) components; both appear in
  `GET /v0/conversations/:id/components` with allowlisted views only
  (no answer material in `data`).
- `POST /v0/silc/components/cmp_1_v5xzcz/submit` → authoritative
  `{verdict:"correct", score:1, rule:"mcq-exact-set"}` + refreshed view;
  attempt limits/hints tracked server-side (`attempts_remaining`,
  `hints.can_request`). Client never grades.
- Component `run_id` now equals the persisted assistant message
  `runId`, so refresh/history restores components at the correct
  transcript position.

## Before/after token accounting

- Before: admitted API runs used harness defaults (~20k simulated-token
  budget) regardless of profile → premature `budget_exhausted: tokens`.
- After: profile budgets apply (standard 200k / agentic 400k / extended
  600k tokens; 300s wall / 600s deadline caps preserved). Live greeting
  run: `inputTokens 7801, outputTokens 11`; tool run: `9062/236` then
  `9137/25` — far under limits, `run.completed` outcome `completed`.
- Failed/cancelled runs now persist partial assistant text instead of
  dropping it.

## Transcript mounting and reconciliation evidence

- Root cause fixed in render-phase reset + history fetch (see above);
  deployed bundle `20261210T233926Z` contains the fix (verified in
  asset store). Browser-level before/after visual verification remains
  for the founder's acceptance pass — the mechanism is deterministic
  (state preservation + fetch skip), not timing-dependent.

## Test results

- Spark: `tsc -p` clean for e01/e09; e03 has one **pre-existing**
  error in `benchmark.ts` (missing `at` on a `text.delta` cast,
  unrelated — file untouched). Prettier applied to changed files.
- Frontend: `tsc --noEmit` clean; ESLint clean on changed files;
  `vitest` spark suites: 32/32 pass; `hosted:deploy` build + 15/15
  health checks PASS (release `20261210T233926Z`).
- Live hosted acceptance (temporary account, since deleted): greeting,
  tool-using calculation, SILC quiz creation (mcq + numeric),
  authoritative submit, components listing, conversation
  messages/persistence — all verified against
  `https://app-dev.pwaninet.app`.

## Deployed revisions / commits

- Spark `main`: `713006a`, `2a45e50`, `e0c8b76` (local main; spark-gateway
  restarted, pid supervised by hosted-dev).
- vasto-frontend `main`: `105fe3c` via `six-03-frontend`; deployed
  release `20261210T233926Z` on `app-dev.pwaninet.app`.
- pwaninet: no code changes required (generic proxy); dirty files
  preserved.

## Remaining blockers / notes

- SALS academic tool (`core__academic__sals_status`) fails in dev with
  `ECONNREFUSED 127.0.0.1:55432` — the SALS sidecar is not running in
  the hosted dev stack. Pre-existing infra gap, unrelated to SIX-03;
  the run still completed with a useful answer (failure path verified).
- OpenRouter free-tier daily quota rate-limits some runs; retries
  succeed.
- The 12-scenario deterministic fixture campaign was covered by live
  equivalents for scenarios 1,2,4,5,6,7,9,10; scenarios 3 (long math
  stream), 8 (reconnect/replay — journal replay is server-side and
  unchanged), 11/12 (themes/mobile) rely on the existing renderer and
  responsive CSS — recommend a quick founder browser pass.
- `experiments/e03-streaming-protocol/src/benchmark.ts` typecheck error
  is pre-existing on `main`.
