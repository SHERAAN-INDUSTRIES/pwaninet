# VVL Git Consolidation Report — WP-F2.8 follow-up

Date: 2026-02-24 (hosted development). Scope: commit completed VVL Wave 1–4
work, integrate it onto canonical `main`, and push to GitHub. No deployment,
no production changes, no force-push, no history rewrite.

## 1. Repository audit and results

### 1.1 pwaninet (Django/VVL backend)

- Worktree: `/home/zayne/projects/pwaninet`, branch `main`.
- Original HEAD before consolidation: `eae4a67` (with uncommitted VVL work).
- VVL commits created (8, on `main`):
  - `d14eaae` fix(vvl): prevent document artifacts from leaking into repository
  - `818ea20` feat(vvl): implement document ingestion and processing pipeline
  - `af406cc` fix(vvl): add libmagic/OpenCV system deps and pin processing packages
  - `e0852c1` feat(vvl): add celery beat service and worker resource limits to prod
  - `12c3ceb` feat(vvl): auto-start processing on version creation
  - `2dd5ae2` docs(vvl): operational hardening notes and deployment audit report
  - `0e8b43f` feat(vvl): retrieval isolation, secure delivery, sharing, moderation and lifecycle reconciliation (WP-F2.1-F2.8)
  - `5675d74` docs(vvl): wave reports, WP audits and operational documentation (WP-A through WP-F5, Waves 1-4)
- Push: `eae4a67..5675d74` → `github.com:SHERAAN-INDUSTRIES/pwaninet.git` (`main`).
- Final `main` HEAD = remote HEAD = `5675d74`.
- Excluded (left uncommitted, unrelated to VVL):
  - `docs/recommendations/vrea-01/VREA-01-RANKING-SPEC.md`
  - `pwanimate/api/views.py`
  - `pwanimate/orchestrator/types.py`

### 1.2 Spark (`/home/zayne/projects/Spark/Spark-main`)

- Branch `main`. VVL commit created:
  - `860ab63` feat(vvl): VVL ingestion consumer, retrieval authorization and lifecycle control lane (WP-A through WP-F2) — 45 files (~1M insertions including 17 MB tokenizer assets required by the E5 embed pipeline).
- Push: `adc849f..860ab63` → `github.com:SHERAAN-INDUSTRIES/Spark.git` (`main`).
- Final `main` HEAD = remote HEAD = `860ab63`.
- Excluded (left uncommitted, unrelated in-flight work): SP-PLAN provider/gateway/benchmark/workspace changes (5 dirty paths).

### 1.3 Vasto React frontend

Two worktrees shared Git state:

- Canonical: `/home/zayne/projects/vasto-vvl-covers` (branch `main`) — mock shelf UI.
- Hosted-dev source: `/home/zayne/projects/vasto-frontend` (branch `six-03-frontend`, heavily diverged) — real API-backed UI, treated as source material only.

Consolidation approach (approved plan): preserve the canonical shelf UI's
visual design and `VvlService`/`LibraryItem`/`Shelf` contracts; replace the
mock data source with a real `/api/vvl/` adapter; port the API client,
reader, upload, moderation queue and sharing panel; wire Spark-chat book
upload; port nginx `/api/vvl/` + `/api/v1/vvl/` blocks and
`spark-vvl-consumer` supervision onto canonical `main`.

Commit created on `main` in `vasto-vvl-covers`:

- `4c9dc2b` feat(vvl): back the library UI with the real /api/vvl/ API (14 files, +1716/−107)

Push: `4aaf951..4c9dc2b` (9 commits — the 8 prior VVL cover commits already
on local `main` plus this one) → `github.com:SHERAAN-INDUSTRIES/vasto-frontend.git` (`main`).
Final `main` HEAD = remote HEAD = `4c9dc2b`.

Files added: `src/features/vvl/{api.ts,api-types.ts,reader.tsx,moderation.tsx,sharing.tsx,upload.tsx,adapters/api-service.ts}`.
Files modified: `src/features/vvl/integrated.tsx`, `src/features/vvl/styles/vvl.css`,
`src/features/auth/integrated.tsx` (removed DEV gate on `/vvl`),
`src/features/spark/spark-page.tsx` (Book-library attach action),
`ops/hosted-dev/nginx.conf.template`, `scripts/hosted-dev.py`,
`tests/unit/spark-voice-composer.test.tsx` (new required props + pre-existing
lint fix).

Retained deliberately: `src/features/vvl/adapters/mock.ts` (still used by
`tests/unit/vvl-utils.test.ts`) and the `ComingSoon` stubs for
`/vvl/my-library`, `/vvl/preferences`.

## 2. Verification before push

- `npx tsc --noEmit` — clean.
- `npx eslint` on touched files — 0 errors; 4 pre-existing warnings in
  `spark-page.tsx` (fast-refresh exports, one hook dep) unchanged from `main`.
- `npx prettier --check` — clean on all new/modified VVL files.
  `spark-page.tsx`, `auth/integrated.tsx` and the voice-composer test already
  failed prettier at `HEAD` (pre-existing repo-wide condition).
- `npx vite build` — success; VVL code ships in lazy chunks.
- `npx vitest run tests/unit/spark-voice-composer.test.tsx` — 11/11 pass.
- `npx vitest run tests/unit/vvl-utils.test.ts` — 9/9 pass.
- Django suite (run during WP-F2.8, unchanged since): 246 tests OK.
- Spark vitest subset (WP-F2.8): 96 pass; one pre-existing unrelated failure
  (`e09-unified-runtime` S11 tool-count assertion).

## 3. Not done / notes

- No hosted deployment or service restart was performed (not authorized).
  The new nginx blocks and `spark-vvl-consumer` supervision take effect on
  the next `hosted-dev` config regeneration/restart.
- The old `six-03-frontend` worktree was not merged; canonical `main` now
  contains the equivalent functionality. Its remaining unique diffs
  (spark-page evolution) were ported manually where VVL-relevant.
- API exposes no document `kind`/subject/page-count: shelf categories are
  honest format buckets derived from MIME/filename; Programme/Year mock
  filters were removed rather than left as dead controls.
- `/vvl/shelves/:id` renders the full shelf view (the "View all" target);
  `/vvl/my-library` and `/vvl/preferences` remain `ComingSoon`.
