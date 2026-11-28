from pathlib import Path
import json,collections,re,ast,hashlib
O=Path(__file__).parent;D=O.parent;R=O.parents[3];x=json.loads((O/'inventory.json').read_text());router=json.loads((O/'router-patterns.json').read_text());metrics=json.loads((O/'static-measurements.json').read_text())
header='Audit date: 21 November 2026 (Africa/Nairobi). Snapshot: current working tree, including pre-existing uncommitted changes. Audit only; recommendations describe future work.\n\n'
def write(name,body): (D/name).write_text('# '+name.removesuffix('.md').replace('_',' ').title()+'\n\n'+header+body+'\n')
def cite(f,n=1):
 p=R/f
 return f'`{f}:{n}`' if not p.exists() or p.stat().st_size else f'`{f}` (empty file)'
def anchor(f,term):
 p=R/f
 if not p.exists():return cite(f)
 for i,l in enumerate(p.read_text(errors='replace').splitlines(),1):
  if term in l:return cite(f,i)
 return cite(f)
def seq(items):return '\n'.join('- '+i for i in items)
local=[a for a in x['apps'] if a['file']!='messaging.frozen/apps.py'];scoped=[a for a in local if a['name']!='workspace']
jsapp=[j for j in x['javascript'] if j['file'].startswith(('static/','documents/static/','notifications/static/'))]
logical=len(set((p['mount'],p['name']) for p in router))
summary=f'''There are **16 installed first-party applications**, of which **15 are in scope**; `workspace` is inventoried only as an integration boundary. There are **17 AppConfig declarations**, including the uninstalled `messaging.frozen` copy. The scan found **387 HTML files**, **377 in template directories**, **265 JavaScript files**, **{len(jsapp)} JavaScript files under application static roots**, and **31 CSS files**. There are **462 explicit path/re_path declarations** across the scan (440 project HTTP declarations, 6 WebSocket declarations including a legacy copy, 9 frozen HTTP declarations and 7 test/support declarations) and **439 root-reachable declarations**, of which **413 are non-include declarations**. Six active DRF router mounts reconstruct to **{len(router)} URL patterns / {logical} named logical patterns**, including API roots and format suffix variants. These are exact counts under the documented definitions, not a claim that all declarations are unique production URLs.\n\n'''
method='''## Method and limits

Inventory comes from AST parsing and source scanning, with no project settings imported, database connection, server startup or production requests. `evidence/build_inventory.py` records the file population and the exclusion policy; `inventory.json` contains exact paths, source locations, inheritance, static references, HTMX attributes and module signals. `expand_routers.py` imports installed DRF under isolated empty settings, constructs inert viewset stand-ins from declared base types, lookup fields and action decorators, and records the actual router patterns in `router-patterns.json`. It does not call application views. Runtime permissions, methods disabled inside view logic, conditional settings, third-party includes, Django admin model registrations and DEBUG media/static patterns need a controlled resolver export before a runtime URL total can be asserted.

The file scan excludes dependency/environment trees, `.git`, collected `staticfiles`, user/private media, build/cache directories and nested `repos`. These are excluded from source counts; that is not proof they are empty or unused. Android source asset copies and `www` are included and labelled separately. Generated reports are excluded from their own inventory. Credential values, environment files and private document bodies were not read or copied. Some dependency HTML under unusual roots can be present in the repository-wide HTML count; the template-directory count is the useful migration denominator.

Static references establish a component is referenced, not that production executes it. Missing literal references do not establish unused status because Django, dynamic imports and computed paths can resolve at runtime. Source decorators and class bodies establish potential response/authentication behavior, not successful endpoint execution. Readiness grades are capability assessments, not test certification. Existing screenshots and prior audit documents are contextual evidence only, not fresh WP0 screenshots or new test results.
'''
write('FRONTEND_ARCHITECTURE_AUDIT.md',summary+method+'''## Architecture and boundaries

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
''')
# Template and route inventory
body=summary+method+'\n## Installed local applications\n\n'+seq(f"{a['name']} — {cite(a['file'],a['line'])}"+(' — outside feature scope' if a['name']=='workspace' else '') for a in local)
body+='\n\n`messaging.frozen/apps.py:4` duplicates the messaging AppConfig but is not installed. `core`, `realtime`, `spark_vector` and the `pwaninet` project package are not additional installed apps. Do not count directories as apps.\n\n## All explicit routes\n\nEach entry is a source declaration, not an HTTP method count. `path(\'\', ...)` aliases and duplicate registrations are retained. The JSON evidence also records mount chains.\n\n'
for p in x['routes']:
 body+=f"- {cite(p['file'],p['line'])} — `{p['route']}` → `{p['view']}`; name `{p['name'] or 'unnamed'}`"+ (f"; include `{p['include']}`" if p['include'] else '')+'\n'
body+='\n## Root-mounted DRF router patterns\n\nThese are reconstructed with installed DRF, including suffix routes and roots. They do not prove that each method succeeds for each user.\n\n'
for p in router:body+=f"- `{p['mount']}{p['pattern']}` → `{p['view']}` {json.dumps(p['actions'])}; {p['source']}.\n"
body+='''\n## Realtime endpoint inventory

Five application WebSocket patterns are mounted: `/ws/notifications/`, `/ws/feed/`, `/ws/online/`, `/ws/post/<post_id>/comments/` (`pwaninet/routing.py:17`), and `/ws/chat/<conversation_id>/` (`messaging/routing.py:14`). `pwaninet/asgi.py` adds session/token identity; consumers enforce domain permissions. Spark SSE is negotiated at `POST /api/pwanimate/chat/` (`pwanimate/api/views.py:227`) and `GET /api/pwanimate/agent-runs/<run_id>/stream/` (`pwanimate/api/agent_runs.py:86`). Journal `/events/` is JSON polling, not SSE. Upload `/api/uploads/<id>/events/` is a ListAPIView JSON response (`uploads/views.py:162`), not SSE despite its name. Messaging media proxy StreamingHttpResponse is byte streaming, not an SSE event contract (`messaging/views.py:2015`). These distinctions prevent false realtime API availability claims.

## All HTML files and template inheritance\n\nLiteral parents and includes are exhaustive for the scan. Dynamic includes and view-selected template names remain in source and require runtime coverage.\n\n'''
for t in x['templates']:
 status='legacy / not installed' if t['legacy'] else ('template-directory candidate' if t['template'] else 'standalone/support/native artifact')
 body+=f"- {cite(t['file'])} — {status}; parent: {', '.join(t['extends']) or 'none literal'}; includes: {', '.join(t['includes']) or 'none literal'}; {len(t['hx'])} HTMX attribute lines; {t['inline_scripts']} inline script openings.\n"
body+='\n## Verifiable duplication and precedence\n\n`search/urls.py:7` and `search/urls.py:8` register the same empty path to the same view with different names. The root `/search/` include also precedes `posts/urls.py` search, so route order matters. `templates/` precedes app template directories (`pwaninet/settings/base.py:109`); matching logical template names can shadow app files. `messaging.frozen` is legacy, not active simply because files exist. `staticfiles` is collected output and excluded from source totals; Android offline-assets and `www` copies remain separately counted. Hash-identical JS groups are recorded below; identity proves duplication of bytes, not dispensability. No unreferenced file is declared dead without runtime evidence.\n\n'
hashes=collections.defaultdict(list)
for j in x['javascript']:hashes[j['sha256']].append(j['file'])
for paths in hashes.values():
 if len(paths)>1:body+='- '+', '.join(f'`{q}`' for q in paths)+'\n'
