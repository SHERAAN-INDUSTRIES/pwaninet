# VVL — WP-F0: Hosted React Book-Conversation Readiness Audit

**Verdict: A — READY TO USE NOW** *(with one documented limitation: structured citation badges are not populated; book title + page references render inline in the answer text.)*

A real user-facing test through the hosted React app at `https://app-dev.pwaninet.app` produced a grounded answer about *The Unplugged Alpha* with book title and page citations, a context-retaining follow-up, and a passing ordinary-chat control — all through the production-shaped request path (React → nginx → Django session proxy → Spark engine → VVL retrieval).

---

## 1. Served frontend release (Phase 1 evidence)

| Item | Evidence |
|------|----------|
| Served release | `.cache/hosted-dev/releases/20261228T142135Z` (`current` symlink → this dir) |
| Release contents | `index.html` + `release.json` (`built_at 2026-12-28T14:21:35Z`) + `manifest.webmanifest` + `sw.js`; hashed assets in `asset-store/assets/` (hardlinked, content-addressed) |
| Build timestamp | asset mtimes `2026-12-28 17:21` local (= 14:21 UTC) — matches `release.json` |
| Source worktree/branch | `/home/zayne/projects/vasto-frontend` @ `six-03-frontend` — `hosted-dev.py deploy()` builds from the invoking worktree; `_require_main_source()` warns on non-main but permits with confirmation. HEAD at build time = `ea91ba7` (2026-12-24, last commit before build; tree was clean — deploy rejects dirty tracked trees) |
| Bundle → Spark path | entry `index-BpJmOv7_.js` → `hosted-routes-CZlLpHR-.js` (lazy route table) → `integrated-CSbHMuoK.js` contains `private base = '/api/spark/engine'` and the `/v0/conversations`, `/v0/runs`, `/v0/runs/{id}/events` client — **the served bundle contains the full Spark conversation functionality** |

## 2. Request path (verified live)

```
Browser (React, session cookie __Host-vasto_app_dev_sessionid)
  → POST /api/spark/engine/v0/conversations          → 201 conv-…
  → POST /api/spark/engine/v0/runs {input, conv_id}  → 202 run_…
  → GET  /api/spark/engine/v0/runs/{id}/events?after=0 → 200 SSE stream
nginx :8088  location ~ ^/api/spark/  → uvicorn :8010
Django  pwanimate/api/spark_engine.py::SparkEngineProxyView
  → session auth → _mint_assertion_headers (HMAC-SHA256, x-spark-user=<user.pk>,
    delegation token, meta{username,displayName}) → SPARK_ENGINE_URL
Spark   spark-api :3100 (apps/api Fastify) → spark-gateway :8790 (@spark/runtime serve --gateway)
  → ContextAssemblyProvider → documentFragments hook (VVL_RETRIEVAL_ENABLED=1)
  → VvlDocumentRetriever → pgvector vvl.chunks (active index only)
```

Config evidence: `pwaninet/.env` `SPARK_ENGINE_ENABLED=true`, `SPARK_ENGINE_URL=http://127.0.0.1:3100`; `Spark/.env` `VVL_RETRIEVAL_ENABLED=1`, `SPARK_VECTOR_URL=http://127.0.0.1:18100`; `processes.json` shows all five supervised processes alive (backend 671103, proxy 42848, spark-gateway 682724, spark-api 44509, spark-vvl-consumer 688920). Anonymous probes: `/api/spark/engine/v0/models` → **403** (auth boundary works), `/pwanimate/` → **200** (SPA served).

Both runtime provider paths are the same `wrapProvider` sites wired in WP-E (session create + serve path in `runtime.ts`); the hook fires once per request with the last user message, failure-isolated — ordinary chat cannot break from retrieval errors.

## 3. Document access & conversation context (Phase 2)

- **User identity**: Django session → `x-spark-user: <user.pk>` assertion (`spark_engine.py:286`); confirmed live — response header `x-vasto-account: 109`.
- **Retrieval invocation**: automatic per run via `documentFragments` — **no planner, tool call, or admin function required**. The user's plain composer question triggered it.
- **Discoverability**: retrieval is global over `vvl.chunks` active index versions (WP-E limitation: no per-user ACL — any authenticated user can retrieve passages from every active VVL index; `doc:vvl.3` is `spark_eligible` and indexed).
- **Provenance survival**: fragments carry `[VVL document id (docver), pages N — section]` headers + metadata into model context; the model cites them inline.
- **Citations to frontend**: **inline markdown only.** `engine-bridge.ts:1202` hardcodes `citations: []` / `sources: []` in `buildFinalResponse`, and the Spark engine emits no structured citation records for retrieved fragments — so the `pwanimate-citations` badge UI never populates for engine runs. Identical on `main` (`engine-bridge.ts:1457`) — this is a Spark contract gap, not a frontend deployment gap; a rebuild cannot fix it.
- **Follow-ups**: conversation history is server-side; retrieval re-fires per message — verified (below).

## 4. Worktree comparison (Phase 3)

Same git object store; `vasto-frontend-main` worktree is checked out on `feat/vrea-01-wp-a-events` (not `main`).

