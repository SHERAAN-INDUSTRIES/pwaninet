# WP2.1 — Security Regression Test Report

All commands executed in `/home/zayne/projects/pwaninet` on the WP2.1 working
tree. No production services, databases, Redis instances, or credentials were
used.

## Isolated WP2.1 suite (authoritative)

```sh
.venv/bin/python -m tests.wp2_1.run
```

- **Result: 42 tests, OK** (121.7s), disposable `postgres:pgvector` container
  `wp2-1-<uuid>`, database `wp2_1`, tmpfs storage, destroyed after run.
- Isolation guards active: external sockets, Celery dispatch, dotenv loading,
  and non-disposable PostgreSQL endpoints blocked (`tests/wp2_1/isolation.py`).
- "WP2.1 blocked external socket" log lines during WS tests are the guard
  working — presence/Redis calls are refused and consumers degrade gracefully.

### Coverage by file

| Test module | Cases |
|---|---|
| `test_csrf_and_document_access.py` | Valid/invalid/missing CSRF on bookmark, rate, share; stats GET-only; anonymous denial; owner/unrelated/anonymous/staff/eligible/ineligible/revoked actor matrix against `DocumentAccessPolicy`; no side effects after rejection |
| `test_messaging_csrf.py` | Conversation create with/without/invalid CSRF; anonymous denial; membership scoping |
| `test_recovery.py` | Atomic fixed-window rate limit (10 allowed, 11th → 429); non-existent account path; IP-keyed counter `vasto:ratelimit:pwidentify:<ip>` |
| `test_sensitive_logging.py` | Post create/share and realtime paths emit no request bodies, file payloads, response data, message contents, usernames-as-targets, or tokens in captured logs |
| `test_ws_security.py` | Approved/denied/malformed WS origins (close before auth); anonymous/non-member/revoked-membership chat denial; invalid token; cross-account event isolation; CommentConsumer post resolution + `visible_posts_for` parity |
| `test_origin_settings.py` | Production CORS/CSRF/WS lists contain no loopback/private-IP/tunnel origins; `capacitor://localhost` classified as native; local dev origins preserved |
| `offline_library.test.mjs` (Node) | Missing-owner fail-closed; owner-only visibility + foreign/unstamped quarantine; blob-URL cache isolation across account switch; `clearAll` purge — **4/4 pass** |

## Supporting checks

```sh
node --test tests/wp2_1/offline_library.test.mjs   # 4/4 pass
node --check static/js/pwanimate/offline-library.js # syntax OK
node --check static/js/storage/indexeddb.js         # syntax OK
.venv/bin/python manage.py check --settings=pwaninet.settings.local  # 0 issues
```

Broader Node suite (navigation/calling/offline harness): **32/32 pass**.

## Existing-suite results (non-WP2.1 labels)

Relevant existing Django tests were run where feasible. Failures observed are
**pre-existing or harness-compatibility issues, not WP2.1 regressions**:

| Area | Observation | Classification |
|---|---|---|
| `posts` document-engagement tests | Fixtures pass removed `academic_unit=` kwarg to `Document.objects.create()` | Pre-existing test/model drift; unrelated to WP2.1 diffs |
| `users` password-reset tests | Older expectations (5 attempts/302) vs. intentional WP2.1 semantics (10 attempts/429 on 11th) | Intentional behavior change — test expectations need owner update, documented in acceptance report |
| Login enumeration tests | Template renders `login_error_message` wording that differs from older assertion string | Pre-existing template/test drift |
| `posts.tests.test_uuid_lookups` | Module exists as `posts/test_uuid_lookups.py` but is not discovered as `posts.tests.test_uuid_lookups` | Pre-existing test-layout issue |
| KLIPY setting | `KLIPY_API_BASE_URL` absent from isolated settings | Harness gap — added to `tests/wp2_1/settings.py`; not a product defect |
| Template context | `app_version` and context processors required by production templates | Harness gap — added to isolated settings |
| Async executor DB connections | Stray connections blocked test-DB teardown | Harness issue — runner now terminates stray backends before destroy |

No WP2.1 change was observed to break a previously passing existing test;
every failure above reproduces on the pre-remediation tree or is a fixture/
expectation drift documented for owner follow-up.

## What was NOT verified (honest limits)

- No production deployment, real Redis, real object storage, or live WebSocket
  server was exercised — realtime tests use the in-process Channels layer.
- Browser click-through of every changed JS caller was not re-run under
  Playwright; callers were verified by source audit (all send `X-CSRFToken`).
- The dormant `storage/indexeddb.js` path has no live caller in the audited
  bundle; its hardening is verified by inspection + syntax check, not runtime.
- Spark/SALS persistent-memory and SALS regression boundaries were not
  re-run end-to-end; WP2.1 touched no Spark/SALS code paths.
- These are isolated regression results — **not** a production security
  certification.
