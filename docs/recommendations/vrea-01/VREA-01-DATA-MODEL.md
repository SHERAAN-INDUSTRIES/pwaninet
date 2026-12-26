# VREA-01 — Data Model & Storage Design (Amended)

**Status:** Specification. All models are proposals; none exist today (verified: `recommendations/` contains `__init__.py`, `apps.py`, `services/`, `tests.py` only — no `models.py`).

**Golden rules:**
1. **PostgreSQL is the authoritative durable store** for events and affinities. Redis holds only derived, rebuildable hot state.
2. **At-least-once delivery, idempotent processing.** No exactly-once claims across Postgres/Redis/HTTP.
3. **Consent precedes collection.** No behavioural row is written for a user who has not consented (or has opted out) — enforced at the ingest boundary (API-CONTRACTS §2.6).

---

## 1. Entity-relationship overview

```
Post ──┬──< PostEngagementEvent >── User        (durable event log — authority)
       ├──< Like / Comment / Repost / SharedPost (existing social mutations)
       ├──1 ReelDistributionState                (reels lifecycle)
       └──1 PostScore                            (materialised ranking inputs)

User ──┬──< UserAuthorAffinity / UserTopicAffinity / UserFormatAffinity /
       │    UserCommunityAffinity                (decayed EMA affinities)
       ├──< UserNegativePreference               (explicit + implicit negatives)
       ├──1 RecommendationConsent                (telemetry consent state)
       └──~ RecommendationExperiment             (deterministic hash — no rows)
```

Existing structures reused (do NOT duplicate): `Follow` (`users/models.py:533`), `Membership`/`Group` (`groups/models.py:114,28`), `HiddenPost` (`posts/models.py:805`), `HiddenAuthor`/`Block` (`users/models.py`), `AuthorPreference` (`posts/models.py:817`), `SharedPost` (`posts/models.py:837`), `Post.content`/`video_transcript`/`search_vector`/`video_width`/`video_height`/`video_duration` (`models.py:62-140`), `Like`/`Comment`/`Repost` (`models.py:635,644,790`).

---

## 2. Proposed Postgres models

### 2.1 `PostEngagementEvent` — durable behavioural event log (amended)

| Field | Type | Constraints / notes |
|---|---|---|
| `id` | BigAutoField | |
| `event_id` | UUIDField | **`unique=True`, DB-enforced.** Client-generated idempotency key |
| `user` | FK → User, CASCADE, db_index | Viewer |
| `post` | FK → Post, CASCADE, db_index | Subject post |
| `event_type` | CharField(32), choices, db_index | Canonical taxonomy — §2.1a |
| `source` | CharField(8) choices `client\|server`, default `client` | **Server-emitted rows are authoritative for social mutations** |
| `session_id` | CharField(36), db_index, null=True | Client session UUID (canonical length **36**, matches API) |
| `playback_id` | CharField(64), null=True, db_index | Client-generated per-playback-session ID — dedupes watch milestones |
| `value` | FloatField null | Magnitude (watch_ratio 0–1, dwell_ms ≥0); `CHECK value IS NULL OR value >= 0` |
| `metadata` | JSONField default=dict | `{surface, position, shelf, self, schema_v}` — **no free text, no PII** |
| `occurred_at` | DateTimeField, db_index | Client-reported time, clamped server-side to `[ingest−24h, ingest+5min]` |
| `created_at` | DateTimeField auto_now_add, db_index | **Server ingestion time — authoritative ordering** |

**Indexes:**
```python
models.Index(fields=['user', 'occurred_at'])                    # per-user history
models.Index(fields=['post', 'event_type', 'occurred_at'])      # per-post velocity
models.Index(fields=['event_type', 'occurred_at'])              # aggregation scans
models.Index(fields=['session_id', 'occurred_at'])              # session replay/debug
models.Index(fields=['user', 'created_at'])                     # retention/deletion scans
```

#### 2.1a Canonical event taxonomy (single authority for API + model + ranking)

**Client telemetry (`source='client'` — observational, non-authoritative):**

