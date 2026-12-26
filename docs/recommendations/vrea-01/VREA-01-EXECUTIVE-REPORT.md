# VREA-01 — Executive Report

**Status:** Read-only architecture specification complete. No implementation performed or authorised.
**Date:** 2026-12-26 · **Author:** Devin (for Engineer / Boss Ramsey)

---

## 1. Current-state assessment

Vasto's feed and reels run on a **single static SQL ranking** (`posts/queries/feed_queries.py:18-104`) that combines hard priority tiers (followed=100, group=80, academic=70/50/40, default=20) with a lifetime engagement score (likes + comments×2 + reposts×3) and a 6-bucket recency step function. Keyset cursor pagination is correctly implemented (`feed_service.py:30-60`).

**The core finding:** the system has **no behavioural telemetry whatsoever**. It cannot observe impressions, watch time, completion, skips, or DM shares — the signals that power every modern recommendation system. Ranking is therefore blind to what users actually consume. Everything else follows from that:

- `author_affinity` annotation is dead code (uniform +30 inside a tier where it can't differentiate).
- `AuthorPreference='less'` is stored but never enforced — a broken user control.
- Reels inherit feed scoring; the carousel is pure recency; `media=video` doesn't enforce `is_reel` (landscape videos leak into `/reels`).
- No exploration, no diversity rules, nondeterministic feed composition (`random.randint` slot).

**Assets verified that de-risk the rebuild:** Redis cache + pooled client, Celery + Beat with dedicated queues, `PostEngagementEvent`-ready schema space in `posts`, `video_transcript`/`search_vector` for topic extraction, a full social graph (`Follow`, `Membership`), `SharedPost` share records, a client-side QoE recorder that already captures playback events but transmits nothing (`media-engine/qoe.ts`), rich video progress hooks (`video-player.tsx:424`, `fullscreen-reel.tsx:576`), and an embedding microservice (`spark_vector`, 768-dim e5) that exists but is Spark-scoped.

## 2. Recommended architecture (summary)

**Instagram-style two-stage pipeline, adapted to Vasto's stack:**

1. **Behavioural intelligence** — `PostEngagementEvent` durable log + batched ingest endpoint + client emitter (reuses existing visibility/progress/share hooks).
2. **Interest modelling** — decayed EMA affinity tables (author, topic, format, community) + explicit/implicit negative preferences.
3. **Candidate generation** — 9 bounded strategies (followed, communities, academic, second-degree, similar, trending, fresh, unexplored, reels pool).
4. **Deterministic ranking** — explainable linear scorer `S_feed`/`S_reel` over ~10 normalised features; weights versioned and calibratable; learned ranker deferred.
5. **Session overlay** — Redis session interest, ±25% bounded boost, 2h TTL, never persisted.
6. **Diversity composition** — author/topic/community caps, deterministic slots, adaptive exploration quota.
7. **Reels as separate product** — dedicated pool, watch-satisfaction-dominated score, staged TEST→PROMOTE→SATURATED→SUPPRESS distribution with Wilson-bound confidence and manipulation guards.

Full detail: `VREA-01-ARCHITECTURE.md`, `VREA-01-RANKING-SPEC.md`, `VREA-01-DATA-MODEL.md`, `VREA-01-API-CONTRACTS.md`.

## 3. Critical design decisions

| # | Decision | Rationale |
|---|---|---|
| D1 | New models live in `posts` app (or new `recs` app — **founder decision**) | `recommendations/` is service-only today; either works, but one canonical home avoids split-brain |
| D2 | Separate `UserFormatAffinity` table vs JSON on profile | Table recommended — uniform EMA logic |
| D3 | `UserInterestProfile` summary row optional | Skip unless profiling shows affinity lookups are hot |
| D4 | Post topics: join table vs JSON on `PostScore` | Controlled-vocabulary lexicon first; join table cleaner for Phase-3 embeddings |
| D5 | `AuthorScore`: Postgres rollup vs Redis-only | Postgres recommended — quality feature needs durability |
| D6 | Client-emitted like/comment/repost events vs server-side signals | Client first (has surface/position context); server signals as deduped backup later |
| D7 | `algo=v2` opt-in param vs automatic experiment assignment | Param now; deterministic-hash experiment assignment in WP-G |
| D8 | Reels endpoint `/api/v1/social/reels/` replaces `media=video` over time | Dedicated contract; `media=video` kept for backward compat |
| D9 | Controlled topic vocabulary (~15–30 campus domains) vs embeddings now | Lexicon now — cheap, explainable; `spark_vector` reuse is Phase-3 optional pending cross-app approval |
| D10 | 90-day raw event retention, aggregate affinities indefinite | Balances behavioural privacy vs model quality |

## 4. What requires founder approval

1. **Backend scope** — WP-A+B+C touch `posts`, new `recs` models, migrations, Celery tasks, new endpoints. Per AGENTS.md §4 this needs one scoped approval covering the package.
2. **`spark_vector` reuse** — embedding the feed/reels domain encroaches on Spark's service boundary; defer decision to Phase 3.
3. **Spark/SALS silo** — recommendation behavioural data must stay out of Spark conversational memory and academic inference unless a separate architecture is approved. Current design enforces this.
4. **Consent/UX copy** — behavioural tracking needs transparent user-facing explanation; WP-F controls ship with it.
5. **Hosted deployment** — WP releases follow AGENTS.md §10 (`hosted:release` for full-stack); standing authorization covers dev only.

## 5. Unresolved questions

- **DAU reality check:** all scale projections are hypothetical. What's the actual current DAU/event-volume expectation? Affects whether WP-H partitioning is ever needed.
- **Topic taxonomy ownership:** who owns the campus-domain lexicon (15–30 topics)? Needs domain input from the product owner.
- **Reels content mix:** what fraction of posts are actually reels today? Determines whether WP-D or WP-C delivers value first.
- **`is_reel` enforcement:** cheapest correct fix — denormalised `is_reel_flag` at ingest vs DB expression? Needs a quick probe of video pipeline write paths.
- **Event consent model:** opt-in vs opt-out for behavioural telemetry? (Campus product, likely opt-out with controls, but founder call.)
- **Group posts in discovery:** should non-member group content (`post_visibility='everyone'`) be eligible for discovery shelf, or members-only? Privacy review needed.

## 6. Dependencies & risks

- **Hard dependency:** WP-A instrumentation must soak ≥1 week before WP-B/C tuning — the #1 schedule risk.
- **Celery Beat** already runs sub-minute schedules; aggregation at 15-min cadence fits existing ops (`serve_beat.sh`, `dev-services.py`).
- **Cursor v2** is the subtlest correctness risk — needs the same rigor the current 4-key codec received.
- **Topic extraction quality** is the biggest *quality* risk; mitigated by priors and coarse vocabulary.
- **Scope discipline:** the roadmap explicitly defers collaborative filtering, learned rankers, Kafka, vector DBs — each has a documented threshold trigger rather than a date.

## 7. Recommended implementation sequence

```
WP-A (instrumentation) → 1wk soak → WP-B (data model) → WP-C (feed v2)
                                    ↘ WP-D (reels) — parallel after events flow
WP-F (feedback controls) — early, independent, small
WP-E (session) — after WP-C
WP-G (experiments) — once v2 live
WP-H (scale) — threshold-triggered
```

Estimated total: ~4–6 engineer-months for WP-A through WP-G at part-time pace; WP-D is the largest single package.

## 8. Evidence base

- Every current-state claim cites `file:line` in `VREA-01-ARCHITECTURE.md` §1.
- External mechanisms traced to Meta system cards, RecSys/KDD papers (YouTube two-stage, Wide&Deep, DLRM, GRU4Rec, LinUCB, Monolith) — see `VREA-01-RESEARCH-REFERENCES.md` with confidence tiers. TikTok claims flagged as secondary-source only.
- Vasto proposals are explicitly labelled as such — no invented citations.

## 9. Confirmation

**No implementation, migration, deployment, commit, or production change occurred.** All work was read-only repository inspection plus specification documents written under `pwaninet/docs/recommendations/vrea-01/`. Implementation requires separate explicit founder approval.

---

## Files created

| File | Location |
|---|---|
| VREA-01-ARCHITECTURE.md | `~/projects/pwaninet/docs/recommendations/vrea-01/` |
| VREA-01-DATA-MODEL.md | same |
| VREA-01-RANKING-SPEC.md | same |
| VREA-01-API-CONTRACTS.md | same |
| VREA-01-IMPLEMENTATION-ROADMAP.md | same |
| VREA-01-RESEARCH-REFERENCES.md | same |
| VREA-01-EXECUTIVE-REPORT.md | same |