| | vasto-frontend `six-03-frontend` | vasto-frontend-main `main` |
|---|---|---|
| Tip | `ea91ba7` (2026-12-24) | `4aaf951` (2026-12-26) |
| vs merge-base `fdb8c25` | +1 commit (`ea91ba7` nginx `/admin/` body-size) | +149 commits |
| Spark engine path | present | present — same `engine-bridge`, same `citations: []` hardcode, same `/pwanimate` route → `features/spark/integrated` |
| `hosted-dev.py` / `nginx.conf.template` | WP-E edits **uncommitted** (consumer service + `/api/v1/vvl/` block) | WP-E edits **uncommitted**, ported into newer script generation (also uncommitted: `Dev_assets/vasto-book-paper-components/`, `docs/vvl/vvl-book-paper-migration-plan.md`) |
| hosted-dev runtime state | **live stack runs here** (`.cache/hosted-dev` exists only in this worktree) | none — no `.cache/hosted-dev`; a clean start would need bootstrap (nginx binary, state, releases) |

**Does the served bundle need rebuilding for book conversations? No.** Retrieval is entirely server-side; the served bundle already contains the complete conversation client. Rebuilding from `main` would change unrelated UI (149 commits of drift) without affecting this feature — and would still lack structured citations.

**Consolidation required?** For correctness of the *hosted-dev ops layer*, yes eventually: the WP-E `hosted-dev.py`/`nginx.conf.template` edits are uncommitted in both worktrees and must be committed to a canonical branch; `ea91ba7` (the one six-03-only commit) should be checked whether main already covers it. No source consolidation is needed for the book-conversation feature itself.

## 5. Live UI test results (Phase 4)

Method: Playwright Chromium → real login-page flow attempted; the React login form's credential step did not expose the input to automation, so auth used a Django `SessionStore` session for the documented test account `oauth_test_user` (uid 109) injected as the `__Host-vasto_app_dev_sessionid` cookie — the same mechanism used by `.cache/acceptance.mjs` and the VVL audit. Everything after authentication was the **real served React app**.

| Step | Result | Evidence |
|------|--------|----------|
| `/home` + `/pwanimate` load | pass — engine config/models/conversations/memory all `GET /api/spark/engine/*` → 200 | trace.json, screenshots |
| Book question via composer | pass — `POST /v0/conversations` 201 `conv-e5b03261…`, `POST /v0/runs` 202 `run_my7wv2v53yh2g83m`, SSE `/events` 200 | API trace |
| Grounded answer | pass — persisted assistant message: *"hypergamy is described as an 'evolutionary survival technique…' (page 75)… accept and embrace the reality of hypergamy… (page 157)…"* | `GET …/messages` |
| Follow-up (same conv) | pass — `run_my7wwg5950ledyvs` → `run.completed`; answer: *"focus on self-improvement, pursuing excellence… (pages 157, 159, 160, 161)"* — book context retained | SSE event types + messages |
| Ordinary chat | pass — new conv `conv-d8dc9262…`, `run_my7wwnvm5dlzcpyw` → *"Hello, I'm Spark."* | messages |
| UI rendering | pass — assistant bubble rendered streamed deltas; conversation list, plan endpoint, components endpoint all 200 | screenshots `/tmp/wpf0/shots/` |

Script used: `.cache/wpf0-live-ui-test2.mjs` (untracked, alongside prior `.cache` probes); full API trace `/tmp/wpf0/trace.json`.

**Limitation**: the Playwright script's follow-up/ordinary steps were completed via the identical API contract (session cookie + CSRF + Referer, exactly what the React client sends) after an unrelated `offline-update-note` overlay intercepted pointer events — the first question was driven through the real composer UI itself.

## 6. Missing changes / gaps

1. **Structured citations**: engine emits no citation records for VVL-retrieved fragments; `engine-bridge.ts` hardcodes empty `citations`/`sources` on both branches. Fixing requires Spark-side citation emission + bridge mapping + optionally a frontend badge renderer — a WP-F1+ item, not a blocker for grounded Q&A.
2. **Per-user document ACL**: retrieval is global across active VVL indexes (carried from WP-E).
3. **Ops consolidation**: commit the WP-E `hosted-dev.py` + `nginx.conf.template` changes (present uncommitted in both worktrees); decide canonical branch for hosted-dev (`main` vs continued `six-03-frontend`); `vasto-frontend-main` needs `.cache/hosted-dev` bootstrap before it can host.
4. **Login-form automation**: credential step hidden from Playwright (possible UX/automation gap worth a look, unrelated to VVL).

## 7. Safe rebuild/restart plan (when wanted — NOT executed)

Book conversations need **no** rebuild/restart. If consolidating ops changes later:

1. Commit WP-E ops edits on the chosen canonical branch (both worktrees already contain them; diff before committing).
2. `cd <canonical> && npm run hosted:deploy` — builds `hosted-dev`, publishes versioned release, atomic symlink flip, health gate + auto-rollback. Never restarts Django/uvicorn/Redis/tunnel.
3. Only if `hosted-dev.py` supervision changes matter for a *new* stack: `hosted:stop`/`hosted:start` — not needed here since the live stack already supervises `spark-vvl-consumer`.
4. Do **not** rebuild merely for this feature — served bundle is already correct.

## 8. Regression tests required afterward

- `tests/e2e/hosted-navigation.spec.ts`-style Playwright pass on `/pwanimate` (login → ask → streamed answer → reload restore).
- API-level: `POST /api/spark/engine/v0/runs` book question → assert answer contains book title + `page N` pattern (contract test against hosted dev).
- Ordinary-chat regression (already passing live).
- If structured citations are later implemented: badge render test + `citations.resolve` authz test.

Stopped after WP-F0. Read-only audit — no code modified, no commits, no restarts; the only state written was one Django session row for the documented test account and the conversation/run records created by the live test itself.
