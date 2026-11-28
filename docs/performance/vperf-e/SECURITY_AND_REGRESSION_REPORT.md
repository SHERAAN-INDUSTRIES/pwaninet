# VPERF-E — Security & Regression Analysis (pre-implementation)

Scope: proposed WP-E2/E3/E4/E5 changes. No code changed yet; this document
records the security invariants each change must preserve and the regression
surface.

## Invariants that must not regress

### Authorization & visibility

- `visible_posts_for()` is the single feed-visibility authority (public /
  authenticated / followers / own / group-member / everyone-group, minus
  blocks and hidden authors). Feed batching MUST apply the identical filter
  to repost sources — a batched `pk__in` fetch through the same function
  preserves semantics; bypassing it (e.g., `Post.objects.filter`) would be
  a privacy regression. Explicit test required.
- `_auth_gate` (pending-2FA check **before** auth check) guards every
  `/api/v1/bootstrap/*` endpoint. Any new sectioned endpoint reuses it
  unchanged; no section may be served to anonymous or challenge-pending
  sessions.
- `protected_file` media transport keeps per-request authorization,
  `Vary: Cookie`, `private` cache directives. VPERF-D owns media
  serializers; VPERF-E does not change media authorization.
- No caching of authorization decisions: cached sections are post-gate
  payloads only; `_auth_gate` and `request.user` checks stay per-request.

### Session & auth

- `__Host-` cookie discipline, Secure/HttpOnly/SameSite=Lax, CSRF on unsafe
  requests — untouched by proposals.
- `BlockedDeviceMiddleware` stays per-request (no caching of the
  device-block check) — revocation timeliness preserved.
- No `SESSION_ENGINE` change recommended (see SESSION_PERFORMANCE_REPORT);
  DB sessions preserve revocation/expiration semantics exactly.
- If branding payload is cached: it contains only public hero media URLs —
  no user data — so caching is safe; still keyed without user identity.

### Cache isolation

- All proposed cache keys are either global-user-independent (release
  scalars — existing pattern) or scoped by `user.pk` / account id.
- No cross-account leakage: recommendation/unread/branding caches never
  mix users; reels carousel key already includes user id.
- LocMemCache is per-process — worker restart wipes it (fail-safe: recompute).
- No `public` cache directives introduced; all API responses remain
  `private, no-store` + `Vary: Cookie`.

## Regression surface by change

| Change | Risk | Mitigation |
|---|---|---|
| Feed batching (E2) | repost source visibility widening; like-flag divergence between wrapper and source posts; image order/cap drift; repost-header ordering differences | identical `visible_posts_for` batch; dual-id like sets; `order_by('order')` + `[:15]` preserved; dedicated regression tests (see FEED_QUERY_OPTIMIZATION_REPORT §Test plan) |
| Bootstrap sections (E3) | legacy consumers of `/bootstrap/` break if envelope changes | additive-only; existing endpoint byte-compatible; new endpoints opt-in |
| Cached explore_groups/unread extras | stale counters/recommendations | bounded TTL ≤300 s; existing invalidation hooks reused |
| Branding cache (E4) | stale hero imagery after admin change | TTL-bounded; optional save-signal invalidation |
| Serializer replacement for messaging list | payload shape drift vs Django templates/React | additive endpoint (`/messaging/v1/react/`); keep field names identical; contract test comparing old vs new payload on fixture data |
| Any index/migration (E6) | write overhead, migration risk on shared DB | none proposed now; separate approval + EXPLAIN evidence required |

## Things explicitly NOT changing

- Feed ordering keys (`priority_tier, engagement_score, created_at, id`)
  and cursor format.
- Repost banner semantics (`get_repost_header_info` Option-A rules).
- Response contracts/versions (`version: 1` envelopes).
- Rate limits, CSRF, CORS, security middleware.
- Celery/broker/worker topology (WP-E7 conclusion: no change justified).

## Verification plan (WP-E8)

- Django test suite subsets: posts API tests, auth API tests
  (`tests/wp2_2/`), bootstrap contract tests, messaging react-api tests,
  groups API tests, documents API tests.
- New `assertNumQueries` regression tests for feed (and spark-convos /
  repository-home if those fixes are approved).
- Manual: anonymous + authenticated + 2FA-pending session checks on every
  touched endpoint; blocked-user feed visibility; private/group posts.
- Before/after measurement on identical data (BACKEND_BASELINE harness).
