# VREA-01 — Recommendation & Personalisation Architecture (Amended)

**Status:** Specification (read-only audit + design). No implementation authorised.
**Scope:** Vasto Feed (`/api/v1/social/feed/`) and Vasto Reels (`/reels/:id`, `media=video` stream).
**Companion documents:** `VREA-01-DATA-MODEL.md`, `VREA-01-RANKING-SPEC.md`, `VREA-01-API-CONTRACTS.md`, `VREA-01-IMPLEMENTATION-ROADMAP.md`, `VREA-01-RESEARCH-REFERENCES.md`, `VREA-01-EXECUTIVE-REPORT.md`, `VREA-01-AMENDMENT-REPORT.md`.

**Amendment note:** this revision resolves the founder's review findings — durable idempotent ingestion, canonical event taxonomy, fully-defined ranking mathematics, stable feed-session pagination, complete reels state machine, consent-first privacy model, corrected roadmap dependencies, consistent capacity model, and explicit Vasto product objectives. Canonical decisions are marked; unresolved items are flagged as founder decisions (D11–D14).

---

## 1. Verified current state

All claims verified against source. References use `repo/path:line`.

### 1.1 Feed pipeline

| Stage | Location | Behaviour |
|---|---|---|
| HTTP entry | `pwaninet/posts/api_home.py:402` (`home_feed`) | Auth gate, cursor validation, `post`/`after`/`media=video` params |
| Ranking orchestration | `posts/services/feed_service.py:63` (`get_ranked_feed`) | Keyset cursor over 4 sort keys |
| Candidate + score SQL | `posts/queries/feed_queries.py:18` | Single annotated queryset; ordering `:104` |
| Serialization | `posts/api_home.py:301` (`serialize_post`) | Batched `_feed_context` (`:119`) |

**Ranking expression (verified, `feed_queries.py:75-104`):** `ORDER BY -priority_tier, -engagement_score, -created_at, -id`; tiers 100/80/70/50/40/20; `engagement_score = likes×1 + comments×2 + reposts×3 + author_affinity + recency_score` (6-bucket step function).

### 1.2 Reels pipeline

| Surface | Location | Behaviour |
|---|---|---|
| Feed carousel | `feed_service.py:151` | Latest 40 video posts, Python `is_reel` filter, 120s cache — **no ranking** |
| Reels stream | `api_home.py:449` + `feed_service.py:107` | Feed queryset + `video_status=READY` — **inherits feed scoring** |
| `is_reel` | `posts/models.py:224` | Python property (height>width / filename heuristics) — not DB-indexed |

**Verified defect:** `media=video` does not enforce `is_reel` → landscape videos can enter `/reels`.

### 1.3 Confirmed defects/gaps (unchanged, still accurate)

1. Zero behavioural telemetry server-side (client QoE exists but transmits nothing — `media-engine/qoe.ts:4-5`).
2. `author_affinity` dead code (`feed_queries.py:68-72,101`).
3. `AuthorPreference='less'` unenforced (`author_preference_service.py:53-68` vs `feed_queries.py` — never read).
4. Lifetime engagement, no velocity.
5. No exploration; non-followed content buried at tier 20.
6. No diversity rules.
7. Nondeterministic composition (`feed_service.py:258,262,270`).
8. No dedicated reels ranker.

**Additional verified facts relevant to amendments:**
- `saved-posts.ts` — saves are **client-localStorage only**; no server Save model (affects `save` event authority — D12).
- `users/models.py` — no `is_verified`/`is_institutional` flag (affects F11 — D13); `institution` FK exists (`:164`).
- `Group.is_official` exists (`groups/models.py:38`) — usable for source-trust signal once author-level flag exists.
- `SharedPost.is_viewed` (`models.py:852`) exists but unused by ranking.

### 1.4 Verified infrastructure

| Component | Evidence | Consequence |
|---|---|---|
| PostgreSQL | `settings/base.py:136` | System of record |
| Redis cache | `base.py:268-289` `FallbackRedisCache`, DB 1, locmem fallback | Hot state only — never sole authority |
| Pooled Redis client | `pwaninet/redis_client.py` | Direct sorted-set/hash access |
| Channel layers | `base.py:472` | Realtime invalidation if needed |
| Celery + Beat | `celery.py`, `base.py:484-599` | Aggregation/reconcile/distribution tasks; queues `default/docs_queue/search_queue/vvl_queue` (`:504-547`) |
| Video pipeline | `posts/tasks.py:257,838` | `video_transcript` + `search_vector` at ingest |
| Embeddings | `spark_vector/app.py` (e5-base, 768d, internal-only) | Phase-3 optional; Spark-scoped — cross-app approval needed |
| Social graph | `Follow` (`users/models.py:533`), `Membership` (`groups/models.py:114`) | Candidate gen + community affinity |
| Academic graph | `User.programme/academic_level/course/year/semester/institution` (`users/models.py:153-308`) | F5 context feature |
| Recommendation services | `recommendations/services/*` — service-only, no models | Natural module home |

