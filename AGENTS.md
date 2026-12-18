# AGENTS.md — PwaniNet / Vasto

## Purpose
This repository contains the existing PwaniNet application, branded Vasto. Follow these instructions when inspecting, planning, implementing, testing, or reviewing changes. Repository code and current tests are the source of truth; this file is guidance, not proof that any particular component exists.

## Read before editing
1. Inspect the repository layout, README, dependency manifests, configuration, relevant routes, models, templates, static assets, and tests.
2. Trace the real request/data flow for the affected feature. Reuse existing utilities and patterns rather than building duplicate systems.
3. State assumptions and identify unknowns. For architecture-level or cross-cutting work, produce a concise implementation plan before editing.
4. Keep changes narrowly scoped. Do not refactor unrelated apps or rename established public contracts without approval.

## Product boundaries
- Vasto is the existing product and identity provider. Legacy PwaniNet names and URLs may still be valid; do not blindly replace them.
- Spark Adaptive Learning System (SALS) applies only to Spark inside the existing Vasto/PwaniNet application. Do not add Vasto Workspaces or Zane features to SALS.
- Vasto Workspaces and Zane are distinct products/projects; do not mix their architectures into this repository without explicit scope.
- Preserve existing authentication, authorization, private-document ownership, consent, academic progress, and data-deletion behavior.

## Existing frontend and design
- Favor reuse of existing Django templates, HTML, CSS, JavaScript, icons, fonts, and theme variables.
- Preserve the established Vasto layout and support both light and dark modes wherever already implemented.
- Do not rewrite the frontend in React, Vue, or another framework without an explicit architectural decision and migration plan.
- Preserve accessibility, keyboard navigation, responsive behavior, and mobile layouts.
- Never treat screenshots or mockups as proof of current source structure; inspect the actual UI code.

## Backend and data
- Verify the actual Python/Django/DRF versions and dependency lock files before using new APIs.
- Use existing service boundaries, authorization checks, migrations, and transaction patterns.
- Do not bypass access checks in document search, preview, download, or offline caching.
- Do not add database columns or perform destructive migrations casually. Provide migration and rollback notes.
- Never expose secrets, API keys, session tokens, or private documents in logs, static bundles, or generated artifacts.

## Vasto Desktop initiative — proposed architecture, not existing implementation
Goal: installable Linux, Windows, and macOS app with high fidelity to the existing Vasto web UI and an intentionally designed offline-first experience.

### Before choosing a desktop framework
- Audit frontend dependencies, Django template rendering, routing, authentication, media storage, uploads, notifications, and realtime features.
- Prototype the same representative Vasto screens in Tauri 2 and/or Electron. Compare UI fidelity, font rendering, startup time, memory, bundle size, accessibility, and Linux compatibility.
- Do not select a framework based only on marketing claims or bundle size.

### Desktop architecture rules
- Bundle all essential frontend assets locally; never make app startup depend on fetching the production website.
- Keep the existing Django backend as the server of record. Do not bundle the entire production Django server or PostgreSQL database unless separately approved and justified.
- Use a dedicated desktop adapter for platform-specific APIs. Keep domain logic and visual components reusable across web and desktop.
- Treat offline and online states explicitly in the UI. Identify features that remain online-only (for example, live calls and cloud AI inference).
- Use local SQLite or an audited equivalent for structured offline records, plus managed local file storage for downloaded media/documents.
- Define synchronization using stable record IDs, change timestamps or versions, idempotency, retries/backoff, a durable outbox, deletion propagation, and conflict policy.
- Isolate cached records by authenticated account. Encrypt/protect sensitive local data using appropriate platform key storage where practical; purge or lock data on logout/account changes according to the security design.
- Never silently cache private files or content without applying server authorization and user-controlled download/cache policies.
- An offline write is a queued local change, not proof of successful server submission.
- Avoid remote-code execution surfaces and excessive native permissions; restrict IPC commands, filesystem access, external URLs, and navigation.
- Design safe app updates with signing and verifiable release artifacts. Preserve data across updates and provide schema migrations/rollback strategy.

### Release targets
- Linux: evaluate .deb, .rpm and AppImage.
- Windows: evaluate .exe / .msi.
- macOS: evaluate .app / .dmg with signing and notarization.
- Build and test on appropriate target operating systems, ideally through CI; do not promise reliable macOS artifacts from a Linux-only local build.