body+='\n## Template tags, context processors and external resource references\n\n'+seq(f"{cite(p['file'],p['line'])} — {p['text']}" for p in x['dependencies_and_tags'])
body+='\n\n## Complete CSS/assets population\n\nAll scanned files and byte sizes, including image/font/native asset paths, are in `evidence/inventory.json` → `files`. All CSS declarations selected for design review are in the design baseline. External URLs in comments are references, not proof of a loaded dependency; inspect the corresponding script/link site before adopting a dependency.\n'
write('TEMPLATE_AND_ROUTE_INVENTORY.md',body)
# Endpoint per entry matrix
body='''## Grading rules

API ready means a JSON/DRF or intentional binary/stream contract exists for that capability; it does not mean production acceptance. Partially API ready means a contract exists but parity/bootstrap/auth/lifecycle is incomplete. Template dependent means the current flow returns HTML. Missing API is reserved for a required new contract not found in the inspected route set. Requires architectural investigation covers mixed responses, dynamic routing and privileged/external boundaries.

Internal `/users/api/internal/...` callbacks use service-account checks (`users/api_internal_views.py:27`) and are server-to-server Workspace integration boundaries, not React user APIs. They are listed for inventory completeness only.

No feature-wide coverage percentage is defensible: URL counts are not a weighted feature denominator, APIs overlap HTML flows, router actions expand dynamically and methods have different authorization. This report provides exact route inventories and graded capabilities instead.

## Feature migration decisions

- Feed/posts/reactions/comments/reposts/sharing: **partially API ready**. `posts/urls.py:25` maps DRF actions; `posts/views.py:85` applies visibility/ownership. Existing template feed ranking/context and UUID-vs-numeric identity need parity. Preserve existing `/api/posts/` and `/api/comments/`; add only missing named actions after checking explicit mappings. An `@action` is not reachable unless routed: PostViewSet is explicitly mapped, not router-registered.
- Groups/announcements/members: **partially API ready**. `groups/views.py:112`, `groups/urls.py:1`; many actions are explicitly mapped and group settings remain HTML. Keep group authorization and invitation/pending-role workflows. Do not invent a generic `/groups/api/` router mount.
- Documents/search/library: **partially API ready**. `documents/urls.py:10` registers 11 resources; `documents/api.py:128` uses central policy. HTML library summaries/upload/new-version UX and private asset transport need parity. Preserve `/documents/api/documents/` and policy-checked file routes.
- Academic units/enrollment/timetable: **partially API ready**. `documents/academic/views.py:84`, `documents/academic/views.py:241`, `documents/academic/views.py:708` combine JSON operations with assembled dashboard HTML. Expose dashboard summary from existing computation; preserve academic context/enrollment and timetable processing state.
- Messaging/themes/reactions/attachments: **partially API ready**. `messaging/urls.py:22` mounts viewsets at `/messaging/v1/`; socket membership and media contracts remain essential. Keep this prefix initially; the six old group message/attachment routes in `groups/urls.py:53` return HTTP 410 through `groups/views.py:2577`. Use the shared active messaging model and never reinterpret legacy GroupMessage IDs as Message IDs.
- Spark run/history/memory/SALS: **API ready for core contracts, partially ready for full UI parity**. `pwanimate/api/urls.py:1` provides explicit resources; preference forms and server-seeded bootstrap remain template-driven. Do not replace orchestration or memory services.
- Login/registration/recovery/2FA/account switch: **template dependent / partially API ready**. `users/views.py:87`, `users/views.py:175`, `users/views.py:291`, `users/views.py:453`, `users/views.py:3302`. JSON wrappers must preserve server challenge state, device enrollment, rate limits and safe redirect semantics.
- Profiles/follows/people/privacy/devices/onboarding: **partially API ready**. `users/views.py:3655` and view functions cover subsets; presentation settings/forms still use HTML. Verify field permissions and action-specific serializers before allowing writes.
- Navigation bootstrap: **missing unified API**. Context processors supply unread counts, identity, release data and calling availability (`pwaninet/settings/base.py:113`). Proposed `GET /api/v1/bootstrap/` is new, not existing.
- Appearance/preferences: **template dependent**. `users/views.py:2297`; propose explicit `GET/PATCH /api/v1/me/preferences/` where server persistence is required, retain non-sensitive local UI overrides.
- Notifications/push: **partially API ready**. `notifications/urls.py:13`, root push endpoints and notification socket. Contract-test read state and badge invalidation.
- Search: **template dependent / partial suggestions JSON**. `search/urls.py:7`, `search/views.py`; propose `GET /api/v1/search/` using existing unified search service with identical authorization.
- Uploads: **partially API ready**. `/api/uploads/` and `/uploads/` are separate (`pwaninet/urls.py`); preserve session/chunk/progress/cancel/finalize semantics and server quotas. UI reimplementation must not invent upload completion before processing finishes.
- Calling: **partially API ready**. `calling/urls.py:1`, `static/js/calling/session.mjs:1`; a reusable state model exists. Keep the global call host across routes; native audio lifecycle and permission flows require tests.
- Custom administration: **template dependent**. `admin_dashboard/urls.py:7`; proposed staff-only `/api/v1/admin/...` should mirror current capability checks, not general user APIs. Retain Django admin as a separate operational application.
- Public/legal/download/error screens: **template dependent**, mainly static React content with release/download metadata supplied by backend. Do not route file delivery or health/schema endpoints to the SPA. `/api/health/` is HTML (`pwaninet/urls.py`), despite its prefix.
- OAuth provider/Workspace integration: **requires architectural investigation at the identity boundary only**. Existing login continuation must remain functional; Workspaces feature migration is excluded.

## Endpoint-level migration matrix

Every statically mounted non-include declaration follows. Format and auth signals are static observations; unclassified callbacks require review. Proposed aliases are recommendations, never claims of availability. Mixed HTML/JSON endpoints must be split or explicitly negotiated. Every new wrapper depends on serializer/schema, existing authorization/service reuse, negative permission tests and a compatibility rollout.

'''
counts=collections.Counter()
for p in x['mounts']:
 if p['include']:continue
 f=p.get('source');formats=p.get('formats',[]);auth=p.get('auth_signals',[]);route='/'+p['full_route'];outscope=p['file'].startswith('workspace/') or 'api_internal_views' in p['view']
 grade='requires architectural investigation'
 if 'retired_group_chat_api' in p['view']:grade='retired contract (410)'
 elif outscope:grade='outside scope'
 elif 'HTML' in formats or 'HTML template' in formats:grade='template dependent' if not any(z in formats for z in ('JSON','DRF response','file','stream')) else 'partially API ready'
 elif any(z in formats for z in ('JSON','DRF response','file','stream')):grade='API ready (contract present)'
 counts[grade]+=1
 proposed=('use /messaging/v1/conversations/ and /messaging/v1/messages/; do not port retired GroupMessage IDs' if grade.startswith('retired') else 'preserve current contract; verify parity' if grade.startswith('API ready') else 'no feature migration; preserve identity boundary' if outscope else 'draft JSON counterpart `/api/v1' + route + '` (proposed only; consolidate shared resources during WP2)')
 body+=f"- **{p['name'] or p['view']}** — `{route}`; route {cite(p['file'],p['line'])}; view `{p['view']}`"+(f" at {cite(f,p.get('view_line',1))}" if f else '')+f". Format: {', '.join(formats) or 'unresolved/dynamic'}; auth signals: {', '.join(auth) or 'unresolved; inspect callback/global settings'}; grade: **{grade}**. Proposed: {proposed}. Dependencies: contract/schema + authorization parity"+(' + fragment/context replacement' if 'HTML' in formats else '')+'.\n'
