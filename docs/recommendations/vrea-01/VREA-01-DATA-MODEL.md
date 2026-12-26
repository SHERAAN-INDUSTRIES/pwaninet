# VREA-01 — Data Model & Storage Design

**Status:** Specification. All models are proposals; none exist today (verified: `recommendations/` has `__init__.py`, `apps.py`, `services/`, `tests.py` only — no `models.py`).

**Golden rule:** PostgreSQL is the system of record. Redis holds only derived, rebuildable hot state. If Redis is flushed, every structure below is reconstructible by Celery replay from Postgres.

---

## 1. Entity-relationship overview

```
Post ──┬──< PostEngagementEvent >── User        (durable event log)
       ├──< Like / Comment / Repost / SharedPost (existing signals — reused, not duplicated)
       ├──1 ReelDistributionState                (reels lifecycle)
       └──< PostScore                            (materialised ranking inputs)

User ──┬──< UserAuthorAffinity                   (creator affinity, decayed)
       ├──< UserTopicAffinity                    (topic affinity, decayed)
       ├──< UserFormatAffinity                   (content-format preference)
       ├──< UserCommunityAffinity                (group/community affinity)
       ├──< UserNegativePreference               (explicit + implicit negatives)
       └──1 RecommendationExperiment assignment  (A/B, deterministic hash)
```

Existing structures reused (do NOT duplicate):

| Need | Existing | Location |
|---|---|---|
| Follow graph | `Follow(follower, followed, created_at)` | `users/models.py:533` |
| Group membership | `Membership(user, group, role, status, joined_at)` | `groups/models.py:114` |
| Hidden posts | `HiddenPost(user, post)` | `posts/models.py:805` |
| Hidden authors / blocks | `HiddenAuthor`, `Block` | `users/models.py` |
| Author preferences | `AuthorPreference(user, author, preference)` | `posts/models.py:817` |
| Shares (incl. DM) | `SharedPost(..., is_viewed)` | `posts/models.py:837` |
| Post media/text | `Post.content`, `video_transcript`, `search_vector`, `video_width/height`, `video_duration` | `posts/models.py:62-140` |
| Likes/comments/reposts | `Like`, `Comment`, `Repost` | `posts/models.py:635,644,790` |

---

## 2. Proposed Postgres models

### 2.1 `PostEngagementEvent` — durable behavioural event log

The spine of the system. One row per client-emitted event.

| Field | Type | Notes |
|---|---|---|
| `id` | BigAutoField | |
| `event_id` | UUID, unique | Client-generated idempotency key |
| `user` | FK → User, CASCADE, db_index | Viewer (never the author for self-events — filtered) |
| `post` | FK → Post, CASCADE, db_index | Subject post; `share_id` accepted at API, resolved to PK |
| `event_type` | CharField(32), choices, db_index | Enum below |
| `session_id` | CharField(64), db_index | Client session UUID; not a FK |
| `value` | FloatField null | Event-specific magnitude (watch_ratio, dwell_ms, count) |
| `metadata` | JSONField default=dict | Extensible: `{surface: 'feed'|'reels'|'carousel', position: n, shelf: 'followed'|'discovery'}` |
| `occurred_at` | DateTimeField, db_index | Client timestamp (clamped server-side) |
| `created_at` | DateTimeField auto_now_add | Ingest time (authoritative ordering) |

**Event types:**

```
impression, watch_start, watch_25, watch_50, watch_95, watch_complete,
replay, skip_fast, like, comment, repost, share_dm, share_external,
save, profile_tap, follow_from_post, hide, not_interested, send_in_chat
```

(`like`/`comment`/`repost` are also emitted as events so the event log is a complete behavioural record; the existing mutation endpoints remain the write path for the social objects themselves — events are derived/parallel, see API-CONTRACTS §4.)

**Indexes:**

```python
models.Index(fields=['user', 'occurred_at'])          # per-user history
models.Index(fields=['post', 'event_type', 'occurred_at'])  # per-post velocity
models.Index(fields=['event_type', 'occurred_at'])    # global aggregation scans
models.Index(fields=['session_id', 'occurred_at'])    # session replay/debug
```

