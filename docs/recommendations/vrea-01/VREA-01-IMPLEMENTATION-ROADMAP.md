# VREA-01 — Implementation Roadmap (Amended)

**Status:** Specification. **No work package is authorised by this document.** Implementation requires separate founder approval per the VREA-01 boundary and the backend-approval gate in `AGENTS.md` §4.

**Amendment:** dependency graph corrected per founder review — privacy/consent (WP-0) precedes all telemetry; similarity strategies deferred to Phase 2; WP-F split by actual model dependencies; capacity triggers unified to DATA-MODEL §6 T1–T8.

Effort: **S** <1wk, **M** 1–3wks, **L** >3wks.

---

## 1. Work packages

| WP | Title | Prerequisites | Effort | Delivers |
|---|---|---|---|---|
| **WP-0** | Privacy, consent & controls foundation | — | M | `RecommendationConsent`, consent endpoints, privacy settings UI, deletion/purge jobs, taxonomy lexicon |
| **WP-A** | Event instrumentation | WP-0 | M | `PostEngagementEvent`, ingest endpoint, server-authoritative emission, client emitter |
| **WP-B** | Data model & aggregation | WP-A | M | Affinity tables, `PostScore`, `FeedSession`, `ReelDistributionState`, `RecommendationExperiment`, Celery aggregation/reconcile/prune |
| **WP-C** | Feed ranker v2 | WP-B | M | Candidates C1–C4,C7–C9 (+C11), `S_feed`, composition, feed sessions, `algo=v2` |
| **WP-D** | Reels engine | WP-A, WP-B | L | Reel pool, `S_reel`, `/reels/` endpoint, distribution state machine |
| **WP-E** | Session personalisation | WP-A, WP-C | S–M | Session Redis state, `M_session` in scorer |
| **WP-F1** | Feedback & implicit negatives | WP-A, WP-B | S–M | `/feed/feedback/`, `UserNegativePreference` writes, implicit negatives |
| **WP-F2** | `'less'` enforcement + controls UI | WP-B, WP-C | S | F8 penalty live in v2, post-sheet/reels "not interested" UI |
| **WP-G** | Evaluation & experimentation | WP-C | M | Metrics rollup, `RecommendationExperiment` assignment, shadow ranking, dashboards |
| **WP-H** | Scale hardening | WP-C + measured triggers | M | Partitioning, caching, query optimisation — **trigger-driven, not scheduled** |
| **Phase 2** | Similarity candidates (C5/C6), contextual bandits, embeddings | WP-G + data volume | L | Deferred — not in initial release |

---

## 2. Dependency graph

```
WP-0 (consent/privacy) ──► WP-A (events) ──► WP-B (models+aggregation)
                              │                  │
                              │                  ├──► WP-C (feed v2) ──► WP-E (session)
                              │                  │         │
                              │                  │         └──► WP-G (experiments)
                              │                  │
                              │                  ├──► WP-D (reels)   [parallel with C]
                              │                  │
                              │                  ├──► WP-F1 (feedback/negatives)
                              │                  │
                              │                  └──► WP-F2 ('less' enforcement) [needs C]
                              │
                              └── WP-F1 also needs WP-B (UserNegativePreference)
WP-H triggered by DATA-MODEL §6 thresholds only.
Phase 2 (similarity/bandits/embeddings) after WP-G proves value.
```

**Critical path:** WP-0 → WP-A → WP-B → WP-C → WP-G.
**Parallel-safe after WP-B:** WP-C, WP-D, WP-F1.
**WP-E** after WP-C (needs scorer integration point).
**WP-F2** after WP-C (penalty only exists in v2 scorer).

---

## 3. Work package detail

### WP-0 — Privacy, consent & controls foundation

**Goal:** consent infrastructure and deletion machinery exist **before** any behavioural row is written.

- `RecommendationConsent` model (DATA-MODEL §2.10) + GET/PUT endpoints (API-CONTRACTS §6).
- Settings → Privacy toggle in React (consent UI).
- `purge_user_telemetry` Celery task (DATA-MODEL §4.2) — wired but inert until events exist.
- Safe topic taxonomy lexicon file (DATA-MODEL §2.3a) — reviewed vocabulary, `other` bucket.
- First-feed-load privacy notice (copy TBD — founder/legal review).
- Tests: consent gate rejects unauthenticated/opted-out; withdrawal purges all telemetry artefacts; explicit prefs retained.

