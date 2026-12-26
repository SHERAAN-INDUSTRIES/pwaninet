# VREA-01 — API Contracts (Amended)

**Status:** Specification. All endpoints are proposals; nothing is implemented.

**Compatibility doctrine:** `GET /api/v1/social/feed/` remains byte-compatible for `algo` absent/`v1` (verified shape at `api_home.py:464-467`). v2 is opt-in via `algo=v2`. All new behaviour is additive.

**Delivery semantics (canonical):** the system provides **at-least-once delivery with idempotent processing**. No exactly-once guarantees are claimed across Postgres, Redis, and HTTP. Duplicates are expected, detected by `event_id` UNIQUE + `ON CONFLICT`, and harmless.

---

## 1. Endpoint inventory

| Endpoint | Method | Status | Purpose |
|---|---|---|---|
| `/api/v1/social/feed/` | GET | Existing — extend | `algo`, `session` params; v2 response adds `recs` block; v2 cursor = feed-session token |
| `/api/v1/social/feed/events/` | POST | New | Batched telemetry ingestion (client events only) |
| `/api/v1/social/feed/feedback/` | POST | New | Explicit negative feedback |
| `/api/v1/social/reels/` | GET | New | Dedicated reels stream (supersedes `media=video` semantics) |
| `/api/author-preferences/` | GET/POST/PATCH/DELETE | Existing — extend semantics | `'less'` enforced by v2 ranker |
| `/api/v1/social/users/<username>/shared-viewed/` | GET | Existing | unchanged |
| Consent endpoints | GET/PUT | New (WP-0) | `RecommendationConsent` read/update |

**Single events endpoint** for feed+reels+carousel (`surface` field distinguishes) — one contract, one rate limit, one dedupe domain.

---

## 2. `POST /api/v1/social/feed/events/` — durable ingestion (amended)

### 2.1 Request

```json
{
  "version": 1,
  "session_id": "9f1c2a4e-6b7d-4e8f-9a0b-1c2d3e4f5a6b",
  "events": [
    {
      "event_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
      "type": "watch_95",
      "post": "b7e1c2d3-…-share-uuid",
      "playback_id": "pb_01JZX…-client-uuid",
      "occurred_at": "2026-12-26T14:03:11.482Z",
      "value": 0.97,
      "surface": "reels",
      "position": 4,
      "shelf": "followed"
    }
  ]
}
```

### 2.2 Field rules (canonical — aligned to DATA-MODEL §2.1)

| Field | Rule |
|---|---|
| `version` | Integer `1`; else `400 unsupported_version` |
| `session_id` | **UUID v4, exactly 36 chars** (canonical — resolves earlier 64-vs-100 mismatch; DB `CharField(36)`). Optional for `surface` contexts that don't need it; required for watch-milestone dedupe chains |
| `playback_id` | Client-generated per playback session, ≤64 chars; required for `watch_*`/`replay`/`skip_fast`; used for milestone dedupe |
| `events` | Array **1–50** items; >50 → `400 batch_too_large`; empty → `400` |
| `event_id` | UUID; **DB-enforced idempotency key** (`PostEngagementEvent.event_id` UNIQUE) |
| `type` | Client-telemetry enum ONLY: `impression, watch_start, watch_25, watch_50, watch_95, watch_complete, replay, skip_fast, profile_tap, dwell` (DATA-MODEL §2.1a — `not_interested` removed: explicit feedback has one authoritative path, `/feed/feedback/` §3). Server-authoritative types (`like, comment, repost, share_dm, share_external, follow_from_post, not_interested, save*, hide`) submitted by client → accepted but stored `source='client'`, `metadata.derived_candidate=true`, **excluded from aggregates** |
| `post` | `share_id` UUID; resolved via `visible_posts_for` (`users/services/privacy.py:112`); invisible/unknown → that event dropped, batch continues |
| `occurred_at` | ISO-8601; clamped to `[now−24h, now+5min]`; older → dropped |
| `value` | Optional float ≥0, per-type bounds (watch_ratio ≤1.0, dwell_ms ≤3,600,000); out-of-range → clamped for ratio types, dropped for others |
| `surface` | `feed \| reels \| carousel \| profile` |
| `position`, `shelf` | Optional ints/enum strings — analytics dimensions only |

