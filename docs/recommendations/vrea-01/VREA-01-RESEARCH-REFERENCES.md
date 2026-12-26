# VREA-01 — Research References (Amended)

**Purpose:** distinguish *verified public mechanisms* from *Vasto engineering proposals*. Only officially published material and peer-reviewed/industry literature is cited.

**Legend:** ✅ verified public source · 📄 academic/peer-reviewed · 📰 reputable secondary reporting · 💡 Vasto proposal (not externally sourced)

**Amendment:** added primary documentation sources (PostgreSQL, Django, Redis, Celery) required by the amendment brief, plus exposure-bias and feed-session/pagination literature. Similarity/embedding techniques re-classified as Phase-2 deferred.

---

## 1. Industry ranking architectures (verified)

### Instagram / Meta

| Source | What it verifies | Relevance |
|---|---|---|
| ✅ [Instagram Feed Ranking System Card](https://ai.meta.com/tools/system-cards/instagram-feed-ranking/) (Meta AI, 2022) | Two-phase design: candidate gathering → ~500 candidates → per-action likelihood models → single combined score; relationship/activity/post-author signals ranked by importance | Validates ARCHITECTURE §3.3–3.4 and F1–F7 feature families |
| ✅ [Instagram Feed — Transparency explainer](https://transparency.meta.com/features/explaining-ranking/ig-feed/) | Light-weight model selects ~500 candidates before full ranking; integrity filtering before ranking | Precedent for bounded candidate generation + hard eligibility gates |
| ✅ ["Shedding More Light on How Instagram Works"](https://about.instagram.com/blog/announcements/shedding-more-light-on-how-instagram-works) (Mosseri, 2021, updated 2023) | Feed vs Reels vs Explore are **separate ranking processes**; Feed signals: post info → author info → user activity → interaction history; Reels weights watch time, sends/shares heavily | Direct precedent for WP-D independent reels engine |
| ✅ [TechCrunch — How Instagram's feed works](https://techcrunch.com/2018/06/01/how-instagram-feed-works/) (2018) | Interest / recency / relationship core factors; frequency-of-use and following-count secondary | Supports F1/F2/F4 weights; following-breadth → diversity rules |
| ✅ [Facebook News Feed FYI](https://business.meta.com/news/news-feed-fyi-bringing-people-closer-together/) (Mosseri, 2018) | "Meaningful interactions" weighting; friends/family over public content | Supports relationship-first weighting + share/comment weighting in F3 |

### YouTube / Google

| Source | What it verifies | Relevance |
|---|---|---|
| 📄 [Covington, Adams & Sargin — "Deep Neural Networks for YouTube Recommendations"](https://dl.acm.org/doi/10.1145/2959100.2959190), RecSys 2016 | Canonical **two-stage** architecture: candidate generation (collaborative filtering, hundreds of candidates) → deep ranking; separates broad personalization from fine-level scoring | Foundational citation for ARCHITECTURE §3.3/§3.4 and deterministic-then-learned progression |
| 📄 ["Wide & Deep Learning for Recommender Systems"](https://arxiv.org/abs/1606.07792), Cheng et al., 2016 | Memorisation + generalisation combination — ancestor of "linear scorer now, learned ranker later" | Supports RANKING-SPEC additive-scorer-first |
| 📄 [Naumov et al. — DLRM](https://arxiv.org/abs/1906.00091), 2019 | Embedding lookups + MLP at Facebook scale | Phase-3 learned-ranker reference; not justified now |

### TikTok / ByteDance

| Source | What it verifies | Relevance |
|---|---|---|
| 📰 [Alex Kreidler's TikTok algorithm analysis](https://alexkreidler.com/blog/tiktok/) (2023) | Hierarchical interest taxonomy; watch time/completion/shares as objectives; "same_author_seen"/"same_tag_today" anti-boredom features | Validates topic taxonomy, diversity rules, reels watch-ratio dominance — **secondary source, directional only** |
| 📄 [ByteDance — "Monolith: Real Time Recommendation System"](https://dl.acm.org/doi/10.1145/3342197.3342201), KDD 2019 | Real-time feature freshness at TikTok scale | Reference only — Vasto uses Celery+Redis batch freshness |
| 📰 [Lee Hanchung — "How Tik-Tok Wins the Social Media Recommendation System War"](https://leehanchung.github.io/blogs/2020/02/18/Tik-Tok-Algorithm/) | ByteDance's own 2018 Toutiao design: relevance/environment/quality/popularity features; logistic-family models | Historical precedent for engineered-features-first approach |

### Other systems

| Source | What it verifies | Relevance |
|---|---|---|
| 📄 [Hidasi et al. — GRU4Rec](https://arxiv.org/abs/1511.06939) (2015/16) | Session state improves next-item prediction | Supports WP-E bounded session overlay |
| 📄 [Li et al. — contextual bandits for news recommendation](https://arxiv.org/abs/1003.0146), WWW 2010 | LinUCB exploration/exploitation | Phase-2 adaptive quota → bandit path |
| 📄 [Wilson — "Probable inference, the law of succession, and statistical inference"](https://www.jstor.org/stable/2276774), 1927 | Wilson score interval | Reels promotion/suppression confidence bounds (RANKING-SPEC §5) |
| 📰 [Pinterest engineering](https://medium.com/pinterest-engineering/) | Pixie random-walk graph recommendations | Phase-2/3 graph candidate-gen option |
| 📰 [Twitter/X algorithm open-sourced](https://github.com/twitter/the-algorithm) (2023) | Heavy ranker over ~48h candidate window; SimClusters; TwHIN embeddings | Phase-3 reference architecture |

---

## 2. Primary platform documentation (added — amendment requirement)

| Source | What it verifies | Relevance |
|---|---|---|
| ✅ [PostgreSQL — INSERT … ON CONFLICT](https://www.postgresql.org/docs/current/sql-insert.html) | `ON CONFLICT DO NOTHING` upsert semantics | `event_id` dedupe mechanism (API-CONTRACTS §2.4) |
| ✅ [PostgreSQL — INSERT … ON CONFLICT … RETURNING](https://www.postgresql.org/docs/current/sql-insert.html) | `ON CONFLICT DO NOTHING RETURNING` yields inserted rows only — accurate accepted/deduped accounting | Ingest response contract (API §2.4); `bulk_create(ignore_conflicts=True)` evaluated and rejected — cannot report per-row insertion |
| ✅ [Django — database transactions](https://docs.djangoproject.com/en/stable/topics/db/transactions/) | `atomic()` boundaries, commit durability | Ingest transaction boundary design |
| ✅ [Redis — data types (hashes, sorted sets)](https://redis.io/docs/latest/develop/data-types/) | `HINCRBY`, `ZADD`/`ZRANGE` semantics | Session/counter/score mirrors (DATA-MODEL §3) |
| ✅ [Celery — periodic tasks / beat](https://docs.celeryq.dev/en/stable/userguide/periodic-tasks.html) | `CELERY_BEAT_SCHEDULE` mechanics | Aggregation/reconcile/distribution jobs (verified configured at `settings/base.py:554`) |
| ✅ [Celery — task retry/idempotency guidance](https://docs.celeryq.dev/en/stable/userguide/tasks.html) | `acks_late`, retry semantics | At-least-once aggregation design |

---

## 3. Evaluation methodology research (added)

| Source | What it verifies | Relevance |
|---|---|---|
| 📄 [Joachims et al. — "Unbiased Learning to Rank" line of work](https://arxiv.org/abs/1608.04468) and related counterfactual LTR literature | Exposure bias: models trained on logged interactions learn position/exposure artefacts, not relevance | **Directly motivates RANKING-SPEC §9**: per-feature AUC is not a weight recipe; offline eval must correct for exposure bias |
| 📄 ["Off-policy evaluation" literature](https://arxiv.org/abs/1707.06309) (Dudík et al., counterfactual risk minimization) | Logged-bandit evaluation methods | Shadow-ranking + A/B design justification |
| 📄 [Metric-independent ranking evaluation — NDCG/gain frameworks](https://en.wikipedia.org/wiki/Discounted_cumulative_gain) | Ranking-quality metrics beyond accuracy | WP-G offline eval metric choice |

---

## 4. Techniques evaluated → verdicts (amended)

| Technique | Verdict for Vasto | Basis |
|---|---|---|
| Content-based filtering (topic/format/author affinity) | ✅ **WP-B/C** | Instagram/TikTok signal priorities; cheap with existing text fields |
| Hybrid (content + social-graph candidates) | ✅ **WP-C** | YouTube two-stage; Meta candidate gathering |
| Two-stage candidate gen → rank | ✅ **WP-C** | Covington'16; Meta ~500-candidate light model |
| Deterministic linear scorer | ✅ **WP-C** | Explainable, testable, weight-versioned; Wide&Deep "wide" path |
| Learning-to-rank (logistic → GBDT → DLRM) | ⏳ **Phase 3+** | Needs feature store + training infra; gate: must beat v2 in A/B |
| Session-based recommendation | ✅ **WP-E (bounded overlay)** | GRU4Rec proves value; Vasto's ±25% multiplier captures most benefit without infra |
| Exploration vs exploitation | ✅ **Adaptive quotas now** → bandits Phase 2 | Li'10; TikTok anti-boredom features |
| **Feed-session materialised pagination** | ✅ **WP-C** | Standard session-snapshot approach; solves score-drift cursor instability — engineering proposal, no external citation needed |
| **Similarity candidates (C5/C6)** | ⏳ **Phase 2 — removed from initial release** | Founder dependency correction; embeddings need `spark_vector` cross-app approval + data volume to justify |
| Collaborative filtering (matrix factorization) | ❌ **Not now** — revisit ~50k DAU | Sparse at campus scale |
| Contextual bandits | ⏳ **Phase 2** | Needs event volume for reliable rewards |
| Embedding similarity / vector search | ⏳ **Phase 3 optional** | `spark_vector` exists (e5-base 768d, internal-only) but Spark-scoped; pgvector or service reuse = founder decision |
| Graph-based (Pixie/SimClusters) | ⏳ **Phase 2–3** | Twitter/Pinterest precedent; Follow+Membership graph ready, walk infra isn't |
| Multi-objective ranking | 💡 **Design principle** | Feed vs Reels objective separation (RANKING-SPEC §7) mirrors Meta's per-surface ranking |

---

## 5. Vasto-specific proposals (not externally sourced)

Original engineering proposals — no external citation:

- `PostEngagementEvent` schema, EMA affinity updates, Redis session overlay, Wilson-bound reel promotion, feed-session HMAC cursors, adaptive exploration quotas, safe topic taxonomy, consent model, `algo=v1|v2` rollout.
- All formulas/weights in `VREA-01-RANKING-SPEC.md` are **PROVISIONAL baselines pending calibration**, not claimed industry values.

---

## 6. Source-quality notes & gaps

- **High confidence:** Meta system cards/transparency pages, RecSys/KDD papers, arXiv preprints, official PostgreSQL/Django/Redis/Celery docs.
- **Medium:** TechCrunch/Mint features, engineering blogs summarising papers.
- **Low/indicative:** TikTok mechanism claims — no official public ranking paper exists; only corroborated claims used (watch-time dominance, interest taxonomy, anti-boredom).
- **Explicitly avoided:** "algorithm leak" content, SEO farms, insider-claim sources.
- **Acknowledged gaps:** no public source gives Instagram's exact Reels weights; campus-scale regime sits between small-app and internet-scale in the literature — threshold-based scaling (DATA-MODEL §6) is the honest answer.
