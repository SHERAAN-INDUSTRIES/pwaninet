# VREA-01 — Ranking Specification (Amended)

**Status:** Specification. Defines the deterministic v1 scorer; trained rankers are a later phase consuming the same features.

**Conventions:** user `u`, candidate post `p`. Every feature `φᵢ(u,p)` is normalised to `[0,1]` by its stated transform. Every feature has: definition, inputs, bounds, fallback, decay, version. All weights are **PROVISIONAL heuristic baselines** — not validated values (see §9 calibration protocol). Config version string is embedded in every response (`recs.config_version`).

**Canonical squash function** (used wherever an EMA score maps to [0,1]):

```
squash(x) = clip(0.5 + 0.125·clip(x, −4, 4), 0, 1)
```

`squash(0)=0.5` (neutral), `squash(4)=1.0`, `squash(−4)=0.0`. Linear, explainable, bounded — no undefined parameters.

---

## 1. Design rules

1. Linear additive score + multiplicative penalties; inspectable term-by-term.
2. All features ∈ [0,1]; missing inputs → documented prior, never NaN.
3. Negatives multiply, never add: `S × N × M_session`.
4. Session influence bounded: `M_session ∈ [0.75, 1.25]` (canonical — resolves earlier 0.5–1.5 conflict).
5. Hard gates in candidate generation only (blocks, hidden, `visible_posts_for`, `AuthorPreference='none'`).
6. **Stable pagination** via materialised feed sessions — §8. Scores may change between requests; the served order within a session does not.

---

## 2. Feed feature catalogue (canonical definitions)

### F1 — Author affinity `φ_author`

- **Definition:** relationship strength between `u` and post author `a`.
- **Formula:** `φ_author = squash(A(u,a))` where `A` = `UserAuthorAffinity.score` clipped [−4,4]. **Fallbacks:** author is followed but no affinity row → `squash(1.0)=0.625`; no follow edge and no row → prior `0.35`; self-post → excluded upstream.
- **Source:** `UserAuthorAffinity` (Postgres) + `Follow` (`users/models.py:533`).
- **Expected influence:** highest-weighted feature (w=0.22).
- **Decay:** half-life 14d at read + daily sweep.
- **Failure modes:** rich-get-richer (mitigated by F10 + author cap); astroturf (mitigated by F6, F3 anomaly review).

### F2 — Topic affinity `φ_topic`

- **Definition:** content-topic match between post labels `T(p)` and user topic affinities.
- **Formula:** `φ_topic = Σ_t T(p)[t] · squash(A_topic(u,t))` where `A_topic` missing → **prior 0.4** (not 0 — avoids penalising unscored topics). If post has no labels → `φ_topic = 0.4`.
- **Source:** `UserTopicAffinity` + `PostScore.topic_labels` (DATA-MODEL §2.7).
- **Decay:** topic half-life 21d.
- **Failure modes:** lexicon misses → prior (graceful); bubble → F10 quotas.

### F3 — Engagement velocity `φ_engagement` (canonical window: 48h)

- **Definition:** current momentum, not lifetime popularity.
- **Formula:** `E(p) = 1.0·L + 2.5·C + 4.0·R + 6.0·S + 3.0·U_cmp + 2.0·U_near` over **trailing 48h**, **trust-tiered sources (DATA-MODEL §2.1b):**
  - `L, C, R, S` = **A1 server-authoritative events only** (`source='server'`; `S`/`save` reserved-inactive until D12; `not_interested` is a negative signal, not in `E`).
  - `U_cmp`, `U_near` = **distinct users whose single best valid A2 playback outcome** in the window is `completed` / `near_complete` (§2.1b rules 2–4). Outcomes are **mutually exclusive per user** — `watch_95`+`watch_complete` in one playback yields only `completed`; partial/skipped/invalid yield 0. **Hard cap: ≤3.0 watch-weight per user per post per window.**
  - Client-submitted copies of server-authoritative types are excluded (`derived_candidate`).
