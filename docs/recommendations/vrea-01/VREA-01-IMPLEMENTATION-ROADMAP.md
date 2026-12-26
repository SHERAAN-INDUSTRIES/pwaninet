# VREA-01 — Implementation Roadmap

**Status:** Specification. **No work package is authorised by this document.** Implementation requires separate founder approval per the VREA-01 assignment boundary and the backend-approval gate in `AGENTS.md` §4.

---

## 1. Work packages

Effort: **S** < 1 week, **M** 1–3 weeks, **L** > 3 weeks (single engineer, part-time assumptions).

| WP | Title | Depends on | Effort | Delivers |
|---|---|---|---|---|
| **WP-A** | Instrumentation foundation | — | M | Event model, ingest endpoint, client emitter, first signals flowing |
| **WP-B** | Data model & aggregation | WP-A | M | Affinity tables, PostScore, Celery aggregation, Redis mirrors |
| **WP-C** | Ranker v2 (feed) | WP-B | M | Candidate strategies, deterministic scorer, composition, `algo=v2` |
| **WP-D** | Reels engine | WP-A, WP-B | L | Reel pool, distribution state machine, `S_reel`, `/reels/` endpoint |
| **WP-E** | Session personalisation | WP-A, WP-C | S–M | Session Redis state, bounded boost in scorer |
| **WP-F** | Feedback & controls | WP-A | S | `/feed/feedback/`, `'less'` enforcement, implicit negatives |
| **WP-G** | Evaluation & experimentation | WP-C | M | Metrics pipeline, `RecommendationExperiment`, dashboards |
| **WP-H** | Scale hardening | WP-C, data | M | Partitioning, caching, query optimisation, rebuild tooling |

---

## 2. WP-A — Instrumentation foundation

**Goal:** every meaningful user-content interaction produces a durable, queryable event. Nothing downstream works without this.

### Backend
- Migration: `PostEngagementEvent` (DATA-MODEL §2.1) — fields, 4 indexes, `event_id` unique, value check constraint.
- `posts/api_feed_events.py`: `POST /api/v1/social/feed/events/` per API-CONTRACTS §2 — auth gate, rate limit (fixed-window, `_fixed_window_limited` pattern), schema validation, `share_id`→PK resolution via `visible_posts_for`, `bulk_create`, Redis dedupe + counter increments.
- Route registration in `posts/urls.py` or `pwaninet/urls.py` alongside existing `/api/v1/social/` routes (`posts/urls.py:16-20` pattern).
- Tests: `posts/tests/` — auth required, batch limits, dedupe idempotency, invisible-post drop, rate limit, self-event flag, malformed events.

### Frontend
- `src/features/social-home/recommendation-events.ts`: session ID (`sessionStorage` UUID), event queue, batch flush (20 events/10s), `keepalive` fetch + `sendBeacon` on `pagehide`, IndexedDB outbox (cap 500, FIFO), try/catch isolation.
- Emitters (minimal viable set first):
  - `post-card.tsx` — `impression` via IntersectionObserver ≥50%/1s.
  - `video-player.tsx` — `watch_start`, `watch_25/50/95/complete` from `onTimeUpdate`+`duration` (`:424-434`), `skip_fast` heuristic.
  - `fullscreen-reel.tsx` — same milestones via `position`/`duration` (`:576-592`), `skip_fast` on `onActiveChange` swipe-away <10%.
  - `post-actions.ts` callers — `like`, `comment`, `repost`, `hide`, `share_dm`/`share_external` from `share-ui.tsx`.
- `feed.ts` — extend `FeedQuery` with `session` (param plumbing only; `algo` comes in WP-C).
- Tests: emitter unit tests (queue, batching, dedupe, offline outbox); component tests asserting events fire on visibility/play thresholds; no-event-on-hidden-tab.

