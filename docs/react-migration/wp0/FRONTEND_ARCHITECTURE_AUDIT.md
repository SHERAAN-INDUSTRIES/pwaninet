# Frontend Architecture Audit

Audit date: 21 November 2026 (Africa/Nairobi). Snapshot: current working tree, including pre-existing uncommitted changes. Audit only; recommendations describe future work.

There are **16 installed first-party applications**, of which **15 are in scope**; `workspace` is inventoried only as an integration boundary. There are **17 AppConfig declarations**, including the uninstalled `messaging.frozen` copy. The scan found **387 HTML files**, **377 in template directories**, **265 JavaScript files**, **251 JavaScript files under application static roots**, and **31 CSS files**. There are **462 explicit path/re_path declarations** across the scan (440 project HTTP declarations, 6 WebSocket declarations including a legacy copy, 9 frozen HTTP declarations and 7 test/support declarations) and **439 root-reachable declarations**, of which **413 are non-include declarations**. Six active DRF router mounts reconstruct to **196 URL patterns / 98 named logical patterns**, including API roots and format suffix variants. These are exact counts under the documented definitions, not a claim that all declarations are unique production URLs.

## Method and limits

Inventory comes from AST parsing and source scanning, with no project settings imported, database connection, server startup or production requests. `evidence/build_inventory.py` records the file population and the exclusion policy; `inventory.json` contains exact paths, source locations, inheritance, static references, HTMX attributes and module signals. `expand_routers.py` imports installed DRF under isolated empty settings, constructs inert viewset stand-ins from declared base types, lookup fields and action decorators, and records the actual router patterns in `router-patterns.json`. It does not call application views. Runtime permissions, methods disabled inside view logic, conditional settings, third-party includes, Django admin model registrations and DEBUG media/static patterns need a controlled resolver export before a runtime URL total can be asserted.

The file scan excludes dependency/environment trees, `.git`, collected `staticfiles`, user/private media, build/cache directories and nested `repos`. These are excluded from source counts; that is not proof they are empty or unused. Android source asset copies and `www` are included and labelled separately. Generated reports are excluded from their own inventory. Credential values, environment files and private document bodies were not read or copied. Some dependency HTML under unusual roots can be present in the repository-wide HTML count; the template-directory count is the useful migration denominator.

Static references establish a component is referenced, not that production executes it. Missing literal references do not establish unused status because Django, dynamic imports and computed paths can resolve at runtime. Source decorators and class bodies establish potential response/authentication behavior, not successful endpoint execution. Readiness grades are capability assessments, not test certification. Existing screenshots and prior audit documents are contextual evidence only, not fresh WP0 screenshots or new test results.
## Architecture and boundaries

The backend is Django with DRF, Channels, Celery and Redis integration. `pwaninet/settings/base.py:45` installs the application set; `pwaninet/settings/base.py:81` orders middleware; `pwaninet/urls.py` mounts the feature URLconfs. Installed versions measured without importing the application: Django 6.1.2, DRF 3.18.3, Channels 4.3.2, django-oauth-toolkit 3.4.1, Playwright 1.64.1. `requirements.txt:1` mostly leaves Python versions unpinned; package declarations are not a reproducible installed lock. `package.json:1` already contains Capacitor and LiveKit. This is an existing cross-platform codebase, not a blank browser-only migration.

`templates/base.html:2591` contains the persistent three-surface shell: left navigation, `#page-content-target`, `#context-rail-target`, plus floating actions. The template is 7,020 source lines and embeds large amounts of CSS and navigation behavior. `templates/base.html:5011` and later swap handlers enforce route-family reload boundaries. Replacing only center-panel HTML with React would leave two lifecycle owners, duplicate listeners, stale context rails and overlapping history handlers.

## Ten layout families

These are migration design families, not ten unrelated base templates:

1. Authentication/guest entry: `templates/registration/login.html`, `users/templates/users/register.html`, recovery and 2FA templates. Many inherit `base.html`, so authentication is a conditional shell state rather than an isolated existing base.
2. Main three-panel social shell: `templates/base.html:2591`, `posts/templates/posts/home.html`, profile and feed partials.
3. Spark: `pwanimate/templates/pwanimate/index.html`, `static/css/pwanimate/pwanimate.css:1`; specialized rails, document preview and chat lifecycle within the global shell.
4. Student academic workspace: `documents/templates/documents/academic_workspace/`, `documents/academic/views.py:241`; timetable overlays and compact mobile navigation.
5. Administration workspace: `admin_dashboard/templates/admin_dashboard/base_workspace.html`; Django `/admin/` remains a separate operational subfamily.
6. Messaging: `messaging/templates/messaging/`, chat state, themes, media and calls; `messaging/consumers.py:28`.
7. Groups: `groups/templates/groups/`, nested settings, announcements and member roles. Structurally derived from the main shell, behaviorally a distinct feature layout.
8. Documents/library/viewer: `documents/templates/documents/base.html`, `documents/static/documents/js/document-viewer.js`; preview and full file surfaces.
9. User settings: `users/templates/users/settings/base_settings.html`, category and detail partials; nested settings navigation.
10. Standalone/public/error/native launch: `templates/404.html`, `templates/500.html`, `templates/legal/`, `templates/offline.html`, `www/index.html`. Calling overlay in `templates/calling/shell.html` is shared persistent UI, not an eleventh top-level family.