- **Normalisation:** `φ_engagement = E / (E + K)` where `K = max(1, median(E over candidate pool))`. **Fallbacks:** empty pool → K=1; all E=0 → `median=0` → `K = max(1, global_median_48h)` from `PostScore` stats cache; if still degenerate (all zero) → `φ_engagement = 0` uniformly.
- **Source:** `PostScore.engagement_48h` (canonical ranking field; `engagement_24h`/`engagement_7d` are analytics-only).
- **Decay:** inherent via trailing window + daily recompute.
- **Failure modes:** manipulation → actor weighting (new accounts 0.3×), REVIEW holds, per-author rate caps (API §2.7).

### F4 — Recency `φ_recency`

- **Formula:** `φ_recency = exp(−age_hours / τ)`, **τ_feed = 36h** (canonical; replaces step function `feed_queries.py:86-94`).
- **Source:** `Post.created_at`.
- **Bounds:** (0,1]; age 0 → 1.0; 36h → 0.37; 7d → 0.009.
- **Failure modes:** none material; τ is the tuning knob (reels τ=72h, §5).

### F5 — Context relevance `φ_context` (Vasto differentiator)

- **Definition:** institutional/academic/community proximity.
- **Formula:** `φ_context = max(φ_programme, φ_course, φ_year, φ_group, φ_institution)` with graded values: same programme+level=1.0, programme=0.8, institution=0.7, department=0.6, course=0.5, year=0.4, member-group post=0.7. All from existing relations (`users/models.py:164,160-188`; `groups/models.py:114`).
- **Decay:** none (structural).
- **Failure modes:** official-content flooding → composition group cap + F11 trust separation.

### F6 — Creator quality `φ_quality`

- **Definition:** author's historical engagement *rate*.
- **Formula:** `Q(a) = (Σ engagements_30d(a) + S₀·Q_prior) / (Σ impressions_30d(a) + S₀)` — Bayesian smoothing, `S₀ = 200` (impression-equivalent prior strength), `Q_prior` = population median engagement rate. Then `φ_quality = Q / (Q + median_Q_candidates)` per-request.
- **Cold start:** author with 0 impressions → `Q = Q_prior` → `φ_quality ≈ 0.5` (neutral, never punished, never boosted).
- **Source:** `PostScore` rollups aggregated per author (Redis `recs:author:{id}:quality`, Postgres backup).
- **Decay:** 30d rolling window.
- **Failure modes:** early on, impressions≈0 → quality contributes noise ≈ prior; acceptable, self-corrects.

### F7 — Format preference `φ_format`

- **Formula:** `φ_format = squash(A_format(u, f(p)))`, missing → 0.5 prior. `f(p)` derived: reel / video / image / text / audio / link / document.
- **Source:** `UserFormatAffinity` + `PostScore.format`.
- **Failure modes:** self-reinforcement — bounded because format is 6% of score.

### F8 — Negative feedback `N(u,p)` (multiplicative penalty)

- **Formula:** `N = Πⱼ (1 − nⱼ·dⱼ)`:
  - `n_author` = **0.5** for `AuthorPreference='less'` (**canonical — resolves 0.6/0.5 conflict**); 1.0 (hard exclude) for `'none'`/block/hidden — handled upstream.
  - `n_topic` = `UserNegativePreference.strength` for matching topics, capped 0.8.
  - `n_format` = same for formats, capped 0.6.
  - `dⱼ` = 1.0 for explicit; `exp(−days_since/30)` decay for implicit (expires_at enforced).
- **Floor:** `N ≥ 0.05`.
- **Source:** `AuthorPreference`, `HiddenPost`/`HiddenAuthor` (defensive), `UserNegativePreference`, `Block`.
- **Failure modes:** accidental suppressions → undo path (API §3) + implicit TTL.

### F9 — Session context `φ_session` → `M_session` (canonical bound)

