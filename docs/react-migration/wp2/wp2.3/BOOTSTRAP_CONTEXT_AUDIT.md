# WP2.3 — Bootstrap Context Audit

Audit of every server-injected value the Django templates rely on at page
startup, classified for React bootstrap suitability. Sources inspected:

- `pwaninet/context_processors.py` (`release_metadata`, `session_identity`)
- `messaging/context_processors.py`, `groups/context_processors.py`,
  `notifications/context_processors.py`, `uploads/context_processors.py`,
  `calling/context_processors.py`, `workspace/context_processors.py`
- `templates/base.html`, `templates/partials/desktop_left_rail.html`,
  `templates/partials/top_nav.html`
- `pwaninet/settings/base.py` (context-processor list, `USE_RESUMABLE_UPLOADS`,
  CSRF/origin policy), `users/api_auth.py` (`_account_payload`, session
  states), `users/services/auth_challenge.py`, `users/services/session_service.py`
- WP0/WP1/WP2.1/WP2.2 contracts under `docs/react-migration/`.

## Classification

### Essential — included in `GET /api/v1/bootstrap/`

| Value | Source | Bootstrap field |
|---|---|---|
| User id, username, display name, email_verified | `users.api_auth._account_payload` | `account.*` |
| `global_role`, `is_staff`, `has_completed_onboarding` | `users.User` fields | `account.*` |
| Navigation section visibility (home, groups, messaging, documents, academic, spark, notifications, profile, settings, downloads, uploads, workspace_sync; admin_panel/django_admin staff-gated) | `desktop_left_rail.html` / `top_nav.html` `{% if request.user.is_staff %}` gates | `capabilities.sections.*` |
| `voice_calling_available` | `calling.context_processors.calling_configuration` (boolean only; LiveKit URL/key/secret never leave backend) | `capabilities.features.voice_calling` |
| Resumable uploads capability | `settings.USE_RESUMABLE_UPLOADS` (env-driven, default on) | `capabilities.features.resumable_uploads` |
| Unread notifications count | `get_cached_unread_count` (30s cache, single aggregate query) | `unread.notifications` |
| Unread messages count | `get_cached_unread_message_count` (30s cache, single aggregate query) | `unread.messages` |
| Group activity dot | `check_any_unread_group_activity` (15s cache) | `unread.group_activity` |
| Workspace sync notice | `workspace.context_processors.workspace_notification` | `unread.workspace_sync` |
| Theme/chat-theme/font/language/audio preferences | `users.User` preference fields rendered into `base.html` JS config | `preferences.*` |
| Release scalars (version, build, environment, channel, mandatory_update, dates, git commit/branch, static fingerprint, native-app flags) | `release_metadata()` — only scalar keys selected | `release.*` |
| Invite URLs (encrypted tokens) | `release_metadata()` → `global_*_invite_url` | `invites.*` |

### Optional — excluded or degraded

| Value | Reason |
|---|---|
| `latest_release` / `current_release` ORM objects | Raw internal objects; only scalar fields are serialized |
| `workspace_show_notification` failure | Returns `null` per-field rather than failing bootstrap |
| Unread counter service failure | Per-counter `null` (documented); not fabricated as 0 |
| Release metadata failure | Falls back to `pwaninet.version` module scalars; invites omitted |

### Route-specific — excluded

| Value | Reason |
|---|---|
| Reel launch data, page blocks, `{% block %}` content | Belongs to the route that renders it, not app bootstrap |
| HTMX partial payloads, per-page context | Fetched per route, not startup |
| `window.isAuthenticated`, `vastoUserId`, `vastoUsername`, `vastoUserRole` | Subsumed by `account.*`; auth state remains owned by `/api/v1/auth/session/` |

### Sensitive — excluded

| Value | Reason |
|---|---|
| `current_session_key`, `client_device_id` (`session_identity`) | Session key is a session credential; exposing it widens XSS blast radius. React force-logout matching needs a WP2.5+ decision (e.g., user-targeted revocation events). |
| LiveKit `LIVEKIT_URL`/`API_KEY`/`API_SECRET` | Provider credentials; only the derived boolean is exposed |
| CSRF token, session cookie | Owned by `/api/v1/auth/csrf/` + cookie jar; never in bootstrap body |
| TOTP secrets, recovery codes, password hashes | Never serialized anywhere |
| `X-Device-ID` / device fingerprints | Device binding stays in auth/device endpoints |

### Unsuitable — excluded

| Value | Reason |
|---|---|
| Template-render functions / HTML strings | Mission forbids using template rendering for JSON |
| `messages` framework payloads | Ephemeral UI state, not startup context |
| Internal service objects, querysets | Serialization boundary violation |

## Notable audit findings

1. **`uploads/context_processors.py` hardcodes `USE_RESUMABLE_UPLOADS: True`**
   while `settings.USE_RESUMABLE_UPLOADS` is env-driven (`base.py:516`).
   Bootstrap exposes the **real setting**; the processor divergence is
   documented as a limitation (template parity fix deferred — changing it
   alters legacy template behavior).
2. **`release_metadata()` performs per-request work** (ReleaseService DB
   lookups, UA sniffing, invite `get_or_create`). Bootstrap reuses it for
   parity but selects only safe scalars; cost is identical to one Django
   page render and is measured in the performance report.
3. **Staff boundary is `is_staff` only** — matching templates exactly.
   Django admin and `admin_dashboard` enforce their own permissions;
   bootstrap capabilities are presentation hints only.
4. **Spark (`pwanimate:index`) is unconditional for authenticated users**
   in the existing nav — no feature flag exists; `sections.spark` is
   therefore `true` for all authenticated accounts.