| Event | Semantics | `value` |
|---|---|---|
| `impression` | Post ≥50% visible ≥1s (feed) / active snap item (reels) | dwell_ms optional |
| `watch_start` | Playback actually started (first frame/play event) | — |
| `watch_25` / `watch_50` / `watch_95` | First crossing of 25/50/95% of duration **per `playback_id`** | watch_ratio at crossing |
| `watch_complete` | Media reached end (`ended` event) or ≥99.5% of duration, once per `playback_id` | watch_ratio |
| `replay` | `currentTime` reset to ≤5% after reaching ≥80%, max 2 counted per `playback_id` | loop_index (1–2) |
| `skip_fast` | Advance/close with <2s watched OR <10% of duration on reels; on feed: scroll-pause within 3s of autoplay start | watch_ratio |
| `profile_tap` | Author avatar/name tapped | — |
| `dwell` | Accumulated visible-but-not-playing time on a card (optional, batched) | dwell_ms |

**Server-authoritative (`source='server'` — emitted by backend on successful mutation, never trusted from client telemetry):**

| Event | Emitted by | `value` |
|---|---|---|
| `like` | `toggle_like` success path (`posts/views.py:1297`) | — |
| `comment` | comment creation (`posts/views.py:1268`, `Comment` post_save) | — |
| `repost` | `Repost`/`Post.repost_of` creation (`posts/signals.py:108,216`) | — |
| `share_dm` | `share_post_view` / share API success with `shared_to` user (`posts/views.py:1446`, `models.py:837`) | — |
| `share_external` | share with `shared_link`/external target | — |
| `follow_from_post` | follow action attributed to post context (when attributable) | — |
| `not_interested` | **`POST /feed/feedback/` only — the single authoritative path for explicit negative feedback** (API §3); writes `UserNegativePreference` + this event | — |
| `save` | **Only if/when a server-side Save endpoint exists — currently client-localStorage only (`saved-posts.ts`); WP-F decision D12** | — |
| `hide` | `hide_post` success (`hide_service.py:5`) | — |

**Rules:**
- `watch_95` ≠ `watch_complete`: 95% is a milestone crossing; `watch_complete` requires media end/≥99.5%. Both may fire for one playback.
- `share_dm` is canonical; `send_in_chat` is **removed** (was duplicate semantics).
- Explicit negative feedback has **one authoritative path**: `POST /api/v1/social/feed/feedback/` → `UserNegativePreference` write + `source='server'` `not_interested` event. A client-submitted `not_interested` telemetry event is **not in the client enum** (removed — it was a duplicate authority path).
- `watch_95` and `watch_complete` are **raw milestone signals, not outcomes**. Each `playback_id` produces exactly **one exclusive outcome** by precedence: `completed` (end/≥99.5%) > `near_complete` (≥95%) > `partial` (≥25%) > `skipped` (<25% or `skip_fast`) > `invalid` (failed validation). A playback crossing 95% then completing yields `completed` only — never two outcomes.
- Client-submitted rows with server-authoritative types are stored `source='client'`, flagged `metadata.derived_candidate=true`, and **excluded from engagement aggregates** — they corroborate but never count.
- Self-events (`post.author == user`): stored with `metadata.self=true`, excluded from all affinity/score aggregation.
- Duplicate watch milestones for the same `playback_id` are deduped client-side (emitted once) AND server-side (aggregation counts `DISTINCT playback_id` per threshold).
- Ordering: `occurred_at` for behavioural semantics; `created_at` for ingestion order. Delayed delivery up to 24h accepted; older dropped.
- Schema versioning: envelope `version` (currently 1); per-event `metadata.schema_v` optional; unknown `event_type` → that event dropped, batch still accepted.

#### 2.1b Trust tiers & playback validation (canonical — resolves client/server authority ambiguity)

**Trust tiers for aggregation:**

| Tier | Events | Aggregation treatment |
|---|---|---|
| **A1 — server-authoritative** (`source='server'`) | `like, comment, repost, share_dm, share_external, follow_from_post, not_interested, save*, hide` | Full weight in all aggregates. Emitted inside mutation paths; client copies never substitute |
| **A2 — validated client-observed** (`source='client'`) | `impression, watch_start, watch_25/50/95, watch_complete, replay, skip_fast, profile_tap, dwell` | Eligible for watch/impression/session features **only after playback validation (§below)**. **Influence cap (canonical):** per (user, post, 48h window) a user contributes at most **one** watch outcome — `completed`→weight 3.0, `near_complete`→weight 2.0, all other outcomes→0 — so A2 watch input to `E(p)` is bounded at 3.0 per user per post per window and can never exceed the A1 social-mutation weights in aggregate |

