# WP2.3 — Navigation & Capabilities Contract

Stable capability contract so React can decide which navigation sections to
render. Capabilities are **presentation hints only** — Django endpoints
remain the authorization boundary. Source of truth: the existing
`templates/partials/desktop_left_rail.html` and `top_nav.html` gates.

## Section map (audited from templates)

| `sections.*` key | Template nav item | Route (Django) | Gate |
|---|---|---|---|
| `home` | Home feed | `posts:home` | authenticated |
| `groups` | Groups dashboard (+ unread dot → `unread.group_activity`) | `groups:groups_dashboard` | authenticated |
| `messaging` | Messages (+ count → `unread.messages`) | `messaging:conversation_list` | authenticated |
| `documents` | Documents home / My Library | `documents:home`, `documents:my_library` | authenticated |
| `academic` | Academic dashboard | `documents:academic:dashboard` | authenticated |
| `spark` | Spark AI (desktop icon + mobile tab) | `pwanimate:index` | authenticated |
| `notifications` | Notifications (+ count → `unread.notifications`) | `notifications:notifications` | authenticated |
| `profile` | Profile | `users:profile` | authenticated |
| `settings` | Settings (+ 2FA entry) | `users:settings` | authenticated |
| `downloads` | Download App | `downloads` | authenticated |
| `uploads` | Upload manager | `uploads_page:upload-manager` | authenticated |
| `workspace_sync` | Workspace sync (+ notice → `unread.workspace_sync`) | `workspace:sync` | authenticated |
| `admin_panel` | Admin Panel | `admin_dashboard:dashboard_home` | `is_staff` |
| `django_admin` | Django Admin | `admin:index` | `is_staff` |

All non-staff sections are `true` for every authenticated user — matching
the templates, which render them unconditionally. There is no per-user
feature-flag system in the audited code; inventing one would diverge from
product behavior.

## Feature flags

| `features.*` key | Meaning | Source |
|---|---|---|
| `voice_calling` | LiveKit voice calling is configured | `calling.context_processors.calling_configuration` → `CALLING_ENABLED && LIVEKIT_URL && LIVEKIT_API_KEY && LIVEKIT_API_SECRET` (boolean only) |
| `resumable_uploads` | Resumable upload protocol enabled | `settings.USE_RESUMABLE_UPLOADS` (env `USE_RESUMABLE_UPLOADS`, default `1`) |

**Audit discrepancy:** `uploads/context_processors.py` hardcodes
`USE_RESUMABLE_UPLOADS: True` for templates while the real setting is
env-driven. Bootstrap exposes the **actual setting**; if ops disables
resumable uploads via env, React sees `false` while legacy templates still
show `true`. Documented limitation — the processor should be aligned in a
later work package (changing it alters legacy template behavior, out of
WP2.3 scope).

## Role surface

- `account.global_role`: `PRESIDENT | DELEGATE | VERIFIED | NORMAL`
  (`users.GlobalRole`) — used by templates for badges/permissions display.
- `account.is_staff`: mirrors `request.user.is_staff`; gates
  `admin_panel`/`django_admin` hints only. `is_superuser` and Django
  permissions are **not** exposed — admin authorization stays server-side.

## Explicit non-goals

- No Vasto Workspaces, Zane, or Shadow Net features.
- No new navigation sections; Spark/SALS architecture untouched.
- React Router owns client routes; these keys are stable identifiers, not
  URLs. Django path hints live in the integration guide.
