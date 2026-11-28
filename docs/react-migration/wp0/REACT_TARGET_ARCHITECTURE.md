# React Target Architecture

Audit date: 21 November 2026 (Africa/Nairobi). Snapshot: current working tree, including pre-existing uncommitted changes. Audit only; recommendations describe future work.

## Decision and stack evaluation

Create a separate frontend repository only after WP0 acceptance. Django remains authoritative for data, authorization, uploads, realtime, Spark/SALS and identity. No frontend repository was initialized in WP0.

React + TypeScript + Vite is a suitable proposed foundation: typed components and route-level lazy chunks suit the existing feature boundaries. React Router should own migrated history and nested persistent layouts. TanStack Query should own server-derived data, pagination, invalidation and request deduplication. Zustand should hold small client state such as rail visibility, selected UI context and transport status, not a second normalized copy of every query response. Use an explicit state machine/reducer for complex run/call/outbox states even when Zustand stores them.

Retain current CSS/fonts/tokens first; introduce CSS Modules only for isolated new ownership boundaries after visual parity. Lucide React replaces rehydrated SVG injection with a typed icon map, preserving current mappings and accessible behavior. Dexie is appropriate for web IndexedDB access but does not supply server sync, authorization, encryption or native filesystem semantics. Vitest should exercise domain/protocol/adapters; Playwright should prove matched visual, navigation, permissions and offline scenarios. Capacitor is already present and must be migrated deliberately. Tauri is a proposed desktop candidate, conditional on the repository-mandated comparative prototype and OS checks.

These are architectural recommendations, not validated version selections. Use pinned compatible releases in WP1 and verify their current official APIs. No library upgrade or install was performed here.

## Proposed frontend repository

```
src/
  app/                 # router, providers, startup, account generation
  layouts/             # app/auth/public/Spark/messages/academic/admin
  components/          # shared visual primitives, sheets, icons, loading states
  features/
    auth/ social/ groups/ documents/ academic/ messaging/
    spark/ notifications/ settings/ uploads/ calling/ admin/
  api/                 # transport, generated DTOs, errors, auth/CSRF policy
  domain/              # pure IDs, state machines, version/conflict contracts
  storage/             # account partition, migrations, outbox, download index
  platforms/
    web/ capacitor/ tauri/ # network, auth, files, secure keys, push, lifecycle
  styles/              # imported baseline CSS, tokens, font assets
  workers/             # approved public asset worker and file workers
  test/                # fixtures, protocol/adapter tests
public/                # immutable startup assets only
native/                # platform build projects, packaging and capabilities
```

Feature modules own routes, queries, mutations, UI and typed mappings. Cross-feature imports use small public interfaces; components do not directly call native bridges or IndexedDB. Backend SDK DTOs are transport types, not authorization policy. Keep fixtures synthetic and generated schema clients reproducible.

## Router architecture

Public/AuthLayout handles legal/download metadata and auth forms. AppLayout persists global navigation, account boundary, notification connection, upload status and CallHost. Its Outlet nests FeedLayout, GroupsLayout with nested group/settings outlets, DocumentsLayout with library/viewer routes, AcademicWorkspaceLayout, MessagingLayout with conversation outlet, SparkLayout with conversation and settings outlets, and UserSettingsLayout. Administration has a capability-gated workspace route or separate mount; Django `/admin/` stays on Django.

Route metadata owns active nav/context rail/mobile controls/title. Route transitions must dispose view subscriptions but preserve intentional global calls/uploads and durable Spark runs. Use search parameters for filters and selection where deep links already exist; preserve UUID/integer converter semantics and legacy aliases. Keep external OAuth/file downloads as browser/server navigation. Navigation blocking protects unsaved forms/drafts only where meaningful; it must not strand mobile back or logouts.

## API transport

One injected client owns base URL, credentials/Authorization policy, CSRF header, timeout/AbortSignal, request ID and structured errors. Distinguish 401/403, validation, rate limit, conflict, quota, processing and offline errors. Do not retry non-idempotent writes automatically. Decode JSON, binary and SSE explicitly; HTML from an unexpected API response is a protocol error, not JSON parse noise. Avoid retry loops on login redirects.

Publish DRF OpenAPI plus manually documented plain-Django JSON/file/SSE/socket contracts; the existing `/api/schema/` route does not prove it covers all of them. Generate TypeScript DTOs only after schema contract tests. Add a unified bootstrap with account identity/capabilities, CSRF, release/config flags and navigation state, using existing context processor services. Prefer existing stable endpoint prefixes while introducing new `/api/v1/` capabilities where required; version semantic changes rather than silently reusing an HTML contract.

Query keys begin with environment/account ID; optimistic updates are limited to reversible display states with rollback. Reconcile socket updates by record ID/version and invalidate bounded queries. Disable generic sensitive-cache persistence. Separate upload binary transport and Spark streaming adapters from ordinary request/response queries.

## Deployment, coexistence and rollback

Use independently built static assets behind the same public origin as Django when feasible. The reverse proxy selects explicit frontend route families/cohorts and passes API, files, OAuth, auth legacy, admin, webhooks, schema/health and sockets unchanged to Django. Never apply a blanket SPA fallback to backend paths. Preserve server rendering for unmigrated routes; crossing between legacy and React remains a document navigation during coexistence. Within a React-owned family, React Router handles navigation without reload.

Deploy backend additive contracts before enabling client use. Use opt-in/internal cohorts, immutable release assets and an explicit route ownership manifest. Dark launch read-only features, then selected writes with parity tests. Record frontend/backend/schema versions in diagnostic metadata without credentials. Route flags can revert a family to Django immediately; keep compatible endpoints and old assets until clients age out. Database changes, if separately approved later, must use expand/contract rather than irreversible client-coupled cutovers.

Account state and offline schemas must survive or be safely purged across rollback. Service workers must not pin a broken release or cache HTML redirects as app assets. Define one worker scope/owner, staged update activation and a recovery path. Native rollback may require a new signed build; do not assume the web flag replaces app-store/package release controls.

## Required backend seams before rollout

Authentication/challenge JSON, bootstrap/navigation state, missing settings/search/admin summaries, consistent object authorization, removal of ordinary CSRF bypasses, native token lifecycle and transport access, stable pagination/IDs/errors, idempotency/version conflicts and explicit file eligibility. Existing policies/services are reused rather than copied into React. See per-feature matrix and security audit for evidence and gates.

