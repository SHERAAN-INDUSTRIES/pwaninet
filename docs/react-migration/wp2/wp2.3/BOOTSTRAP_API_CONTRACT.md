# WP2.3 — Bootstrap API Contract

Base path: `/api/v1/bootstrap/` — mounted in `pwaninet/urls.py` via
`pwaninet/api_bootstrap.py` (`app_name='pwaninet_bootstrap'`).

| Method | Path | Auth | Purpose |
|---|---|---|---|
| GET | `/api/v1/bootstrap/` | Required | Full authenticated application context (contract v1) |
| GET | `/api/v1/bootstrap/unread/` | Required | Volatile unread counters only (cheap badge refresh) |

## Relationship to `/api/v1/auth/session/`

`/api/v1/auth/session/` remains the **sole authority** for authentication
state (`anonymous` / `challenge_pending` / `authenticated`). Bootstrap
never reports auth state and never contradicts it:

- Clients MUST call `/session/` (or rely on the WP2.2 session model) before
  or alongside bootstrap. A `challenge_pending` or `anonymous` session
  receives `401` from bootstrap — it is not a bootstrap payload.
- Bootstrap `account.*` is a *presentation* summary for an already
  authenticated session; it is not proof of authentication.
- On logout/account switch, clients re-run the WP2.2 session flow; bootstrap
  is re-fetched only after the session reports `authenticated` for the new
  account generation.

## Authentication & error contract

All responses: `Content-Type: application/json`,
`Cache-Control: private, no-store`, `Vary: Cookie`.

| Condition | Status | Body |
|---|---|---|
| Valid authenticated session | 200 | Bootstrap payload (below) |
| Anonymous session | 401 | `{"error":{"code":"authentication_required","message":"..."}}` |
| Pending mandatory 2FA | 401 | `{"error":{"code":"challenge_pending","message":"..."}}` |
| Wrong method (POST etc.) | 405 | Django default (HTML) — clients must use GET |
| CSRF | n/a | GET is safe; no CSRF token required |

Pending-2FA is checked **before** the authenticated check, so a session
carrying `_2fa_pending_*` state can never receive application data even if
it also appears authenticated. `auth_challenge.pending_state()` also clears
expired challenges as a side effect (shared WP2.2 semantics).

## Response schema — `GET /api/v1/bootstrap/`

```jsonc
{
  "version": 1,                          // contract version (integer)
  "generated_at": "2026-…Z",             // ISO-8601 server timestamp
  "account": {
    "id": "42",                          // stable account id (string)
    "username": "jane",
    "display_name": "Jane Doe",
    "email_verified": true,
    "global_role": "NORMAL",             // PRESIDENT|DELEGATE|VERIFIED|NORMAL
    "is_staff": false,                   // presentation hint only
    "has_completed_onboarding": false
  },
  "capabilities": {
    "sections": {                        // navigation visibility hints
      "home": true, "groups": true, "messaging": true, "documents": true,
      "academic": true, "spark": true, "notifications": true,
      "profile": true, "settings": true, "downloads": true, "uploads": true,
      "workspace_sync": true,
      "admin_panel": false,              // is_staff only
      "django_admin": false              // is_staff only
    },
    "features": {
      "voice_calling": false,            // derived bool; never credentials
      "resumable_uploads": true          // settings.USE_RESUMABLE_UPLOADS
    }
  },
  "unread": {
    "notifications": 3,                  // int; null if service unavailable
    "messages": 0,                       // int; null if service unavailable
    "group_activity": false,             // bool; null if service unavailable
    "workspace_sync": false              // bool; null if service unavailable
  },
  "preferences": {
    "theme_preference": "system",
    "chat_theme_preference": "default",
    "font_size_preference": "medium",
    "font_family_preference": "default",
    "font_style_preference": "normal",
    "language_preference": "en",
    "audio_preference": "muted"
  },
  "release": {                           // safe scalars only — no ORM objects
    "app_version": "1.4.2", "app_build": 320,
    "latest_app_version": "1.4.2", "latest_app_build": 320,
    "latest_apk_version": "1.4.2",
    "is_native_app": false, "client_installed_version": null,
    "is_native_update_available": false,
    "app_environment": "production",
    "app_release_date": "…", "app_git_commit": "…", "app_git_branch": "…",
    "app_release_channel": "stable", "app_mandatory_update": false,
    "static_fingerprint": "ab12cd34ef56"
  },
  "invites": {
    "app_url": "/i/<encrypted-token>/",
    "platform_url": "/i/<encrypted-token>/"
  }
}
```

### `GET /api/v1/bootstrap/unread/`

```jsonc
{
  "version": 1,
  "generated_at": "…",
  "unread": { "notifications": 3, "messages": 0,
              "group_activity": false, "workspace_sync": false }
}
```

Cheap refresh contract for badge counters; same auth gate and headers.

## Field semantics & stability

- `unread.*` values are `int|bool|null`: `null` means the backing optional
  service failed — clients must render "unknown", never treat null as 0.
- `release.*` scalars may individually be `null` when no Release row exists;
  `app_version`/`app_build`/`app_environment` always fall back to
  `pwaninet.version` module values.
- `invites.*` are `null` when invite services are unavailable.
- `capabilities.*` are **presentation hints only** — every backend endpoint
  enforces its own authorization. `is_staff`/`admin_panel`/`django_admin`
  mirror the existing `request.user.is_staff` template gate; Django admin
  permissions are unchanged.
- `preferences.*` are the user's stored enum strings (WP1 theme tokens map
  onto these; no new preference system was added).

## Explicit exclusions (never serialized)

Session keys, CSRF tokens, cookies, password hashes, TOTP secrets, recovery
codes, LiveKit/provider credentials, `Release`/`latest_release` ORM objects,
device fingerprints, private documents/messages/groups content, and any
cross-account data. `session_identity` (`current_session_key`) is
deliberately excluded — see BOOTSTRAP_CONTEXT_AUDIT.md.

## Caching & invalidation

- Response headers forbid shared caching (`private, no-store`); React must
  not persist bootstrap in shared CDN/service-worker caches.
- Server-side: unread counters use existing 15–30s service caches;
  release+invite metadata is cached 60s per (user, native signature)
  (`bootstrap:meta:*`) because `ReleaseService` sync is expensive.
  Counter freshness contract = the existing service TTLs; clients refresh
  badges via `/unread/` or realtime events (WP2.5).
- No ETag/Last-Modified: payload is small and per-session.