Mobile is a responsive presentation of these families, not a second application. Media-query evidence is fully catalogued in the visual baseline. Shell top bars, bottom navigation, sheets and safe areas must survive route transitions without loss of focus, scroll position or playback policy.

## Navigation findings

`templates/partials/desktop_left_rail.html:7` uses `hx-get` for home, groups, repository, library, notifications, profiles, settings, downloads and custom dashboard. The same file at lines 33, 76, 85, 153 and 172 explicitly disables boosting for messaging, academic dashboard, Spark, upload manager and Django admin. `templates/base.html:5011` additionally detects Spark/messaging transitions and forces location changes, so link attributes alone do not define actual behavior. `static/js/admin/admin-workspace.js:60` additionally intercepts entry/exit of the custom admin workspace before HTMX; user feedback paths are exceptions (`:43`). Full-page auth, file downloads, external OAuth handoffs and Django admin remain legitimate navigation boundaries. All template HTMX attributes are enumerated in the inventory.

Use a single React Router owner for frontend routes, a persistent AppLayout with header/navigation/call host, and nested Outlet layouts for Spark, messages, academic workspace, documents, groups and settings. Render contextual rails from route metadata/components. Keep URL filters and pagination in search parameters, restore per-route scroll, cancel view requests on exit, and retain durable run/call state outside short-lived route components. Avoid embedding legacy HTMX controllers inside React-owned nodes. Coexistence requires explicit route ownership at the reverse proxy, not two routers competing in one DOM.

## Business logic that must stay authoritative

- Feed visibility and edit/delete permissions: `posts/views.py:100` and `posts/views.py:103` use policy/queryset checks; do not reconstruct them with client-side filters.
- Academic eligibility and document access: `documents/access_policy.py:5` re-reads account scope, enrollment overrides, availability and generated-private resources. Collection membership is not an access grant.
- Group membership/role decisions: `groups/views.py:112`, `groups/views.py:214`, `groups/views.py:348`.
- Message membership and ownership: `messaging/views.py:102`, `messaging/views.py:332`, `messaging/consumers.py:551`.
- Shell context has database/cache effects: `messaging/context_processors.py:7`, `groups/context_processors.py:4`, `pwaninet/context_processors.py:10`. Replace presentation injection with a bounded bootstrap/navigation-state API; preserve the services and their invalidation rules.
- Template tag libraries format and query data; the tag inventory lists every registration location. Move formatting to typed presentation utilities, but retain authorization/aggregation on the backend.
- Spark orchestration, persistent memory, study consent and academic write guards remain backend contracts; see the dedicated Spark report.

## Server-seeded context to expose deliberately

Notifications use cached unread counts (`notifications/context_processors.py:4`); uploads add a resumable feature flag (`uploads/context_processors.py:4`); release metadata resolves current/latest web/APK releases and native installed-version behavior (`pwaninet/context_processors.py:10`); session identity is provided at line 141. Group activity (`groups/context_processors.py:4`) and messaging unread counts (`messaging/context_processors.py:7`) require bounded account-scoped queries/invalidation. Calling configuration exposes availability only, keeping API credentials on the server (`calling/context_processors.py:4`). A frontend bootstrap should expose only public configuration and account-authorized summaries, never serialized release/provider secrets or arbitrary service objects. Workspace notification injection remains an integration boundary outside migration scope.

## Principal blockers

There is no demonstrated complete JSON contract for authentication state transitions, all shell context or every settings/admin action. HTML/JSON/file content negotiation must be made explicit. Authorization parity and CSRF exceptions need tests before exposing additional clients. Offline storage has multiple generations with differing isolation guarantees. Visual parity is unverified without fresh matched screenshots. Frontend API schema completeness and runtime route resolution remain unverified. These constrain feature rollout; they do not prevent an isolated WP1 foundation after engineering accepts the conditions.