### Acceptance criteria
- [ ] ≥95% of impressions on feed posts produce an event row within 60s under normal connectivity.
- [ ] Replaying the same batch twice yields `deduped` count, zero duplicate rows.
- [ ] Events endpoint p95 < 150ms at 50-event batches; zero impact on feed latency (async Redis only).
- [ ] Offline: events queue survives reload, replay on reconnect, cap enforced.
- [ ] No telemetry code path can throw into render/playback (fault-injection test).
- [ ] Django tests pass; `npm run lint`/`tsc`/`vitest` green; hosted deploy verified per AGENTS.md §10.

### Rollout
Ship dark (emit only). Verify event volume/quality for 1 week before WP-B consumes it.

---

## 3. WP-B — Data model & aggregation

**Goal:** raw events become durable user/post intelligence.

### Backend
- Migrations: `UserAuthorAffinity`, `UserTopicAffinity`, `UserFormatAffinity`, `UserCommunityAffinity`, `UserNegativePreference`, `PostScore`, `AuthorScore` (or Redis rollup — decide D5), `ReelDistributionState` (needed by WP-D; may land here), `RecommendationExperiment`.
- Topic extraction service `recommendations/services/topics.py`: controlled vocabulary lexicon matched over `content` + `video_transcript` (+ `search_vector` terms); assigns `PostTopic` labels (join table or JSON on PostScore — D4). Hook into post-save or aggregation (prefer aggregation — no write amplification on post create).
- Celery tasks `recommendations/tasks.py`:
  - `aggregate_events` (Beat 15min): watermark in Redis; fold events → affinity EMAs (β=0.9), PostScore upsert, Redis mirrors (`recs:user:{uid}:top_*`, `recs:post:{id}:score`).
  - `decay_affinities` (Beat daily): half-life decay + prune ~0 rows.
  - `prune_events` (Beat daily): batched delete >90d.
  - `rebuild_recs_redis` (manual): full rebuild.
- New Celery queue `recs_queue` optional; default queue acceptable at current scale.
- Tests: EMA math, decay, watermark idempotency, topic extraction fixtures, retention job, rebuild correctness.

### Acceptance criteria
- [ ] After simulated events, affinity rows match hand-computed EMA within tolerance.
- [ ] Aggregation is idempotent (re-run same window → same scores).
- [ ] Redis flush → `rebuild_recs_redis` restores hot state; feed reads still correct from Postgres.
- [ ] `makemigrations --check` clean; migrations tested on isolated DB; `manage.py test recommendations posts` green.
- [ ] Account deletion removes all user affinity/event rows (`account_deletion.py` extended).

---

## 4. WP-C — Feed ranker v2

**Goal:** `algo=v2` personalised feed, behind flag, rollback-safe.

### Backend
- `recommendations/services/candidates.py`: strategy functions C1–C9 (ARCHITECTURE §3.3) returning bounded querysets; union+dedupe.
- `recommendations/services/ranking.py`: feature computation + `S_feed` assembly (RANKING-SPEC §2–3); weights in versioned config.
- `recommendations/services/composition.py`: diversity rules + deterministic slots.
- `posts/services/feed_service.py`: `get_ranked_feed_v2` alongside v1; cursor v2 encode/decode.
- `api_home.py`: `algo`/`session` params, `recs` response block, `reasons` templates.
- Fix verified defects in passing: enforce `AuthorPreference='less'` as score penalty (WP-F may own this — coordinate), remove/replace dead `author_affinity` annotation in v2 path (leave v1 untouched).
- Tests: unit tests per feature transform; scorer determinism; composition caps; cursor round-trip; v1/v2 isolation; privacy exclusions still absolute.

### Frontend
- `feed.ts`: `FeedQuery.algo`, `session`; parse `recs` block.
- `home-view.tsx`/`reels-page.tsx`: pass session ID; `algo=v2` behind experiment assignment (WP-G) or dev flag.
- Optional: surface `reasons` as subtle badges (design decision — not required for ranking to work).

### Acceptance criteria
- [ ] `algo=v2` feed returns personalised ordering; `algo` absent → byte-identical v1 behaviour.
- [ ] Same cursor+state → identical page (determinism test).
- [ ] Diversity: no >2 consecutive same-author posts in test fixtures; topic cap enforced.
- [ ] p95 feed latency ≤ v1 + 30ms (feature loads are O(1) Redis/Postgres lookups).
- [ ] All hard exclusions (block/hide/private/'none') verified in v2 path.
- [ ] Offline replay harness compares v1 vs v2 on logged sessions.

