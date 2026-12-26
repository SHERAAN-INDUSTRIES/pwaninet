# VREA-01 — Executive Report (Amended)

**Status:** Specification for founder review. **No implementation authorised.**
**Audience:** founder/owner. Details live in the six companion documents under `docs/recommendations/vrea-01/`.

**Amendment note:** this revision incorporates the founder's consolidated review. It resolves the ingestion-durability, taxonomy, pagination, reels state-machine, consent, dependency, capacity, and product-objective findings; the full issue-by-issue register is in `VREA-01-AMENDMENT-REPORT.md`.

---

## 1. Current-state assessment (verified)

Vasto's feed ranking is a single SQL expression over 30 posts — lifetime engagement, coarse recency buckets, and dead-code author affinity. It is deterministic, cheap, and has zero behavioural telemetry. Reels inherit the same scorer; the `media=video` filter does not enforce `is_reel`, so landscape videos can leak into the reel stream. There is no `is_verified`/`is_institutional` author flag; saves exist only in browser localStorage.

**Infrastructure verified and reusable:** PostgreSQL, Redis (`FallbackRedisCache` + pooled client), Celery + Beat with dedicated queues, video transcript/search-vector pipeline, `recommendations/services/` (service-only, no models), `spark_vector` embeddings service (Spark-scoped).

**Gap:** everything between "post is published" and "user sees it" is unmeasured. The recommendation engine's first job is therefore *measurement*, not ranking.

---

## 2. Recommended architecture (one paragraph)

Consent-gated, durable, idempotent telemetry → Postgres-authoritative event store with `event_id` uniqueness → watermark-driven Celery aggregation into multi-vector user affinities → bounded candidate generation → deterministic explainable scorer → diversity composition → materialised feed sessions for stable pagination; Reels run a separate scorer over an `is_reel`-enforced pool with an explicit TEST→PROMOTE→SATURATED→SUPPRESS distribution state machine. Redis holds only rebuildable hot state; every decision is Postgres-recoverable.

---

## 3. Critical design decisions

| # | Decision | Canonical choice | Status |
|---|---|---|---|
| D1 | Model home | New `recs` app recommended (posts app is already large) | **Founder decision** |
| D2 | Ranking v1 shape | Deterministic linear scorer, `config_version`-stamped weights | Proposed — defensible baseline |
| D3 | Pagination | **FeedSession materialisation** (≤300 IDs, 30min TTL, HMAC cursor) — replaces score+id cursor | Proposed — chosen for stability |
| D4 | Ingestion delivery | **At-least-once + DB idempotency** (`event_id` UNIQUE, `ON CONFLICT`); outbox rejected for v1 | Canonical |
| D5 | Event authority | Social mutations emit `source='server'` events; client telemetry for watch/impression only | Canonical |
| D6 | Session multiplier | `[0.75, 1.25]` single canonical bound | Canonical (was conflicting) |
| D7 | `'less'` penalty | `n_author=0.5` single canonical value | Canonical (was conflicting) |
| D8 | Engagement window | Trailing **48h velocity** for ranking; lifetime kept in `PostScore` for reference | Canonical (was conflicting) |
| D9 | Similarity/embeddings | **Deferred to Phase 2** — `spark_vector` reuse needs cross-app approval | Founder decision |
| D10 | spark_vector boundary | Recs stays out of Spark memory per SILO | Canonical |
| D11 | **Consent default** | Opt-in vs opt-out for behavioural telemetry | **Founder decision — blocks WP-0 completion** |
| D12 | **Server-side Save** | `save` event requires a real Save model/API; currently localStorage-only | **Founder decision — affects F-feature & `save` authority** |
| D13 | **Verified-author flag** | F11 φ_trust needs `is_verified`/`is_institutional` field; does not exist | **Founder decision — F11 ships honest-zero meanwhile** |
| D14 | **Opportunity metadata** | F12 φ_opp needs opportunity/job/internship typing; does not exist | **Founder decision — F12 ships honest-zero meanwhile** |

---

## 4. Vasto product objectives (explicit, per amendment §3.I)

- **Feed objective:** useful discovery — institutional updates, internships/opportunities, academic content, community discussion, creator content, social updates. Ranking must surface *actionable* content (open/share opportunity; **save gated on D12**) over raw engagement.
- **Reels objective:** satisfying video discovery — completion, rewatch, shares; watch time necessary but **not sufficient** (shares/follows weighted comparably; **saves excluded until D12**).
- **Neither surface optimises time-spent as sole metric.** Guardrail metrics (negative-feedback rate, repetition rate, creator-exposure distribution) gate every rollout.

---

## 5. Unresolved questions requiring founder approval

1. **D11 consent model** — opt-in or opt-out default; legal copy review.
2. **D1 model location** — `recs` app vs `posts` extension.
3. **D12 server Save** — build a Save model (enables `save` event + saved-content candidate/signal) or keep local-only and drop `save` from v1 taxonomy.
4. **D13 verified/institutional flag** — add field now (unblocks F11 trust dimension) or defer.
5. **D14 opportunity typing** — how internships/jobs are represented (new `Post.kind`? metadata? external link detection?) — unblocks F12.
6. **WP-0→C backend approval** — single scoped approval covering migrations, endpoints, Celery tasks, per AGENTS.md §4.

---

## 6. Dependencies & risks

**Hard dependency chain:** WP-0 (consent) → WP-A (events) → WP-B (models/aggregation) → WP-C (feed v2) → WP-G (experiments). WP-D (reels) and WP-F1 (feedback) parallel after WP-B. WP-F2 (`'less'` enforcement) needs WP-C. WP-H is trigger-driven only. Phase 2 (similarity, bandits, embeddings) after WP-G proves value.

**Top risks:** consent-default ambiguity blocking collection; topic-lexicon quality; feed-session storage growth (mitigated by TTL+purge); scope creep toward ML (gated); backend-approval latency (single scoped request recommended).

---

## 7. Recommended implementation sequence

WP-0 → WP-A → WP-B → {WP-C, WP-D, WP-F1} → WP-F2 → WP-E → WP-G → WP-H on triggers. Estimated total effort: ~4–6 engineer-months across WPs; WP-0+A+B ≈ 6–9 weeks critical path. (Estimates are planning ranges, not commitments.)

---

## 8. Evidence base

- **Verified existing code:** every claim in ARCHITECTURE §1 carries `file:line` citations re-verified during amendment.
- **Research:** RESEARCH-REFERENCES separates Meta system cards, peer-reviewed RecSys papers, official PostgreSQL/Django/Redis/Celery docs, and clearly-flagged secondary TikTok reporting.
- **Honesty notes:** all ranking weights are PROVISIONAL baselines pending WP-G calibration; capacity figures are projections with explicit assumptions, not measurements; F11/F12 are honest-zero until D13/D14 land.

---

## 9. Final readiness verdict

**Specification is internally consistent and implementable** — subject to the four open founder decisions (D11–D14) and one scoped backend approval. The amended docs resolve every mandatory amendment item; residual risks are product/legal decisions, not engineering gaps. WP-A remains **unauthorised** until founder review.

---

*End of executive report. Full audit trail in `VREA-01-AMENDMENT-REPORT.md`.*
