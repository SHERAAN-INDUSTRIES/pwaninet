# VREA-01 — Recommendation & Personalisation Architecture

**Status:** Specification (read-only audit + design). No implementation authorised.
**Scope:** Vasto Feed (`/api/v1/social/feed/`) and Vasto Reels (`/reels/:id`, `media=video` stream).
**Companion documents:** `VREA-01-DATA-MODEL.md`, `VREA-01-RANKING-SPEC.md`, `VREA-01-API-CONTRACTS.md`, `VREA-01-IMPLEMENTATION-ROADMAP.md`, `VREA-01-RESEARCH-REFERENCES.md`, `VREA-01-EXECUTIVE-REPORT.md`.

---

## 1. Verified current state

All claims below were verified against source. File references use `repo/path:line`.

### 1.1 Feed pipeline

| Stage | Location | Behaviour |
|---|---|---|
| HTTP entry | `pwaninet/posts/api_home.py:402` (`home_feed`) | Auth gate, cursor validation, optional `post`/`after`/`media=video` params |
| Ranking orchestration | `pwaninet/posts/services/feed_service.py:63` (`get_ranked_feed`) | Resolves following/group IDs, applies keyset cursor over 4 sort keys |
| Candidate + score SQL | `pwaninet/posts/queries/feed_queries.py:18` (`get_prioritized_feed_queryset`) | Single annotated queryset; ordering at line 104 |
| Serialization | `pwaninet/posts/api_home.py:301` (`serialize_post`) | Batched context at `_feed_context` (line 119) — already N+1 conscious |

**Ranking expression (verified, `feed_queries.py:75-104`):**

```
ORDER BY -priority_tier, -engagement_score, -created_at, -id

priority_tier = 100 followed author | 80 member group | 70 same course+year
              | 50 same course | 40 same year | 20 default
engagement_score = likes*1.0 + comments*2.0 + reposts*3.0
                 + author_affinity (flat +30 iff followed — dead code,
                   see §1.3) + recency_score (step function: 50/40/30/20/10/5)
```

- Counts are live `Count()` annotations per request — correct but expensive at scale.
- `recency_score` is a 6-bucket step function, not a decay curve.
- Cursor pagination encodes all four sort keys (`feed_service.py:30-60`) — correct keyset pagination, stable under concurrent writes.

**Candidate pool (`feed_queries.py:27-47`):** followed authors OR reposts-by-followed, ANDed with group membership rules; OR'd with a broad seed branch (own posts + all `PUBLIC`/`AUTHENTICATED` posts + `post_visibility='everyone'` group posts); OR'd with member-group, same-course, same-year clauses. Exclusions: `HiddenPost`, `HiddenAuthor`, blocks via `visible_posts_for` (`users/services/privacy.py:112`).

### 1.2 Reels pipeline

| Surface | Location | Behaviour |
|---|---|---|
| Feed carousel | `feed_service.py:151` (`get_reels_carousel`) | Latest 40 video posts, Python-side `is_reel` filter, 120s cache — **no ranking** |
| Reels route stream | `api_home.py:449` + `feed_service.py:107` | Same ranked queryset + `video_status=READY` filter — **inherits feed scoring, not reel scoring** |
| `is_reel` detection | `posts/models.py:224` | Height>width, `post_type`, or filename heuristics — property, not indexed |
| `/reels/:id` seed | `api_home.py:419` | Single-post lookup by `share_id` |

**Verified defect:** `media=video` filters only `video_status=READY` (`feed_service.py:108-111`); `is_reel` is not enforced in the stream, so landscape videos can enter `/reels`.

### 1.3 Confirmed defects and gaps