\* `save` is reserved-inactive until founder decision D12 (server Save model) — no `save` events are emitted or counted meanwhile.

### 2.3 Transport & ordering

- **Auth:** session auth via `_auth_gate` pattern (`api_home.py:13`); anonymous → 401.
- **Consent gate (WP-0 prerequisite):** user must have `RecommendationConsent.telemetry=True` and `withdrawn_at IS NULL` → else `403 telemetry_not_consented` (whole batch rejected — no partial collection for opted-out users).
- **Rate limits (canonical):** 60 batches/min/user AND 600 events/min/user via `_fixed_window_limited` (`api_playback.py:37` pattern) → `429 rate_limited` + `Retry-After`. Security counters (`recs:rate:*`) are security telemetry — exempt from recs retention.
- **Body cap:** ~64KB.
- **Self-events:** accepted, `metadata.self=true`, excluded from aggregation.
- **Ordering:** `occurred_at` semantics, `created_at` ingestion order; delayed ≤24h accepted.

### 2.4 Processing pipeline (transactional boundaries — canonical)

```
1. Envelope + per-event validation          [no DB writes]
2. Consent check                            [Redis cache 1h + DB fallback]
3. Rate-limit increment                     [Redis — security telemetry]
4. Resolve share_id→post PKs                [1 visibility-filtered IN query]
5. BEGIN;
     INSERT INTO post_engagement_event (event_id, user_id, post_id, ...)
       VALUES (...), (...), ...
       ON CONFLICT (event_id) DO NOTHING
       RETURNING event_id;                ← one statement, ≤50 rows
   COMMIT;                                   ← durability point
6. AFTER COMMIT (best-effort, never blocks response):
     Redis: session hash updates, post counters, consent cache touch
7. Return 202 {accepted, deduped, dropped} ← even if step 6 failed
```

**Step 5 is the transaction boundary — implemented as raw SQL, not `bulk_create`.** Django's `bulk_create(ignore_conflicts=True)` cannot report *which* rows were inserted, so it cannot produce accurate `accepted`/`deduped` counts. The specified mechanism is a single parameterized multi-row `INSERT ... ON CONFLICT (event_id) DO NOTHING RETURNING event_id` executed on `connection.cursor()` inside `transaction.atomic()`:

- `RETURNING` yields exactly the newly-inserted `event_id`s → `accepted = len(returned)`.
- `deduped = valid_submitted − accepted` (rows skipped by `ON CONFLICT`).
- `dropped = events filtered before insert` (schema-invalid, invisible post, cross-post `playback_id` reuse, unknown `event_type`). Playback-plausibility failures are NOT dropped — they are inserted with `metadata.suspicious` and counted in `suspicious` (DATA-MODEL §2.1b).
- The statement is atomic: any DB error rolls back the whole batch → `503 ingest_unavailable` (retryable; `event_id` dedupe makes client retry safe).
- Self-events are inserted normally with `metadata.self=true` and counted in `accepted` (they are durable rows, excluded only from aggregation).

Steps 1–4 failures → request rejected, nothing persisted (retryable or permanent per §2.5). Step 6 failures → events are durable; Redis drift repaired by `reconcile_recs_redis` (hourly Beat).

### 2.5 Failure semantics & retry classification