## Validation expectations
- Run the repository's existing applicable tests and add regression tests for changed behavior.
- For desktop work, test cold launch with network disabled, previously cached content, an account switch, offline writes and reconnect, interrupted sync, local database migration, logout, and app update.
- Verify visual fidelity with screenshots of the same representative page at matched viewport size, zoom, font availability, and theme.
- Report exact commands run, observed results, untested paths, risks, and manual acceptance steps. Never claim tests passed unless executed.

### Database migration note
When making changes to model field `max_length` values, verify that corresponding database migrations have been applied. The `value too long for type character varying(100)` error in this codebase was caused by migration `0022_increase_documentfile_file_max_length` not being applied to the database, leaving the `file` column as `varchar(100)` instead of `varchar(1024)` as the model specifies. Always run `manage.py migrate <app> <migration>` after adding or modifying migrations.

### Separate issue: /health 404
The logs show `GET /health HTTP/1.1" 404 Not Found`. The health check endpoint is registered as `/api/health/` (name `health_check`), not `/health`. Requests to `/health` without the `/api/` prefix will naturally return 404. This is unrelated to the database migration fix.

## Git commit attribution
- AI engineering agents must not append `Co-authored-by: Devin` trailers to Git commit messages.
- Do not append equivalent AI-agent co-author attribution trailers, bot attribution footers, or automatic promotional commit-message signatures.
- Disable agent-generated co-author footer insertion where the agent's own configuration supports it.
- Respect the repository's existing configured Git author and committer identity; do not impersonate another contributor.
- Preserve genuine human contributor attribution.
- Do not remove existing cryptographic commit-signing requirements, and do not modify `user.name`, `user.email` or signing configuration to conceal authorship.
- Do not rewrite existing Git history to remove historical attribution.
- Verify newly created commit messages before pushing.
- Correct an accidental prohibited attribution trailer before publication using a safe, coordinated procedure; never force-push shared branches merely to remove attribution.

## Agent working style
- Explain relevant decisions concisely, then implement and verify. Prefer incremental, reviewable changes.
- For bug fixes: reproduce, identify root cause, patch, add regression coverage, retest.
- Do not claim a task is complete when blocked by missing credentials, platforms, infrastructure, or unverified browser behavior.
- Ask for approval before irreversible operations, broad data migrations, new production services, or major framework changes.

# Vasto Virtual Library (VVL) Engineering Guidelines

## Authoritative Research Reference

The VVL research workspace is the primary technical reference for all VVL-related development.

Research workspace:
`$HOME/VVL research/`

Documentation:
`$HOME/VVL research/VVL Documentation/`

The workspace contains research and analysis of:
- Docling
- Unstructured
- Apache Tika
- OCRmyPDF
- Marker
- Haystack

## Mandatory Instructions for Agents

1. Before implementing, modifying or extending VVL functionality, inspect the relevant documentation in the VVL research workspace.
2. Treat the research documentation as the starting point for architectural decisions.
3. Do not assume that every researched repository should become a project dependency.
4. Do not copy entire repositories or blindly introduce their dependencies.
5. Verify current upstream documentation, versions, APIs and licenses before adopting a component.
6. If implementation requirements conflict with documented architecture, explain the conflict before proceeding.
7. Record significant architectural decisions and deviations.
8. Do not modify the research repositories unless explicitly instructed.

## Architectural Boundaries

- VVL owns document management, metadata, ingestion, extraction, classification, processing, storage, permissions and content APIs.
- Spark owns AI inference, model orchestration, embeddings, vector storage and semantic retrieval.
- Workspaces consumes VVL through defined APIs and references; it must not duplicate VVL's canonical document records.
- VVL should initially remain a well-isolated module within the existing Vasto Django backend.
- Avoid unnecessary services, containers and infrastructure overhead.

## Engineering Discipline

- Audit existing code before modifying it.
- Preserve existing Vasto functionality.
- Prefer incremental, testable changes.
- Do not introduce heavyweight dependencies without justification.
- Document important decisions, migrations and operational requirements.
- Never treat AI-inferred metadata as verified information without appropriate confidence and provenance.
