# VREA-01 — Ranking Specification

**Status:** Specification. Defines the deterministic v1 scorer; a trained ranker is a later phase consuming the same features.

**Notation:** user `u`, candidate post `p`, features `φᵢ(u,p) ∈ [0,1]` (normalised), weights `wᵢ`. Final score `S(u,p)`. All features are computed at request time from precomputed stores (DATA-MODEL); none require per-request aggregation queries.

---

## 1. Design rules for the scorer

1. **Linear, additive, inspectable.** `S = Σ wᵢ·φᵢ − penalties`. Every term independently testable; weights adjustable without code change (config/DB-driven).
2. **Normalised features.** Every `φᵢ` maps to `[0,1]` via a stated transform, so weights are comparable across features.
3. **Multiplicative negatives.** Negative feedback applies as `S × Π(1 − nⱼ·dⱼ)` (penalty factors), never as negative additive terms that could be drowned out by positives.
4. **Bounded session influence.** Session features can shift score by at most ±50%.
5. **Hard gates before scoring.** Blocks, hidden authors/posts, privacy (`visible_posts_for`, `users/services/privacy.py:112`), `AuthorPreference='none'` — exclusions happen in candidate generation, never in the scorer.

---

## 2. Feed feature catalogue

Each feature lists: **measures → calculation → source → expected influence → normalisation → decay → failure modes.**

### F1 — Author affinity `φ_author`