\* `save` exists only if/when D12 (server Save) is approved — until then the event type is reserved and contributes nothing.

**Playback validation rules (server-side, at ingest + re-checked at aggregation):**

1. **Milestone monotonicity:** per `playback_id`, thresholds must be non-decreasing in watch position (`watch_start` → `watch_25` → `watch_50` → `watch_95` → `watch_complete`). `watch_complete` subsumes earlier milestones — a playback reaching completion does not require all milestone rows to exist. Out-of-order or impossible sequences (e.g., `watch_complete` with `occurred_at` before `watch_start`, `watch_95` value <0.95) → playback marked `metadata.suspicious='sequence'`.
2. **Value plausibility:** `value` (watch_ratio) must be ∈ [0,1]; `watched_seconds` implied by ratio×duration must not exceed `duration × 1.5`. Duration outside reel bounds [3s,180s] or feed bounds [3s,600s] → playback invalid.
3. **Replay cap:** max 2 `replay` events counted per `playback_id`; excess flagged suspicious.
4. **Best-outcome dedupe:** per (user, post, window), only the user's single best valid playback outcome counts toward completion/velocity metrics (completed > near_complete > partial > skipped) — one user cannot inflate metrics via repeated playbacks. This is also the **A2 influence cap**: max one outcome, weights {completed:3.0, near_complete:2.0, else:0}.
5. **Suspicious handling — two canonical levels, applied identically everywhere:**
   - **Level 1 (playback):** a playback failing any validation rule is flagged `metadata.suspicious=<reason>`, **persisted** (audit trail), and **excluded from all aggregates** — the row is never deleted for being suspicious.
   - **Level 2 (user-window):** if **>20% of a user's playbacks within an aggregation window are suspicious**, **all** of that user's A2 watch events for that window are excluded from aggregates (persisted rows untouched). Level-2 exclusion applies to watch/impression/session features only — A1 server-authoritative events are unaffected.
   - Suspicious events are reported separately in the ingest response (`suspicious` count — API §2.6) and never silently corrupt legitimate behaviour: only flagged playbacks/users are excluded, never whole accounts.
6. **Cross-check:** `playback_id` reuse across different posts → all associated events dropped (gaming vector, API §2.7).

**Volume/retention:** see §6 (amended capacity model). Raw events retained **90 days**, then batch-deleted by `occurred_at` range (see §4).

### 2.2 `UserAuthorAffinity` — creator affinity

| Field | Type | Notes |
|---|---|---|
| `user` | FK → User | |
| `author` | FK → User | |
| `score` | FloatField default 0 | EMA, clipped to [-4, 4] |
| `impressions` | IntegerField default 0 | Denormalised confidence count |
| `positives`, `negatives` | IntegerField default 0 | Weighted event sums |
| `last_event_at` | DateTimeField null | Drives decay |
| `updated_at` | DateTimeField auto_now | |

`unique_together (user, author)`; index `(user, -score)`. Half-life **14 days**, applied at read + daily sweep.

### 2.3 `UserTopicAffinity` — topic affinity

| Field | Type | Notes |
|---|---|---|
| `user` | FK → User | |
| `topic` | CharField(32), db_index | **Safe content taxonomy — §2.3a** |
| `score` | FloatField | EMA clipped [-4,4] |
| `confidence` | FloatField | impression-weighted ∈ [0,1] |
| `last_event_at`, `updated_at` | DateTime | |

`unique_together (user, topic)`. Half-life **21 days**.

#### 2.3a Safe topic taxonomy (canonical, replaces earlier list)

Content-descriptive categories only — **no identity attributes**. Removed vs. earlier draft: `faith` (and any religion/politics/health/orientation-adjacent categories). Canonical v1 vocabulary:

```
academic, careers, events, sports, music, arts, food, memes,
technology, design, news, community, entrepreneurship, films, other
```

`other` is the honest bucket — never force-fit. Expansion requires taxonomy review (no sensitive categories, ever). Topic labels assigned to posts at aggregation time by lexicon match over `content` + `video_transcript` (+ `search_vector` terms); a post may carry multiple labels summing to 1.

### 2.4 `UserFormatAffinity` — content-format preference