1. **Zero behavioural telemetry.** No impression, view, watch-time, skip, or share-to-DM events exist anywhere in the stack. Ranking cannot observe the strongest prediction signals.
2. **`author_affinity` is dead code** (`feed_queries.py:68-72,101`): +30 applies uniformly to every followed author inside tier 100 where it cannot differentiate; non-followed candidates never reach the comparison.
3. **`AuthorPreference='less'` unenforced** (`posts/models.py:817`, `author_preference_service.py:53-68`): stored and exposed via `/api/author-preferences/`, but `get_prioritized_feed_queryset` never reads it. Only `'none'` (synced to `HiddenAuthor` at `author_preference_service.py:29-32`) is enforced.
4. **Lifetime engagement, no velocity.** All-time counts let stale viral posts dominate within a tier.
5. **No exploration.** Non-followed content sits at tier 20 beneath every followed post; no discovery quota, no fresh-creator lane.
6. **No diversity rules.** No cap on consecutive same-author posts, repeated topics, or repost chains.
7. **Nondeterministic composition.** `reels_carousel_index` hardcoded (3/5) and `suggestion_index = random.randint(2,6)` (`feed_service.py:258,262,270`) — feed layout varies per request.
8. **Reels have no dedicated ranker** — see §1.2.

### 1.4 Frontend surfaces (verified)

| Hook point | File:line | Available signal |
|---|---|---|
| Feed infinite query | `vasto-frontend-main/src/features/social-home/home-view.tsx:83` | Page loads, cursor |
| Pagination sentinel | `feed-pagination.tsx:60` | Scroll depth |
| Inline video visibility | `video-player.tsx:251` (55% enter / 30% exit hysteresis) | Impression-grade visibility |
| Playback progress | `video-player.tsx:424` (`onTimeUpdate` → rAF-throttled `current`), `:431` duration | Watch position, ratio |
| Feed autoplay arbitration | `feed-autoplay.ts` (`watchFeedVideo`, fully-visible-one-at-a-time) | Active playback ownership |
| Media QoE recorder | `media-engine/qoe.ts:4-5` | **In-memory only — "Nothing is transmitted anywhere"** (verified comment). Play/stall/grant events exist client-side |
| Reels position/duration | `fullscreen-reel.tsx:576-592` (`position`, `duration`, progress slider) | Watch ratio, completion |
| Reels swipe | `fullscreen-reel.tsx` `onActiveChange` → `reels-page.tsx:144` | Skip/swipe-away events |
| Double-tap like | `fullscreen-reel.tsx:717-726` | Implicit positive |
| Share sheet | `share-targets.tsx`, `share-ui.tsx`, `post-actions.ts` | Share intent (currently no backend event) |
| Existing mutations | `post-actions.ts:42-75` | like/repost/hide endpoints |

### 1.5 Verified infrastructure

| Component | Evidence | Consequence for VREA-01 |
|---|---|---|
| PostgreSQL | `pwaninet/settings/base.py:136` `DATABASES` | System of record for events + affinities |
| Redis cache | `base.py:268-289` `CACHES` → `FallbackRedisCache`, DB 1, locmem fallback | Session state, hot counters, score cache |
| Pooled Redis client | `pwaninet/redis_client.py` (`get_redis_client`, pool max 50) | Direct Redis access for sorted sets/hashes |
| Channel layers | `base.py:472` | Realtime invalidation if needed |
| Celery + Beat | `pwaninet/celery.py`, `base.py:484-493,554-599` | Periodic aggregation tasks; queues: `default`, `docs_queue`, `search_queue`, `vvl_queue` (`base.py:504-547`) |
| Video pipeline | `posts/tasks.py:257` `process_large_video`, `:838` `extract_video_transcript` (writes `video_transcript` + search vector, `tasks.py:893`) | Transcript text available for topic extraction at ingest time |
| Embeddings service | `spark_vector/app.py` — FastAPI, `multilingual-e5-base`, 768-dim, OpenAI-compatible `/v1/embeddings`, internal network only | **Exists but Spark-scoped.** Reuse requires explicit cross-app approval; Phase-2 optional |
| Text search vectors | `Post.search_vector` (`models.py:140`), `video_transcript` (`models.py:139`) | Cheap topic/content features without new infra |
| Social graph | `Follow` (`users/models.py:533`), `Membership`/`Group` (`groups/models.py:114,28`) | Candidate generation + community affinity |
| Share records | `SharedPost` (`posts/models.py:837`, `is_viewed` at :852) | DM-share signal partially exists; `is_viewed` unused by ranking |
| Academic graph | `User.programme/academic_level/course/year/semester` (`users/models.py:153-308`) | Academic affinity features |
| Recommendation services | `recommendations/services/{engine,user,group,document}_recommender.py` | Service-only app, **no models** — natural home for new ranking services |