---

## 5. WP-D — Reels engine

**Goal:** dedicated reels recommendation with staged distribution.

### Backend
- `recommendations/services/reels.py`: reel candidate pool (`is_reel` enforced — add DB-level flag `Post.is_reel_flag` maintained at ingest/probe time, or expression index; verify cheapest correct approach), `S_reel` scorer, `/api/v1/social/reels/` endpoint.
- `ReelDistributionState` machine + `reel_distribution_tick` Celery task (Beat 10min): TEST→PROMOTE/SUPPRESS per RANKING-SPEC §5 with Wilson bounds.
- Seed audience selection: followers cap 200 + academic peers cap 100 + discovery slice 50.
- Manipulation guards: new-account weighting, velocity anomaly → REVIEW.
- Fix verified defect: `media=video` stream must not serve landscape videos (`feed_service.py:108`); `/reels/` endpoint supersedes it.
- Tests: state machine transitions, Wilson-bound promotion, seed audience composition, landscape exclusion, per-author TEST cap.

### Frontend
- `reels-page.tsx`: switch stream source from `readReelFeed(media=video)` to `/api/v1/social/reels/`; keep seed-post lookup (`post=` param).
- `fullscreen-reel.tsx`: emit reel watch events with `surface='reels'` (WP-A hooks extended).
- `feed.ts`: `readReels` function + types.

### Acceptance criteria
- [ ] New vertical reel enters TEST, accumulates bounded seed impressions, transitions per thresholds.
- [ ] Landscape video never appears in `/reels/` results (regression test).
- [ ] SUPPRESS reversible via REVIEW; no auto-permanent suppression.
- [ ] Reels p95 latency ≤ feed p95; swipe pagination unchanged UX.
- [ ] Watch-ratio signals measurably change ordering (A/B or replay evidence).

---

## 6. WP-E — Session personalisation

**Goal:** within-session adaptation ("reads my mind"), zero long-term footprint.

### Backend
- `recommendations/services/session.py`: Redis hash update on ingest (topic/author/format weights), `M_session` computation.
- Scorer integration: bounded [0.75,1.25] multiplier (RANKING-SPEC F9).
- Session cap: max 10 active sessions/user; TTL 2h sliding.

### Frontend
- Already sends `session_id` (WP-A); ensure feed/reels requests include `session` param.

### Acceptance criteria
- [ ] Watching 3 same-topic reels shifts subsequent reel ordering measurably within session.
- [ ] Skip-storm on a topic reduces its session boost; effect gone after TTL/expiry.
- [ ] No session data written to Postgres affinity tables (verify by inspection + test).
- [ ] Logout/account-switch clears session Redis keys.

---

## 7. WP-F — Feedback & controls

**Goal:** user-facing negative controls actually work.

### Backend
- `POST /api/v1/social/feed/feedback/` per API-CONTRACTS §3.
- Enforce `AuthorPreference='less'` in v2 scorer (penalty F8); keep `'none'` hard exclusion.
- Implicit negatives: `UserNegativePreference(source=implicit)` auto-created on repeated `skip_fast`/`not_interested` (≥3 in 7d), TTL 30d.
- Frontend: "Not interested" / "See less like this" in post sheet (`post-sheet.tsx`) and reel overflow menu; topic-level option where topics are exposed.

### Acceptance criteria
- [ ] 'less' preference demonstrably demotes author in v2 feed (test).
- [ ] `not_interested` reduces similar content within session and dampens long-term affinity.
- [ ] Undo path restores prior state.
- [ ] All controls work on reels surface too.

---

## 8. WP-G — Evaluation & experimentation

**Goal:** prove the engine works; prevent metric-gaming.

