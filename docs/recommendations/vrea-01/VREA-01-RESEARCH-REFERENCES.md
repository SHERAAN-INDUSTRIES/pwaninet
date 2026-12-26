# VREA-01 — Research References

**Purpose:** distinguish *verified public mechanisms* from *Vasto engineering proposals*. Nothing below claims access to proprietary Instagram/TikTok/YouTube internals; only officially published material and peer-reviewed/industry literature is cited.

**Legend:** ✅ verified public source · 📄 academic/peer-reviewed · 📰 reputable secondary reporting · 💡 Vasto proposal (not sourced externally)

---

## 1. Industry ranking architectures (verified)

### Instagram / Meta

| Source | What it verifies | Relevance to VREA-01 |
|---|---|---|
| ✅ [Instagram Feed Ranking System Card](https://ai.meta.com/tools/system-cards/instagram-feed-ranking/) (Meta AI, 2022) | Two-phase design: candidate gathering → ~500 candidates → per-action likelihood models → single combined score; "thousands of signals"; relationship/activity/post-author signals ranked by importance | Validates ARCHITECTURE §3.3–3.4 two-stage design and F1–F7 feature families |
| ✅ [Instagram Feed — Transparency explainer](https://transparency.meta.com/features/explaining-ranking/ig-feed/) (Meta, updated 2026) | Light-weight model selects ~500 candidates before full ranking; integrity filtering before ranking | Direct precedent for bounded candidate generation + hard eligibility gates |
| ✅ ["Shedding More Light on How Instagram Works"](https://about.instagram.com/blog/announcements/shedding-more-light-on-how-instagram-works) (Mosseri, 2021, updated 2023) | Feed vs Reels vs Explore are **separate ranking processes**; Feed signals ranked: post info → author info → user activity → interaction history; Reels weights watch time, sends/shares heavily | Direct precedent for WP-D independent reels engine and §3.5 design |
| ✅ [TechCrunch — How Instagram's feed works](https://techcrunch.com/2018/06/01/how-instagram-feed-works/) (2018) | Interest / recency / relationship as core factors; frequency-of-use and following-count as secondary signals | Supports F1/F2/F4 weights; "following breadth" signal → informs author-cap/diversity rules |
| ✅ [Facebook News Feed FYI](https://business.meta.com/news/news-feed-fyi-bringing-people-closer-together/) (Mosseri, 2018) | "Meaningful interactions" weighting; friends/family prioritised over public content | Supports relationship-first weighting + share/comment weighting in F3 |

### YouTube / Google

| Source | What it verifies | Relevance |
|---|---|---|
| 📄 [Covington, Adams & Sargin — "Deep Neural Networks for YouTube Recommendations"](https://dl.acm.org/doi/10.1145/2959100.2959190), RecSys 2016 | Canonical **two-stage** architecture: candidate generation (collaborative filtering, hundreds of candidates) → deep ranking model; explicitly separates "broad personalization" from "fine-level" scoring | Foundational citation for ARCHITECTURE §3.3/§3.4; also the canonical argument for *deterministic-then-learned* progression |
| 📄 ["Wide & Deep Learning for Recommender Systems"](https://arxiv.org/abs/1606.07792), Cheng et al., 2016 | Combines memorisation (deep) and generalisation (wide linear) — the intellectual ancestor of "linear scorer now, learned ranker later" | Supports RANKING-SPEC §1 additive-scorer-first approach |
| 📄 [Naumov et al. — "Deep Learning Recommendation Model for Personalization and Recommendation Systems"](https://arxiv.org/abs/1906.00091), 2019 | DLRM: embedding lookups + MLP over sparse/dense features at Facebook scale | Reference for the Phase-3 learned ranker; explicitly *not* justified at Vasto's current scale |

### TikTok / ByteDance

| Source | What it verifies | Relevance |
|---|---|---|
| 📰 [Alex Kreidler's analysis of TikTok's algorithm](https://alexkreidler.com/blog/tiktok/) (2023) — cites Zhao's paper and ByteDance's Monolith paper | Hierarchical interest categorisation; watch time + completion + shares as ranking objectives; "same_author_seen"/"same_tag_today" anti-boredom features; collaborative filtering over interest groups | Validates topic taxonomy (DATA-MODEL §2.3), diversity rules (RANKING-SPEC §6), and reels watch-ratio dominance |
| 📄 [Zhao — "Analysis on the 'Douyin (Tiktok) Mania' Phenomenon Based on Recommendation Algorithms"](https://www.researchgate.net/publication/321847529) (undergraduate paper, 2018 — **weak source, treat as indicative**) | Early description of Douyin's recommendation flow | Low-confidence; corroborating only |
| 📄 [ByteDance — "Monolith: Real Time Recommendation System With Collisionless Embedding Table"](https://dl.acm.org/doi/10.1145/3342197.3342201), KDD 2019 | Real-time feature freshness infrastructure at TikTok scale | Reference only — Vasto uses Celery+Redis batch freshness instead (justified by scale) |
| 📰 [Lee Hanchung — "How Tik-Tok Wins the Social Media Recommendation System War"](https://leehanchung.github.io/blogs/2020/02/18/Tik-Tok-Algorithm/) | ByteDance's own 2018 Toutiao recommendation design post: features = relevance/environment/quality/popularity; logistic-regression-family models | Historical precedent that industrial recsys often runs on engineered features + simple models before deep learning |

### Other systems

| Source | What it verifies | Relevance |
|---|---|---|
| 📄 [Hidasi et al. — "Session-based Recommendations with Recurrent Neural Networks"](https://arxiv.org/abs/1511.06939) (GRU4Rec, 2015/2016) | Session state materially improves next-item prediction; session models complement long-term profiles | Supports WP-E session overlay design |
| 📄 [Li et al. — "A Contextual-Bandit Approach to Personalized News Article Recommendation"](https://arxiv.org/abs/1003.0146), WWW 2010 | LinUCB-style contextual bandits for exploration/exploitation | Reference for Phase-2 adaptive quotas → later contextual bandit |
| 📄 [Wilson — "Probable inference, the law of succession, and statistical inference"](https://www.jstor.org/stable/2276774), 1927 | Wilson score interval | Used in RANKING-SPEC §5 for statistically-sound reel promotion thresholds |
| 📰 [Pinterest engineering — related-pin recommendation](https://medium.com/pinterest-engineering/) (various posts) | Pixie random-walk graph recommendations; candidate generation via inverted indexes | Graph-based candidate gen is a documented Phase-3 option (ARCHITECTURE §5) |
| 📰 [Twitter/X recommendation algorithm open-sourced](https://github.com/twitter/the-algorithm) (2023) | Real-time heavy ranker over ~48h candidate window; SimClusters community detection; TwHIN embeddings | Reference architecture for "heavy ranker" phase; confirms community-detection value (C4 second-degree) |

---

## 2. Techniques evaluated → verdicts

| Technique | Verdict for Vasto | Basis |
|---|---|---|
| Content-based filtering (topic/format/author affinity) | ✅ **Now** — core of WP-B/C | Instagram/TikTok both weight content+author signals; cheap with existing text fields |
| Hybrid (content + social-graph candidates) | ✅ **Now** — C1–C4 strategies | YouTube two-stage; Instagram candidate gathering |
| Two-stage candidate gen → rank | ✅ **Now** — ARCHITECTURE §3.3/3.4 | YouTube RecSys'16 canonical; Meta ~500-candidate light model |
| Learning-to-rank (logistic → GBDT → DLRM) | ⏳ **Phase 2–3** — after deterministic scorer proves value | Covington'16/Wide&Deep/DLRM; requires feature store + training loop Vasto lacks |
| Session-based recommendation | ✅ **Now (lightweight)** — Redis overlay, not RNN | Hidasi'16 proves value; Vasto's bounded-multiplier version captures most benefit without infra |
| Exploration vs exploitation | ✅ **Now (ε-greedy quotas)** → bandits later | Li'10 contextual bandits; TikTok anti-boredom features |
| Embedding similarity | ⏳ **Phase 3 optional** — `spark_vector` exists (768-dim e5) but Spark-scoped | Requires cross-app approval; pgvector or service reuse decision deferred |
| Graph-based (Pixie-style random walk, SimClusters) | ⏳ **Phase 2–3** | Twitter/Pinterest precedent; Follow+Membership graph is ready but walk infra isn't |
| Collaborative filtering (matrix factorization) | ❌ **Not now** — revisit ~50k DAU | Sparse interaction matrix at campus scale; author-affinity covers the need |
| Contextual bandits | ⏳ **Phase 2** — replace fixed quotas | Li'10; needs event volume for reliable reward estimates |
| Multi-objective ranking (watch time AND well-being/diversity) | 💡 **Design principle now** — diversity rules + adaptive quotas are the Vasto-appropriate analogue | Instagram's own documentation separates Feed (relationships) from Reels (discovery) objectives |

---

## 3. Vasto-specific proposals (not externally sourced)

These are engineering proposals derived from Vasto's verified constraints — they have no external citation because they're original design:

- `PostEngagementEvent` schema, EMA affinity updates, Redis session overlay, Wilson-bound reel promotion, `algo=v1|v2` flag rollout, adaptive exploration quotas bounded [5%,30%], controlled-vocabulary topic lexicon.
- All formulas/weights in `VREA-01-RANKING-SPEC.md` are **defensible baselines pending calibration**, not claimed industry values.

---

## 4. Source-quality notes

- **High confidence:** Meta system cards/transparency pages, RecSys/KDD peer-reviewed papers, arXiv preprints.
- **Medium confidence:** TechCrunch/Mint news features (paraphrase official posts), engineering blogs summarising papers.
- **Low confidence / indicative only:** TikTok has **no official public ranking paper**; all TikTok mechanism claims derive from secondary analysis (Kreidler, Hanchung, Zhao) and should be treated as directional, not authoritative. VREA-01 deliberately uses only the *widely corroborated* claims (watch-time dominance, interest taxonomy, anti-boredom features).
- **Explicitly avoided:** viral "TikTok algorithm leaked" posts, SEO content farms, and any source claiming insider knowledge of Instagram's production models.

---

## 5. Gaps acknowledged

- No public source provides Instagram's exact Reels ranking weights — VREA-01's `S_reel` weights are proposals calibrated to *documented signal priorities* (watch time > sends > likes), not copied values.
- Academic-session/contextual recommenders (course-aware feed) have thin public literature; Vasto's `φ_context` is an original adaptation of its existing tier logic (`feed_queries.py:75-83`) into a soft feature.
- Campus-scale (tens of thousands of users, dense real-world community) sits between "small app" and "internet-scale" regimes in the literature — the roadmap's threshold-based scaling (§WP-H) is the honest answer rather than citing a single reference architecture.