| Field | Type | Notes |
|---|---|---|
| `user` | FK → User | |
| `format` | CharField(16) choices: `text, image, video, reel, audio, link, document` | Derived per post at feature time |
| `score` | FloatField | EMA |
| `impressions`, `engagements` | Integer | Confidence |
| `last_event_at`, `updated_at` | DateTime | |

`unique_together (user, format)`.

### 2.5 `UserCommunityAffinity` — group/community affinity

| Field | Type | Notes |
|---|---|---|
| `user` | FK → User | |
| `group` | FK → `groups.Group` | **Required** — general/vasto-wide affinity lives in a dedicated `group=NULL`-free design: use a sentinel `Group` row or a separate `scope` CharField. **Resolved: add `scope` CharField(16) `group|general`, `group` FK null allowed only when scope='general'** |
| `score` | FloatField | EMA |
| `last_event_at`, `updated_at` | DateTime | |

`unique_together (user, scope, group)` — Postgres 15+ treats NULLs as distinct under `NULLS NOT DISTINCT` option; use `UniqueConstraint(nulls_distinct=False)` or the scope sentinel. Implementation detail fixed at WP-B; contract: one row per (user, community-or-general).

### 2.6 `UserNegativePreference` — durable negatives

| Field | Type | Notes |
|---|---|---|
| `user` | FK → User | |
| `kind` | CharField(16) choices: `author, topic, format` | |
| `target` | CharField(64) | author_id / topic key / format |
| `source` | CharField(16) choices: `explicit, implicit` | |
| `strength` | FloatField | 0..1; **canonical `'less'` mapping = 0.5** |
| `expires_at` | DateTimeField null | Implicit entries TTL **30 days**; explicit never expire (user-controlled) |
| `created_at`, `updated_at` | DateTime | |

`unique_together (user, kind, target)`. Hard exclusions (`'none'`, blocks, hidden) remain in existing tables — this table holds *soft* negatives only.

### 2.7 `PostScore` — materialised ranking inputs (amended)

| Field | Type | Notes |
|---|---|---|
| `post` | OneToOneField → Post | |
| `engagement_24h` | FloatField | Analytics window (dashboards) |
| `engagement_48h` | FloatField | **Canonical ranking window** (RANKING-SPEC F3) |
| `engagement_7d` | FloatField | Analytics window |
| `watch_score` | FloatField null | Reel-only: completion/rewatch weighted |
| `impressions_24h` | IntegerField | **Unique** impressions (distinct user per 24h) |
| `impressions_48h` | IntegerField | Unique impressions, ranking window |
| `skip_rate` | FloatField null | skip_fast / impressions_48h |
| `share_rate` | FloatField null | shares / impressions_48h |
| `topic_labels` | JSONField default=list | `[{topic, weight}]` — set at aggregation |
| `format` | CharField(16) | Denormalised for rank-time O(1) |
| `computed_at` | DateTimeField | Freshness marker |

`engagement_*` weights (canonical, RANKING-SPEC F3): like=1.0, comment=2.5, repost=4.0, share_dm/share_external=6.0 (A1); **watch term = 3.0·U_completed + 2.0·U_near_complete** where U_* = distinct users whose single best valid A2 outcome in the window is that class — mutually exclusive, ≤3.0 watch-weight per user per post per window (§2.1b); save=5.0 **reserved but inactive until D12 approves a server Save**. Client-submitted copies of server-authoritative types are excluded (`derived_candidate`).

### 2.8 `ReelDistributionState` — reels lifecycle (amended)