**Constraints:** `unique_together` not needed (`event_id` unique suffices); `CheckConstraint` that `value IS NULL OR value >= 0`.

**Volume estimate:** see §6. At 1M DAU this is the highest-write table — mitigations: batched `bulk_create` (500/batch), `occurred_at` monthly range partitioning (deferred to Phase 3 if needed), 90-day retention with batched nightly delete.

**Query patterns:**
- Aggregation job: `WHERE occurred_at > watermark AND event_type IN (...)` grouped by (user, author) / (user, topic) / post.
- Debug/analytics: per-user timeline.
- Never queried on the feed hot path (features come from affinity tables).

### 2.2 `UserAuthorAffinity` — creator affinity

| Field | Type | Notes |
|---|---|---|
| `user` | FK → User | |
| `author` | FK → User | |
| `score` | FloatField default 0 | EMA in [-1, 1]-ish; positive=like, negative=dislike |
| `impressions` | IntegerField default 0 | Denormalised count for confidence weighting |
| `positives` | IntegerField default 0 | Weighted positive events |
| `negatives` | IntegerField default 0 | Weighted negative events |
| `last_event_at` | DateTimeField null | Drives decay |
| `updated_at` | DateTimeField auto_now | |

`unique_together (user, author)`. Index `(user, -score)` for top-author lookups.

**Update:** Celery aggregation recomputes EMA: `score = β·score + (1-β)·event_weight`, β=0.9 per aggregation window; plus time decay `score *= 0.5^(days_since_update/14)` applied lazily at read or by periodic sweep.

### 2.3 `UserTopicAffinity` — topic affinity

| Field | Type | Notes |
|---|---|---|
| `user` | FK → User | |
| `topic` | CharField(64), db_index | From controlled vocabulary `recs_topic` table or lexicon key |
| `score` | FloatField | EMA, decayed |
| `confidence` | FloatField | impressions-weighted certainty ∈ [0,1] |
| `last_event_at`, `updated_at` | DateTime | |

`unique_together (user, topic)`. Topics are **controlled vocabulary** (campus domains: `programming`, `design`, `events`, `sports`, `music`, `news`, `study`, `careers`, `memes`, `faith`, `food`, `other` …) — extracted by keyword/lexicon matching over `content` + `video_transcript` at ingest/aggregation time. Controlled vocab keeps the feature sparse, explainable and cheap; free-text embeddings are Phase 3.

**Conflict handling:** per-topic independent EMA means multi-interest users keep multiple high affinities; exploration quota (ARCHITECTURE §4.3) guarantees non-zero exposure to low-affinity topics.

### 2.4 `UserFormatAffinity` — content-format preference

| Field | Type | Notes |
|---|---|---|
| `user` | FK → User | |
| `format` | CharField(16) choices: `text, image, video, reel, audio, link, document` | Derived per post at feature time |
| `score` | FloatField | EMA of engagement rate per format |
| `impressions`, `engagements` | Integer | Confidence |
| `last_event_at`, `updated_at` | DateTime | |

`unique_together (user, format)`. Small fixed cardinality — could be a JSONField on a `UserInterestProfile` row instead; **decision D2** recommends separate table for uniform EMA update logic.

### 2.5 `UserCommunityAffinity` — group/community affinity

| Field | Type | Notes |
|---|---|---|
| `user` | FK → User | |
| `group` | FK → `groups.Group`, null=True | null = "general/vasto-wide" bucket |
| `score` | FloatField | EMA of engagement with group's posts |
| `last_event_at`, `updated_at` | DateTime | |

`unique_together (user, group)` (Postgres treats NULLs distinct — use a sentinel or `Group` FK required + separate general row; **implementation detail to resolve in WP-B**). Complements hard membership: affinity captures *engagement*, membership captures *eligibility*.

### 2.6 `UserNegativePreference` — durable negatives

| Field | Type | Notes |
|---|---|---|
| `user` | FK → User | |
| `kind` | CharField(16) choices: `author, topic, format` | |
| `target` | CharField(64) | author_id / topic key / format |
| `source` | CharField(16) choices: `explicit, implicit` | explicit = user action (hide, "see less"); implicit = repeated skip_fast |
| `strength` | FloatField | 0..1; implicit entries expire if unreinforced |
| `expires_at` | DateTimeField null | Implicit negatives TTL ~30d |
| `created_at`, `updated_at` | DateTime | |