**Acceptance:** [ ] consent endpoints + UI work; [ ] purge task deletes events/affinities/Redis for a test user; [ ] taxonomy contains zero identity-attribute categories; [ ] default consent state per founder decision D11.

### WP-A — Event instrumentation

- `PostEngagementEvent` migration (fields per DATA-MODEL §2.1 incl. `source`, `playback_id`, `session_id` CharField(36)).
- `POST /api/v1/social/feed/events/` — full contract API-CONTRACTS §2: consent gate, rate limits, `visible_posts_for` resolution, single txn `INSERT ... ON CONFLICT (event_id) DO NOTHING RETURNING event_id`, post-commit Redis, failure matrix behaviour.
- Server-authoritative emission in mutation paths (API-CONTRACTS §4) — like/comment/repost/share/hide/follow.
- Client emitter `recommendation-events.ts` + emitters at verified hook points (API-CONTRACTS §8): post-card visibility, video-player timeupdate, fullscreen-reel milestones/swipe, share sheet.
- Tests: idempotent replay with accurate accepted/deduped counts, consent gate, rate limit, invisible-post drop, self-event flag, milestone dedupe per `playback_id`, playback-validation suspicious flags (DATA-MODEL §2.1b), offline outbox, fault isolation.

**Acceptance:** [ ] ≥95% impressions produce rows ≤60s; [ ] replay → `deduped`, zero dupes; [ ] ingest p95 <150ms @50-event batches; [ ] server mutations emit events without client telemetry; [ ] opted-out user → 403, zero rows.

### WP-B — Data model & aggregation

- Migrations: `UserAuthorAffinity`, `UserTopicAffinity`, `UserFormatAffinity`, `UserCommunityAffinity`, `UserNegativePreference`, `PostScore`, `FeedSession`, `ReelDistributionState`, `RecommendationExperiment`.
- `recommendations/services/topics.py` — lexicon topic extraction over `content`+`video_transcript`.
- Celery tasks: `aggregate_events` (15m watermark), `decay_affinities` (daily), `prune_events` (nightly, range-scaled batches), `reconcile_recs_redis` (hourly), `purge_feed_sessions` (hourly), `purge_user_telemetry` (on demand).
- Redis mirrors per DATA-MODEL §3.
- Tests: EMA math, decay, watermark idempotency, reconcile correctness, retention batching, rebuild.

**Acceptance:** [ ] affinity rows match hand-computed EMA; [ ] aggregation idempotent on replay; [ ] Redis flush → rebuild restores; [ ] retention deletes >90d in volume-scaled batches; [ ] account deletion cascades.

### WP-C — Feed ranker v2

- `recommendations/services/{candidates,ranking,composition,session}.py`.
- Candidate strategies C1–C4, C7–C9, C11 (institutional via `Group.is_official`; author flag pending D13).
- `S_feed` per RANKING-SPEC §3 (F1–F12, gated F11/F12 honest-zero until data exists).
- FeedSession materialisation + HMAC cursor (RANKING-SPEC §8).
- `algo=v2` in `api_home.py` + `feed.ts` plumbing.
- Fix in v2 path only: dead `author_affinity`, `'less'` penalty wired (F8), deterministic slots.
- Tests: feature transforms, scorer determinism, composition caps, cursor codec round-trip + tamper, feed-session expiry/reset, v1/v2 isolation, privacy exclusions absolute.

**Acceptance:** [ ] v2 personalised; v1 byte-identical; [ ] same session → stable order across pages; [ ] diversity caps hold; [ ] p95 ≤ v1+30ms; [ ] all hard exclusions verified.

### WP-D — Reels engine

- `recommendations/services/reels.py` + `/api/v1/social/reels/` endpoint.
- `is_reel` DB enforcement (denormalised flag at ingest vs expression — decide in WP).
- `S_reel` per RANKING-SPEC §4.
- `ReelDistributionState` machine + `reel_distribution_tick` — transitions per RANKING-SPEC §5, all thresholds PROVISIONAL pending WP-G.
- Seed audience: followers 200 + academic 100 + discovery 50, unique impressions; anti-monopoly caps.
- Frontend: `reels-page.tsx` → new endpoint; reel watch events `surface='reels'`.
- Tests: state machine fixture transitions, Wilson bounds, landscape exclusion, per-author caps, deletion cascade.