body+='\n## Router resources and actions\n\nFor all reconstructed patterns, methods and views see `TEMPLATE_AND_ROUTE_INVENTORY.md` and `evidence/router-patterns.json`. These are existing endpoint candidates; keep the current prefix and viewset business logic while adding typed contracts. API roots and format suffixes are not independent feature coverage.\n\nStatic route grading totals (heuristic, per declaration, not feature coverage): '+json.dumps(dict(counts))+'.\n'
write('API_READINESS_MATRIX.md',body)
# JS
body='''## Strategy

Preserve pure behavior and backend contracts; replace DOM lifecycle controllers. A module can contain reusable logic and replaceable rendering simultaneously. The per-file classification below is based on inspected signals, not an assertion of runtime liveness. Vendor dependencies are reusable subject to licensing, version pinning, CSP and bundle review; bundled duplicates are not independently implemented features.

Critical migration seams:

- `templates/base.html:5011`: HTMX navigation/history/swap interception and out-of-band rails. React Router must become the sole history owner for migrated routes.
- `static/js/pwanimate/pwanimate-chat.js:1`: 9,229-line controller binds chat, streaming, study context, document viewer, uploads, speech and dynamic icons. Extract typed protocol/state behavior before replacing rendering; never import the whole controller into a React effect.
- `static/js/pwanimate/activity-trail.js:26`: Markdown-rendered agent explanations; retain public activity projection and sanitization. Do not display raw internal orchestration events.
- `static/js/chat/core/websocket.js:1`: connection/reconnect and event reconciliation; adapt into a connection service with deduplication and route-independent lifetime.
- `static/js/chat/ui/renderer.js:1`: HTML injection and message/media DOM; replace with components, preserving stable message identity, ordering, replies, edits and receipts.
- `static/js/video-manager.js:1`: global video/reel playback state and visibility. Reels must retain single active playback, pause/resume, mute and download/range semantics.
- `static/js/global-audio-manager.js:1` and `static/js/calling/session.mjs:1`: coordinate playback and voice sessions above route layouts. Explicitly dispose tracks, listeners, timers and object URLs on logout.
- `static/js/upload/`: resumable sessions, queues, validation, progress, native transport and persistence. Adapt protocol/state machine; replace UI bindings. Browser reload and duplicate submission must not duplicate finalization.
- `documents/static/documents/js/document-viewer.js:1`: PDF.js worker, document loading and previews; adapt resource lifecycle and replace DOM wrapper. Keep private headers/authorized transport through fetch/blob or approved backend URLs.
- `static/js/storage/` versus `static/js/upload/` storage managers: similar names are not proof of identical storage contracts. Consolidate only after schema and ownership inventory.
- `static/js/pwanimate/spark-icons.js:1` and application icon utilities: map literal and dynamically generated names into a typed Lucide React registry. Old Bootstrap icon aliases require a verified mapping, not string replacement.
- `static/js/native-app.js:1`, `native-offline.js`, `native-pwa-install.js`, `update-manager.js`: separate browser PWA behavior from Android/Tauri adapters; do not bundle bridge globals as browser assumptions.

## Contract mismatches already visible in source

`static/js/shared/api/groups-api.js:14` requests `/api/groups/` and later root group CRUD/posts paths, but `groups/urls.py:34` mounts explicit actions beneath `/groups/api/groups/...` and does not expose that root CRUD collection. A JavaScript helper is therefore not proof an endpoint exists or is reusable unchanged. Validate every shared helper URL against the route inventory before adapting it. The six legacy group-chat/attachment endpoints return 410 (`groups/views.py:2577`); the active shared messaging model is the migration target.

## Silent break risks

HTMX afterSwap reinitialization, document-level delegation, inline onclick handlers, global singleton guards, history cache restore, OOB context rail replacement, CSRF acquired from rendered HTML, backend-seeded dataset JSON, stale closure account identity, duplicate fetch on mount, stream chunk splitting, double effects during development, missing PDF worker paths, failed icon refresh, automatic media playback restrictions, upload retries, keyboard focus in sheets, mobile back handling, local account-switch invalidation and theme initialization before first paint all require explicit migration tests. Abort of a Spark fetch does not mean cancel of its durable run.

## Complete JavaScript file matrix

Each signal lists up to 15 representative source lines. Files with no DOM signals are adaptable candidates; they still need side-effect and platform inspection. Tests/support/native build artifacts remain in the repository total and are labelled by path. No file is confirmed obsolete solely by a static no-reference result.

'''
for j in x['javascript']:
 body+=f"- **{j['classification']}** — {cite(j['file'])}; {j['bytes']} bytes / {j['lines']} lines. "+'; '.join(k+': '+','.join(map(str,v)) for k,v in j['signals'].items())+'. Migration: '+('keep as pinned package/vendor asset; verify loading and worker paths' if j['classification']=='reusable dependency' else 'extract state/protocol utilities; rewrite render/listener lifecycle as components and hooks' if 'UI controller' in j['classification'] else 'review side effects, type inputs/outputs, inject platform/network/storage adapters')+'.\n'