- **Measures:** how much user `u` values content from author `a`.
- **Calculation:** `φ_author = σ(k · A(u,a))` where `A` is the EMA score from `UserAuthorAffinity.score` and `σ` a squashing function, e.g. `σ(x) = max(0, min(1, 0.5 + x/4))`. `k` scales sensitivity.
- **Source:** `UserAuthorAffinity` row (fallback: `Follow` edge → neutral 0.35; no edge → prior).
- **Expected influence:** high for followed creators (IG's strongest feed signal is relationship).
- **Normalisation:** squash to [0,1]; unknown authors get population prior (~0.3), not 0 — prevents cold-start blindness.
- **Decay:** half-life 14 days applied at read (`score *= 0.5^(Δt/14d)`) and swept daily.
- **Failure modes:** rich-get-richer loop (mitigated by exploration quota + freshness shelf); spam author with bought likes (mitigated by quality feature F6 and negative feedback).

### F2 — Content/topic affinity `φ_topic`

- **Measures:** match between post topics and user topic affinities.
- **Calculation:** post has topic distribution `T(p)` (multi-label, Σ=1, from lexicon match at ingest). `φ_topic = Σ_t T(p)[t] · norm(A_topic(u,t))` where `norm` squashes `UserTopicAffinity.score` to [0,1]. If post untagged → `φ_topic = prior`.
- **Source:** `UserTopicAffinity` + post topic labels (stored on `PostScore` or a `PostTopic` join — DATA-MODEL decision D4).
- **Expected influence:** medium-high; primary discovery signal.
- **Normalisation:** weighted average over present topics; unknown topics contribute prior.
- **Decay:** topic EMA half-life 21 days (interests drift slower than creator tastes).
- **Failure modes:** lexicon misses (→ prior, graceful); topic spam (→ F6 quality + velocity caps); filter bubble (→ C9 unexplored-topic strategy + adaptive quota).

### F3 — Social proof / engagement velocity `φ_engagement`

- **Measures:** current momentum of the post, not lifetime popularity.
- **Calculation:** `E(p) = 1.0·L₄₈ + 2.5·C₄₈ + 4.0·R₄₈ + 6.0·S₄₈ + 3.0·W₄₈` where subscripts = weighted event counts in trailing 48h from `PostEngagementEvent`/`PostScore.engagement_24h` (like=1, comment=2.5, repost=4, share_dm/external=6, watch_complete=3 for reels, watch_95=2). Normalise: `φ_engagement = E / (E + K)` with `K` = median E across candidate pool (per-request, robust to scale drift) — a soft-rank transform.
- **Source:** `PostScore.engagement_24h` (Postgres, refreshed 15 min) + Redis counters for fresher sub-window signal.
- **Expected influence:** high for discovery/trending content; moderate within followed shelf.
- **Normalisation:** `E/(E+K)` bounds to [0,1); K computed per request over candidate pool.
- **Decay:** inherent — trailing windows expire; plus explicit `age` damping below.
- **Failure modes:** vote manipulation rings (mitigate: per-author rate caps in event ingest, F6 quality, anomaly flag → REVIEW); brigading (mitigate: weight events by actor affinity/standing — Phase 2).

### F4 — Recency `φ_recency`

- **Measures:** freshness of the post.
- **Calculation:** `φ_recency = exp(−age_hours / τ)`, τ = 36h for feed. (Replaces the 6-bucket step function at `feed_queries.py:86-94`.)
- **Source:** `Post.created_at`.
- **Expected influence:** moderate; prevents feed fossilisation without hiding good older content (unlike hard cutoffs).
- **Normalisation:** already [0,1]; at age 0 → 1.0, 36h → 0.37, 7d → 0.009.
- **Decay:** self-decaying by construction.
- **Failure modes:** none significant; τ is the tuning knob (feed vs reels differ — reels τ ≈ 72h since reel consumption is more browse-y).

### F5 — Academic/community relevance `φ_context`

- **Measures:** institutional proximity — Vasto's differentiator vs generic social feeds.
- **Calculation:** `φ_context = max(φ_programme, φ_course, φ_year, φ_group)` where each is a graded match: programme+level = 1.0, programme = 0.8, department = 0.6, course = 0.5, year = 0.4, group member = 0.7 (only if group post), else 0. Values mirror the intent of the current tiers (`feed_queries.py:75-83`) but as a soft feature.
- **Source:** `User.programme/academic_level/course/year` (`users/models.py:160-308`), `Membership` (`groups/models.py:114`).
- **Expected influence:** medium — this is Vasto's identity feature; higher weight than a generic social app.
- **Normalisation:** max of graded matches ∈ {0, 0.4…1.0}.
- **Decay:** none (structural attribute).
- **Failure modes:** over-weights official/group content → spam vector; mitigated by capping group-post share per page (composition) and F6.

### F6 — Creator quality `φ_quality`

- **Measures:** historical engagement *rate* of the author — does their audience actually respond?
- **Calculation:** `Q(a) = Σ_engagements(a, 30d) / (Σ_impressions(a, 30d) + S₀)` smoothed with prior `S₀`; then `φ_quality = Q / (Q + median_Q)` per-request normalisation.
- **Source:** `PostScore` aggregates per author (new rollup `AuthorScore` — decision D5, or computed in aggregation job and cached in Redis `recs:author:{id}:quality`).
- **Expected influence:** medium; protects against low-effort/high-volume creators.
- **Normalisation:** ratio-to-median per request.
- **Decay:** 30d rolling window.
- **Failure modes:** new creators have no history → prior = population median (neutral, not punished); needs impressions data → until event volume exists, falls back to absolute engagement velocity only (graceful degradation).

### F7 — Format preference `φ_format`

- **Measures:** does the user engage with this media format?
- **Calculation:** post format `f(p)` ∈ {text, image, video, reel, audio, link, document} (derived: reel if `is_reel`, video elif video, image elif images, etc.). `φ_format = norm(UserFormatAffinity[f(p)])`.
- **Source:** `UserFormatAffinity`.
- **Expected influence:** low-medium early (signal sparse), grows with data.
- **Failure modes:** self-reinforcing (user only sees reels → only reels) — mitigated because format is one feature among many, not a filter.

### F8 — Negative feedback `N(u,p)` (penalty, multiplicative)

- **Measures:** explicit + implicit dislikes.
- **Calculation:** `N = Πⱼ (1 − nⱼ·dⱼ)` where factors:
  - `n_author` = 0.9 if `HiddenAuthor`/block/`AuthorPreference='none'` — though these are hard-excluded earlier, `'less'` → `n=0.6` (new enforcement)
  - `n_topic` = min(0.8, `UserNegativePreference[strength]`) for matching topics
  - `n_format` = similar for formats
  - `n_post` = 0.95 if `HiddenPost` (defensive; already excluded)
  - `dⱼ` = decay factor for implicit negatives (expires_at)
- **Source:** `HiddenPost`, `HiddenAuthor`, `AuthorPreference`, `UserNegativePreference`, `Block`.
- **Expected influence:** strong suppression, never below floor ~0.05.
- **Failure modes:** accidental hides → recovery via "unhide"/preference reset; implicit negative over-trigger → TTL + reinforcement requirement.

### F9 — Session context `φ_session`

- **Measures:** what the user is into *right now*.
- **Calculation:** session topic weights `S_s(t)` from Redis `recs:session:{uid}:{sid}` (ARCHITECTURE §3.6). `φ_session = max(0, min(1, Σ_t T(p)[t] · S_s(t) / max_weight))` — match between post topics and session-hot topics. Applied as bounded multiplier `M_session = 1 + β·(φ_session − 0.5)` with β=0.5 → range [0.75, 1.25].
- **Source:** Redis session hash (2h TTL).
- **Expected influence:** the "it reads my mind" layer — noticeable within a session, zero long-term lock-in.
- **Decay:** TTL expiry; also per-event recency weighting inside the hash update.
- **Failure modes:** binge distortion (watch 10 dance reels → feed floods dance) — capped at ±25%, expires in 2h, never writes to Postgres affinities.

### F10 — Exploration bonus `φ_explore`

- **Measures:** deliberate novelty injection.
- **Calculation:** assigned per candidate by strategy tag: discovery/freshness/unexplored-topic candidates get `φ_explore = quota_share`; followed-shelf candidates get small ε=0.05. Quota adaptive per ARCHITECTURE §4.3.
- **Source:** candidate strategy metadata (carried through pipeline, not recomputed).
- **Expected influence:** ensures the score can't completely bury new creators — a floor, not a boost.
- **Failure modes:** quota too high → spam feel; adaptive controller bounds it.

---

## 3. Feed score assembly

```
S_feed(u,p) = N(u,p) · M_session(u,p) ·
              [ w_author·φ_author + w_topic·φ_topic + w_eng·φ_engagement
              + w_rec·φ_recency  + w_ctx·φ_context  + w_qual·φ_quality
              + w_fmt·φ_format   + w_exp·φ_explore ]
```

### Baseline weights (v1, pre-calibration)

| Weight | Value | Rationale |
|---|---|---|
| `w_author` | 0.22 | Relationship is the #1 feed signal (IG-documented: "friends and family" first) |
| `w_topic` | 0.16 | Content relevance; grows in importance as affinity data accumulates |
| `w_engagement` | 0.18 | Social proof, velocity-weighted |
| `w_recency` | 0.10 | Freshness without fossilisation |
| `w_context` | 0.14 | Vasto differentiator: academic/community relevance |
| `w_quality` | 0.08 | Creator quality guardrail |
| `w_format` | 0.06 | Format preference |
| `w_explore` | 0.06 | Novelty floor |
| **Σ** | 1.00 | |

**Calibration strategy (defensible, not invented):**
1. **Phase 0 baseline:** ship with these weights; they encode the *documented priority order* of signals (relationship > content > social proof > freshness), not fitted values.
2. **Offline evaluation:** once ≥2 weeks of events exist, compute feature-label correlations (e.g. AUC of each φᵢ vs `watch_complete`/`like`) and adjust weights proportionally — documented procedure, reproducible.
3. **A/B:** `RecommendationExperiment` `feed_algo_v2` vs control; guardrail metrics (ARCHITECTURE §eval) must not regress >5%.
4. **Manual review:** weights live in a config dict/DB row, versioned, changeable without deploy.

---

## 4. Reels ranking specification

Reels use a **separate score** `S_reel` over a separate candidate pool. Never reuse `S_feed` with a video filter.

### R1 — Predicted watch satisfaction `ψ_watch` (dominant)

- **Measures:** probability the user watches this reel meaningfully.
- **Calculation:** `ψ_watch = σ( a·reel_completion_rate_48h + b·author_reel_affinity + c·topic_match + d·freshness )` — a logistic squash over reel-specific aggregates. `reel_completion_rate_48h` = `watch_complete+watch_95 / watch_start` per reel from `PostScore`/`ReelDistributionState.metrics`.
- **Source:** `PostEngagementEvent` aggregates → `ReelScore` (PostScore extended with reel fields or dedicated rollup — DATA-MODEL §2.7 note).
- **Influence:** ~45% of final score. TikTok-documented dominant signal is watch time; we use *predicted* satisfaction, not raw views.
- **Failure modes:** 3-second-loop manipulation (video loops inflate "completion") — mitigate by capping counted watch time at duration and discounting `replay` beyond 2 loops; require minimum watch_start sample before rate is trusted (Bayesian smoothing with prior).

### R2 — Watch ratio evidence `φ_watched`

Per-user-per-reel isn't stored; instead per-post distribution stats + per-user format/author/topic affinities supply the personalization. `φ_watched` = reel's `watch_score` from `PostScore` (completion + rewatch weighted, skip-penalised), normalised `x/(x+K)`.

### R3 — Share/send signal `φ_share`

`share_dm`/`send_in_chat`/`share_external` weighted 6–8× likes (IG-documented: sends are the strongest Reels signal). `φ_share = shares_48h / (impressions_48h + K)`.

### R4 — Skip/negative penalty `N_reel`

`skip_fast` (<2s or <10% watched then advance) counts as strong negative: `skip_rate = skips/impressions`; penalty factor `(1 − min(0.9, 3·skip_rate))`. `not_interested` on a reel → author+topic negative entries.

### R5 — Freshness/exploration `φ_fresh`

New reels get bounded boost while in TEST/PROMOTE (distribution state supplies multiplier 1.0–1.3); SATURATED reels decay faster (τ=48h vs 72h).

### Assembly

```
S_reel(u,p) = N_reel · M_session ·
   [ 0.45·ψ_watch + 0.20·φ_watched + 0.15·φ_share
   + 0.10·φ_author_reel + 0.05·φ_topic + 0.05·φ_fresh ]
```

`φ_author_reel` = author affinity restricted to reel-format engagements (from `UserFormatAffinity`/`UserAuthorAffinity` filtered by format=reel).

---

## 5. Reels staged distribution (creator fairness + manipulation resistance)

Per `ReelDistributionState` (DATA-MODEL §2.8), owned by `reel_distribution_tick`:

| Stage | Entry | Exit criteria |
|---|---|---|
| **TEST** | Reel READY + `is_reel` + passes quality floor (duration 3–90s, has transcript or visual signal) | ≥300 seed impressions AND ≥30 watch_starts |
| → PROMOTE | completion-rate Wilson **lower bound** > author-median − 1σ AND skip_rate < 40% | — |
| **PROMOTE** | broad candidate pool (C10), full S_reel scoring | impressions ≥ 5000 or 72h elapsed |
| → SATURATED | strong metrics (top decile of cohort) → keep with decay; weak → SUPPRESS | — |
| **SUPPRESS** | Wilson upper bound < cohort median − 1σ, or sustained negative feedback, or policy flag | manual REVIEW override only |

**Fairness guarantees:**
- Seed audience = author's followers (cap 200) + academic peers (cap 100) + small random discovery slice (cap 50) — every new reel gets a real, bounded test.
- Promotion uses **confidence bounds, not point estimates** — a reel with 30 views and 100% completion does NOT auto-promote (Wilson LB handles small samples).
- Per-author concurrent TEST cap (e.g. 3) prevents feed flooding by one creator.
- SUPPRESS is reversible via REVIEW; no permanent suppression without human flag.

**Manipulation resistance:**
- Events from brand-new accounts (<24h, <5 followers) weighted 0.3× in aggregation.
- Velocity anomaly: >10× cohort-median impressions/hour triggers REVIEW hold.
- `skip_fast` storms from single IP/session discounted (session cap on negative events per post).

---

## 6. Diversity & composition rules (post-score, deterministic)

Applied in order after scoring, before pagination:

1. **Dedup** by `post.id` (union of strategy candidates may overlap) and collapse repost-wrapper/original pairs keeping higher `S`.
2. **Author cap:** ≤2 posts per author per 10-post page; if violated, swap with next-best candidate from different author.
3. **Topic cap:** no topic >50% of page unless it's the user's dominant topic (>0.6 affinity) — then cap 70%.
4. **Community cap:** ≤3 group posts per page from non-member-discovery groups.
5. **Shelf quotas:** adaptive exploration quota fills reserved slots *before* ranking tail — discovery/freshness candidates bypass the author cap but not hard exclusions.
6. **Slot determinism:** carousel/suggestion insertion positions derived from `hash(user_id ‖ page_index)` — stable across requests for the same page, replacing `random.randint` (`feed_service.py:270`).
7. **Reel interleave:** reel carousel occupies a fixed slot index per page (e.g. position 3 of every 10) or is suppressed when reels quota is exhausted — deterministic, not random.

**Pagination contract:** cursor v2 = `(S_final, created_at, id)` encoded same pattern as today (`feed_service.py:30-60`); composition runs per-page on the over-fetched candidate window (fetch `limit × 3` scored candidates, compose to `limit`) so diversity swaps don't starve pages. `has_more` computed on pre-composition exhaustion.

---

## 7. Calibration & experimentation protocol

1. **Guardrail metrics** (must not regress >5% vs control): feed latency p95, negative-feedback rate, skip rate, session length.
2. **Primary metrics:** watch satisfaction (watch_95+/watch_start), share rate, creator-diversity index (unique authors per 100 impressions), new-creator exposure.
3. **Offline replay:** log features+scores for sampled traffic; replay historical event logs through candidate scorers to compare weight sets before shipping.
4. **Weight versioning:** `scoring_config` JSON in `RecommendationExperiment` or settings; every feed response embeds `algo_version` + `config_version` in metadata for analysis.
5. **Rollback:** `algo=v1` flag instant-reverts to current SQL path (untouched).

---

## 8. Failure-mode catalogue (cross-feature)

| Failure | Detection | Mitigation |
|---|---|---|
| Filter bubble | topic entropy per user declines | C9 quota + adaptive exploration floor |
| Rich-get-richer | top-decile authors capture >60% impressions | F6 quality + freshness shelf + author cap |
| Manipulation/astroturf | velocity anomaly, new-account clusters | actor weighting, REVIEW state, rate caps |
| Cold-start user | <10 events | fall back to academic+popularity prior; onboarding recommender already exists (`recommendations/services/engine.py:56`) |
| Cold-start creator | author impressions < threshold | TEST distribution + neutral quality prior |
| Sparse signals early | affinity tables empty | graceful priors everywhere; system improves monotonically with data |
| Redis flush | health check | rebuild command; Postgres fallback reads |
| Session binge distortion | session counters spike | ±25% cap, 2h TTL, no Postgres writes |

---

*End of ranking specification. API contracts in `VREA-01-API-CONTRACTS.md`.*