| Field | Type | Notes |
|---|---|---|
| `post` | OneToOneField → Post | Reel posts only |
| `state` | CharField(16) choices: `TEST, PROMOTE, SATURATED, SUPPRESS, REVIEW` | Single writer: `reel_distribution_tick` |
| `seed_impressions` | IntegerField default 0 | **Unique** impressions served in TEST |
| `seed_watch_starts` | IntegerField default 0 | Unique users starting playback — informational; the TEST gate uses `n_valid` (valid outcomes, RANKING-SPEC §5) |
| `metrics` | JSONField | Snapshot at each transition: `{p_obs, p_est, ci_lower, ci_upper, sat, insufficient_data, skip_rate, share_rate, baseline, n_valid, outcome_counts}` — three separate quantities per RANKING-SPEC §4/§5 |
| `suppression_kind` | CharField(16) null choices: `performance, policy, media` | Distinguishes metric-driven suppression from moderation/media failures — governs REVIEW eligibility (RANKING-SPEC §5) |
| `reentry_count` | IntegerField default 0 | TEST re-entries via REVIEW; max 2 per reel lifetime |
| `cooldown_until` | DateTimeField null | Earliest automatic SUPPRESS→REVIEW eligibility |
| `state_changed_at`, `promoted_at` | DateTime null | |
| `review_reason` | CharField(64) null | Why REVIEW/SUPPRESS triggered; `repeat_failure` marks terminal suppression |
| `reviewed_by` | FK → User, null | Moderator who approved/denied REVIEW→TEST (human gate, RANKING-SPEC §5 rule 2) |

Transitions fully specified in RANKING-SPEC §5 (second-pass canonical). All thresholds marked PROVISIONAL pending WP-G experiment data.

### 2.9 `RecommendationExperiment` — A/B framework

| Field | Type | Notes |
|---|---|---|
| `key` | CharField(64) unique | e.g. `feed_algo_v2` |
| `variants` | JSONField | `{control: 50, treatment: 50}` |
| `status` | CharField(16) | draft/running/concluded |
| `started_at`, `ended_at` | DateTime null | |

Assignment: deterministic `sha256(experiment_key + '|' + user_id) % 100` → variant bucket. No per-user rows.

### 2.10 `RecommendationConsent` — telemetry consent (new, required before WP-A)

| Field | Type | Notes |
|---|---|---|
| `user` | OneToOneField → User | |
| `telemetry` | BooleanField default=False | **Default OFF until founder approves default-ON** — see §4.2 |
| `consented_at`, `withdrawn_at` | DateTime null | Audit trail |
| `policy_version` | CharField(16) | Which privacy notice version was accepted |

Ingest boundary rejects events for users without `telemetry=True` **or** with `withdrawn_at` set (API-CONTRACTS §2.6). Withdrawal triggers async deletion (§4.2).

### 2.11 `FeedSession` — durable pagination snapshot backing (new, RANKING-SPEC §8 / API §5)

| Field | Type | Notes |
|---|---|---|
| `id` | UUIDField primary_key | `feed_sid`, embedded (signed) in cursor |
| `user` | FK → User, db_index | |
| `surface` | CharField(8) | `feed` or `reels` |
| `candidate_ids` | JSONField | Ordered list of post PKs (or share_ids) — the materialised ranking |
| `algo_version`, `config_version` | CharField(32) | Ranking snapshot identity |
| `created_at` | DateTimeField auto_now_add | |
| `expires_at` | DateTimeField, db_index | `created_at + 30min`; rows purged by periodic task |

**Why Postgres, not Redis-only:** cursor stability must survive Redis flush/restart; a JSON list of ≤300 IDs is small (~10–20KB). Redis may mirror it as hot cache (`recs:feedpage:{feed_sid}`), but Postgres is authoritative — satisfies "Redis never sole authority" for anything affecting correctness.

Hot mirror: `recs:feedpage:{feed_sid}` → JSON `{ids, offset_state}` TTL = remaining session life. On miss, read Postgres row.

### 2.12 Optional: `UserInterestProfile` (summary row)

Denormalised per-user top-k summary refreshed hourly — **deferred**: only build if profiling shows affinity-table lookups are hot (decision D3, unchanged).

---

## 3. Redis structures (derived, rebuildable)

Namespace `recs:` via `pwaninet/redis_client.py` pooled client. **Every key is recomputable from Postgres**; a `rebuild_recs_redis` management command replays events.

| Key pattern | Type | Contents | TTL | Writer | Reader |
|---|---|---|---|---|---|
| `recs:session:{uid}:{sid}` | Hash | topic/author/format weights, counters | 2h sliding | ingest (post-commit, best-effort) | ranker |
| `recs:post:{post_id}:counters` | Hash | per-type 24h counters (hot hint only) | 48h | ingest (post-commit) | aggregation cross-check |
| `recs:user:{uid}:top_authors` / `:top_topics` | Sorted set | affinity top ~200 | 24h | aggregation | candidate gen/ranker |
| `recs:feedpage:{feed_sid}` | String JSON | mirror of FeedSession | = session remaining | feed view | feed view |
| `recs:reel:{post_id}:queue` | Sorted set | TEST pool by seed score | state-driven | distribution tick | reels candidate gen |
| `recs:rate:{kind}:{id}` | String | fixed-window rate limits | window | ingest | ingest |
| `recs:agg:watermark` | String | last processed `created_at`/`id` | — | aggregation | aggregation |
| `recs:consent:{uid}` | String | consent cache (1h) | 1h | consent endpoints | ingest fast-path |