---

## 2. Target architecture overview (amended)

```
┌─────────────────────────────── CLIENT (React) ───────────────────────────────┐
│ post-card / video-player / fullscreen-reel / share-ui / settings             │
│   visibility · play/pause · timeupdate · swipe · share intent · consent      │
│        │                                                                    │
│        ▼  batched, keepalive, IndexedDB outbox, consent-gated                │
│   recommendation-events client  ── session_id + playback_id (UUIDs)          │
└──────────────────────────────────┬───────────────────────────────────────────┘
                                   │ POST /api/v1/social/feed/events/
                                   ▼
┌─────────────────────────────── INGEST (Django) ──────────────────────────────┐
│ consent check → rate limit → schema validate → dedupe-ready                  │
│   BEGIN: INSERT..ON CONFLICT(event_id)..RETURNING PostEngagementEvent      │
│   COMMIT ──────────────► durable authority (Postgres)                        │
│   AFTER COMMIT (best-effort): Redis session/counter updates                  │
│        │ failures → reconcile_recs_redis (hourly)                            │
│ Celery beat: aggregate_events (15m) · decay · prune (90d) · reconcile (1h)   │
│             reel_distribution_tick (10m) · purge_feed_sessions (1h)         │
└──────────────────────────────────┬───────────────────────────────────────────┘
                                   │
        ┌──────────────────────────┼───────────────────────────┐
        ▼                          ▼                           ▼
┌─ CANDIDATE GEN ─┐      ┌─ FEED SESSION ──────────┐   ┌─ SESSION ─┐
│ C1–C9 strategies│      │ materialised ID list    │   │ Redis     │
│ (Postgres,      │ ───► │ (FeedSession, ≤300 IDs, │ ◄─│ interest  │
│  bounded)       │      │  30min TTL, HMAC cursor)│   │ overlay   │
│                 │      └───────────┬────────────┘   └───────────┘
│ C10 reels pool  │                  ▼
└─────────────────┘      ┌─ RANK + COMPOSE ────────┐
                         │ S_feed / S_reel scorer  │
                         │ diversity caps         │
                         └───────────┬────────────┘
                                     ▼
              GET /feed/?algo=v2  ·  GET /reels/
```

### Design principles (amended)

1. **Postgres authority, Redis derived.** Every Redis structure rebuildable; dedupe is DB-enforced, never Redis-only.
2. **At-least-once + idempotent.** Duplicates expected and harmless (`event_id` UNIQUE, `ON CONFLICT`, window-recompute aggregation).
3. **Consent before collection.** `RecommendationConsent.telemetry` gate at ingest; withdrawal purges telemetry (DATA-MODEL §4.2).
4. **Additive rollout.** `algo=v1|v2`, `config_version` stamped, instant rollback.
5. **Deterministic before learned.** Explainable linear scorer first; AUC is not a weight recipe (exposure bias, correlated features — RANKING-SPEC §9).
6. **Reels are a separate product** — own pool, score, distribution state machine, endpoint.
7. **Product-purpose ranking.** Feed optimises *useful discovery* (institutional, academic, opportunities, community); Reels optimises *satisfying video discovery* — watch time necessary, not sufficient (RANKING-SPEC §7).
8. **Reuse before invent.** `recommendations/services/` home; `redis_client.py`, Celery Beat, `FallbackRedisCache`, QoE recorder, existing mutation endpoints extended not duplicated.

---

## 3. Component responsibilities (amended)

### 3.1 Behavioural Intelligence