### 1.6 Discrepancies found vs. the prior audit

- The prior audit implied no event infrastructure exists — **partially corrected**: `media-engine/qoe.ts` records rich playback QoE client-side but transmits nothing, and `SharedPost.is_viewed` exists server-side. Both are reusable foundations, not greenfield.
- `is_reel` is a Python property (`models.py:224`) evaluated per-object — the carousel pays this cost in Python over 40 rows; any reels candidate query needs a DB-level filter (expression or denormalised flag).
- `group_recommender.py` and `document_recommender.py` were not deep-audited here; they serve group/document suggestions, not post ranking, and are out of scope except as precedent for service-layer design.

---

## 2. Target architecture overview

```
┌─────────────────────────────── CLIENT (React) ───────────────────────────────┐
│ post-card / video-player / fullscreen-reel / share-ui                        │
│   visibility observers · play/pause · timeupdate · swipe · share intent      │
│        │                                                                    │
│        ▼  batched, keepalive, offline queue (IndexedDB)                      │
│   recommendation-events client  ── session_id (sessionStorage UUID)          │
└──────────────────────────────────┬───────────────────────────────────────────┘
                                   │ POST /api/v1/social/feed/events/
                                   ▼
┌─────────────────────────────── INGEST (Django) ──────────────────────────────┐
│ events view: auth → rate limit → schema validate → dedupe (event_id)        │
│   ├─► PostEngagementEvent  (Postgres, durable log, bulk_create)              │
│   └─► Redis: session hash update + counter increments (hot path, sync)       │
│ Celery beat (new 'recs_queue' or default):                                   │
│   aggregate_events → UserAuthorAffinity / UserTopicAffinity / PostScore      │
│   reel_distribution_tick → staged rollout state machine                      │
└──────────────────────────────────┬───────────────────────────────────────────┘
                                   │
        ┌──────────────────────────┼───────────────────────────┐
        ▼                          ▼                           ▼
┌─ CANDIDATE GEN ─┐      ┌─ RANKING ──────────────┐   ┌─ SESSION ─┐
│ followed shelf  │      │ deterministic score    │   │ Redis     │
│ discovery shelf │ ───► │ v1 (this spec)         │ ◄─│ session   │
│ freshness shelf │      │ features from DATA-MODEL│   │ interest  │
│ reels pool      │      └───────────────────────┘   └───────────┘
└─────────────────┘                │
                                   ▼
                    ┌─ COMPOSITION / DIVERSITY ─┐
                    │ dedupe · author cap ·      │
                    │ topic spread · carousel    │
                    │ slot · keyset cursor v2    │
                    └───────────┬───────────────┘
                                ▼
              GET /api/v1/social/feed/  (backward-compatible)
              GET /api/v1/social/feed/?algo=v2 (or header)
```

### Design principles

1. **Durable-first.** Postgres is the system of record for events and affinities; Redis holds derived hot state only. Every Redis structure is rebuildable from Postgres + Celery replay.
2. **Additive, not replacement.** The existing feed endpoint and cursor contract stay valid; v2 ranking ships behind an explicit opt-in (`algo=v2` param or `X-Recs-Version` header) so rollback is a flag flip, not a deploy.
3. **Deterministic before learned.** v1 is an explainable weighted scoring function over engineered features — no model training required, fully unit-testable, weights calibratable offline. A learned ranker (logistic/GBDT) is a later phase consuming the same feature store.
4. **Reels are a separate product.** Dedicated candidate pool, dedicated score, dedicated staged distribution — never `media=video` on the feed queryset.
5. **Reuse before invent.** `recommendations/services/` is the natural module home; `redis_client.py`, Celery Beat, `FallbackRedisCache`, the QoE recorder, and existing mutation endpoints are extended, not duplicated.

---

## 3. Component responsibilities

### 3.1 Behavioural Intelligence (new)