### Backend
- `RecommendationExperiment` model + deterministic hash assignment (`sha256(key+user_id)`).
- `algo` auto-assignment: experiment `feed_algo_v2` routes % of users to v2 (server-side, transparent to client).
- Metrics job: nightly rollup from `PostEngagementEvent` → experiment report (watch satisfaction, share rate, CTR, negative rate, diversity index, new-creator exposure, retention proxy).
- Guardrail alerts: latency p95, error rate, negative-feedback rate.

### Acceptance criteria
- [ ] Assignment deterministic & sticky per user.
- [ ] Weekly experiment report generated automatically.
- [ ] Baseline (v1) metrics captured **before** v2 ramp — required for comparison.
- [ ] Kill-switch: experiment status → all users v1 within one deploy/config change.

---

## 9. WP-H — Scale hardening (triggered by thresholds, not calendar)

| Threshold | Action |
|---|---|
| Events >5M/day | Monthly partitioning on `PostEngagementEvent.occurred_at`; archive >90d to cold storage |
| Feed p95 >400ms | Page-level result caching (`recs:feedpage:*`, 5min TTL); candidate pool precompute for top users |
| Affinity rows >10M | Redis sorted-set mirrors become primary read; Postgres nightly sync |
| 100k+ DAU | Evaluate pgvector/`spark_vector` embeddings for content similarity (Phase 3); evaluate batch scoring pipeline |
| 1M DAU | Columnar analytics export (BigQuery/ClickHouse) for offline eval; dedicated `recs_queue` workers |

---

## 10. Recommended sequence

```
WP-A ──► (1 wk data soak) ──► WP-B ──► WP-C ──┐
                  │                          ├─► WP-G (experiment live)
                  ├──► WP-D (parallel) ──────┤
                  ├──► WP-E (after C) ────────┤
                  └──► WP-F (after A, parallel)┘
WP-H triggered by metrics thresholds
```

- **WP-A first, always** — every other package consumes its data.
- **WP-D can parallel WP-B/C** once events flow (reels needs events + PostScore only).
- **WP-F is small and independent** — ship early for user trust.
- **Do not start WP-C before ≥1 week of event data** — the scorer needs real distributions to normalise against.

---

## 11. Testing requirements (all WPs)

- **Unit:** every feature transform, EMA update, state transition, cursor codec, diversity rule.
- **Integration:** ingest→aggregate→score→compose→serialize round-trip; v1/v2 isolation.
- **Contract:** API-CONTRACTS payloads validated in tests (frontend `feed.ts` protocol checks pattern, `feed.ts:141-160`).
- **Regression:** existing feed/reels behaviour unchanged under `algo=v1`; Django template feed untouched.
- **Privacy:** blocked/hidden/private users' content never enters v2 candidates (reuse `visible_posts_for` tests).
- **Load:** ingest endpoint at 10× expected batch rate; feed endpoint with cold vs warm caches.
- **Frontend:** Strict Mode double-mount doesn't double-emit; offline outbox replay; account switch clears session state.

---

## 12. Risks

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| Event volume lower than projected (users don't scroll/watch) | Medium | Affinities stay sparse; priors carry system | Graceful priors everywhere; enrich with implicit signals (dwell, scroll depth) |
| Topic lexicon quality poor | Medium | φ_topic noisy | Start coarse (15–25 campus topics); expand with data; embeddings Phase 3 |
| Celery Beat aggregation lag | Low | Stale scores ≤15min | Acceptable; Redis counters give sub-window freshness for velocity |
| Cursor v2 complexity bugs | Medium | Pagination skips/dupes | Extensive codec tests; keep v1 cursor path untouched |
| Scope creep toward ML early | Medium | Delays value | Hard gate: deterministic scorer must beat v1 in A/B before any learned model |
| Privacy concerns over behavioural tracking | Medium | Trust/compliance | Transparent controls (WP-F), 90d retention, Spark-memory silo, consent copy review |
| Backend approval delays | — | Blocks WP-A–D | Single scoped approval request covering WP-A+B+C backend changes upfront |

---

*End of roadmap. Research references in `VREA-01-RESEARCH-REFERENCES.md`.*
