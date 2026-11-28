# WP2.3 — React Bootstrap Integration Guide

How the WP1 React foundation should consume `GET /api/v1/bootstrap/`.
Documentation only — **no React repository changes were made**.

## Fetch order on app start

1. `GET /api/v1/auth/session/` — authoritative auth state.
   - `anonymous` → render public/guest shell; do NOT call bootstrap.
   - `challenge_pending` → render 2FA challenge flow (WP2.2); do NOT call
     bootstrap — it will 401 `challenge_pending` anyway.
   - `authenticated` → proceed.
2. `GET /api/v1/bootstrap/` — application context for the authenticated
   account. On 401 `authentication_required`/`challenge_pending`, fall back
   to step 1 (session may have expired or a challenge started mid-flight).
3. `GET /api/v1/bootstrap/unread/` — optional immediate badge refresh;
   realtime events (WP2.5) remain the primary invalidation channel.

## TanStack Query mapping (WP1)

- Query key must include environment + account id + generation, per WP1
  `ACCOUNT_AND_STORAGE_ISOLATION.md`: e.g.
  `['bootstrap', env, accountId, generation]`.
- `staleTime`: bootstrap is deploy/user-preference data — a few minutes is
  safe; unread badges should use the `/unread/` endpoint or realtime
  invalidation instead of refetching the whole payload.
- Never persist bootstrap in IndexedDB/localStorage as an offline cache —
  WP1 permits only synthetic drafts and theme preference locally. Bootstrap
  contains account-scoped unread state and invite URLs; treat it as
  session-memory-only server state.

## Account-generation isolation (critical)

- The bootstrap request is bound to the session cookie at request time.
  If the account generation advances while the request is in flight
  (logout, account switch via `/api/v1/auth/accounts/switch/`, forced
  logout), the late response MUST be discarded — check the captured
  generation/account id against current state before writing to the query
  cache (WP1 already mandates rejecting late results).
- On account switch: WP2.2 switch endpoint replaces the session cookie and
  returns the new `account`; React must advance generation, clear
  account-scoped state, then refetch `/session/` + `/bootstrap/`.
- Bootstrap `account.id` is the stable backend account identifier for
  local-record ownership (WP1 storage isolation key).

## React Router layouts

- Root layout reads `capabilities.sections` to render nav; route guards for
  `admin_panel`/`django_admin` are UX hints — Django admin pages remain
  server-rendered and enforce their own auth.
- `unread.*` feeds badge components; `null` means "service unavailable" —
  render no badge, never zero.

## Session/connection lifecycle

- **Logout** (`POST /api/v1/auth/logout/`): clear bootstrap query cache,
  advance generation, then show guest shell. WP2.2 broadcasts force_logout
  over the notifications channel for open tabs.
- **Connection recovery**: on realtime reconnect or `online` event, refetch
  `/unread/` (cheap) rather than full bootstrap; full bootstrap only when
  session state is uncertain.
- **Offline startup**: bootstrap requires network + session; WP1 offline
  mode must not fabricate bootstrap data. If offline with a live session,
  React may render the last in-memory bootstrap but MUST NOT treat stale
  unread/preferences as authoritative — badges hidden, writes disabled per
  WP1 outbox rules.
- **Pending 2FA**: bootstrap is never fetched during `challenge_pending`;
  after `/2fa/verify/` succeeds the session rotates and bootstrap may be
  fetched fresh.

## Field usage notes

- `preferences.*` map onto WP1 theme/font stores (values are the Django
  enum strings; WP1 owns token mapping).
- `release.*` drives update banners (`app_mandatory_update`,
  `is_native_update_available`, `latest_*` vs `app_*`); `static_fingerprint`
  is for asset-cache eviction parity.
- `capabilities.features.voice_calling` gates call UI entry points only;
  LiveKit credentials are never exposed — call setup remains a backend
  concern.
- `invites.*` are per-user encrypted share URLs — safe to render as share
  links; do not log or persist beyond session state.
