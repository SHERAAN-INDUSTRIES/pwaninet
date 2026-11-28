# WP2.1 — API Security Contract (governs WP2.2+)

This contract binds every backend contract subsequently exposed to the React
frontend. It codifies the post-WP2.1 security posture; deviations require
engineering approval recorded in the relevant WP report.

## 1. Authentication

- Web clients authenticate with **credentialed same-origin Django session
  cookies** (`SessionAuthentication`). No JWT, no new token type for web.
- `Authorization`/token auth remains a constrained compatibility path for
  non-browser/native clients only (see §7).
- Every endpoint declares its auth requirement explicitly; `AllowAny` is a
  deliberate, reviewed choice — never a default.
- Bootstrap/identity state must be re-fetched after login, 2FA completion,
  logout, and account switch. The server is authoritative for identity.

## 2. CSRF

- Every **unsafe** method (POST/PUT/PATCH/DELETE) reachable by a cookie-
  authenticated browser client **must** enforce CSRF. `@csrf_exempt` is
  prohibited on ordinary authenticated mutations.
- Exemptions are permitted only where an alternative verification mechanism
  exists (signed webhooks, OAuth state/nonce, provider signature) and must be
  documented at the exemption site.
- React clients send the CSRF token via the approved header
  (`X-CSRFToken`) obtained through the WP2 bootstrap contract — never by
  disabling CSRF or relying on SameSite alone.
- Login and anonymous auth endpoints get explicit CSRF/session protection;
  `SessionAuthentication`'s enforcement does not cover them automatically.

## 3. Object-level authorization

- Every object fetch/mutation resolves through the domain's centralized
  policy (e.g., `DocumentAccessPolicy`, `visible_posts_for`, membership
  checks) — never raw `objects.get()` followed by implicit trust.
- Knowing a UUID/`share_id`/slug grants nothing by itself.
- Private, draft, deleted, and non-ready resources return the same denial
  surface as the canonical detail view (parity, not just presence of a check).
- Authorization is evaluated **per request**; revocation of entitlement,
  membership, or account status takes effect immediately.
- Staff/privileged bypasses must be explicit policy outcomes, not view-level
  shortcuts.

## 4. Error handling

- API errors return structured JSON with stable codes; no stack traces,
  SQL, or internal paths.
- AuthN failure → 401; authZ failure → 403/404 per the domain's
  existence-hiding convention (do not leak object existence).
- Rate limiting returns 429 with `Retry-After` where the backend supports it.
- Unexpected HTML/redirect responses to API calls are treated as contract
  violations by the client and logged server-side without payloads.

## 5. Private response caching

- Private/authenticated responses carry `Cache-Control: private, no-store`
  (or the repo's established equivalent) and `Vary` on auth-relevant headers.
- Service workers and any client cache must never store authenticated API
  responses, private documents, messages, Spark memory, or academic records.
- Only explicitly approved public/immutable assets may enter shared caches.
- Signed/private media URLs are short-lived and single-purpose; they are
  never logged (see §6).

## 6. Logging restrictions

- Never log: passwords, credentials, `Authorization`/session identifiers,
  CSRF tokens, private message/document contents, Spark conversations,
  request bodies on error paths, response payloads, signed media URLs, or
  target usernames in security events beyond what operational need requires.
- Permitted: request IDs, route names, status codes, object IDs where already
  non-secret, safe booleans, field **names** (not values), counts.
- Exception handlers must not dump `request.data`/`request.body`/response
  content into logs.

## 7. Transport (HTTP + realtime)

- HTTP: same-origin session + CSRF (§1–2). Timeouts and cancellation are
  client concerns; the server must not require long-lived request state.
- WebSocket: explicit `WS_ALLOWED_ORIGINS` allowlist enforced **before**
  consumer auth; browser origins must not use query-string tokens; consumers
  re-check authorization on connect **and** per message/event.
- Query-string DRF tokens are a constrained compatibility path only:
  absent `Origin`, Capacitor origin, or loopback. WP2.5 owns their replacement.
- SSE (Spark agent runs) is authenticated HTTP with the same session/CSRF
  semantics as other unsafe/sensitive endpoints.

## 8. Mutation idempotency & safety

- Mutations exposed to React must be safe under retry: use idempotency keys,
  unique constraints, or natural idempotent semantics (PUT-style) where the
  client may retry after timeout.
- The WP1 outbox contract stays disabled until backend idempotency is
  demonstrated per endpoint; no silent write replay.
- Destructive operations require explicit confirmation semantics and are
  never triggered by GET.

## 9. Account isolation

- Every server-derived record is scoped to the authenticated account;
  cross-account list/detail/mutation/file/stream access is a release-blocking
  defect.
- Negative tests must cover: unrelated account, anonymous, revoked
  membership/entitlement, disabled account, and mid-session revocation.
- Account switch/logout must invalidate server-side state where the backend
  owns it (sessions, device tracking, socket groups) — client cleanup alone
  is insufficient.

## 10. Server-side authority

- The React client is never authoritative for identity, permissions,
  consent, academic progress, or data deletion. All are re-validated
  server-side per request.
- Frontend route guards and hidden UI are UX only.
- Spark/SALS consent and academic write guards remain server-enforced and
  unchanged by this contract.

## 11. Credential revocation

- Logout, password change, 2FA changes, and admin revocation must invalidate
  sessions/devices server-side; realtime connections must be terminated or
  re-authorized.
- Native compatibility tokens must be revocable and expiring; their lifecycle
  is a WP2.5 deliverable.

## Gate for WP2.2

A contract may be exposed to React only when: auth + CSRF posture satisfies
§1–2; object authorization satisfies §3 with cross-account negative tests;
caching/logging satisfy §5–6; realtime (if any) satisfies §7; and mutation
safety satisfies §8 where applicable.
