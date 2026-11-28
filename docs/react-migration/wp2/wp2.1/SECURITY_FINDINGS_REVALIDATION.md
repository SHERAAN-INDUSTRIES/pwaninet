# WP2.1 — Security Findings Revalidation

Package: WP2.1 backend security remediation for the Vasto React migration.
Backend repository: `/home/zayne/projects/pwaninet/` (revision baseline `9764857` plus pre-existing uncommitted Spark/SALS and template work, all preserved).
Scope: revalidate every WP0 finding against current source **before** changing code; record evidence, disposition, and remediation pointer.

## Method

Each WP0 finding was re-read from `docs/react-migration/wp0/AUTH_AND_SECURITY_AUDIT.md`,
`API_READINESS_MATRIX.md`, and `OFFLINE_AND_PLATFORM_ARCHITECTURE.md`, then located and
re-verified in current source by direct file/line inspection and by executing the
isolated test harness (`python -m tests.wp2_1.run`) against a disposable
PostgreSQL/pgvector container. No production database, Redis, object storage, or
external service was contacted; `tests/wp2_1/isolation.py` blocks sockets, Celery
dispatch, dotenv loading, and non-disposable database endpoints.

## Findings register

| # | WP0 finding (priority) | Current-source evidence | Disposition |
|---|---|---|---|
| 1 | CSRF exemptions on authenticated mutations — `documents/views.py` bookmark/rate, `messaging/views.py` conversation create (High) | Confirmed. `@csrf_exempt` present on `toggle_bookmark`, `rate_document`, `share_document`, `document_stats`, and `create_conversation` before remediation. | **Confirmed → remediated.** See `CSRF_REMEDIATION_REPORT.md`. |
| 2 | Document engagement authorization parity gap vs `DocumentAccessPolicy` (High) | Confirmed. Bookmark/rate/share/stats fetched `Document.objects.get(share_id=...)` and mutated engagement state without consulting `documents/access_policy.py`. | **Confirmed → remediated.** See `DOCUMENT_AUTHORIZATION_REPORT.md`. |
| 3 | WebSocket credentials in query strings; no origin validation (High) | Confirmed. `pwaninet/asgi.py` wrapped the router in `TokenAuthMiddleware` + `AuthMiddlewareStack` with no `OriginValidator`; DRF token accepted via `?token=` query param for any origin. `realtime/consumers.py` `CommentConsumer` performed no post-visibility authorization at all. | **Confirmed → remediated with documented residual risk.** See `REALTIME_SECURITY_REPORT.md`. |
| 4 | Mixed-generation offline storage isolation (Medium) | Confirmed. `static/js/pwanimate/offline-library.js` admitted records with missing `owner_id`, returned cached blob URLs before ownership re-validation, and only rejected cross-owner access when both owners existed. `static/js/storage/indexeddb.js` used a global `vastoStorage` DB with no owner key on any store. | **Confirmed → remediated (targeted).** See `OFFLINE_OWNERSHIP_REMEDIATION.md`. |
| 5 | Credentialed broad origin configuration (Medium) | Confirmed and **worse than reported**: `production.py` inherited `CSRF_TRUSTED_ORIGINS`/`CORS_ALLOWED_ORIGINS` entries from `base.py` including `http://localhost:*`, private-IP regexes, and development tunnel origins; `WS_ALLOWED_ORIGINS` did not exist. | **Confirmed → remediated.** See `PRODUCTION_ORIGIN_POLICY.md`. |
| 6 | Recovery identity disclosure; non-atomic rate-limit counters (Medium) | Confirmed. `users/views.py` password-recovery lookup used cache `get`/`set` (non-atomic) and returned distinguishable responses for unknown account vs. 2FA-enrolled account. | **Partially remediated; product decision deferred.** Rate limiting is now atomic; response indistinguishability is documented as requiring product approval. See `WP2_1_ACCEPTANCE_REPORT.md` §Remaining risks. |
| 7 | Sensitive content logging (Medium) | Confirmed. `posts/views.py` logged `request.data`, uploaded file fields, and response payloads on post create/share; `realtime/consumers.py` used `print()` with usernames and message content in notification/comment paths. | **Confirmed → remediated.** Sensitive values replaced by safe metadata; regression tests assert absence. |
| 8 | HTML injection / `innerHTML` cross-cutting XSS boundary (Medium) | Confirmed as a standing risk; Spark's Markdown renderer already fails closed without DOMPurify. | **Out of WP2.1 remediation scope** — architectural, deferred to the frontend hardening milestone. Recorded as residual risk. |

## Additional defect discovered during revalidation

- **`posts/views.py` share redirect bug (pre-existing, fixed):** `share_post_view`
  redirected with `share_share_id=<id>` while the `post_details` URL pattern
  expects `share_id`. Any successful share-link resolution 500'd/404'd after
  redirect. Corrected to `share_id` as part of the logging edit in the same
  function; covered by the CSRF/document-access regression tests.

## Disproven / already-fixed items

- Messaging `ChatConsumer` already enforced authentication and conversation
  membership on connect, on incoming messages, and on outgoing group events
  (`messaging/consumers.py`). No membership bypass was found; regression tests
  now pin this behavior.
- `documents/api.py` DRF viewset already applied `DocumentAccessPolicy` to
  querysets; the parity gap was confined to the exempt function views.
- `static/js/offline-pages-worker.js`, `offline-capture.js`, and
  `messaging/offline-cache.js` were already account/generation-scoped and
  fail-closed; no changes required there.

## Isolation evidence

- Runner: `tests/wp2_1/run.py` creates a uniquely named disposable
  `postgres:pgvector` Docker container (`wp2-1-<uuid>`), database `wp2_1`,
  role `wp2_1`, tmpfs-backed storage; it refuses non-disposable endpoints and
  strips inherited DB/cache credentials before loading `tests/wp2_1/settings.py`.
- `tests/wp2_1/isolation.py` blocks external sockets, Celery dispatch, dotenv
  loading, and non-disposable PostgreSQL connections; locmem cache and the
  in-process Channels layer are used.
- Baseline: the WP0-reported weaknesses were reproduced by the new regression
  tests **before** remediation (exemptions accepted POSTs without CSRF;
  foreign-account bookmark succeeded; denied WS origins were not rejected;
  unstamped offline records were readable).

## Files inspected (primary)

`documents/views.py`, `documents/access_policy.py`, `documents/api.py`,
`messaging/views.py`, `messaging/consumers.py`, `realtime/consumers.py`,
`pwaninet/asgi.py`, `pwaninet/settings/{base,local,production}.py`,
`users/views.py`, `posts/views.py`, `static/js/pwanimate/offline-library.js`,
`static/js/storage/indexeddb.js`, `static/js/offline-pages-worker.js`,
`static/js/offline-capture.js`, `static/js/messaging/offline-cache.js`,
`static/service-worker.js`, `capacitor.config.json`.