**Post-commit ordering (amended):** Redis updates happen **only after** the Postgres transaction commits. Redis failure never rolls back or invalidates persisted events; the hourly `reconcile_recs_redis` task replays Postgres→Redis for any drift window.

---

## 4. Data lifecycle, consent & deletion (amended)

### 4.1 Retention

| Data | Retention | Mechanism |
|---|---|---|
| `PostEngagementEvent` | **90 days** | Nightly `prune_events`: delete by `occurred_at < now−90d` in **range-scaled batches** — batch size = `max(10k, projected_daily_volume/20)` capped 200k, looped until done, off-peak. When monthly partitioning lands (capacity trigger **T2** — events table >50M rows or >100 GB heap), retention becomes `DROP PARTITION` — O(1). |
| Affinity rows | Indefinite while score > prune floor (~0.01); else swept | `decay_affinities` daily |
| `FeedSession` | 30 min TTL semantics; rows deleted by `expires_at` sweep hourly | `purge_feed_sessions` Beat task |
| `ReelDistributionState`, `PostScore`, `RecommendationExperiment` | Indefinite (operational/analytical) | — |
| Redis | All TTL-bound or rebuilt | — |

### 4.2 Consent & withdrawal (required before WP-A ships)

- **Model:** opt-out telemetry with explicit in-product notice at first feed load + Settings → Privacy toggle (`RecommendationConsent`). **Default state is a founder decision (D11)** — spec supports either; collection starts only for `telemetry=True`.
- **Withdrawal flow:** toggle off → `withdrawn_at=now` → async task `purge_user_telemetry(user)`:
  1. Delete `PostEngagementEvent` rows where `user=` (batched).
  2. Delete `User*Affinity`, `UserNegativePreference(source='implicit')` rows.
  3. Delete Redis `recs:session:{uid}:*`, `recs:user:{uid}:*`, `recs:consent:{uid}`.
  4. Retain **explicit** user controls (`AuthorPreference`, `HiddenPost`, `HiddenAuthor`) — those are user-set preferences, not telemetry.
  5. Ingest boundary immediately rejects further events (`consent` checked per batch, cached 1h in Redis, invalidated on change).
- **Re-consent:** `consented_at` updates, `withdrawn_at` cleared; affinities rebuild from scratch (no resurrection of deleted data — correct and acceptable).
- **Profile reset:** Settings action → same purge + `FeedSession`/experiment-neutral state cleared; user returns to cold-start priors.
- **Content-author deletion:** events where the deleted user is `post.author` remain (they describe viewer behaviour toward a post; post cascade deletes them anyway via `post` FK when posts are deleted). Events where deleted user is the *viewer* cascade via `user` FK.
- **Security/abuse telemetry separation:** rate-limit counters, abuse flags, and `Review` states are **security telemetry**, governed by security retention (not the 90-day recs window) and never used for ranking features.
- **Backups:** Postgres backups inherit table retention; no special handling needed beyond documenting that restored backups may contain events younger than their logical deletion if restore precedes the next prune — acceptable, disclosed.
- **Access control:** event/affinity tables readable only by aggregation tasks and a designated analytics role; never exposed via API responses (only coarse `reasons` strings leave the server).
- **Sensitive inference prohibition:** the taxonomy (§2.3a) contains only content descriptors. Aggregation code must not derive or store identity attributes (religion, politics, health, orientation, etc.). Lexicon is the enforcement point.

---

## 5. Update frequency summary

