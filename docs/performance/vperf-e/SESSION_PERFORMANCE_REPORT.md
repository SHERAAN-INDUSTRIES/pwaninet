# VPERF-E4 — Session Endpoint Performance Report

Endpoint: `GET /api/v1/auth/session/` → `users/api_auth.py::auth_session`
→ `_session_state` → `_session_payload`.

## Composition (measured, 4 queries per call)

| # | Query | Source | Necessity |
|---|---|---|---|
| 1 | `django_session` SELECT by `session_key` | `SessionMiddleware` — **DB-backed session engine** (no `SESSION_ENGINE` override anywhere; default `db`) | required for auth |
| 2 | `users_user` full-row SELECT | `AuthenticationMiddleware`/`get_user` | required |
| 3 | `users_deviceaccount` by `(user_id, session_key)` | `BlockedDeviceMiddleware` — device-block enforcement on every authenticated request | security check |
| 4 | `users_heroshowcaseset ... ORDER BY '?' LIMIT 1` | `_branding_payload()` — random active hero set for login-page branding, **on every session call including authenticated ones** | branding only |

Measured: ~12 ms wall in-process, ~44–78 ms uvicorn warm, ~90 ms via nginx,
~0.5 s edge (WAN-dominated).

## Findings

1. **The endpoint is already cheap server-side.** 4 indexed queries, ~5 ms
   SQL. The VPERF-00 ~1.3 s figure was WAN latency + cold conditions, not
   Django execution.
2. **`ORDER BY '?'` hero query is uncached** and runs for anonymous,
   challenge-pending *and* authenticated callers — authenticated API
   clients never render the branding payload. Candidates: (a) cache the
   resolved branding dict in LocMemCache with a bounded TTL (hero sets are
   admin-managed, change rarely — invalidate on `HeroShowcaseSet` save via
   signal or accept TTL staleness ≤300 s); (b) skip branding entirely for
   authenticated sessions if the React client doesn't consume it (verify
   with VPERF-B — contract change, needs coordination).
3. **DB session engine**: every authenticated request across the whole API
   pays one `django_session` read (~1 ms on this dataset). `cached_db`
   would move that read to LocMemCache/Redis — measurable gain is small
   (~1–3 ms/request) because the query is a PK lookup. Risks: cache
   coherence on logout/session flush (cached_db does clear on
   save/delete), worker restarts (LocMemCache loses sessions → mass
   logout; DB remains source of truth only if engine stays db or cache is
   shared). **Recommendation: not worth it for hosted_dev single-worker +
   LocMemCache** — a LocMemCache-backed `cached_db` would log everyone out
   on every backend restart, which is *worse* for the deploy-restart
   scenario VPERF-H just improved. If Redis-backed `cached_db` is ever
   wanted, it requires the shared-cache decision in WP-E5 first.
4. **BlockedDeviceMiddleware query** is per-request by design (revocation
   timeliness); ~1 ms indexed. Leave as-is — caching it would weaken
   block enforcement.
5. **Middleware chain**: 18 layers; session endpoint pays Session + Auth +
   BlockedDevice + UserActivity(cache) + watchdog(lock file) + maintenance
   (cache) ≈ the 30–50 ms gap between view time and uvicorn TTFB.
   `PERFORMANCE_TIMING_ENABLED` env exists for opt-in Server-Timing
   diagnostics — recommend using it during before/after measurement rather
   than adding permanent instrumentation.

## Target assessment

Mission target: session <300 ms p75 warm. **Server-side already meets it**
(~90 ms nginx hop). **Edge cannot meet it** while Cloudflare path RTT is
~450 ms — one round trip alone exceeds the budget. Honest report: the
achievable target is <100 ms server-side; edge p75 ~500 ms is a network
floor unless responses become edge-cacheable (they must not — session state
is per-cookie; `private, no-store` is correct).

## Proposed changes (pending approval)

1. Cache `_branding_payload()` result (LocMemCache, TTL 300 s, key includes
   contract version). ~1 query + random-sort eliminated per call.
2. Optional (coordinate VPERF-B): omit `branding` for authenticated
   session responses if unused — saves the query entirely on the hot path.
3. No session-engine change. Document decision rationale above.
