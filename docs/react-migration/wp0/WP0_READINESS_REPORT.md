# Wp0 Readiness Report

Audit date: 21 November 2026 (Africa/Nairobi). Snapshot: current working tree, including pre-existing uncommitted changes. Audit only; recommendations describe future work.

There are **16 installed first-party applications**, of which **15 are in scope**; `workspace` is inventoried only as an integration boundary. There are **17 AppConfig declarations**, including the uninstalled `messaging.frozen` copy. The scan found **387 HTML files**, **377 in template directories**, **265 JavaScript files**, **251 JavaScript files under application static roots**, and **31 CSS files**. There are **462 explicit path/re_path declarations** across the scan (440 project HTTP declarations, 6 WebSocket declarations including a legacy copy, 9 frozen HTTP declarations and 7 test/support declarations) and **439 root-reachable declarations**, of which **413 are non-include declarations**. Six active DRF router mounts reconstruct to **196 URL patterns / 98 named logical patterns**, including API roots and format suffix variants. These are exact counts under the documented definitions, not a claim that all declarations are unique production URLs.

## Executive decision

**CONDITIONALLY READY** for engineering acceptance and an isolated WP1 foundation. This is not readiness for production cutover or an assertion that all existing routes/features have passing runtime coverage. WP0 stops here; await engineering acceptance before WP1.

The application has ten documented layout families. Existing API coverage is strongest for Spark's core contracts, document resources, post/comment actions and messaging; complete feature parity is partial because templates still assemble shell context, settings/authentication workflows, academic/admin summaries and some interaction responses. No percentage is asserted without an agreed feature denominator and runtime contract coverage. Six active router mounts add 196 reconstructed patterns, while project route declarations also contain non-API HTML/file/stream/redirect endpoints. Route totals are source inventory totals, not a certified production resolver count.

## Major blockers and risks

- Authentication/bootstrap/settings/search/admin contracts need additive API work; auth must preserve 2FA, recovery, device controls and safe OAuth continuation.
- Ordinary authenticated CSRF-exempt writes, document engagement policy divergence, query-string WebSocket tokens and missing visible socket origin validation require separate security remediation/verification.
- Template shell and feature controllers depend on shared DOM/global state/HTMX history and full-page workspace boundaries.
- Offline code contains both newer account-scoped controls and older globally keyed stores; end-to-end account switch/logout/in-flight invalidation needs proof.
- Spark requires protocol, replay, consent, memory, academic-write and document-context fidelity; backend architecture stays unchanged.
- No fresh desktop/mobile screenshots, live runtime benchmark, real-device run or full backend/browser suite was performed.

## Recommended migration

Use a separate typed React repository and independently built assets, preferably same-public-origin reverse proxy to preserve web session authentication. Adopt route-family coexistence with explicit ownership, keep Django authoritative, add contracts around existing services, preserve CSS before scoping, and migrate in tested slices. Web rollback routes a family back to Django; additive APIs remain compatible. Bundle essential assets for native/offline launch. Native credential lifecycle and desktop framework selection need dedicated evidence, not automatic JWT or Tauri adoption.

## Verification and scope

Only audit documentation and local evidence/scripts were added under `docs/react-migration/wp0/`. Existing application edits were observed before work and not rewritten. No migration, source implementation, production request/data modification, dependency upgrade, React initialization, commit or push was performed. Workspace integrations were recorded only as routing/identity boundaries; Vasto Workspaces, Zane and Shadow Net feature work is excluded.

The source inventory parsed with zero syntax errors; static asset bytes/gzip were measured. Existing calling-session and Spark Markdown/LaTeX unit checks exited successfully. These narrow checks do not certify application security, browser rendering, real calls, backend connectivity, deployed settings or performance. Complete third-party/admin/DEBUG route resolution and dynamically selected templates still need a controlled runtime export. Missing static references are not proof of unused files.

## Conditions for WP1 acceptance

1. Engineering approves the working-tree baseline, route-family strategy and web/native authentication direction.
2. A synthetic isolated runtime environment is assigned for fresh screenshot, schema/resolver, authorization and performance baselines.
3. Security and API gaps have owners and become rollout gates; offline ownership/idempotency begin in the foundation rather than being postponed.
4. Separate frontend foundation work is explicitly authorized; existing Django application behavior remains untouched until separately reviewed backend changes are approved.

## Reports

- [FRONTEND_ARCHITECTURE_AUDIT.md](FRONTEND_ARCHITECTURE_AUDIT.md)
- [TEMPLATE_AND_ROUTE_INVENTORY.md](TEMPLATE_AND_ROUTE_INVENTORY.md)
- [API_READINESS_MATRIX.md](API_READINESS_MATRIX.md)
- [JAVASCRIPT_MIGRATION_MATRIX.md](JAVASCRIPT_MIGRATION_MATRIX.md)
- [DESIGN_SYSTEM_AND_VISUAL_BASELINE.md](DESIGN_SYSTEM_AND_VISUAL_BASELINE.md)
- [AUTH_AND_SECURITY_AUDIT.md](AUTH_AND_SECURITY_AUDIT.md)
- [SPARK_COMPATIBILITY_AUDIT.md](SPARK_COMPATIBILITY_AUDIT.md)
- [OFFLINE_AND_PLATFORM_ARCHITECTURE.md](OFFLINE_AND_PLATFORM_ARCHITECTURE.md)
- [PERFORMANCE_BASELINE.md](PERFORMANCE_BASELINE.md)
- [REACT_TARGET_ARCHITECTURE.md](REACT_TARGET_ARCHITECTURE.md)
- [MIGRATION_ROADMAP.md](MIGRATION_ROADMAP.md)
- [WP0_READINESS_REPORT.md](WP0_READINESS_REPORT.md)

## Reproducible evidence

- `evidence/build_inventory.py`, `inventory.json`: exact file, app, route, template, JS, style, tag/context/dependency inventory and scope exclusions.
- `evidence/expand_routers.py`, `router-patterns.json`: isolated installed-DRF route reconstruction, without app imports.
- `evidence/measure_static.py`, `static-measurements.json`: static byte/gzip/hash measurements.
- `evidence/working-tree-status.txt`: pre-existing working-tree changes plus audit directory at capture; not a clean-HEAD claim.
- `evidence/write_reports.py`: deterministic report assembly from evidence and reviewed findings.
- `evidence/verify_audit.py`, `verification.json`: report count, citation path/line bounds, JS/measured-file hash preservation and unchanged non-audit working-tree status. This verifies structural references, not every interpretation or runtime behavior.

Final readiness verdict: **CONDITIONALLY READY**.

