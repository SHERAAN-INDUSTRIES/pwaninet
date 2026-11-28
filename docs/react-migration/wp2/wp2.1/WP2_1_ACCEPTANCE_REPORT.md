# WP2.1 — Acceptance Report

Backend security remediation for the Vasto React migration. Backend-only;
`/home/zayne/projects/vasto-frontend/` untouched; no commits or pushes made.
Spark/SALS orchestration, memory, and SALS code unchanged. All pre-existing
uncommitted development work (Spark memory migrations/services, template work,
AGENTS.md notes, etc.) preserved.

## Verdict: **CONDITIONALLY READY**

All mandatory WP2.1 remediation items are implemented and verified by the
isolated suite (42/42). Two items are explicitly deferred with affected
surfaces documented — they do not block WP2.2 because no React-facing contract
depends on them yet, but they **must** be resolved or risk-accepted before the
affected features ship to React.

## Findings revalidated → disposition

| WP0 # | Finding | Result |
|---|---|---|
| 1 | CSRF exemptions on authenticated mutations | **Remediated** — 5 exemptions removed; callers audited; regression-tested |
| 2 | Document authorization parity gap | **Remediated** — `DocumentAccessPolicy.can_read` on all engagement endpoints; actor matrix tested |
| 3 | WebSocket token-in-URL + no origin check | **Remediated with residual** — origin allowlist + constrained token path; CommentConsumer visibility added. Reusable native tokens deferred to **WP2.5** |
| 4 | Mixed offline storage isolation | **Remediated** — fail-closed ownership, quarantine, owner-keyed blob URLs, lifecycle cleanup; dormant `indexeddb.js` hardened |
| 5 | Credentialed broad origin config | **Remediated** — production lists rebuilt fail-closed; loopback/private-IP/tunnel origins removed; settings tests added |
| 6 | Recovery disclosure + non-atomic limits | **Partially remediated** — atomic fixed-window limit (10/5min, 429 on 11th) done; indistinguishable account/2FA responses **deferred pending product decision** |
| 7 | Sensitive logging | **Remediated** — request/response bodies, message contents, targets removed; safe metadata retained; log-absence tests added |
| 8 | `innerHTML` XSS boundary | **Deferred** — architectural, frontend-hardening milestone; Spark renderer already fails closed |

## Confirmed risks remediated

CSRF bypass on document/messaging mutations; private-document engagement by
UUID knowledge; WS connections from arbitrary origins; query-string token
reuse on browser origins; comment-socket access to non-visible posts;
production origin inheritance of dev/private-IP/tunnel entries; non-atomic
recovery rate limiting; sensitive payloads in application logs; cross-account
read of unstamped offline records and pre-validation blob URL return.

## Findings disproven / already fixed

ChatConsumer membership enforcement; DRF document queryset policy; newer
offline caches (pages-worker, capture, messaging-cache) — all already correct.

## Modified files (WP2.1 only)

- `documents/views.py` — CSRF exemptions removed; `DocumentAccessPolicy` guards
- `messaging/views.py` — CSRF exemption removed
- `messaging/templates/messaging/conversation_detail_refactored.html` — CSRF cookie lookup
- `posts/views.py` — sensitive logging removed; `share_id` redirect bug fixed
- `pwaninet/asgi.py` — WS stack: origin policy → constrained token → session auth
- `pwaninet/ws_security.py` — **new** origin policy + token middleware
- `pwaninet/settings/base.py` — `WS_ALLOWED_ORIGINS` setting
- `pwaninet/settings/local.py` — explicit dev WS origins
- `pwaninet/settings/production.py` — fail-closed CORS/CSRF/WS origins
- `realtime/consumers.py` — CommentConsumer auth/visibility; safe logging
- `users/views.py` — atomic recovery rate limit
- `static/js/pwanimate/offline-library.js` — fail-closed ownership, quarantine, owner-keyed blob URLs, cleanup
- `static/js/storage/indexeddb.js` — owner stamping + fail-closed reads/deletes
- `tests/wp2_1/` — **new** isolated runner, settings, isolation guard, 6 test modules, Node test, origin probe

## Test evidence

| Command | Result |
|---|---|
| `.venv/bin/python -m tests.wp2_1.run` | **42/42 OK** (121.7s, disposable Postgres) |
| `node --test tests/wp2_1/offline_library.test.mjs` | **4/4 pass** |
| Broader Node suite | **32/32 pass** |
| `manage.py check --settings=pwaninet.settings.local` | 0 issues |
| Existing Django suites | Non-green due to **pre-existing** fixture/expectation drift (documented in regression report); no WP2.1-attributable regressions found |

## Database isolation evidence

Disposable `postgres:pgvector` container per run (`wp2-1-<uuid>`), db/role
`wp2_1`, tmpfs storage; runner refuses non-disposable endpoints; isolation
module blocks external sockets/Celery/dotenv; container destroyed post-run.
No production or shared database was touched.

## Existing frontend compatibility

All audited JS/HTMX callers already send `X-CSRFToken`; the messaging template
cookie lookup was extended (not weakened) for the local cookie name. No
template/JS contract was removed. Django pages remain Django-owned; React
repo untouched.

## Remaining risks & deferred items

1. **Recovery response indistinguishability** — account-existence/2FA
   response uniformity needs a product decision; current responses may still
   distinguish states. Rate limiting is fixed. *Blocks:* nothing in WP2.2;
   *required before:* recovery flow exposed to React.
2. **WebSocket query-string tokens** — constrained but still reusable for
   Capacitor/loopback/no-Origin clients. *Assigned:* WP2.5.
3. **`innerHTML` XSS surface** — architectural; *assigned:* frontend
   hardening milestone.
4. **Pre-existing test drift** — `academic_unit` fixtures, login error
   wording, password-reset expectations, `test_uuid_lookups` discovery —
   owner follow-up; none caused by WP2.1.
5. **Offline multi-tab revocation timing** — bounded by existing broadcast;
   deeper lifecycle is WP12 scope.

## Owner-side verification commands

```sh
cd /home/zayne/projects/pwaninet
.venv/bin/python -m tests.wp2_1.run                      # full isolated suite (needs Docker)
.venv/bin/python -m tests.wp2_1.run tests.wp2_1.test_ws_security   # focused labels work too
node --test tests/wp2_1/offline_library.test.mjs
.venv/bin/python manage.py check --settings=pwaninet.settings.local
```

## Readiness for WP2.2

The `API_SECURITY_CONTRACT.md` is in force. WP2.2 may expose React-facing
contracts that satisfy §1–3 and §5–8; recovery-flow exposure must wait on the
product decision in §Remaining risks #1, and any realtime contract must respect
the WP2.5 token constraint.

**Stopping here per scope. Awaiting engineering acceptance before WP2.2.**