- **Client emitter** (`src/features/social-home/recommendation-events.ts`, new): owns session ID, event queue, batching (flush at 20 events or 10s), `navigator.sendBeacon`/`fetch keepalive` on hide/unload, offline IndexedDB outbox with replay on reconnect. Emits nothing when `document.hidden` spam would result — visibility-gated.
- **Ingest endpoint** `POST /api/v1/social/feed/events/` (new, `posts/api_feed_events.py`): session auth, fixed-window rate limit (pattern: `_fixed_window_limited`, `api_playback.py:37`), pydantic-style manual validation consistent with `_json`/`_error` helpers, `event_id` dedupe via Redis `SET NX EX`, `bulk_create` to Postgres, synchronous Redis counter/session update.
- **Aggregation** (Celery Beat, e.g. every 15 min): folds raw events into affinity rows and post score deltas; prunes raw events past retention.

### 3.2 User Interest Modelling (new)

- **Interest profile** = decayed affinity vectors over: authors, topics, content formats (text/image/video/reel/audio/link), communities (groups), academic attributes, and negative preferences.
- Topics derived from `content` + `video_transcript` via lightweight extraction (hashtag/keyword/entity matching against a curated campus-domain lexicon first; embeddings later via `spark_vector` if approved).
- Conflicting signals handled by **multi-vector representation** (not a single interest): the profile keeps per-dimension affinities independently, so "watching programming reels" doesn't erase "reads education posts". Session state overlays temporarily (§3.6).
- Update rule: exponential moving average with per-event-type weights and per-dimension half-lives; negative events apply multiplicatively, not additively, so they suppress rather than erase.

### 3.3 Candidate Generation (extend `feed_queries.py`)

Replace the monolithic `filters` OR-chain with explicit **strategies**, each returning a bounded candidate set:

| # | Strategy | Source | Eligibility |
|---|---|---|---|
| C1 | Followed creators | `Follow` (`users/models.py:533`) | `visible_posts_for` + not hidden |
| C2 | Followed communities | `Membership` APPROVED (`groups/models.py:114`) | group posts, `post_visibility` rules |
| C3 | Academic relevance | `User.course/year/programme` (`users/models.py:160-188`) | same programme > course > year > level |
| C4 | Second-degree | authors followed-by-followed (1-hop `Follow` join, capped) | discovery exclusions |
| C5 | Similar creators | authors co-engaged by lookalike users (Phase 2; embeddings Phase 3) | — |
| C6 | Similar content | topic/embedding similarity to user's top affinities | — |
| C7 | Trending | engagement velocity z-score over trailing 24h | quality floor |
| C8 | Fresh/emerging | newest posts from creators with low follower counts | fairness quota |
| C9 | Unexplored topics | topics with near-zero user affinity, epsilon-greedy | exploration quota |
| C10 | Reels pool | `is_reel` + `video_status=READY` + reel distribution state | separate ranker (§3.5) |

Each strategy: eligibility filter → cap (e.g. 150–300) → union → dedupe by `post.id`/`share_id` → score → compose. Strategy caps prevent any single source from starving the pool.

### 3.4 Feed Ranking Engine (new module `recommendations/services/ranking.py`)

Deterministic linear scorer over normalized features (full spec in `VREA-01-RANKING-SPEC.md`). Runs **after** candidate generation, **before** diversity composition. Key properties:

- Scores computed per (user, candidate-set) at request time from precomputed affinity/score tables — no per-request `Count()` annotation storms; engagement velocity read from Redis/Postgres `PostScore` rows.
- Cursor v2 encodes `(final_score, created_at, id)` — same keyset pattern as today (`feed_service.py:30-60`), extended by one key.
- `algo` flag selects v1 (current SQL path, untouched) vs v2.

### 3.5 Reels Recommendation Engine (new `recommendations/services/reels.py`)

Independent pipeline, never a feed filter:

1. **Candidate pool**: reels eligible for the user (visibility + not hidden + `is_reel` enforced at DB level via denormalised flag or expression index).
2. **Distribution state machine** per reel (Postgres `ReelDistributionState` or Redis with Postgres backing): `TEST → PROMOTE → SATURATED → SUPPRESS`, driven by Celery `reel_distribution_tick`.
3. **Score**: watch-ratio-weighted (see RANKING-SPEC §5), dominated by completion/rewatch/share signals and penalized by `skip_fast`/`not_interested`.
4. **Cold start**: new reel enters TEST with seed audience = author's followers + academic peers, capped impressions/hour; promotion requires minimum sample + confidence bound (Wilson score lower bound on completion rate, not raw rate — manipulation resistant).
5. **Landscape exclusion**: enforce `is_reel` server-side in the reels queryset (fix verified defect §1.2) — prefer a stored boolean `is_reel_flag` maintained at ingest (video probe already knows width/height: `video_width`/`video_height`, `models.py:111-120`) over per-row Python property evaluation.

### 3.6 Session Personalisation (new `recommendations/services/session.py`)

- **Session ID**: client-generated UUID in `sessionStorage` (per-tab, survives reload, dies with tab) sent with events and optionally the feed request. Server does not trust it for auth — only for grouping.
- **State**: Redis hash `recs:session:{user_id}:{session_id}` → interest topic weights + counters; TTL 2h sliding, refreshed on each event batch.
- **Update**: on each ingested event, increment topic/author counters; on `watch_complete`/`watch_95` add positive weight, on `skip_fast`/`not_interested` subtract (floor at 0).
- **Application**: at rank time, fetch session hash (one Redis `HGETALL`, ~µs), compute session-topic match per candidate, apply bounded multiplicative boost ∈ [0.5, 1.5]. Session state never writes to Postgres affinity tables — it is strictly ephemeral overlay (§ privacy: no long-term profiling from a single session).
- **Isolation**: session boosts cannot overcome hard exclusions (blocks, hidden, privacy) and are capped so a binge session can't dominate the next day's feed.

### 3.7 Feed Composition & Diversity (new `recommendations/services/composition.py`)

Post-score ordering → deterministic pass:

- **Author cap**: max 2 consecutive posts per author per page (configurable).
- **Repost-chain collapse**: repost wrapper + original in same page → keep higher-scored, annotate.
- **Topic spread**: if top-k share one dominant topic (>60%), demote repeats.
- **Community spread**: cap group posts per page unless user is heavily group-engaged.
- **Shelf quotas**: adaptive exploration quota (§4.3) decides how many discovery/freshness candidates survive composition; followed shelf fills remainder.
- **Carousel/suggestion slots**: deterministic positions derived from cursor-stable seed (e.g. `slot = hash(user_id, page_index) % period`) replacing `random.randint` (`feed_service.py:270`).
- **Reel interleave**: reel carousel position fixed per page index or content-aware (after N posts), never random.

---

## 4. Data flows

### 4.1 Impression → ranking (steady state)

1. Client renders post card ≥50% visible 1s → `impression` event queued.
2. Batch POST → ingest validates, dedupes, `bulk_create`s event row, increments Redis `recs:post:{id}:imp` and session hash.
3. Celery `aggregate_events` (every 15 min) recomputes `PostScore` deltas and user affinity EMA rows.
4. Next feed request: candidate gen reads Postgres + Redis scores; ranker applies features incl. velocity; composition enforces diversity; cursor v2 paginates.

### 4.2 Reel lifecycle

1. `process_large_video` completes (`posts/tasks.py:257`) → post-save hook creates `ReelDistributionState(TEST)` if `is_reel`.
2. `reel_distribution_tick` (Celery Beat, e.g. 10 min) evaluates TEST reels against thresholds → PROMOTE (wider candidate pool) / SUPPRESS (quality floor fail).
3. PROMOTE reels enter C10 pool; score computed per request from `ReelScore` Redis sorted set refreshed by tick.
4. SATURATED reels decay via recency term; SUPPRESS requires manual review flag or sustained negative feedback.

### 4.3 Adaptive exploration