- **Definition:** ephemeral within-session interest.
- **Formula:** session topic weights `S_s(t)` from Redis `recs:session:{uid}:{sid}` (2h TTL). `match = max_t T(p)[t]·S_s(t)`; `φ_session = clip(match / S_max, 0, 1)` where `S_max` = max session weight (normalises to session's hottest topic = 1). **`M_session = 1 + 0.5·(φ_session − 0.5)` → range [0.75, 1.25]** (canonical; earlier 0.5–1.5 superseded).
- **Source:** Redis session hash — never Postgres.
- **Failure modes:** binge distortion — capped ±25%, TTL expiry, zero long-term writes.

### F10 — Exploration bonus `φ_explore`

- **Formula:** strategy-tag driven: discovery/freshness/unexplored candidates `φ_explore = q` (adaptive quota share, §6); followed-shelf `ε = 0.05`.
- **Adaptive quota:** `q` per (user, day) ∈ **[0.05, 0.30]**, adjusted by discovery-shelf engagement ratio vs followed-shelf (ARCHITECTURE §4.3); deterministic per (user, day-bucket) for pagination stability.
- **Failure modes:** quota extremes → controller bounds + negative-feedback brake.

### F11 — Source trust `φ_trust` (new — product objective)

- **Definition:** credibility of the *source* — distinct from relevance.
- **Formula:** `φ_trust = 1.0` if author is verified-institutional/official; `0.7` if author has ≥10 posts AND quality prior above median; else `0.5` neutral. **Requires `User.is_verified`/`is_institutional` flag — does NOT exist today (`users/models.py` verified: only `email_verified`, `institution` FK). Founder decision D13 + WP scope.** Until flag exists, `φ_trust ≡ 0.5` constant (feature present, zero effect — honest placeholder, not fake data).
- **Source:** new user flag (proposed) + `PostScore`/author aggregates.
- **Note:** trust ≠ reach. Official accounts get credibility weight, **not** unlimited distribution — F6/F3 still gate them.

### F12 — Opportunity utility `φ_opp` (new — product objective, provisional)

- **Definition:** time-sensitive useful content (internships, deadlines, events, opportunities).
- **Formula:** `φ_opp = freshness_decay(age) × action_rate(post_type)` where `action_rate` = (shares + link_opens + **saves only if D12 approved**) / impressions for opportunity-classified posts. **Requires `Post.opportunity` metadata (type, expires_at) — does NOT exist today. Founder decision D14.** Until then `φ_opp ≡ 0` and opportunity content flows through normal features.
- **Expiry:** opportunity posts past `expires_at` → excluded from candidates entirely (hard gate, not score).

---

## 3. Feed score assembly (canonical)

```
S_feed(u,p) = N(u,p) · M_session(u,p) ·
   [ 0.22·φ_author + 0.16·φ_topic  + 0.18·φ_engagement
   + 0.10·φ_recency + 0.14·φ_context + 0.08·φ_quality
   + 0.06·φ_format + 0.06·φ_explore ]
   + 0.05·φ_trust·gate + 0.05·φ_opp·gate      ← gated features, zero until data exists
```

Weights renormalise to Σ=1 when gated features activate. **PROVISIONAL** — rationale: relationship > content > social proof > freshness ordering mirrors documented industry signal priorities (RESEARCH-REFERENCES §1), not fitted values.

---

## 4. Reels ranking (canonical)

Separate pool, separate score. `media=video` is deprecated in favour of `/api/v1/social/reels/`.

### R1 — Watch satisfaction `ψ_watch` (canonical outcome model — replaces unbounded ratio formula)

**Per-playback outcome classification** (mutually exclusive, evaluated per `playback_id`, precedence order — DATA-MODEL §2.1b):

| Outcome | Condition | Satisfaction weight |
|---|---|---|
| `invalid` | Fails playback validation (impossible sequence, fabricated duration/ratio, suspicious) | excluded entirely |
| `completed` | Reached media end (`ended`) or ≥99.5% of duration | 1.00 |
| `near_complete` | Reached ≥95% but not complete (`watch_95` fired, no `watch_complete`) | 0.75 |
| `partial` | Best milestone crossed ≥25% but <95% | 0.35 |
| `skipped` | `watch_start` with best crossing <25%, or `skip_fast` | 0.00 |

**Per-user dedup:** `user_outcome(u, reel)` = best outcome across the user's valid playbacks (completed > near_complete > partial > skipped). One user contributes **exactly one** outcome per reel per evaluation window — repeated playbacks cannot inflate counts. Users with only invalid playbacks are excluded from the denominator.

**Population metrics** (all over distinct users, TEST window or trailing 48h) — **three separate quantities, never conflated:**

```
n_valid   = users with ≥1 valid playback outcome
C, NC, P, SK = user counts per outcome class (mutually exclusive, sum = n_valid)

p_obs  = C / n_valid                                    ← raw observed proportion, ∈[0,1]
p_est  = (C + 2) / (n_valid + 7)                       ← Bayesian posterior mean, Beta(2,5) prior → (C+α)/(n+α+β)
CI     = Wilson 95% interval on p_obs (n = n_valid)     ← valid: independent per-user binary outcomes
sat    = (1.00·C + 0.75·NC + 0.35·P + 0.00·SK) / n_valid  ∈ [0,1]  (weighted mean, separate from proportion)
```

- **Zero-valid behaviour:** `n_valid = 0` → `p_obs` undefined; `p_est = 2/7 ≈ 0.286` (prior mean); CI undefined → metrics snapshot records `insufficient_data=true`; state machine treats evaluation as **inconclusive → extend TEST** (never promotes/suppresses on zero data).
- **Usage:** `sat` feeds `ψ_watch`; `p_obs`/`CI`/`p_est` feed the state machine (§5). Author baseline and PROMOTE/SUPPRESS decisions use `p_est` (smoothed — small samples can't produce extreme estimates) with CI computed on `p_obs`.
- The old `(WC + 0.5·W95)/WS` formula is **removed**: it could exceed 1 (one playback emits both milestones) and mixed per-event and per-user units.
- `skip_rate(post) = skip_fast_events / max(1, impressions_48h)`; `share_rate(post) = (share_dm + share_external) / max(1, impressions_48h)` (A1 only; `save` excluded until D12).

```
ψ_watch = clip(
    0.45·sat_norm + 0.20·author_reel_aff_norm
  + 0.15·share_rate_norm      + 0.10·topic_match_norm
  + 0.10·freshness_norm, 0, 1)
```

- `_norm` variants: per-request `x/(x+K_reel)` with `K_reel` = candidate-pool median (same fallback rules as F3); `sat_norm` normalises `sat` (§4 metrics).
- `author_reel_aff_norm` = `squash` of author affinity **computed over reel-format events only** (format-filtered aggregation — aggregation job emits per-(user,author,format) rows or a reel-only score column; WP-B detail).
- **Predicted vs observed separation:** `ψ_watch` is the *predicted* component from population aggregates. Observed per-user evidence enters via `M_session` and `N_reel` — stated explicitly: `S_reel` blends predicted satisfaction (population) with observed signals (user/session), never conflates them.
- **Watch-ratio semantics:** `watch_ratio = min(1, watched_seconds / duration)`; `watch_complete` requires ≥99.5% or `ended`; `replay` counts max 2 loops per `playback_id`; effective watch_seconds capped at duration; replays beyond 2 flagged suspicious (§2.1b two-level policy).
- **Worked example (metrics):** reel R TEST window: 100 valid users → outcomes C=40, NC=20, P=25, SK=15 (`n_valid=100`, `p_obs=0.40`, `p_est=(40+2)/107≈0.393`, Wilson95 CI on 0.40 ≈ [0.31, 0.50], `sat=(40+15+8.75)/100=0.6375`). User U's 95%-then-complete playback counts once as `completed` (precedence). If instead `n_valid=0`: `p_est=0.286`, `insufficient_data` → TEST extends, no transition.
- **Cold start:** `n_valid < 30` → `p_est` uses prior `Beta(α=2, β=5)` (posterior mean formula above already encodes it); small samples regress toward 0.286 and cannot auto-promote (see §5).

### R2 — Reel score assembly

```
S_reel(u,p) = N_reel(u,p) · M_session(u,p) ·
   [ 0.45·ψ_watch + 0.20·φ_watched + 0.15·φ_share
   + 0.10·φ_author_reel + 0.05·φ_topic + 0.05·φ_fresh ]
```

`φ_watched` = `PostScore.watch_score` normalised; `φ_share` = `share_rate` normalised; `φ_author_reel`/`φ_topic` reuse F1/F2 transforms restricted to reel context; `φ_fresh` = recency with τ=72h × distribution-state multiplier (TEST/PROMOTE ∈ [1.0,1.3], SATURATED decays, SUPPRESS excluded).

`N_reel` = `N(u,p)` (F8) × skip penalty `(1 − min(0.9, 3·skip_rate))` floored at 0.05.

---

## 5. Reels staged distribution (canonical state machine)

Single writer: `reel_distribution_tick` (Celery Beat, 10 min). All metrics use **unique users** (distinct `user` per event type per post) unless stated. All thresholds **PROVISIONAL** — validated via WP-G experiments before being treated as final.

### Canonical transition table (single source of truth — all other docs reference this)

| From | Trigger | To | Kind / condition |
|---|---|---|---|
| — | Reel READY + `is_reel` + duration ∈[3s,180s] + quality floor | **TEST** | `reentry_count=0`, fresh seed |
| TEST | metrics evaluation (min sample met or 72h elapsed) | PROMOTE | `p_est` CI-LB > author baseline AND skip_rate<0.40 AND share_rate≥median |
| TEST | metrics evaluation | SUPPRESS(`performance`) | CI-UB < baseline OR skip_rate>0.60 ×2 evals |
| TEST | anomaly trigger (§rules) | REVIEW | integrity signal — pauses distribution |
| TEST | `n_valid=0` at evaluation | TEST (extend once, +200 impressions) | `insufficient_data` — never transitions on zero data |
| PROMOTE | `impressions≥5000` OR 7d elapsed | SATURATED | strong performance |
| PROMOTE | degraded metrics (same thresholds as TEST) | SUPPRESS(`performance`) | re-evaluated every tick |
| PROMOTE | anomaly trigger | REVIEW | integrity signal |
| SATURATED | top-quartile decay / degraded metrics | SUPPRESS(`performance`, rare) | τ=48h decay window |
| SATURATED | anomaly trigger | REVIEW | integrity signal |
| SUPPRESS(`performance`) | `cooldown_until` elapsed (= entry +14d) | REVIEW | **automatic**, tick-driven |
| SUPPRESS(`policy`\|`media`) | — | *(no automatic exit)* | human moderator may send to REVIEW |
| SUPPRESS(any, terminal) | — | *(no exits)* | `review_reason='repeat_failure'` or human-denied |
| REVIEW | human approves AND `reentry_count<2` AND ≥30d since last SUPPRESS | TEST | `reentry_count+=1`, fresh seed, prior metrics discarded |
| REVIEW | human denies OR `reentry_count≥2` | SUPPRESS(terminal) | `review_reason` records decision |

### Canonical transition rules

1. **SUPPRESS → REVIEW is automatic for `suppression_kind='performance'` only**, after `cooldown_until = state_changed_at + 14 days`. `suppression_kind='policy'` or `'media'` suppressions have **no automatic exit** — a human moderator must explicitly move them to REVIEW (policy violations are not metric problems; media failures need human verification).
2. **REVIEW → TEST requires human approval** (moderator recorded in `reviewed_by`; no automatic re-test). Eligibility: `reentry_count < 2` **and** ≥30 days since the reel's last SUPPRESS entry. A reel may therefore enter TEST at most **3 times total** (initial + 2 re-entries). Each approval increments `reentry_count` and resets to TEST with a **fresh seed audience** (prior seed metrics do not carry over).
3. **Terminal suppression:** any SUPPRESS transition while `reentry_count ≥ 2`, any human-denied REVIEW, or a second `suppression_kind='performance'` failure → SUPPRESS permanent: `review_reason='repeat_failure'` (or `human_denied`), **no outgoing transitions**. The reel never re-enters TEST.
4. **REVIEW entry triggers (automatic, any non-terminal state):** >10× cohort-median impressions/hour; >50% of early events from accounts <24h old; moderation report on reel; `skip_rate > 0.8` in first 100 impressions. These pause distribution pending review — integrity signals, distinct from performance suppression.
5. **`suppression_kind` values:** `performance` (metric thresholds), `policy` (moderation violation — human-set), `media` (`video_status → failed`/unplayable — automatic).

### TEST details

- **Seed audience (unique impressions):** author's followers cap **200** + academic peers (same programme/course/year) cap **100** + random discovery slice cap **50** = max **350** unique seed impressions per reel.
- **Anti-monopoly:** per-author concurrent TEST cap **3**; max **5** new reels entering TEST per author per 24h; seed audience sampled without replacement across an author's simultaneous TEST reels.
- **Min sample:** `seed_impressions ≥ 300` unique AND `n_valid ≥ 100` (users with ≥1 valid playback outcome, R1).
- **Metrics at evaluation (R1 outcome model — three separate quantities):**
  - `p_obs = C/n_valid` — raw observed completion proportion.
  - `p_est = (C+2)/(n_valid+7)` — Bayesian-smoothed estimate (Beta(2,5) prior); **the value compared against baselines**.
  - `CI` — Wilson 95% interval on `p_obs` (n=`n_valid`); `insufficient_data` when `n_valid=0`.
  - `sat` — weighted outcome mean feeding `ψ_watch`.
  - `skip_rate = skip_fast_events / seed_impressions`; `share_rate = (share_dm+share_external) / seed_impressions` (A1 only).
- **Author baseline:** median `p_est` of author's last ≤10 reels (min 3 reels else population prior 0.286). New creators → population prior — **no special pleading, no penalty**.
- **Confidence bounds & decisions:**
  - **PROMOTE iff:** `CI_LB(p_obs) > author_baseline` AND `skip_rate < 0.40` AND `share_rate ≥ population_median_share_rate`.
  - **SUPPRESS(`performance`) iff:** `CI_UB(p_obs) < author_baseline` OR `skip_rate > 0.60` sustained over 2 evaluations.
  - **Inconclusive** (CI straddles baseline): extend TEST once (+200 impressions cap) then decide; second inconclusive → PROMOTE with SATURATED-fast-track flag (benefit of doubt to creators, bounded exposure).
- **PROMOTE → SATURATED:** `impressions ≥ 5000` OR 7d elapsed in PROMOTE; whichever first. SATURATED reels keep serving with decay; re-promotion impossible without new content (repost = new Post → new TEST, `reentry_count` resets per Post).
- **Deletion/expiry:** post delete → cascade removes state row; `video_status → failed` → SUPPRESS `suppression_kind='media'`; opportunity-expired reels → excluded via F12 gate.
- **Determinism/testability:** every transition is a pure function of `(state, metrics_snapshot, thresholds, config_version, reentry_count, cooldown_until)` evaluated inside the Celery task — unit-testable with fixture metrics; no request-path mutation.

---

## 6. Diversity & composition (canonical)

Order after scoring, before pagination (per page of `limit`, over-fetch `limit×3` candidates):

1. **Dedup** by `post.id`; collapse repost-wrapper/original pairs keeping higher `S`.
2. **Author cap:** ≤2 consecutive posts per author per page.
3. **Topic cap:** no topic >50% of page; if user's dominant topic affinity >0.6 → cap 70%.
4. **Community cap:** ≤3 non-member-discovery group posts per page.
5. **Shelf quotas:** adaptive `q` ∈ [0.05,0.30] fills discovery/freshness slots pre-composition; bypass author cap, never hard exclusions.
6. **Deterministic slots:** carousel/suggestion positions = `hash(user_id ‖ page_index ‖ config_version) mod period` — stable, replaces `random.randint` (`feed_service.py:270`).
7. **Reel interleave:** fixed slot per page or quota-driven; deterministic.

---

## 7. Objectives separation (product-driven, canonical)

| | **Feed** | **Reels** |
|---|---|---|
| Primary objective | Useful discovery: institutional updates, academic info, opportunities, communities, creator content | Engaging video discovery — watch satisfaction necessary but **not sufficient** |
| Watch time role | Minor (autoplay evidence only) | Major but bounded by skip/negative penalties and diversity |
| Trust | F11 matters (institutional sources) | F11 applies but doesn't override satisfaction floor |
| Opportunity content | F12 + expiry hard gate | N/A initially |
| Exploration | Adaptive quota q ∈ [5%,30%] | TEST distribution IS the exploration mechanism |
| Success ≠ time spent | Yes — shares, opportunity actions, discussion quality weigh equally (**saves gated on D12 — no reliable server data yet**) | Yes — completion AND share/follow-through (**saves gated on D12**); infinite scroll alone is not success |

---

## 8. Stable pagination — feed sessions (canonical design)

**Problem:** cursor `(score, created_at, id)` is unstable — scores change as events/affinities/session state evolve between page requests.

**Options evaluated:**

| Approach | Verdict |
|---|---|
| Live-score cursor (status quo pattern) | ❌ Unstable — duplicates/skips guaranteed under score drift |
| Versioned ranking/profile snapshots per request | ❌ Heavy; stale profiles hurt quality; complex invalidation |
| **Materialised feed-session candidate list** | ✅ **Chosen** — bounded, simple, recoverable |

**Design (canonical):**

1. **Session start** (first page request, `algo=v2`, no cursor): run full pipeline → materialise ordered candidate ID list (max **300**) into `FeedSession` row (Postgres, DATA-MODEL §2.11) + Redis mirror. `feed_sid` = random UUID.
2. **Cursor:** `v2|{feed_sid}|{offset}|{config_version}` — **HMAC-signed** server-side (`itsdangerous`-style or `hmac.new(settings.SECRET_KEY, payload)`); tampering → 400. `config_version` mismatch → treated as expired.
3. **Page fetch:** load ID list (Redis mirror → Postgres fallback) → slice `[offset : offset+limit×3]` → **revalidate each candidate** via `visible_posts_for` batch + `HiddenPost`/`HiddenAuthor`/deletion check → drop unavailable → compose → take `limit` → next cursor offset advances by consumed count.
4. **Stability guarantees:** order frozen at session creation; scores/affinities may drift but served sequence doesn't; visibility revalidated every page (deleted/blocked content disappears mid-session — correct behaviour).
5. **Expiration:** `expires_at = created_at + 30min` sliding (refreshed on each page fetch, max 2h absolute). Expired/missing → `400 feed_session_expired` → client resets feed query (existing `cursorReset` pattern, `home-view.tsx:108-125`).
6. **Cache loss:** Redis mirror lost → Postgres `FeedSession` row serves; row purged/lost → same expired path → client restarts at page 1. **No silent instability** — degradation is explicit reset, not duplicates.
7. **Behaviour on expiry:** user sees feed restart from top — acceptable for a 30-min browsing session; new content ranked fresh (feature, not bug).
8. **`has_more`:** true while unconsumed IDs remain AND last composition page was full; false at list end → client may start a new session for "load more" or infinite-scroll triggers new session seamlessly (server returns `new_feed_sid` hint when list exhausts mid-scroll).
9. **Same mechanism for reels** (`surface='reels'`, own `FeedSession` rows, reels candidate pool).

**What this does NOT guarantee:** cross-session stability (intentional — freshness between sessions), or stability if `config_version` changes mid-session (intentional — config deploys reset sessions, bounded blast radius).

---

## 9. Calibration & experimentation protocol (canonical stages)

| Stage | When | Method | Output |
|---|---|---|---|
| 1. Heuristic baseline | WP-C ship | Weights §3 as documented; `config_version` stamped | v2 serves behind flag |
| 2. Offline calibration | ≥2wk events | Feature-label analysis on logged data — **not** naive per-feature AUC→weight mapping: account for exposure bias (only shown items have labels), correlated features, and engagement≠satisfaction (watch_complete/share weighted over like). Use pairwise ranking evaluation (NDCG@10 on held-out sessions) to compare weight sets | Proposed weight deltas, reviewed |
| 3. Shadow ranking | During stage 2 | `algo=shadow` computes v2 scores on live traffic, logs would-be order, serves v1 | Bias/variance check without user impact |
| 4. Controlled A/B | WP-G | `RecommendationExperiment` deterministic assignment; 5%→25%→50% ramp | Guardrail-gated rollout |
| 5. Learned ranker | Phase 3+ | Logistic/GBDT on same features; requires training infra | Only if stage 4 shows headroom |

**Guardrails (canonical):** feed/reels p95 latency, ingest p95, negative-feedback rate, skip rate, session length, creator-diversity index — any >5% regression vs control → auto-hold rollout.

**Rollback:** `algo=v1` (or experiment status=concluded) restores current SQL path instantly; `config_version` rollback restores prior weights.

---

*End of ranking specification. API contracts in `VREA-01-API-CONTRACTS.md`.*