`unique_together (user, kind, target)`. **Explicit negatives map to existing controls**: hide → `author`/`post-level`; `AuthorPreference='less'` → `author` strength 0.5; `='none'` stays enforced via `HiddenAuthor` (hard exclusion, unchanged). Implicit negatives auto-expire so the system recovers if a user's taste changes.

### 2.7 `PostScore` — materialised post ranking inputs

| Field | Type | Notes |
|---|---|---|
| `post` | OneToOneField → Post | |
| `engagement_24h` | FloatField | Σ weighted events trailing 24h |
| `engagement_7d` | FloatField | Σ weighted events trailing 7d |
| `watch_score` | FloatField null | Reel-only: completion/rewatch weighted |
| `impressions_24h` | IntegerField | CTR denominator |
| `skip_rate` | FloatField null | skip_fast / impressions_24h |
| `share_rate` | FloatField null | shares / impressions_24h |
| `computed_at` | DateTimeField | Freshness marker |

Updated by Celery aggregation every 15 min for posts with recent events + daily full sweep for decayed recompute. Read path: single indexed lookup per candidate batch (`post_id__in`).

**Why a table, not just Redis:** PostScore is read on every feed request and must survive Redis flushes; it's small (one row per active post) and cheap to recompute.

### 2.8 `ReelDistributionState` — reels lifecycle

| Field | Type | Notes |
|---|---|---|
| `post` | OneToOneField → Post | Reel posts only |
| `state` | CharField(16) choices: `TEST, PROMOTE, SATURATED, SUPPRESS, REVIEW` | |
| `seed_impressions` | IntegerField default 0 | Count served in TEST |
| `seed_positives` | IntegerField default 0 | Weighted positives in TEST |
| `promoted_at`, `state_changed_at` | DateTime null | |
| `metrics` | JSONField | Snapshot at each transition (rates, CIs) |

State machine transitions owned exclusively by `reel_distribution_tick` Celery task — never mutated by request path (avoids races).

### 2.9 `RecommendationExperiment` — A/B framework

| Field | Type | Notes |
|---|---|---|
| `key` | CharField(64) unique | e.g. `feed_algo_v2` |
| `variants` | JSONField | `{control: 50, treatment: 50}` |
| `status` | CharField(16) | draft/running/concluded |
| `started_at`, `ended_at` | DateTime null | |

Assignment is **deterministic hash** `sha256(experiment_key + user_id) % 100` → variant — no per-user rows needed, consistent across devices, no storage growth. Conclusion analysis joins `PostEngagementEvent` by variant.

### 2.10 Optional: `UserInterestProfile` (summary row)

A denormalised per-user summary (top topics, top authors, format prefs, exploration responsiveness) refreshed hourly — exists **only** to make rank-time feature loading O(1) instead of O(k) row fetches. If profiling shows affinity-table lookups are already fast enough, skip this table (decision D3).

---

## 3. Redis structures (derived, rebuildable)

All keys namespaced `recs:` (separate from existing `pwaninet` prefix — `base.py:273`). Access via `pwaninet/redis_client.py` pooled client or a dedicated `recommendations/redis.py` wrapper.

| Key pattern | Type | Contents | TTL | Writer | Reader |
|---|---|---|---|---|---|
| `recs:session:{uid}:{sid}` | Hash | topic→weight, author→weight, format→weight, counters | 2h sliding | ingest view | ranker (session boost) |
| `recs:evt:{event_id}` | String | dedupe marker | 24h | ingest view | ingest view |
| `recs:post:{post_id}:counters` | Hash | `imp_24h`, `like_24h`, `skip_24h`, `share_24h`, … | 48h | ingest view (INCR) | aggregation job |
| `recs:post:{post_id}:score` | Sorted set member / String JSON | latest computed score | until next aggregate | aggregation | ranker fallback |
| `recs:user:{uid}:top_authors` | Sorted set | author_id → affinity (top ~200) | 24h | aggregation | candidate gen / ranker |
| `recs:user:{uid}:top_topics` | Sorted set | topic → affinity | 24h | aggregation | ranker |
| `recs:reel:{post_id}:queue` | Sorted set | TEST pool by seed score | state-driven | distribution tick | reels candidate gen |
| `recs:rate:{kind}:{id}` | String counter | fixed-window rate limits (events endpoint) | window | ingest | ingest |
| `recs:feedpage:{uid}:{cursor_hash}` | String | optional page-level result cache (Phase 2) | 5 min | ranker | feed view |