| Job | Schedule | Work |
|---|---|---|
| `aggregate_events` | Celery Beat, 15 min | Watermark-driven fold → affinity EMAs, PostScore, Redis mirrors |
| `decay_affinities` | Beat, daily | Half-life decay + prune ~0 rows |
| `prune_events` | Beat, nightly (off-peak) | Range-scaled batched delete >90d (§4.1) |
| `reconcile_recs_redis` | Beat, hourly | Replay Postgres→Redis for drift repair |
| `reel_distribution_tick` | Beat, 10 min | TEST→PROMOTE/SUPPRESS/REVIEW transitions |
| `purge_feed_sessions` | Beat, hourly | Delete expired `FeedSession` rows |
| `purge_user_telemetry` | On withdrawal / account deletion | §4.2 |
| `rebuild_recs_redis` | Manual/ops | Full Redis rebuild |

---

## 6. Capacity model (amended — consistent assumptions)

**Canonical assumptions (labelled, not measured):**
- Events per active user per day: **~90** (≈3 feed sessions × ~30 events: impressions+watch milestones+actions).
- DAU scenarios below; "monthly rows" = DAU × 90 × 30.
- Row size estimate ~0.6 KB heap+index → storage = rows × 0.6KB.
- Peak ingest: events arrive in client batches; assume worst-case 50% of daily events in a 3h evening window.

| DAU | Events/day | Rows/month | Storage/month (est.) | 90-day live set | Peak ingest (events/s) |
|---|---|---|---|---|---|
| 1,000 | 90k | 2.7M | ~1.6 GB | ~5 GB | ~4 |
| 10,000 | 900k | 27M | ~16 GB | ~50 GB | ~42 |
| 50,000 | 4.5M | 135M | ~80 GB | ~240 GB | ~210 |
| 100,000 | 9M | 270M | ~160 GB | ~480 GB | ~420 |
| 1,000,000 | 90M | 2.7B | ~1.6 TB | ~4.8 TB | ~4,200 |

These are **projections for capacity planning, not measurements**. Actuals come from WP-A telemetry.

**Evidence-based triggers (canonical — replaces conflicting earlier thresholds):**

| ID | Trigger (measured) | Action |
|---|---|---|
| T1 | Feed/reels p95 > 400ms sustained 7d | Page-result caching; candidate precompute for top users |
| T2 | Events table > 50M rows OR > 100 GB heap | Monthly `occurred_at` partitioning; retention → `DROP PARTITION` |
| T3 | Ingest p95 > 500ms or write contention | Increase batch cap to 100; dedicated `recs_queue` workers |
| T4 | `aggregate_events` duration > 10 min | Parallelise by `post`/`user` hash shard; lengthen Beat interval |
| T5 | Redis memory > 70% of instance | Trim sorted-set caps; shorten TTLs; evaluate dedicated Redis DB |
| T6 | Feed DB read replicas needed (CPU >70% sustained) | Read replica for candidate/score reads; writes stay primary |
| T7 | Analytics queries degrade OLTP | Export events to columnar store (BigQuery/ClickHouse) — **only** when triggered |
| T8 | 1M DAU sustained | Re-evaluate streaming infra (Kafka/Kinesis) and learned ranker — documented decision point, not a schedule |

**Explicitly not introduced:** Kafka, Elasticsearch, dedicated recs microservice, vector DB — none justified below T2/T7/T8 thresholds.

---

## 7. Consistency & failure model

- **Ingest idempotent & countable:** single parameterized multi-row `INSERT INTO post_engagement_event (...) VALUES (...),(...) ON CONFLICT (event_id) DO NOTHING RETURNING event_id` inside `transaction.atomic()` (API-CONTRACTS §2.4). `accepted` = rows returned by `RETURNING`; `deduped` = valid submissions − accepted. Django's `bulk_create(ignore_conflicts=True)` cannot report per-row insertion and is **not** used for the response contract; the raw cursor is the specified mechanism (≤50 rows/batch — one round trip). Duplicate submissions return accurate `deduped` counts with zero duplicate rows.
- **Aggregation at-least-once:** watermark `(last_created_at, last_id)` in Redis `recs:agg:watermark`; window recompute (not blind increments) where feasible → reprocessing is naturally idempotent; crash mid-window → watermark unchanged → replay.
- **Redis loss:** rebuild from Postgres; feed degrades to Postgres affinity reads until mirror repopulates.
- **Postgres loss:** events are telemetry, not user content — loss acceptable and disclosed; affinities rebuild from remaining events.

---

*End of data model. Ranking mathematics in `VREA-01-RANKING-SPEC.md`.*