write('JAVASCRIPT_MIGRATION_MATRIX.md',body)
# Visual baseline
body='''## Preserve the current appearance

No redesign is proposed. The source baseline is the current working tree, not HEAD, because many existing templates and icon mappings are already modified. CSS should initially be transferred in current cascade order with stable selectors, then scoped incrementally where parity is proven. Moving CSS into modules too early changes specificity, global modal placement, ancestor theme selectors and utility precedence.

## Tokens, typography and dimensions

`templates/base.html:1483` defines navbar height 56px, safe-area inset variables, and 60px at min-width 768px. Light tokens at line 1496: primary #2563eb, hover #1d4ed8, light #dbeafe, text #0f172a, secondary/muted #64748b, background #f8fafc, card #ffffff, border #e2e8f0. Dark tokens at line 1516: primary #6366f1, hover #818cf8, light #312e81, text #e4e6eb, background #18191f, card #242526, border #3a3b3c. Navigation/search backgrounds are separate variables; preserve their translucency and focus states. Font scale and selectable family/style must survive first paint and route changes.

`static/css/fonts.css:1` locally declares Inter (400/500/600), Roboto, then additional families later in the file. Default actual UI stack is system-ui, -apple-system, Roboto, Inter, sans-serif, overridden by `--font-family`; declaring Inter does not make it the default. Bootstrap icon font has an explicit exception in `templates/base.html:1554`. Preserve font files, weight mapping, fallback order and font-display behavior; capture screenshots after fonts load.

Desktop grid declarations at `templates/base.html:323` and `static/css/custom.css:1340` use minmax(200px,240px), minmax(0,800px), minmax(240px,340px). This is bounded responsive sizing, not three universally fixed widths. Spark overrides in `static/css/pwanimate/pwanimate.css:8` define left rail 240px, collapsed rail 56px, initial context width 0px, minimum 280px and maximum 50%; at line 2372 the grid uses these current widths. Context resizing is persisted by the chat controller (`static/js/pwanimate/pwanimate-chat.js:152`).

Breakpoints are not uniform: shell uses 992px/1200px desktop transitions, mobile uses 767.98px and 768px variants; CSS additionally contains 360px, 400px, 480px, 575.98px/576px, 991px and 1199.98px rules. The exhaustive source declaration list below is authoritative for exact values. Preserve boundaries before consolidating them; test immediately on both sides of each layout-changing breakpoint.

## Components and coupling

Bootstrap CSS/utilities and bundle coexist with custom buttons, cards, rounded sheets, modals, status/progress overlays, loaders and skeletons (`templates/base.html:1336`, `static/css/custom.css:1`, `static/css/postcard.css:1`). Transfer computed dimensions, padding/gaps, radii, borders, shadow behavior and disabled/focus/loading states. React component wrappers must preserve ancestor classes and DOM shape while selectors still depend on `.app-shell-layout`, `#page-content-target`, `#context-rail-target`, Bootstrap `.modal/.show`, HTMX classes and feature root classes. Replace inline template conditionals with props, not new design decisions.

Animations include grid transitions, skeleton/pulse/loading states, media and sheet gestures. Reduced-motion conditions exist in both base and Spark CSS; do not drop them. Existing light/dark overrides are distributed across base, shared and feature styles; transferring only the root palette is insufficient.

Lucide is both static markup and dynamic injected HTML. `static/js/pwanimate/spark-icons.js:1` maps aliases and rehydrates after HTMX; chat creates icons in preview, activity, questions and uploads. Inventory literal `data-lucide` values plus mapping registries and generated values. React should render icon components at creation time with the same stroke width, size and accessible labels; decorative icons stay aria-hidden. Existing `tests/lucide/application-mappings.json` is a useful contract but is pre-existing and not a new WP0 test result.

## Screenshot limitation and acceptance procedure

**No new desktop or mobile screenshots were captured.** No safe isolated application database/fixture environment was established. Starting the default settings and requesting pages can write sessions, activity, counters or release state; that would violate this audit's data constraints. Existing screenshots under `docs/verification/spark/` were found, but are not certified as current visual baseline or regenerated here. No browser performance or screenshot pass is claimed.

Engineering acceptance needs fixture-backed captures at 390×844 mobile, 768×1024 tablet, 1280×900 and 1440×900 desktop, plus 320px stress width; each in light/dark, matched zoom/device scale/fonts/data. Cover login/2FA/recovery, feed/reel, groups/settings, academic timetable, messaging/media/call overlay, documents/PDF, Spark streaming/activity/questions/context rail/memory/consent, user settings, errors and offline launch. Capture loading/empty/error/permission-denied states. Proposed parity criterion: no intentional redesign, no unexplained layout shift, and at most 0.5% changed pixels per approved stable screenshot after masking time/media/dynamic content; review text rendering differences manually. This is a proposed gate, not a measured outcome.

## Exact style declaration catalogue

Each entry preserves the source line and literal declaration. Includes spacing, width, font, media, animation and token declarations selected by the inventory scanner. It is a source catalogue, not a computed-style dump: inherited/cascade values require browser capture. CSS files and inline template styles are both included.

'''
body+=seq(f"{cite(z['file'],z['line'])} — `{z['text'].replace('`','')}`" for z in x['design'])
write('DESIGN_SYSTEM_AND_VISUAL_BASELINE.md',body)
# Auth security
write('AUTH_AND_SECURITY_AUDIT.md','''## Existing behavior

`users/views.py:87` registers through PwaniSignupForm and preserves validated same-host continuation and invitations. `users/views.py:175` subclasses Django LoginView; successful identity handling includes device and 2FA flows. `users/views.py:291` is a separate pending-session 2FA challenge. React must never treat password success as completed login when a challenge is pending.

`users/views.py:453` implements username-based recovery with explicit no-account/no-2FA responses, cache-based rate limiting (10 lookups per 300 seconds), pending-session state and a 2FA/recovery-code path. `users/views.py:607` requires a time-limited reset grant, validates the password and consumes session grant state. Django auth URLs are also included at `pwaninet/urls.py` under `/accounts/`; migration must preserve both entry families until product acceptance resolves intended navigation. Email verification (`users/views.py:856`) is explicitly non-blocking; do not accidentally turn it into a new login requirement.

Google completion/linking and redirect mode exist (`users/views.py:1117`, `users/views.py:1205`, `users/views.py:1345`). The cross-site Google redirect is CSRF exempt for a documented reason and checks the Google double-submit cookie using constant-time comparison before verifying the identity token. It also uses service rate limiting. This exception is materially different from ordinary session-authenticated write exemptions. The OAuth provider is mounted at `/o/` with root metadata. Its Workspace-specific authorization view is outside feature scope; preserve identity continuation without redesigning that product.

DRF defaults at `pwaninet/settings/base.py:264` are SessionAuthentication then TokenAuthentication, authenticated permissions, pagination and anon/user throttles. JWT authentication and token URL registrations are commented out; an installed simplejwt dependency is not evidence of active JWT support. Production settings at `pwaninet/settings/production.py:41` enable HTTPS redirect/HSTS and secure HttpOnly session cookies, with SameSite=Lax. Base settings use insecure cookie flags for development. Production values depend on the actual settings module and proxy trust; deployment behavior was not observed.

CORS is credentialed and includes localhost, Capacitor and private-IP origin regexes (`pwaninet/settings/base.py:549`). Production merges additional CSRF origins with the base set (`pwaninet/settings/production.py:64`) rather than replacing it; development/tunnel allowances can therefore survive production configuration. Review deployed allowlists and proxy-header trust rather than assuming DEBUG=False narrows them.

## Findings and priority

1. **High: CSRF exemptions on normal authenticated mutation routes.** `documents/views.py:1123` bookmark and `documents/views.py:1161` rate use csrf_exempt plus login_required and POST. `messaging/views.py:1140` exempts conversation creation. A cookie-authenticated client should require CSRF validation for these writes. SameSite=Lax is defense in depth, not justification to bypass CSRF. Add regression tests and remove exemptions as a separately accepted backend change before broadening origins. No exploit attempt or code change was made.
2. **High: document action authorization parity gap.** Bookmark/rate bodies fetch `Document.objects.get(share_id=...)` directly (`documents/views.py:1132`, `documents/views.py:1170`) rather than applying DocumentAccessPolicy before recording engagement. A known private UUID can therefore reach a different policy path than DRF document access; verify intended behavior and protect the action consistently. This finding concerns engagement/metadata, not a demonstrated private-file download bypass.
3. **High-priority investigation: WebSocket credentials and origin handling.** `pwaninet/asgi.py:45` accepts a reusable DRF token in the query string. Tokens may leak through proxy/access logs, telemetry or copied URLs. The visible ProtocolTypeRouter wraps TokenAuthMiddleware and AuthMiddlewareStack but has no AllowedHostsOriginValidator/OriginValidator. Require explicit allowed origins and scoped, short-lived socket tickets or approved header/native transport. Consumer membership checks exist (`messaging/consumers.py:43`, `messaging/consumers.py:551`); do not confuse transport hardening with absent membership checks.
4. **Medium: mixed offline isolation generations.** New OfflinePages code uses account/generation gates (`static/js/offline-pages-worker.js:1`), while `static/js/storage/indexeddb.js:8` names a shared vastoStorage database with no owner key in its store declarations. Spark offline library also admits legacy unstamped records or a missing current owner (`static/js/pwanimate/offline-library.js:98`); blob access only rejects when both owners exist and differ (`:130`, `:148`), and cached object URLs are returned before that check (`:122`). Lifecycle cleanup exists at line 445, but does not establish fail-closed ownership under every missed/failed logout path. Demonstrate complete account switch/logout cleanup and reject unknown ownership before persisting private React query data.
5. **Medium: credentialed broad origin configuration.** Narrow production CORS/CSRF lists and test exact deployed frontend/native origins. CORS, CSRF and SameSite solve different problems. Do not use wildcard credentialed access or disable CSRF to make split deployment work.
6. **Medium: recovery identity disclosure and non-atomic counters.** `users/views.py:493` returns distinguishable account/2FA states; cache get/set throttles can race under concurrency. Product/security review should decide generic responses and atomic/distributed limits while preserving recovery support. DRF throttles do not automatically cover plain Django views or sockets.
7. **Medium: sensitive content logging.** `posts/views.py:117` logs request.data, files and response data in create(). A React client will not fix backend log exposure. Review retention/redaction before wider API usage. Credential-like filenames are present in the repository root; their contents and git-tracking status were not inspected, so no claim of exposed active secrets is made.
8. **Medium: HTML injection remains a cross-cutting XSS boundary.** Many JS controllers use innerHTML. Spark's Markdown renderer fails closed without DOMPurify and performs a final sanitization pass (`static/js/pwanimate/pwanimate-chat.js:1967`, `:2024`, `:2058`); retain that behavior. Unit checks mock the sanitizer boundary and do not prove browser XSS resistance.

## Authorization and private media

`documents/access_policy.py:5` centralizes public/owner/restricted academic eligibility, current account scope and generated-private resources; `documents/api.py:146` applies it to querysets even when some actions use AllowAny. AllowAny alone is not evidence of public private documents. `documents/views.py:363` serves private resource assets with authentication and no-store. File delivery near `documents/views.py:1249` checks private storage and emits no-store. Audit storage/CDN bypasses and every signed URL before certifying privacy; no media origin requests were made.

Post viewsets filter through visible_posts_for and use separate edit/delete permissions (`posts/views.py:100`). Messaging querysets filter membership and consumers recheck membership for events and writes (`messaging/views.py:102`, `messaging/consumers.py:181`). Group membership, moderation, role transfer and announcements have action-specific checks (`groups/views.py:124`). Frontend route guards are UX only. Every new endpoint needs cross-account negative tests at list/detail/mutation/file/stream boundaries, including revoked membership and disabled accounts.

SSE is authenticated HTTP, not a public EventSource feed. Spark agent-run endpoints explicitly scope run lookup by user (`pwanimate/api/agent_runs.py:48`, `:89`); chat POST and resumed streams need the same auth/CSRF semantics. Preserve consent and academic write guards.

## Recommended web architecture

Keep session authentication for web. The frontend repository and deployment pipeline can be independent while a reverse proxy serves the browser app and Django API under the same public origin. That preserves secure HttpOnly cookies and avoids cross-site cookie fragility. Add a documented CSRF/bootstrap endpoint and JSON login/challenge/logout/error contracts by wrapping existing services, not rewriting authentication. Re-bootstrap after login, 2FA, account switch and credential changes. Do not store session secrets in localStorage. Maintain server-side revocation/device tracking.

If distinct origins are mandatory, allow only exact origins, send credentials explicitly, deliver CSRF through an approved bootstrap response, and test SameSite/domain behavior in real browsers. Distinct origins can still be same-site; a truly cross-site deployment has additional cookie restrictions and needs a deliberate decision. SessionAuthentication's CSRF enforcement for authenticated requests is not sufficient protection for a new anonymous login endpoint; explicitly protect login.

## Native Android and desktop

Use bundled frontend assets and a platform auth adapter. First evaluate the existing token flow with server-side revocation, expiration/rotation and device association; default DRF tokens are simple and long-lived, so current support is not sufficient evidence of production native session lifecycle. If the existing OAuth provider can securely support a first-party public native client, evaluate system-browser Authorization Code + PKCE and exact app links/loopback redirect rules. This is an investigation, not permission to reuse Workspace-specific grants or to implement a new JWT stack.

Store native credentials in OS-backed secure storage; keep short-lived access state in memory; never put a client secret in the bundle. Ensure token clients can access required downloads/streams without falling back to session-only login_required views. Avoid long-lived URL tokens; use constrained, expiring download/socket tickets when a transport cannot set headers. Logout must revoke server/device grants, disconnect realtime/calls, invalidate query data and purge or cryptographically lock account-local sensitive data.

## External guidance checked

[DRF authentication](https://www.django-rest-framework.org/api-guide/authentication/) documents HTTPS requirements for TokenAuthentication and session CSRF behavior. [DRF AJAX/CSRF/CORS](https://www.django-rest-framework.org/topics/ajax-csrf-cors/) distinguishes origin and authentication policy. [Django CSRF guidance](https://docs.djangoproject.com/en/dev/howto/csrf/) explains CSRF bootstrap/header requirements. [Tauri capabilities](https://v2.tauri.app/security/capabilities/) supports a least-privilege desktop bridge. These support recommendations; repository findings above are based on source, not external documentation. No penetration test or deployed configuration certification was performed.
''')
# Spark
write('SPARK_COMPATIBILITY_AUDIT.md','''## Compatibility decision

Spark can move to React through its existing HTTP/SSE contracts while its orchestrator, persistent memory and SALS remain authoritative backend systems. This is a frontend transport/presentation migration, not an engine migration. Do not migrate internal service objects into browser state or infer study consent from local preferences. Billing/quota checks and provider orchestration remain server-only.

## Contract map

- Conversation history: `/api/pwanimate/conversations/` and `/<conversation_id>/`, `pwanimate/api/views.py:1816` and `:1837`. The HTML boot path (`pwanimate/views.py:165`) additionally excludes internal task messages, attaches exports/errors, applies public_events and seeds study context/history. Compare serialized history with this boot projection before claiming parity. Cursor/page contracts, title edits, deletion and empty history must work independently of templates.
- Chat: `POST /api/pwanimate/chat/`, `pwanimate/api/views.py:194`. The controller requests `Accept: text/event-stream, application/json` (`static/js/pwanimate/pwanimate-chat.js:6785`). Auth failures and quota/error JSON may arrive instead of a stream; parse Content-Type before choosing a decoder.
- Stream framing: the controller at line 7144 dispatches `academic_consent`, `interaction_accepted`, `activity`, `status`, `chunk` and `response`. Preserve UTF-8 decoding across network chunk boundaries, multiline data and incomplete frames; HTTP chunks are not SSE events. Final response is authoritative reconciliation, not just appended text. Public activity summaries must remain separate from raw chain-of-thought/internal tool traces.
- Agent activity dialog: `static/js/pwanimate/activity-trail.js:26`, hydrated on swaps at line 586; maps run stages/checklists/explanations and active interaction state. React should render a typed activity model with stable event/sequence keys and preserve collapsed/manual expansion state without leaking another account's history.
- Durable run recovery: `/api/pwanimate/agent-runs/<run_id>/`, `/stream/`, `/events/`, `/cancel/`, `/retry/`; `pwanimate/api/agent_runs.py:40`, `:86`, `:399`. Streams tail the durable event journal and accept `?after=<seq>` (`pwanimate/api/agent_runs.py:57`, `:91`), with `limit` for journal polling and `next_seq` in replay responses. Inspect exact query and replay semantics in those methods and preserve ordered deduplication. Disconnect/abort only drops the client stream; cancellation requires the cancel endpoint. The stream emits keep-alives and a terminal response/timeout; reconnect through run status and journal rather than submitting another chat.
- Interactive question blocks: chat continuation carries `interaction_id`, `resume_run_id`, and answer payload (`static/js/pwanimate/pwanimate-chat.js:7449`). Server run resolution scopes both run and interaction by user (`pwanimate/api/agent_runs.py:167`). Keep accepted-interaction acknowledgement, disable double submission, recover acknowledgement lost on disconnect, and avoid re-opening already resolved questions.
- Follow-up suggestions: `/api/pwanimate/follow-ups/<follow_up_id>/execute/`, `pwanimate/api/followups.py`; current controller at line 7943. Preserve suggested action identifiers, deduplication and server validation; do not synthesize arbitrary server action bodies from displayed text.
- Persistent memory: `/api/pwanimate/memory/` and `/<memory_id>/`, `pwanimate/api/study_assistant.py:16`, `:70`. GET is private no-store; PATCH supports fact action/version/text and preference changes; DELETE forgets memory without deleting chat history or academic records. Memory approval, automatic extraction and enablement are separate controls. Treat version conflicts as reload/review, not silent overwrite. Current working tree contains additional memory lifecycle work; audit does not certify its database migration status.
- SALS learning records: `/api/pwanimate/academic/`, `/academic/detect/`, `/academic/records/<record_id>/`, concept/evidence/mastery/assessment resources (`pwanimate/api/urls.py`). Preserve record status, historical read-only states and backend academic write guard (`pwanimate/api/academic_guard.py:5`). The frontend may visualize mastery; it must not compute authoritative academic progress or bypass server record writability.
- Study consent and context: `/api/pwanimate/study-context/<conversation_id>/`, `pwanimate/api/study_context.py:8`, plus study-session/teaching/checkpoint/summary APIs. POST includes generation to detect stale context and returns a conflict payload. Preserve explicit tracking request, consent actions, pause/resume and selected session. A chat-mode toggle does not equal consent to write academic records.
- Uploads and vision policy: `/attachments/upload/`, `/<attachment_id>/status/`, `/vision-policy/`, `/view/`, `/download/` under the API prefix (`pwanimate/api/views.py:1377`, `:1721`, `:1738`). Preserve processing status, allowed types, per-account ownership, cancellation and policy prompts. A selected local file is not yet usable document context.
- Document context rail: `/context/documents/`, `/offline/library/`, `/offline/documents/<share_id>/...`, `pwanimate/api/views.py:1425`, `:1576`, `:1603`. Preserve authorized search, selected context chips, PDF navigation/page selection, preview/open/download/save actions, desktop resizable rail and mobile sheet. Collection membership is not permission to fetch a resource; reuse DocumentAccessPolicy.
- Markdown/LaTeX: `static/js/pwanimate/pwanimate-chat.js:1852`, `:1967`, `:2024`, `:2058` uses Marked, DOMPurify and KaTeX, preserves code/math delimiters and sanitizes after math insertion. Keep fail-closed text if sanitizer unavailable and KaTeX trust=false. Pin local renderer/worker/font assets for native/offline operation.
- Voice and generated resources: `/voice/transcribe/`, `/voice/synthesize/`, `/messages/<message_id>/resources/`; retain audio permissions, playback coordination and private resource links. These are online service operations even if cached output remains readable offline.

## React boundaries

Create separate conversation/history queries, durable run transport/state, interaction form components, public activity components, sanitized Markdown renderer, study context/consent components and document rail/viewer adapter. Keep user/account/run/conversation IDs in query keys; use an explicit run state machine rather than a collection of unrelated booleans. Do not persist sensitive memory responses in a generic query-cache persister. Use incremental rendering throttled to a frame/bounded cadence; avoid re-rendering the entire history for every token.

The global application shell can persist while Spark route components mount/unmount. Run state may outlive a route, but UI subscriptions, resize handlers, media tracks and stream readers need explicit disposal. Reopening a conversation must reconcile server state before enabling continuation.

## Required acceptance cases

Run the existing `tests/spark/` browser and protocol scenarios in an isolated fixture environment against both frontends: chunk splitting, malformed JSON/error responses, interruption/replay, duplicate interaction submission, accepted-but-response-lost recovery, cancel/retry, stale context generation, historical records, consent denied/approved, memory enable/disable/forget/edit conflict, cross-account access, removed documents, attachment processing/failure, PDF worker offline, Markdown XSS/LaTeX/code and mobile context rail. Existing test files are evidence of intended contracts, not proof they pass now.

WP0 ran `node tests/spark/markdown-math-unit.cjs`: exit 0, both success messages. It uses real Marked/KaTeX and mocked sanitizer boundaries; it is not a browser sanitization or full Spark test. No Spark code, SALS service, database record or migration was changed.
''')
# Offline
write('OFFLINE_AND_PLATFORM_ARCHITECTURE.md','''## Existing implementation

Offline work is already substantial. `static/service-worker.js:1` versions caches by release/build/revision and serves core assets. Its fetch handler at line 286 routes navigation through OfflinePages, clears on account-changing paths, bypasses ordinary HTMX fragments and handles virtual media range requests. `static/js/offline-pages-worker.js:1` implements account-scoped rendered pages, denied routes/actions, authorization response headers, generation checks, invalidation and deletion of owner media/chat databases. `static/js/offline-capture.js:4` seeds capture with the body's user ID. `pwaninet/offline.py:1`, `pwaninet/native_offline.py:1` and `pwaninet/middleware/cache_headers.py:1` are part of the backend approval boundary, not replaceable generic browser caches.

At the same time, `static/js/storage/indexeddb.js:8` has a global vastoStorage database and URL/ID keyed stores; upload and messaging have additional managers. Spark offline-library additionally allows unowned legacy records or missing current owner (`static/js/pwanimate/offline-library.js:98`, `:130`, `:148`), while newer messaging caches are owner-namespaced (`static/js/messaging/offline-cache.js:25`). Spark has logout/switch cleanup hooks at line 445, but absence of an owner must fail closed even when hooks are missed. This is a mixed-generation storage architecture. Do not assume a new Dexie wrapper automatically fixes existing account isolation or safely migrates old data. Enumerate old databases/caches, prove owner metadata, migrate only demonstrably owned records, and discard or quarantine ambiguous records rather than attaching them to the current user.

`capacitor.config.json:4` already bundles `www`, allows specified remote navigation and disables Android service-worker request resolution. `www/launch.js:1`, `static/js/native-offline.js:1` and the Android bridge are relevant existing adapters. A new React build must start from its local bundle without remote Django HTML, retain deep links and auth callback behavior, and not silently depend on the current remote navigation shell. No Tauri implementation was established in the inspected source; desktop readiness requires a prototype and target-platform verification under `AGENTS.md`.

## Capability decisions

- Launch: local HTML/JS/CSS/fonts/icons and a minimal last-account selector can render offline. Initial sign-in and revocation validation need connectivity. Do not auto-unlock another account from a stale last-user flag.
- Navigation: React Router can move between bundled routes offline. Pages without approved account data show an explicit unavailable/download-required state; no network fallback to arbitrary cached authenticated HTML.
- Documents: explicit authorized download stores metadata and file bytes with account ownership, version/hash, MIME and access expiry policy. Reading/downloading to the viewer works offline after download; new entitlement checks, search outside cached metadata, sharing and uploads remain online.
- Message history: previously synchronized authorized conversations can render offline, including cached attachments. Live delivery, typing, receipts and calls require connectivity. Queued outgoing messages remain visibly pending and do not claim a server ID/read state.
- Posts/reels: cached metadata and user-approved media can be browsed offline. Recommendations, fresh feed, reactions/shares and moderation need connectivity; media seeking needs range-capable file/blob adapters. Avoid blanket caching of every feed video.
- Spark history: locally approved conversation snapshots can render with bundled Markdown/LaTeX assets. Cloud inference, run continuation, authoritative memory changes, SALS writes and live agent status remain online. Offline display must not imply a run stopped or a consent action succeeded.
- Preferences: local non-sensitive display preferences work offline, synchronized later if server-backed. Security/privacy/consent/account changes should not be silently queued as ordinary appearance settings.
- Composition: durable account-scoped draft text and attachment references can be saved locally. Sending requires online authentication and current conversation permission. Explain unsent, retrying, failed and accepted states distinctly.

## Proposed storage boundary

Use a StoragePort with accountId and schemaVersion required by every call. Web adapter: Dexie/IndexedDB for structured records, Cache Storage only for public immutable assets and explicitly approved file objects where suitable. Native adapters: SQLite or audited equivalent for structured data and managed file storage for downloads, with credential/encryption keys in platform key storage. Domain records and outbox semantics remain shared; web storage APIs are not a substitute for native filesystem/keychain guarantees.

Partition queries, databases/file directories and encryption keys by stable backend account ID plus environment/tenant where applicable. Each record needs server ID, version/update timestamp, deletion marker, owner, sync state and last authorized/validated time. Never use only a URL, current username or global localStorage key as an authorization namespace. Do not persist memory/health/academic-private records by default merely because TanStack Query supports persistence.

## Service worker policy

Precache hashed public app assets at install. Make asset cache-first immutable; stage a new build and activate with a controlled reload that preserves drafts. Keep API auth/login/private memory/stream responses network-only by default. Offline reads come from approved structured stores, not generic fetch caching. Respect no-store, signed URL expiry and server eligibility; never cache CSRF tokens or credentials as page content. Preserve Range/206 behavior for saved media. Keep SPA fallback restricted to owned frontend routes, excluding `/api`, `/accounts`, `/o`, file endpoints, admin, webhooks and backend health/schema.

Separate immutable app-version cache invalidation from account data. On login/switch, cancel old queries and streams first, advance an identity generation, close old database handles, purge/lock old account stores, then bootstrap the new account. Late responses with old generations cannot write. On logout/revocation, invalidate in all tabs/windows via broadcast and remove sensitive rendered state, temporary files and object URLs. Prove actual deletion or encryption lock despite blocked IndexedDB handles. Offline access revocation cannot be instant while disconnected; define maximum offline authorization age and communicate that limitation.

## Sync and conflict policy

An outbox item has a client UUID/idempotency key, owner, operation type, payload, dependency IDs, base version, attachment state, created time and retry status. Serialize dependent operations, retry transient failures with backoff/jitter, and stop on authorization errors. Backend idempotency is a prerequisite: a durable client queue alone does not prevent duplicate messages or uploads.

Messages append once with server reconciliation; edits use base versions and show conflicts. Reactions/bookmarks should express desired state rather than blind toggles on retry. Preferences can use per-field last-write rules for non-sensitive values. Academic records, consent and memory conflict handling remain backend-authoritative and online-first. Persist tombstones and sync cursors, recheck membership before replay, and never replay user A's queue as user B. Quota/permission failure leaves an explicit failed item, not an endless retry.

## Platform gates

Capacitor: verify Android back, app links, camera/file permissions, MIME/URI conversion, uploads after backgrounding, push token registration/revocation, native audio, OS storage eviction, offline cold start and signed update installation. Existing package declarations mix Capacitor CLI 7 and runtime/plugin 8 ranges (`package.json:1`); audit compatibility in WP1/WP13 without upgrading dependencies in WP0.

Tauri: follow repository instructions to prototype Tauri 2 and/or Electron before final framework selection; measure font rendering, memory, cold startup, accessibility and Linux compatibility. Tauri remains the proposed candidate, conditional on evidence. Restrict capabilities/IPC/file and URL scopes, disallow untrusted remote content from native APIs, use system-browser auth, signed updates and schema migrations. Build/sign/test Windows and macOS on appropriate hosts; Linux-only evidence cannot certify them. See [Tauri capabilities](https://v2.tauri.app/security/capabilities/) and [Tauri security](https://v2.tauri.app/security/).

## Acceptance

Test offline cold launch, every saved content family, expired eligibility, missing files, disk quota, interrupted writes, duplicate reconnect, logout/account switch while requests are in flight, multi-tab invalidation, revoked conversation membership, cache schema upgrade/rollback and app update. Security controls must be proven before enabling sensitive persistence, not deferred to final performance testing.
''')
# Perf
body='''## What was measured

Only static source/asset measurements and narrow side-effect-free checks were run. `evidence/measure_static.py` reads source bytes and produces reproducible Python gzip lengths and hashes in `static-measurements.json`. Gzip size is a local compression result, not observed transfer size. No server latency, database query count, browser startup, memory, LCP, INP or live network waterfall was measured. Even apparently read-only GETs can have side effects: `pwanimate/api/agent_runs.py:43` lazily recovers stale runs; default-runtime requests were therefore not used as harmless probes.

'''
for m in metrics['assets']:body+=f"- `{m['file']}`: **{m['bytes']:,} raw bytes**, **{m['gzip_bytes']:,} gzip bytes**, {m['lines']:,} lines.\n"
body+=f"\nAll {len(x['javascript'])} scanned JavaScript files total {metrics['javascript_bytes']:,} bytes; all scanned CSS totals {metrics['css_bytes']:,} bytes. This includes vendor, native/support copies and files not necessarily loaded together. It is not an initial route bundle estimate.\n"
body+='''
## Verified checks

- `python3 docs/react-migration/wp0/evidence/build_inventory.py`: parsed all scanned Python sources with zero syntax errors and emitted exact source inventories. Inventory scan elapsed is recorded in JSON; it is filesystem analysis time, not app performance.
- `.venv/bin/python docs/react-migration/wp0/evidence/expand_routers.py`: reconstructed 196 DRF patterns using inert viewsets and installed DRF, without application imports.
- `python3 docs/react-migration/wp0/evidence/measure_static.py`: raw/gzip source measurements above.
- `node --test tests/calling/session.test.mjs`: exit 0; Node reported one passing file-level test and no failures. This covers session logic in the existing test file with injected fakes, not real calling/media connectivity.
- `node tests/spark/markdown-math-unit.cjs`: exit 0, two success messages covering Marked/KaTeX rendering and authored examples. DOMPurify is mocked in this unit boundary; no browser/XSS/layout certification.
- `.venv/bin/python -c 'from importlib.metadata import version; ...'`: read installed dependency metadata only, versions reported in the architecture audit.

No database test runner, Django server, migration, production endpoint or dependency installation was run. Existing browser/database test files and prior screenshots were inspected as contract evidence but not represented as passing WP0 runs.

## Source-supported bottleneck hypotheses

`templates/base.html:1336` loads many shared styles and `:1355` loads early synchronous scripts, including HTMX. The 357,387-byte base template is source size, not rendered response size; conditional branches and compression change actual output. Extensive inline styles/scripts reduce route-level caching/splitting opportunities. Measure the rendered document before asserting template CPU dominates.

`templates/base.html:5011` forces full loads across Spark/messaging boundaries, reinitializing shared navigation/media/native integrations. Large chat, renderer and video modules perform DOM work and can contend on the main thread. Global inclusion of feature CSS (`templates/base.html:1347`) widens initial stylesheet work even on non-Spark routes. Duplicate module copies and rehydration listeners are risks; no duplicate network request count was measured.

Template rendering calls context processors (`pwaninet/settings/base.py:113`), including group activity and cached message counts. `messaging/context_processors.py:7` already caches unread counts for 30 seconds. Do not claim every page runs that count query; measure warm/cold cache separately. Spark boot loads conversation messages and export projections (`pwanimate/views.py:175`); pagination/windowing and chat initialization deserve profiling with realistic history sizes. File preview uses large PDF worker assets; lazy loading helps only if worker/renderer dependencies do not enter unrelated route bundles. LiveKit is large but should be call-triggered, not necessarily a startup cost.

Media decode/network/range loading and feed pagination must be measured separately from Django HTML. React does not automatically eliminate database-dependent page data, authorization queries, image/video bytes or server AI latency.

## Reproducible future runtime baseline

Provision synthetic accounts/content and a throwaway database/object store with outbound email, push, billing, AI and background workers safely stubbed. Pin revision/settings/browser/OS/fonts; use identical content and viewports for both frontends. Benchmark anonymous login/public pages and authenticated feed/documents/messages/academic/Spark with cold and warm assets/cache. Record at least 20 repeat navigations per route and report median/p95, not a single best run. Keep cache/account isolation tests separate from speed runs.

Use the existing PerformanceTimingMiddleware (`pwaninet/middleware/performance_timing.py:1`, gated in `pwaninet/settings/base.py:103`) only in that controlled environment. Capture Server-Timing, query counts/time, total requests/transferred bytes, LCP/CLS/INP, long tasks, render count, history navigation time and memory after repeated route changes. For Spark distinguish server first event/token time from client event-to-paint and reconnect replay latency. For offline measure bundle cold launch and first readable cached content with network disabled.

## Proposed measurable acceptance gates

These are proposed budgets requiring engineering approval and baseline calibration, not achieved metrics:

- Matched representative mobile fixture: p75 LCP ≤2.5s, INP ≤200ms, CLS ≤0.1; no regression versus current frontend on comparable routes.
- Warm client navigation: p95 visible route content ≤500ms when data is already cached; no full document request for React-owned internal navigation.
- Initial app-owned JavaScript target ≤250 KiB gzip excluding deferred PDF/KaTeX/LiveKit route capabilities; record actual vendor contribution and fail unexplained regressions over 10%.
- Spark stream event-to-paint p95 ≤100ms under a recorded synthetic stream, zero duplicated final messages/interactions on replay, and no unintended new run on reconnect.
- Cached offline launch target ≤2s on representative Android and Linux hardware with complete required local assets and no network dependency.
- Repeated route cycles: no accumulating sockets/listeners/media tracks, no sustained upward heap trend after garbage collection; report raw traces and hardware rather than invent a universal memory ceiling.
- API query/latency budgets: no regression versus fixture baseline; establish per-route bounded pagination and query counts before setting production SLOs.

Screenshot parity and authorization are release gates even when speed budgets pass.
'''
write('PERFORMANCE_BASELINE.md',body)
write('REACT_TARGET_ARCHITECTURE.md','''## Decision and stack evaluation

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
''')
# Roadmap
packages=[
('WP0','Architecture audit','Current work; engineering acceptance','M','Static completeness is strong; runtime visual/performance/auth parity remains unverified.','Twelve reports, exact defined inventories, evidence and limitations accepted; no implementation authorization implied.'),
('WP1','Separate React repository foundation','WP0 acceptance; choose route ownership/auth direction','M','Do not accidentally upgrade backend dependencies or initialize in this repository.','Pinned compatible tooling, TypeScript strictness, lint/build/unit/browser smoke pipeline, synthetic fixtures, platform/API interfaces; no production takeover.'),
('WP2','Backend API infrastructure','WP0; parallel with WP1 under separate approval','XL','Incomplete JSON shell/auth/settings, inconsistent exceptions, schema and native lifecycle.','Additive contracts reuse policies/services; schema and cross-account/CSRF/ownership tests; documented JSON/file/SSE errors and native auth; no regression in Django frontend.'),
('WP3','Shared design system','WP1; fresh legacy screenshot fixture environment','L','Inline CSS/cascade, Bootstrap behaviors, dynamic icons and fonts.','Baseline tokens/fonts/CSS parity; buttons/forms/modals/sheets/loaders/light/dark/motion tested at matched viewports.'),
('WP4','Authentication pages','WP2 auth/challenge contracts; WP3','XL','2FA/recovery/device/account-switch/OAuth continuation and anonymous-login CSRF.','Login, signup, pending 2FA, recovery, verification, linked Google account, logout/revocation and account switch match backend semantics; negative security tests.'),
('WP5','Standalone and error pages','WP1/WP3; release/download metadata contract where needed','S-M','SPA fallback can steal health/files/OAuth/admin routes.','Legal/download/offline/404/error deep links work; correct status and backend exclusions; assets local for offline/native launch.'),
('WP6','Persistent application shell','WP2 bootstrap; WP3; WP4 auth boundary','XL','Multiple history owners, OOB rails, route reload guards, global media/calls.','Nested layouts, responsive rails/bottom nav, scroll/focus/back behavior; one router/connection owner; no duplicate requests/listeners; account-generation invalidation.'),
('WP7','Social features and groups','WP2 social/group parity; WP6','XL','Visibility, sharing, role transfer, media/reels and uploads span services.','Feed/post/comment/reaction/repost/share/profile/group/announcement/member flows and denied cases match; media playback/download behavior preserved.'),
('WP8','Academic, documents and library','WP2 policy/dashboard/file contracts; WP6; upload adapter','XL','Enrollment-derived eligibility, private generated files, timetable processing and PDF workers.','Document/library/search/upload/version/preview/download and timetable/enrollment flow parity; cross-account and changed-entitlement tests; private assets never public-cached.'),
('WP9','Messaging, notifications and calls','WP2 membership/socket/native transport; WP6; storage/outbox primitives','XL','Retired group chat paths, durable messaging, reconnect/media/audio/background lifecycle.','Use active conversations, receipts/reactions/edit/delete/theme/attachments; notification badge and call persistence; replay/dedup/membership revocation; media permission tests.'),
('WP10','Spark frontend only','WP2 Spark bootstrap/settings parity; WP6; WP8 viewer/files; realtime/parser tests','XL','9k-line controller, durable run recovery, consent/memory/SALS and sensitive output.','All Spark compatibility cases pass against unchanged orchestration/memory/SALS services; context-generation conflicts, interactions, replay, no-store and rendering preserved.'),
('WP11','Settings and remaining custom admin pages','WP2 settings/staff contracts; WP6; auth/device rules','L-XL','Privacy/account deletion/2FA are security flows, not cosmetic settings.','Each inventoried settings/admin route has parity or explicit retained-Django ownership; field/capability checks, device invalidation and account deletion verified.'),
('WP12','Offline and performance verification','Starts in WP1/WP2; completes after each feature and WP7-WP11','XL','Sensitive isolation and idempotency cannot be retrofitted safely at the end.','Offline cold start/read/drafts, interrupted sync, conflicts, revocation/account switch, quota/schema/rollback plus approved visual/performance budgets and traces.'),
('WP13','Capacitor Android client','Platform adapters prototyped WP1; WP4 native auth; WP12','XL','Existing native bundle/bridge, plugin version alignment, background/media and signing.','Bundled offline startup; deep links/secure tokens/push/files/camera/audio/back; Android-device performance, isolation and signed update verified.'),
('WP14','Desktop platform validation and Tauri candidate','WP1 comparative prototype; WP4 native auth; WP12','XL','AGENTS requires evidence before framework selection; OS key storage, IPC and signing.','Approve framework from measured prototype; least-privilege bridge, offline files/sync/updates; Linux/Windows/macOS native CI/manual acceptance and signing.'),
('WP15','Production migration and cutover','Accepted WP2-WP12 and platform-specific gates for each released client','XL','Old clients, service worker releases, redirects and rollback-compatible contracts.','Cohort canary and telemetry thresholds, route manifest, tested instant web rollback, native recovery plan, documented retained routes and approved final cutover.')]
body='''## Refined sequencing

The proposed package names are useful, but the order is not a strict chain. WP1 and WP2 can run in parallel after acceptance; WP3 needs fresh screenshots before declaring parity. Auth security, offline ownership, API idempotency and platform abstractions start during WP1/WP2 rather than waiting for WP12. WP5 static/public pages can precede complete authentication. WP6 precedes large feature ports. WP8 document/viewer work is a prerequisite for full Spark context parity. Messaging includes calls/notifications rather than leaving global realtime outside the roadmap. Custom admin and security settings must be explicitly accounted for. WP14 must validate the desktop framework before committing to Tauri.

Complexity labels are relative planning judgments, not time estimates: S small, M medium, L large, XL cross-domain/high-risk. Source evidence underpinning each package is in the architecture, API, JS, security, Spark and offline reports; no implementation is included here.

'''
for num,title,deps,size,risk,accept in packages:
 body+=f'## {num} — {title}\n\nDependencies: {deps}. Complexity: **{size}**.\n\nBlockers/risks: {risk}\n\nAcceptance: {accept}\n\n'
