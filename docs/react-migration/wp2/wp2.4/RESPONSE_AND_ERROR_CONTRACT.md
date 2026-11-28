# WP2.4 — Response & Error Contract

Backward-compatible error policy for the API surface. **No global rewrite
of legacy responses** — this document classifies what exists and defines
the contract going forward.

## Error envelope families in production today

| Family | Shape | Used by |
|---|---|---|
| WP2.x envelope | `{"error":{"code","message", ...}}` | `/api/v1/auth/*`, `/api/v1/bootstrap/*`, `/api/` CSRF failures, `/api/` 404/403 (new WP2.4 handlers) |
| DRF default | `{"detail": "..."}` or `{"field": ["..."]}` | All APIView/ViewSet endpoints (posts, uploads, pwanimate, documents api, messaging v1, …) |
| Ad-hoc JSON | endpoint-specific | Django FBV JSON endpoints (offline access, invite-data, groups unread) |
| HTML | technical pages / login redirects | Non-API routes only |

## Status-code policy (contract for new/modified endpoints)

| Status | Meaning | Code examples |
|---|---|---|
| 400 | validation failure | `validation_failed`, field errors |
| 401 | unauthenticated / expired session / pending 2FA | `authentication_required`, `challenge_pending`, `invalid_credentials` |
| 403 | authenticated but denied | `permission_denied`, `csrf_failed` (CSRF rejections are 403) |
| 404 | missing **or intentionally hidden** resource | `not_found` — private resources return 404, never 403, to avoid existence leaks |
| 409 | state/version conflict | `BAD_STATE` (upload complete), optimistic-concurrency conflicts |
| 413 | payload too large | server/proxy limit |
| 415 | unsupported media type | non-JSON/non-multipart bodies on JSON endpoints |
| 422 | semantically invalid (where already supported) | rare; most validation is 400 |
| 429 | rate limited | `Retry-After` header required (WP2.2 recovery/auth limits) |
| 500/503 | server/service failure | `R2_NOT_CONFIGURED` (503), generic 500 — never stack traces |

## WP2.4 change: `/api/` 404/403 JSON handlers

`pwaninet/api_errors.py` gained `not_found` and `permission_denied_error`
handlers, wired as `handler404`/`handler403` in `pwaninet/urls.py`:

- `/api/*` unmatched routes → `404 {"error":{"code":"not_found"}}`
  `private, no-store` (previously Django's HTML technical 404).
- `/api/*` `PermissionDenied` → `403 {"error":{"code":"permission_denied"}}`.
- All other paths → Django defaults (HTML) — legacy pages unchanged.
- Active only when `DEBUG=False` (Django handler semantics); dev keeps
  technical pages.

## JSON-vs-HTML guarantees (tested)

- `/api/v1/bootstrap/` anonymous → JSON 401 (never login redirect).
- `/api/posts/` anonymous → JSON 401/403 via DRF.
- Unknown `/api/v1/…` → JSON 404 (new).
- Unknown non-API path → HTML 404 (unchanged).
- CSRF failures on `/api/` → JSON 403 `csrf_failed` (WP2.1).
- HTML auth pages, OAuth redirects, invite landings, downloads →
  intentionally unchanged.

## Rules for error bodies

- Machine-readable `code`/`detail`/`error_code` — never rely on message
  text for control flow.
- Messages are safe: no stack traces, credentials, request bodies, or
  private-resource existence hints.
- Request identifiers: not currently emitted; WP1 correlation is
  client-side. Adding `X-Request-ID` propagation is a candidate for a
  later package (needs middleware + logging pipeline decisions).
- `Retry-After` on 429 where the limiter knows the window (WP2.2 does).

## Known inconsistencies (documented, deferred)

- DRF `{"detail"}` vs WP2.x `{"error":{…}}` — unifying requires either a
  custom `EXCEPTION_HANDLER` (affects every DRF endpoint; needs its own
  compatibility package) or client-side dual parsing. WP1 transport
  should accept both shapes; recommend a dedicated error-normalization
  work package rather than ad-hoc mixing.
- Some FBV JSON endpoints return ad-hoc shapes — inventoried, not
  rewritten (backward compatibility).