| Failure | HTTP | Retryable? | Recovery |
|---|---|---|---|
| Validation error (bad schema, oversized batch) | 400 | **No** — client drops/fixes | — |
| Auth failure | 401 | No (re-auth) | — |
| Consent absent | 403 | No | Client stops emitting |
| Rate limited | 429 | **Yes** — `Retry-After` | Client backs off, retains outbox |
| Postgres transaction failure (deadlock, conn loss) | 503 `ingest_unavailable` | **Yes** — client retries whole batch; `event_id` dedupe makes retry safe | `reconcile` not needed (nothing committed) |
| Commit succeeds, response lost (client timeout/disconnect) | (none received) | **Yes** — client retries same `event_id`s | Server: `deduped` count returns; zero duplicate rows |
| Commit succeeds, Redis update fails | 202 (normal) | n/a | `reconcile_recs_redis` hourly replay repairs counters/session |
| Redis unavailable at step 3 (rate limit) | 503 `ingest_unavailable` | Yes | Fail-closed on rate limit (security), but **Postgres path unaffected** |
| Redis unavailable at step 6 | 202 | n/a | Same reconcile path |
| Worker crash mid-aggregation | n/a | n/a | Watermark `(created_at,id)` unchanged → window reprocessed; window-recompute aggregation is idempotent |
| Event replay after partial failure | n/a | n/a | `event_id` dedupe + watermark → no double-count |

**Outbox evaluation (canonical decision):** a transactional outbox table (events → outbox → Redis publisher) was evaluated and **rejected for v1**: Redis state is derived/rebuildable from Postgres, so the outbox's only consumer is reconstructible state — the hourly reconcile job provides the same guarantee with less machinery. Revisit only if Redis drift proves material in WP-B metrics.

### 2.6 Response — `202 Accepted`

```json
{
  "version": 1,
  "accepted": 46,
  "deduped": 2,
  "dropped": 2,
  "suspicious": 3,
  "redis_degraded": false
}
```

- `accepted` = `event_id`s returned by `INSERT ... RETURNING` (newly persisted rows).
- `deduped` = valid events whose `event_id` already existed (`ON CONFLICT DO NOTHING` skipped them) — i.e., **previously persisted**.
- `dropped` = events **rejected without persistence**: schema-invalid, unknown `post`, post invisible via `visible_posts_for`, `playback_id` reused across posts, unknown `event_type`.
- `suspicious` = **separate informational count** of persisted rows (subset of `accepted`+`deduped`) flagged `metadata.suspicious` by playback validation (DATA-MODEL §2.1b) — they ARE stored for audit but excluded from recommendation aggregates. The three primary counts are mutually exclusive and sum to `len(events)`; `suspicious` overlaps them by design.
- `redis_degraded` = step-6 partial failure signal (informational; client need not act).

**Canonical accounting example:** batch of 50 → `accepted:46, deduped:2, dropped:2, suspicious:3` means 48 rows persisted (46 new + 2 prior), 2 rejected pre-insert, and 3 of the persisted rows carry suspicious flags excluded from aggregates.

**Retry accounting guarantee:** if the client never receives the 202 (lost response, disconnect) and resubmits the same batch, every `event_id` conflicts → response is `accepted: 0, deduped: N` — accurate, idempotent, zero duplicate rows. At-least-once delivery with DB-enforced idempotency; no exactly-once claim across Postgres/Redis/HTTP.

### 2.7 Abuse protections

- New accounts (<24h, <5 followers): events accepted but aggregation weights them 0.3× (RANKING-SPEC F3).
- Per-(user,post) event rate cap: >50 events/min on one post → excess dropped (prevents metric stuffing).
- `playback_id` must be unique per playback; reuse across posts → events dropped (replay-milestone gaming).
- **Playback validation (server-side, DATA-MODEL §2.1b — two canonical levels):** Level 1 — each failing playback is persisted with `metadata.suspicious=<reason>` and excluded from aggregates. Level 2 — if >20% of a user's playbacks in a window are suspicious, all that user's A2 watch events for the window are excluded (A1 server events unaffected). Legitimate users are never silently corrupted: exclusions are per-playback or per-user-window, never whole-account.
- Client-observed watch events are **observational telemetry, never server-authoritative** — they feed aggregates only through the A2 trust tier at reduced, capped influence (DATA-MODEL §2.1b); social mutations remain the authoritative record of likes/comments/shares.
- IP/session clustering checks deferred to security telemetry layer — not recs scope.

---

## 3. `POST /api/v1/social/feed/feedback/` — explicit feedback