**Rebuild guarantee:** every key above is recomputed by `aggregate_events`/`rebuild_*` Celery tasks from Postgres; a `rebuild_recs_redis` management command replays the last N days of events.

---

## 4. Data lifecycle

| Data | Hot path | Warm | Cold | Deletion |
|---|---|---|---|---|
| `PostEngagementEvent` | — | Postgres | — | Batch delete >90d (aggregation task); user deletion cascades via FK |
| Affinity rows | — | Postgres | — | Decay to ~0 → row pruned by sweep; account deletion cascades |
| `PostScore`/`ReelDistributionState` | Redis mirror | Postgres | — | Cascade on post/user delete |
| Redis session | hot (2h TTL) | — | — | TTL expiry; logout/account-switch clears `recs:session:{uid}:*` and `recs:user:{uid}:*` |
| `RecommendationExperiment` | — | Postgres | — | Manual conclude; rows retained for analysis |

**Account deletion:** extend `users/services/account_deletion.py` (existing pattern at `:86-109` deletes `AuthorPreference`, `HiddenPost`, etc.) to delete all `User*Affinity`, `UserNegativePreference`, `PostEngagementEvent` rows where `user=`. Events where the user is the *author* of the post are retained (they're the post's metrics, anonymised of viewer identity is inherent — events store viewer, not author, so author deletion only cascades via `post` FK when the post itself is deleted — verify cascade semantics in WP-B).

---

## 5. Update frequency summary

| Job | Schedule | Work |
|---|---|---|
| `aggregate_events` | Celery Beat, 15 min | Fold new events → affinity EMAs, PostScore, Redis mirrors; watermark in cache |
| `decay_affinities` | Beat, daily | Apply time-decay to stale affinity rows; prune ~0 rows |
| `reel_distribution_tick` | Beat, 10 min | TEST→PROMOTE/SUPPRESS transitions |
| `prune_events` | Beat, daily | Delete events >90d in batches of 10k |
| `rebuild_recs_redis` | Manual/ops | Full Redis rebuild from Postgres |

---

## 6. Scale projection

| DAU | Events/day (est. ~40/user) | PostEngagementEvent rows/mo | Notes |
|---|---|---|---|
| 1k | 40k | ~1.2M | Trivial; single Postgres table fine |
| 10k | 400k | ~12M | Index maintenance OK; add nightly partitioning |
| 100k | 4M | ~120M | Partition by `occurred_at` month; archive cold |
| 1M | 40M | ~1.2B | Requires partitioning + possibly columnar archive (ClickHouse/BigQuery export) — **defer decision until ≥100k DAU** |

Redis memory at 1M DAU: session hashes ~2h TTL dominate; estimate <2GB with caps (max 500 sessions/user improbable; enforce per-user session cap 10). PostScore rows bounded by active-post count.

---

## 7. Consistency & failure model

- **Ingest is idempotent** (`event_id` dedupe) — client retries are safe.
- **Aggregation is at-least-once** with watermark in Redis `recs:agg:watermark`; reprocessing is idempotent because affinity updates are EMA-recompute-from-window rather than blind increments where feasible; where blind increments are used, watermark prevents double-count.
- **Redis loss** → rebuild command restores hot state within one aggregation cycle; feed degrades gracefully to Postgres affinity reads (slower but correct).
- **Postgres loss** → events lost; acceptable because events are behavioural telemetry, not user content. Affinities rebuildable from remaining events + social graph.

---

*End of data model document. Ranking mathematics in `VREA-01-RANKING-SPEC.md`.*