Quota is not fixed 60/25/15. It adapts per user from session+long-term exploration responsiveness: track `discovery_click_through` (impression→engagement on discovery-shelf items). If discovery engagement ≥ followed-shelf engagement × 0.5, grow quota up to a cap (e.g. 30%); if discovery negative-feedback rate > 2× baseline, shrink toward floor (e.g. 5%). Bounds prevent both filter bubbles and spam-feel. Deterministic per (user, day) so pagination stays consistent.

---

## 5. What is deliberately NOT built (now)

| Technique | Verdict | Rationale |
|---|---|---|
| Collaborative filtering (user-user / item-item matrix) | **Later** | Sparse at campus scale; author-affinity + content-affinity covers 90% of value. Revisit at ~50k DAU with interaction matrix. |
| Deep learning ranker (DLRM/xDeepFM) | **Later** | Needs feature store + training infra Vasto lacks; deterministic scorer first, log-regression second. |
| Real-time model retraining | **Never (near-term)** | Celery batch affinity updates suffice; online learning adds risk without scale need. |
| Kafka / separate recs microservice / Elasticsearch | **Not justified** | Postgres + Redis + Celery covers ≤1M DAU with the design in DATA-MODEL §6. |
| Vector DB for embeddings | **Phase 3 optional** | pgvector on Postgres or `spark_vector` reuse — decide after affinity v1 proves value. |
| Multi-armed bandit exploration | **Phase 2** | Epsilon-greedy quotas now; contextual bandit once event volume supports it. |

---

## 6. Component → file/module map (proposed, not implemented)

| Component | Proposed location | Notes |
|---|---|---|
| Event ingest view | `posts/api_feed_events.py` + route in `posts/api_urls.py` or `pwaninet/urls.py` | Follows `api_home.py` conventions (`_auth_gate`, `_json`, `_error`) |
| Event model + affinities | `posts/models.py` (or new `recs` app if preferred — decision D1) | See DATA-MODEL |
| Candidate strategies | `posts/queries/feed_queries.py` refactor or `recommendations/services/candidates.py` | Keep `get_prioritized_feed_queryset` for `algo=v1` |
| Scorer | `recommendations/services/ranking.py` | Pure functions over feature dicts — unit-testable |
| Reels pipeline | `recommendations/services/reels.py` + Celery tasks in `recommendations/tasks.py` | New `recs_queue` Celery queue optional |
| Session state | `recommendations/services/session.py` via `pwaninet/redis_client.py` | No new infra |
| Composition | `recommendations/services/composition.py` | Deterministic, cursor-stable |
| Client emitter | `src/features/social-home/recommendation-events.ts` + integration in `video-player.tsx`, `fullscreen-reel.tsx`, `post-card.tsx`, `share-ui.tsx` | See API-CONTRACTS §5 |

---

## 7. Architecture diagrams (text)

### 7.1 Request path (feed, algo=v2)

```
GET /api/v1/social/feed/?cursor=…&algo=v2
  └─ home_feed_v2 (api_home.py sibling)
       ├─ auth gate / cursor decode (v2 cursor format)
       ├─ candidate_generation(user)          [Postgres, bounded]
       ├─ load_features(user, candidates)     [Redis HGETALL session + Postgres affinity rows + PostScore]
       ├─ score(candidates, features)         [ranking.py — pure]
       ├─ compose(scored, quotas)             [composition.py — diversity]
       ├─ paginate (keyset on score,created_at,id)
       └─ serialize_post (existing, unchanged contract + optional recs metadata)
```

### 7.2 Event path

```
client emitter ──batch──► POST /feed/events/
                            ├─ validate schema (event_id uuid, type enum, post share_id, ts, value)
                            ├─ dedupe: Redis SET recs:evt:{event_id} NX EX 86400
                            ├─ Postgres bulk_create PostEngagementEvent
                            ├─ Redis: HINCRBY session topic/author; INCR post counters
                            └─ 202 {accepted: n}
Celery beat aggregate_events (15m):
  raw events → per (user,author) EMA update → UserAuthorAffinity
             → per (user,topic)   EMA update → UserTopicAffinity
             → per post           velocity counters → PostScore upsert
             → retention: delete events > 90d (batched)
```

---

*End of architecture document. Data model details in `VREA-01-DATA-MODEL.md`.*