**Acceptance:** [ ] TEST→PROMOTE/SUPPRESS per canonical transition table (RANKING-SPEC §5); [ ] landscape never served; [ ] performance-SUPPRESS auto-enters REVIEW after 14d cooldown; policy/media suppressions have no automatic exit (human → REVIEW only); REVIEW→TEST human-gated, max 2 re-entries (3 TEST entries total), second performance failure or exhausted re-entries → terminal SUPPRESS; `n_valid=0` → insufficient_data, no transition; [ ] reels p95 ≤ feed p95.

### WP-E — Session personalisation

- `recommendations/services/session.py` — Redis hash updates on ingest, `M_session ∈ [0.75,1.25]`.
- Session cap 10/user, TTL 2h sliding; cleared on logout/account switch.
- Tests: session shift measurable; TTL expiry; no Postgres writes; account isolation.

### WP-F1 — Feedback & implicit negatives

- `POST /feed/feedback/` (API-CONTRACTS §3).
- `UserNegativePreference` writes (explicit); implicit negatives on ≥3 skip_fast/not_interested in 7d (TTL 30d).
- Undo path.
- Tests: strength/TTL semantics, undo, topic/author scoping.

### WP-F2 — `'less'` enforcement + controls UI

- F8 penalty live in v2 scorer (`AuthorPreference='less'` → ×0.5).
- UI: "Not interested" / "See less" in `post-sheet.tsx` + reel overflow; topic option.
- Tests: 'less' demotes in v2 ordering; undo restores.

### WP-G — Evaluation & experimentation

- Nightly metrics rollup from `PostEngagementEvent` (RANKING-SPEC §9): satisfaction, share rate, CTR, negative rate, diversity index, creator exposure, freshness, latency. **Save rate is reported as `unavailable` until D12 is approved** — localStorage saves are not server data and must not appear in experiment success metrics.
- `RecommendationExperiment` deterministic assignment; `algo=shadow` mode.
- Guardrail alerts + auto-hold; kill-switch.
- **Baseline capture on v1 BEFORE v2 ramp** — required.

### WP-H — Scale hardening (trigger-driven)

Actions mapped 1:1 to DATA-MODEL §6 triggers T1–T8. No calendar schedule; each action requires its measured trigger.

---

## 4. Verification requirements (all WPs)

- Unit: every transform/EMA/transition/codec/diversity rule.
- Integration: ingest→aggregate→score→compose→serialize; v1/v2 isolation; feed-session lifecycle.
- Contract: API-CONTRACTS payloads (frontend `feed.ts` protocol-check pattern `:141-160`).
- Privacy: opted-out → zero rows; blocked/hidden/private never in candidates; withdrawal purge verified.
- Load: ingest at 10× expected rate; feed cold/warm cache.
- Frontend: Strict Mode no double-emit; outbox replay; account switch clears state.
- Backend gate: `manage.py test`, `makemigrations --check`, isolated-DB migrations per AGENTS.md §4/§8.

---

## 5. Risks (amended)

| Risk | L | I | Mitigation |
|---|---|---|---|
| Consent default ambiguity (D11) | M | H | WP-0 ships toggle either way; collection waits for explicit founder default decision |
| Event volume below projection | M | M | Graceful priors; dwell/scroll-depth enrichment |
| Topic lexicon quality | M | M | Coarse 15-topic vocab; `other` honest bucket; expand with data |
| FeedSession storage growth | L | L | 30min TTL + hourly purge; ≤300 IDs/row |
| Cursor/session bugs | M | M | Codec + expiry tests; v1 path untouched |
| Scope creep to ML | M | M | Hard gate: deterministic must beat v1 in A/B first |
| Privacy/regulatory | M | H | WP-0 first; taxonomy whitelist; 90d retention; silo from Spark |
| Backend approval latency | — | H | Single scoped approval for WP-0+A+B+C requested upfront |

---

## 6. Capacity & retention (canonical — see DATA-MODEL §6 for full model)

Consistent assumptions: ~90 events/user/day; projections (not measurements) at 1k/10k/50k/100k/1M DAU. Triggers T1–T8 govern all scaling actions. Retention: events 90d (range-scaled batch delete → partition drop when T2 hits); sessions 30min; affinities indefinite-with-floor.

---

*End of roadmap. References in `VREA-01-RESEARCH-REFERENCES.md`.*
