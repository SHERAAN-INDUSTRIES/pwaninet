# VREA-01 — API Contracts

**Status:** Specification. All endpoints are proposals; nothing here is implemented.

**Compatibility doctrine:** the existing feed contract (`GET /api/v1/social/feed/` → `{version, account_id, results, reels_carousel?, next_cursor, has_more}`, `api_home.py:464-467`) remains **byte-compatible** for `algo` absent/`v1`. v2 is opt-in and additive.

---

## 1. Endpoint inventory

| Endpoint | Method | Status | Purpose |
|---|---|---|---|
| `/api/v1/social/feed/` | GET | **Existing — extend** | Add optional `algo`, `session` params; v2 response adds optional `recs` metadata block |
| `/api/v1/social/feed/events/` | POST | **New** | Batched behavioural event ingestion |
| `/api/v1/social/feed/feedback/` | POST | **New** | Explicit negative feedback (not_interested, see-less-topic) |
| `/api/v1/social/reels/` | GET | **New** | Dedicated reels stream (replaces `media=video` semantics over time) |
| `/api/v1/social/reels/events/` | POST | **New** (or reuse feed/events with `surface='reels'`) | Reels-specific events — recommend **reuse** with surface tag |
| `/api/author-preferences/` | GET/POST/PATCH/DELETE | **Existing — extend semantics** | `'less'` now enforced by ranker (was dead) |
| `/api/v1/social/users/<username>/shared-viewed/` | GET | Existing | unchanged |

Recommendation: **one events endpoint** for feed+reels (`surface` field distinguishes) — fewer contracts, shared rate limit, shared dedupe. Reels get a dedicated *read* endpoint because its ranking/pagination differs.

---

## 2. `POST /api/v1/social/feed/events/` — event ingestion

### Request

```json
{
  "version": 1,
  "session_id": "9f1c2a4e-…-uuid",
  "events": [
    {
      "event_id": "3fa85f64-…-uuid",
      "type": "watch_95",
      "post": "b7e1…-share-uuid",
      "occurred_at": "2026-12-26T14:03:11.482Z",
      "value": 0.97,
      "surface": "reels",
      "position": 4,
      "shelf": "followed"
    },
    {
      "event_id": "8ad2…-uuid",
      "type": "impression",
      "post": "c41e…-share-uuid",
      "occurred_at": "2026-12-26T14:03:09.100Z",
      "surface": "feed",
      "position": 7
    }
  ]
}
```

### Field rules

| Field | Rule |
|---|---|
| `version` | Must be `1`; else 400 `unsupported_version` |
| `session_id` | UUID v4, client-generated; server stores opaque. Max 100 chars |
| `events` | Array, **1–50 items**; empty → 400; >50 → 400 `batch_too_large` |
| `event_id` | UUID; **idempotency key** — Redis `SET recs:evt:{id} NX EX 86400`; duplicates silently dropped (counted in `deduped`) |
| `type` | Enum: `impression, watch_start, watch_25, watch_50, watch_95, watch_complete, replay, skip_fast, like, comment, repost, share_dm, share_external, save, profile_tap, follow_from_post, hide, not_interested, send_in_chat` |
| `post` | Post `share_id` (UUID) — resolved server-side; unknown/invisible → event dropped individually (not whole batch) |
| `occurred_at` | ISO-8601; clamped to `[now−24h, now+5min]`; malformed → drop event |
| `value` | Optional float ≥0; per-type semantics (watch_ratio 0–1, dwell_ms, etc.); out-of-range → clamp or drop per type spec |
| `surface` | `feed | reels | carousel | profile` — analytics dimension |
| `position`, `shelf` | Optional ints/strings for composition analytics |

### Validation & security

- Auth: session auth via `_auth_gate` pattern (`api_home.py:13,404`); anonymous → 401.
- **Authorization:** `post` must be visible to user via `visible_posts_for` (`users/services/privacy.py:112`) — invisible post events dropped silently (no oracle).
- **Self-events:** events where `post.author == user` accepted but flagged `self=true` in metadata; excluded from affinity aggregation (prevents self-inflation).
- **Rate limit:** `_fixed_window_limited` pattern (`api_playback.py:37-44`): e.g. 60 batches/min/user + 500 events/min/user → 429 `rate_limited` with `Retry-After`.
- **Size:** request body cap ~64KB (50 events × ~400B).
- **No PII in events:** no free text, no IP stored on event row (rate-limit keys may use existing mechanisms).