- **Client emitter** (`recommendation-events.ts`): session UUID (sessionStorage), `playback_id` per media mount, consent pre-check, queue, 20-event/10s flush, `keepalive`+`sendBeacon`, IndexedDB outbox (500 FIFO), full fault isolation.
- **Ingest** (`posts/api_feed_events.py` proposed): consent gate → rate limit → validate (+playback validation) → `visible_posts_for` resolution → single Postgres transaction (`INSERT ... ON CONFLICT (event_id) DO NOTHING RETURNING event_id` — accurate accepted/deduped counts) → post-commit best-effort Redis → 202. Full contract: API-CONTRACTS §2.
- **Server-authoritative events:** like/comment/repost/share/hide/follow emitted inside existing mutation paths (`source='server'`) — never dependent on browser telemetry (API-CONTRACTS §4).
- **Aggregation** (Celery Beat): watermark-driven window recompute → affinity EMAs, `PostScore`, Redis mirrors; hourly Redis reconcile. Aggregation is **trust-tiered** (DATA-MODEL §2.1b): A1 server-authoritative mutation events count at full weight; A2 client-observed telemetry counts only after playback validation — one exclusive outcome per playback, one best outcome per (user,post,window), hard cap 3.0 watch-weight/user/post/window. Suspicious handling is two-level: per-playback exclusion (persisted, flagged) and per-user-window exclusion (>20% suspicious playbacks → all that user's A2 watch events for the window excluded; A1 unaffected). Explicit negative feedback has one path: `POST /feed/feedback/` → server event.

### 3.2 User Interest Modelling

- Multi-vector affinities (author/topic/format/community) — independent EMAs, conflicting signals coexist (RANKING-SPEC F1/F2/F7).
- **Safe topic taxonomy** (DATA-MODEL §2.3a): content descriptors only; `faith` and all identity-attribute categories removed.
- Negatives: explicit (`UserNegativePreference`) + implicit (skip-storm derived, 30d TTL) + existing hard exclusions.
- Consent-scoped: opted-out users produce zero telemetry rows and frozen affinities.

### 3.3 Candidate Generation

Bounded strategies C1–C9 (unchanged from prior spec, ARCHITECTURE §3.3 of v1) **plus C11 institutional/official sources** (uses `Group.is_official` now; author-level flag pending D13). **C5/C6 similarity strategies moved to Phase 2** — not in initial release (G-dependency correction).

### 3.4 Feed Ranking + Feed Sessions

- `S_feed` deterministic scorer (RANKING-SPEC §3) over normalised features F1–F12.
- **FeedSession materialisation** (RANKING-SPEC §8): first page creates ≤300-ID ordered snapshot; HMAC-signed cursor `v2|feed_sid|offset|config_version`; per-page visibility revalidation; 30min sliding TTL; explicit expiry→reset (no silent instability).

### 3.5 Reels Engine

- Dedicated pool (`is_reel` DB-enforced — requires denormalised flag or expression; WP-D decision), `S_reel` scorer, `/api/v1/social/reels/` endpoint.
- `ReelDistributionState` machine — full transitions in RANKING-SPEC §5 (TEST→PROMOTE→SATURATED→SUPPRESS→REVIEW, Wilson bounds, anti-monopoly caps, deterministic).

### 3.6 Session Personalisation

Redis `recs:session:{uid}:{sid}` (2h TTL), `M_session ∈ [0.75,1.25]` canonical bound, never persisted to Postgres.

### 3.7 Composition & Diversity

Unchanged rules (author/topic/community caps, deterministic slots) — now cursor-stable via feed sessions.

---

## 4. Data flows (amended)

### 4.1 Event → ranking

1. Client event → consent-gated batch POST.
2. Ingest: validate → Postgres txn commit (durable) → best-effort Redis.
3. `aggregate_events` (15m, watermark) → affinities + PostScore + Redis mirrors.
4. Feed request → candidates → features (Redis+Postgres) → `S_feed` → compose → **FeedSession materialise** → signed cursor pages.

### 4.2 Reel lifecycle

Unchanged concept; transitions now fully specified (RANKING-SPEC §5) — single-writer Celery task, fixture-testable.

### 4.3 Adaptive exploration

`q ∈ [0.05, 0.30]` per (user, day-bucket), deterministic; bounded by discovery-engagement ratio and negative-feedback brake.

---

## 5. Deliberately NOT built (now) — unchanged verdicts

CF matrix factorization, deep ranker, online learning, Kafka/ES/microservices, vector DB — all deferred with threshold triggers (DATA-MODEL §6 T1–T8). **Added:** similarity candidate strategies (C5/C6) and learned ranker explicitly Phase 2+.

---

## 6. Module map (proposed)

| Component | Location | Notes |
|---|---|---|
| Event ingest | `posts/api_feed_events.py` + urls | Follows `api_home.py` conventions |
| Consent endpoints | `posts/api_privacy.py` or `users/api_settings.py` extension | WP-0 |
| Models | `posts/models.py` or new `recs` app — **D1 founder decision** | DATA-MODEL |
| Candidates/scorer/composition/session/reels | `recommendations/services/{candidates,ranking,composition,session,reels}.py` | Pure, testable |
| Tasks | `recommendations/tasks.py` + Beat schedule entries | `aggregate_events`, `reconcile_recs_redis`, `reel_distribution_tick`, `prune_events`, `purge_feed_sessions`, `purge_user_telemetry` |
| Client emitter | `src/features/social-home/recommendation-events.ts` | API-CONTRACTS §8 |

---

## 7. Diagrams

### 7.1 Feed request path (algo=v2)

```
GET /feed/?algo=v2[&cursor=v2|sid|off|cfg]
 ├─ consent check (telemetry not required to READ feed)
 ├─ cursor? → load FeedSession IDs → slice → revalidate → compose → page
 └─ no cursor → candidates → features → score → compose
      → create FeedSession(≤300 IDs) → page 1 + signed cursor
```

### 7.2 Event path

```
client ──batch──► POST /feed/events/
   consent? → rate limit? → validate → resolve posts
   → BEGIN INSERT..ON CONFLICT..RETURNING → COMMIT
   → post-commit Redis (best-effort) → 202
Celery: aggregate(15m) · reconcile Redis(1h) · prune events(90d, nightly)
        reel tick(10m) · purge sessions(1h) · purge telemetry(on withdrawal)
```

---

*End of architecture. Data model in `VREA-01-DATA-MODEL.md`.*