```json
{
  "version": 1,
  "session_id": "…",
  "kind": "not_interested",
  "post": "…-share-uuid",
  "scope": "post | author | topic",
  "topic": "memes"
}
```

| `kind` | Canonical effect |
|---|---|
| `not_interested` | `UserNegativePreference(author or topic, source='explicit', strength=0.6)` + `not_interested` event (`source='server'`) |
| `see_less_topic` | `UserNegativePreference(kind='topic', strength=0.6, source='explicit')` |
| `see_none_author` | delegates to `set_author_preference(..., 'none')` (`author_preference_service.py:6`) — no duplicate logic |
| `less_like_author` | sets `AuthorPreference='less'` → canonical penalty **0.5** (RANKING-SPEC F8) |
| `undo` | removes weakest matching implicit negative / resets preference to `normal` |

Response: `200 {status:'success', applied:{…}}` — mirrors `post-actions.ts` result style.

---

## 4. Server-authoritative event emission (canonical)

Social mutations emit `PostEngagementEvent` rows **server-side** (`source='server'`) inside the existing mutation paths — a successful like/comment/repost/share/follow/hide **never depends on a browser telemetry request**:

| Mutation | Emission point | Event |
|---|---|---|
| Like | `toggle_like` success (`posts/views.py:1297`) | `like` |
| Comment | comment create path (`posts/views.py:1268`) / `Comment` post_save | `comment` |
| Repost | `Repost`/`Post.repost_of` save (`posts/signals.py:108,216`) | `repost` |
| DM share | `share_post_view` with `shared_to` (`posts/views.py:1446`) | `share_dm` |
| External share | share with `shared_link` | `share_external` |
| Hide | `hide_post` (`hide_service.py:5`) | `hide` |
| Follow-from-post | follow endpoint when post context attributable | `follow_from_post` |
| Save | **Reserved-inactive until founder approves D12 (server Save model)** — currently client-localStorage (`saved-posts.ts`); no `save` events are emitted or counted meanwhile | `save` |

Server emission is best-effort post-commit (event insert failure must not fail the mutation — logged + retried by reconcile sweep over Like/Comment/Repost/SharedPost deltas; **the social object is the source of truth**, events are derived analytics).

---

## 5. `GET /api/v1/social/feed/` — v2 contract (amended)

### 5.1 Request params

| Param | Values | Default | Notes |
|---|---|---|---|
| `algo` | `v1` \| `v2` | `v1` until experiment ramps | Opt-in; WP-G assigns server-side |
| `session` | UUID | — | Browser session ID for `M_session`; header `X-Recs-Session` alternative |
| `cursor` | string | — | **v2: feed-session token** (below); v1: legacy 4-key cursor |

### 5.2 Feed-session cursor (canonical — stable pagination)

- Format: `v2|{feed_sid}|{offset}|{config_version}` — **HMAC-signed** with `settings.SECRET_KEY`; tamper → `400 invalid_cursor`.
- First page (`algo=v2`, no cursor): server creates `FeedSession` (DATA-MODEL §2.11) — materialised ordered candidate IDs (≤300), `expires_at=+30min` sliding (max 2h absolute).
- Subsequent pages: slice IDs `[offset:offset+limit×3]` → revalidate visibility (`visible_posts_for` + hidden/deleted) → compose → emit next offset.
- `config_version` mismatch or expired/missing session → `400 feed_session_expired` → client resets feed (existing `cursorReset` pattern `home-view.tsx:108-125`).
- `has_more=false` at list end; server may return `new_feed_sid` hint for seamless continuation.
- v1 cursor + `algo=v2` (or vice versa) → `400 invalid_cursor`.

### 5.3 Response

```json
{
  "version": 1,
  "account_id": "…",
  "results": [ /* serialize_post shape, unchanged */ ],
  "reels_carousel": [ /* ranked in v2 */ ],
  "next_cursor": "v2|…",
  "has_more": true,
  "feed_session": "…uuid…",
  "recs": {
    "algo": "v2",
    "config_version": "2026-12-26.1",
    "shelves": {"followed": 7, "discovery": 2, "freshness": 1},
    "exploration_quota": 0.2
  }
}
```