### Response — `202 Accepted`

```json
{
  "version": 1,
  "accepted": 48,
  "deduped": 2,
  "dropped": 0,
  "retry_after_ms": null
}
```

Partial success is normal (per-event drops). `dropped` counts invalid/invisible; `deduped` counts `event_id` collisions.

### Processing (server, synchronous hot path ≤50ms target)

1. Validate envelope + per-event schema.
2. Dedupe via Redis `SET NX EX`.
3. Resolve `share_id`→post PK in one `IN` query (visibility-filtered).
4. `bulk_create` `PostEngagementEvent` rows (batch ≤500).
5. Redis updates: `HINCRBY recs:session:{uid}:{sid}` topic/author counters; `HINCRBY recs:post:{id}:counters` per-type 24h counters; `INCR` rate-limit keys.
6. Return 202. Aggregation to Postgres affinity tables is **asynchronous** (Celery) — never blocks ingest.

### Failure semantics

- Client retries are safe (idempotent `event_id`).
- Server 5xx → client keeps events in outbox, retries with backoff.
- `occurred_at` drift >24h → dropped (stale events can't poison aggregates).

---

## 3. `POST /api/v1/social/feed/feedback/` — explicit feedback

```json
{
  "version": 1,
  "session_id": "…",
  "kind": "not_interested",
  "post": "…-share-uuid",
  "scope": "post | author | topic",
  "topic": "dance"            // required when scope=topic
}
```

| `kind` | Effect |
|---|---|
| `not_interested` | `UserNegativePreference(kind=author or topic, source=implicit→explicit on repeat)`; emits `not_interested` event; if scope=author and user picks "see less" → also `AuthorPreference='less'` |
| `see_less_topic` | `UserNegativePreference(kind=topic, strength=0.6, source=explicit)` |
| `see_none_author` | delegates to existing `set_author_preference(..., 'none')` (`author_preference_service.py:6`) — **no duplicate logic** |
| `undo` | Removes weakest matching implicit negative / resets preference to `normal` |

Response: `200 {status:'success', applied: {...}}` mirroring existing mutation style (`post-actions.ts` `LikeResult`).

---

## 4. Events derived from existing mutations

Like/comment/repost/hide already have endpoints. Two options:

- **A (recommended):** client emits corresponding `type` events through `/feed/events/` *in addition* to calling the existing endpoints — single pipeline, no backend changes to mutation views.
- **B:** backend emits events server-side in `post_save` signals (`posts/signals.py` already fires notification events at `:20,108,158`) — more reliable (can't be blocked) but duplicates client events → dedupe by `(user, post, type, minute-bucket)` server-side.

**Decision D6:** implement A first (simpler, client already knows context like `surface`/`position`); add B later for like/comment/repost as authoritative backup with dedupe.

---

## 5. `GET /api/v1/social/feed/` — v2 contract

### Request (all new params optional)

| Param | Values | Default | Notes |
|---|---|---|---|
| `algo` | `v1` \| `v2` | `v1` (until experiment ramps) | Explicit opt-in; experiment assigns via cookie/header later |
| `session` | UUID | — | Session ID for session-boost; falls back to `X-Recs-Session` header |
| `cursor` | string | — | **v2 cursor** when `algo=v2` (different encoding — see below) |
| `media`, `post`, `after` | existing | — | Unchanged semantics; `media=video` deprecated in favour of `/reels/` but still works |

### Response — additive `recs` block (only when `algo=v2`)

```json
{
  "version": 1,
  "account_id": "…",
  "results": [ /* identical serialize_post shape */ ],
  "reels_carousel": [ /* now ranked, not recency */ ],
  "next_cursor": "v2|…",
  "has_more": true,
  "recs": {
    "algo": "v2",
    "config_version": "2026-12-26.1",
    "shelves": {"followed": 7, "discovery": 2, "freshness": 1},
    "exploration_quota": 0.2
  }
}
```

`results[]` items gain **optional** fields (additive, safe for existing clients):

```json
{
  "…existing fields…": "…",
  "recs": {
    "score": 0.83,
    "shelf": "followed",
    "reasons": ["Because you follow @ada", "Popular in Computer Science"]
  }
}
```

`reasons` are **template-generated from feature contributions**, never expose raw scores/affinities of other users — keep to IG-style coarse explanations.

### Cursor v2

`v2|{score_bits}|{created_at_ts}|{id}` — same 3-part keyset pattern, prefixed for format detection. Server rejects `v1` cursor with `algo=v2` (and vice versa) → `400 invalid_cursor` (existing pattern, `api_home.py:430-437`).

### `GET /api/v1/social/reels/` — dedicated reels stream

Same envelope as feed; params: `cursor`, `post` (seed lookup — **replaces** `/reels/:id` seed path over time), `after`. Response `results` are reel posts only (`is_reel` enforced server-side — fixes verified defect). `reels_carousel` omitted. `recs.shelf` values: `test | promote | saturated`.

---

## 6. Frontend integration points (React)

New module: `src/features/social-home/recommendation-events.ts` (single emitter, queue, session ID). All emission is **fire-and-forget** — recommendation UX must never block on telemetry.

| File | Integration | Events emitted |
|---|---|---|
| `post-card.tsx` | IntersectionObserver ≥50% visible 1s (new small observer; `video-player.tsx:251` pattern reusable) | `impression` (+`dwell_ms` on exit) |
| `video-player.tsx` | `onPlay`/`onPause`/`onTimeUpdate` (`:396-434`), `duration` (`:431`) | `watch_start`, `watch_25/50/95/complete` (threshold crossings), `skip_fast` (pause<2s after autoplay then scroll away) |
| `fullscreen-reel.tsx` | `position`/`duration` (`:576-592`), `onActiveChange` (`reels-page.tsx:144`), double-tap like (`:717`) | watch milestones, `skip_fast` on swipe-away <10%, `replay` on loop, `like` |
| `share-ui.tsx` / `share-targets.tsx` | share completion callbacks | `share_dm`, `share_external`, `send_in_chat` |
| `comment-system.tsx` / `post-actions.ts` | after successful like/comment/repost/hide | corresponding event types (Option A, §4) |
| `home-view.tsx` / `reels-page.tsx` | feed/reels fetch wrappers | pass `session` + `algo` params; `shelf` prop drilling for analytics |
| `feed.ts` | `readFeed`/`readReelFeed` | add optional `{algo, session}` to `FeedQuery` (`feed.ts:113-121`) |

**Session ID:** `sessionStorage.getItem('recs:sid') ?? crypto.randomUUID()` — per-tab, cleared on tab close. Sent as `session` param and in every event batch.

**Transport:**
- Batch flush: 20 events or 10s, whichever first.
- `fetch(..., {keepalive: true})` for flushes; `navigator.sendBeacon` fallback on `pagehide`/`visibilitychange=hidden`.
- Offline: queue persists to IndexedDB (small outbox, cap 500 events, FIFO drop); replay on `online` event. The app already has offline infrastructure (`features/offline-media`) — reuse patterns, not necessarily the same store.
- **Telemetry must never throw into UI paths** — emitter wraps everything in try/catch, drops on failure.

---

## 7. Error catalog

| Status | Code | Meaning |
|---|---|---|
| 400 | `unsupported_version` | `version != 1` |
| 400 | `batch_too_large` | >50 events |
| 400 | `invalid_cursor` | cursor/algo mismatch or malformed (existing convention) |
| 401 | `authentication` | `_auth_gate` (existing) |
| 429 | `rate_limited` | event/feedback flood; `Retry-After` header |
| 404 | `not_found` | single-post lookup miss (existing) |

---

## 8. Compatibility checklist

- [ ] `GET /feed/` without `algo` returns byte-identical shape (v1 path untouched).
- [ ] Existing `cursor` values remain valid for v1; v2 cursors rejected on v1 and vice versa.
- [ ] `media=video`, `post=`, `after=` semantics unchanged.
- [ ] `serialize_post` output unchanged for v1; v2 additions are additive-only inside `recs` key.
- [ ] Django template (legacy) feed unaffected — it uses `posts/views.py` + templates, separate path (`posts/urls.py`).
- [ ] `AuthorPreference` API contract unchanged; `'less'` enforcement is ranker-internal.
- [ ] Mobile/Capacitor clients: events endpoint is plain HTTPS POST — no native bridge needed.

---

*End of API contracts. Roadmap in `VREA-01-IMPLEMENTATION-ROADMAP.md`.*
