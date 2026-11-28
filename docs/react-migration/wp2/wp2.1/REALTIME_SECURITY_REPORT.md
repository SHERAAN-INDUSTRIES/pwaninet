# WP2.1 — Realtime (WebSocket) Security Report

## Scope

WP0 finding 3 (High): WebSocket transport accepted a reusable DRF token in the
query string for any origin, with no origin validation; `CommentConsumer`
additionally performed no post-visibility authorization.

## Changes

### 1. Origin policy — `pwaninet/ws_security.py` (new), `pwaninet/asgi.py`

- `WebSocketOriginPolicy` wraps the WebSocket stack **before** any consumer or
  token middleware runs.
- Allowed origins come from the explicit `WS_ALLOWED_ORIGINS` setting
  (Channels wildcard syntax). `base.py` derives a safe default; `local.py`
  lists development origins explicitly; `production.py` builds a fail-closed
  first-party list (see `PRODUCTION_ORIGIN_POLICY.md`).
- Behavior:
  - **Approved origin** → passes through.
  - **Missing `Origin` header** → passes through to consumer-level
    authentication (non-browser/native clients; documented compatibility path).
  - **Malformed or denied origin** → `websocket.close` via Channels'
    `WebsocketDenier` before authentication executes.
- Query-string token compatibility is retained **only** for: absent `Origin`,
  Capacitor origins, or loopback hosts — `TokenAuthMiddleware` now refuses to
  inject a token user for ordinary browser origins, which must authenticate by
  session cookie. This is the constrained compatibility path WP0 asked for;
  full native credential migration remains **WP2.5**.

### 2. Consumer authorization — `realtime/consumers.py`

- `CommentConsumer` now resolves post IDs (numeric, UUID, and share-ID forms),
  rejects unknown posts, and requires the post to be inside
  `visible_posts_for(user)` — the same visibility function page views use.
  Anonymous users see only public posts; private/followers/group-restricted
  posts are refused.
- `ChatConsumer` membership enforcement (connect + per-message + per-event)
  was verified already correct; no bypass found.
- Sensitive `print()` logging in notification/comment paths replaced with
  structured `logger` calls carrying IDs/status only — no message bodies,
  usernames-as-targets, or payloads.

## Regression coverage — `tests/wp2_1/test_ws_security.py`

- Approved origin connects; denied origin receives `websocket.close` **before**
  auth; malformed `Origin` fails closed.
- Anonymous connection to member-only chat → rejected; non-member → rejected;
  membership revoked mid-connection → subsequent events refused.
- Invalid/expired token → unauthenticated scope, consumer denies.
- Cross-account isolation: events for conversation A never reach a socket
  scoped to conversation B.
- Comment socket: unknown post rejected; private post rejected for
  non-authorized user; public post allowed for anonymous.

All tests run inside a **single event loop per communicator** (multi-loop
`async_to_sync` usage previously leaked app tasks — test-harness fix, not a
product change).

## Files modified

- `pwaninet/ws_security.py` — new origin policy + constrained token middleware.
- `pwaninet/asgi.py` — WebSocket stack: origin policy → token middleware →
  session auth → URL router (removed duplicated inline token middleware).
- `realtime/consumers.py` — CommentConsumer resolution/visibility; logging.
- `pwaninet/settings/{base,local,production}.py` — `WS_ALLOWED_ORIGINS`.

## Remaining risks (documented, not remediated)

- **Reusable query-string tokens remain** for Capacitor/loopback/no-Origin
  clients. They can still leak via proxy logs on those paths. Mitigation is
  scoped (origin-gated) but the credential itself is long-lived. **Deferred to
  WP2.5** (scoped short-lived socket tickets / approved native transport).
- Missing-`Origin` non-browser clients bypass origin checks by design; they
  still require valid session/token auth at the consumer.
- No JWT introduced; Django session auth unchanged.