body+='''## Mandatory engineering decisions

Accept the current-working-tree baseline or provide a frozen revision; approve same-origin web proxy vs distinct-origin auth; assign owners for each API/security gap; define native token issuance/revocation and safe stream/file transport; approve offline data sensitivity/expiry/conflict policies; provision synthetic fixture infrastructure; capture matched visual/runtime baselines; verify resolver/schema completeness; define support for existing Android versions and explicit desktop prototype criteria.

WP1 can begin after those foundation decisions are accepted, without waiting for every feature API to exist. Feature rollout must wait for the corresponding contract and security gates. No WP1 implementation, repository creation or dependency upgrade is authorized by this audit's verdict.
'''
write('MIGRATION_ROADMAP.md',body)
reports=['FRONTEND_ARCHITECTURE_AUDIT.md','TEMPLATE_AND_ROUTE_INVENTORY.md','API_READINESS_MATRIX.md','JAVASCRIPT_MIGRATION_MATRIX.md','DESIGN_SYSTEM_AND_VISUAL_BASELINE.md','AUTH_AND_SECURITY_AUDIT.md','SPARK_COMPATIBILITY_AUDIT.md','OFFLINE_AND_PLATFORM_ARCHITECTURE.md','PERFORMANCE_BASELINE.md','REACT_TARGET_ARCHITECTURE.md','MIGRATION_ROADMAP.md','WP0_READINESS_REPORT.md']
body=summary+'''## Executive decision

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

'''+seq(f'[{q}]({q})' for q in reports)+'''

## Reproducible evidence

- `evidence/build_inventory.py`, `inventory.json`: exact file, app, route, template, JS, style, tag/context/dependency inventory and scope exclusions.
- `evidence/expand_routers.py`, `router-patterns.json`: isolated installed-DRF route reconstruction, without app imports.
- `evidence/measure_static.py`, `static-measurements.json`: static byte/gzip/hash measurements.
- `evidence/working-tree-status.txt`: pre-existing working-tree changes plus audit directory at capture; not a clean-HEAD claim.
- `evidence/write_reports.py`: deterministic report assembly from evidence and reviewed findings.
- `evidence/verify_audit.py`, `verification.json`: report count, citation path/line bounds, JS/measured-file hash preservation and unchanged non-audit working-tree status. This verifies structural references, not every interpretation or runtime behavior.

Final readiness verdict: **CONDITIONALLY READY**.
'''
write('WP0_READINESS_REPORT.md',body)
print('Wrote',len(reports),'reports')