Per-post additive `recs` block: `{score, shelf, reasons[]}` — template-generated coarse explanations only; never raw affinities or other users' data.

### 5.4 `GET /api/v1/social/reels/`

Same envelope; params `cursor` (reels feed-session token), `post` (seed lookup), `after`. Results = reels only (`is_reel` DB-enforced — fixes verified defect). `recs.shelf` ∈ `test|promote|saturated`. `reels_carousel` omitted.

---

## 6. Consent endpoints (WP-0 prerequisite — before any telemetry)

| Endpoint | Method | Contract |
|---|---|---|
| `/api/v1/social/privacy/recommendations/` | GET | `{telemetry: bool, policy_version, consented_at, withdrawn_at}` |
| same | PUT | `{telemetry: bool, policy_version}` → sets/clears consent; withdrawal enqueues `purge_user_telemetry` (DATA-MODEL §4.2) |

Withdrawal is effective **immediately** at the ingest boundary (consent checked per batch, 1h Redis cache invalidated on change).

---

## 7. Error catalog (canonical)

| Status | Code | Meaning |
|---|---|---|
| 400 | `unsupported_version` | `version != 1` |
| 400 | `batch_too_large` | >50 events |
| 400 | `invalid_cursor` | malformed/tampered/cross-algo cursor |
| 400 | `feed_session_expired` | feed-session token stale/missing/config mismatch |
| 401 | `authentication` | `_auth_gate` |
| 403 | `telemetry_not_consented` | events batch for opted-out user |
| 404 | `not_found` | single-post lookup miss |
| 429 | `rate_limited` | flood; `Retry-After` header |
| 503 | `ingest_unavailable` | Postgres/Redis infra failure — retryable |

---

## 8. Frontend integration (canonical emit points)

New module `src/features/social-home/recommendation-events.ts`: session ID (`sessionStorage` UUID v4), `playback_id` per media element mount, queue, batch flush (20 events/10s), `keepalive` + `sendBeacon` on `pagehide`, IndexedDB outbox (cap 500 FIFO), total try/catch isolation, **consent check before first emit** (GET privacy endpoint cached).

| File | Integration | Events |
|---|---|---|
| `post-card.tsx` | IntersectionObserver ≥50%/1s | `impression`, `dwell` |
| `video-player.tsx` | `onPlay/onPause/onTimeUpdate` (`:396-434`), `duration` (`:431`) | `watch_start/25/50/95/complete`, `replay`, `skip_fast` |
| `fullscreen-reel.tsx` | `position`/`duration` (`:576-592`), `onActiveChange`, double-tap like | watch milestones, `skip_fast` on swipe <10%, `replay` |
| `share-ui.tsx`/`share-targets.tsx` | share completion | `share_dm`/`share_external` (client telemetry; server event is authoritative) |
| `comment-system.tsx`/`post-actions.ts` | mutation success | like/comment/repost/hide → **server events only**; client may send corroborating telemetry (non-counted) |
| `home-view.tsx`/`reels-page.tsx` | fetch wrappers | pass `session`, `algo`; handle `feed_session_expired` via existing reset |
| `feed.ts` | `FeedQuery` | add `algo`, `session`; parse `recs`/`feed_session` |
| Settings UI | privacy toggle | consent GET/PUT |

---

## 9. Compatibility checklist

- [ ] `GET /feed/` without `algo` → byte-identical v1 shape.
- [ ] Legacy cursor valid only with v1; v2 token only with v2; cross-use → 400.
- [ ] `media=video`, `post=`, `after=` unchanged.
- [ ] `serialize_post` unchanged; v2 additions only inside `recs`/`feed_session` keys.
- [ ] Django template feed (`posts/views.py` + templates) untouched.
- [ ] `AuthorPreference` API unchanged; `'less'` enforcement is ranker-internal.
- [ ] Mobile/Capacitor: plain HTTPS — no native bridge.

---

*End of API contracts. Roadmap in `VREA-01-IMPLEMENTATION-ROADMAP.md`.*
