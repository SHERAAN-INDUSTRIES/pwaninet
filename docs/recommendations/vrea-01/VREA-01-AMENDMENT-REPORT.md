# VREA-01 — Amendment Report

**Scope:** consolidated amendment of the seven VREA-01 specification documents per the founder's review. Documentation-only; no code, migrations, dependencies, deployments, or implementation work performed.
**Documents amended:** ARCHITECTURE, DATA-MODEL, RANKING-SPEC, API-CONTRACTS, IMPLEMENTATION-ROADMAP, RESEARCH-REFERENCES, EXECUTIVE-REPORT (all rewritten in place); this report added.

---

## 1. Executive summary

The original specification was architecturally sound but had ten classes of defects: non-durable event ingestion semantics, an ambiguous 18-event taxonomy, undefined ranking mathematics, unstable score-based pagination, an incomplete reels distribution state machine, no consent gate, incorrect WP dependencies, inconsistent capacity assumptions, missing Vasto product objectives, and an unverified evidence trail in places. All ten are resolved below. Four decisions remain genuinely open (D11–D14) because they require product/legal/data-model choices the codebase cannot answer; all ranking weights are explicitly PROVISIONAL pending calibration.

---

## 2. Critical issues found → corrections made

### A. Durable behavioural-event ingestion (was: implied at-most-once, Redis-adjacent)

| Issue | Correction |
|---|---|
| Ingest contract did not specify durability boundary | API-CONTRACTS §2.4 now defines an explicit 7-step pipeline; Postgres `COMMIT` is the durability point; Redis updates are post-commit best-effort |
| No dedupe guarantee | `PostEngagementEvent.event_id` UNIQUE + `INSERT ... ON CONFLICT DO NOTHING RETURNING` → DB-enforced idempotency (mechanism corrected in second pass — `bulk_create` cannot return per-row counts) (PostgreSQL `ON CONFLICT` docs cited) |
| Redis could be sole dedup authority | Canonical rule: Redis is never dedup authority; all Redis state rebuildable from Postgres |
| No failure matrix | Full 9-row matrix (API-CONTRACTS §2.5): rejection, txn failure, duplicate, lost response, Redis failure, Redis down, worker crash, replay — each with HTTP status, retryability, recovery |
| No outbox decision | Transactional outbox **evaluated and rejected for v1** (Redis state is reconstructible; hourly `reconcile_recs_redis` gives same guarantee with less machinery); revisit criterion defined |
| "Exactly-once" risk | Canonical semantics: **at-least-once delivery + idempotent processing**; no exactly-once claims anywhere |
| Worker-crash semantics undefined | Watermark `(created_at,id)` + window-recompute aggregation = idempotent reprocessing |

### B. Canonical event taxonomy (was: 18 mixed-authority events)

| Issue | Resolution (canonical) |
|---|---|
| `watch_95` vs `watch_complete` conflict | Both retained with distinct semantics: `watch_95` = crossed 95% threshold (early-exit proxy); `watch_complete` = reached `duration` end (natural completion). Deduped per `playback_id` |
| `share_dm` vs `send_in_chat` | `share_dm` canonical; `send_in_chat` removed entirely |
| `save` authority | Client-localStorage saves can't produce server events; `save` is **server-authoritative only** and ships honest-zero until D12 (server Save model) is decided |
| Self-events | Accepted with `metadata.self=true`, excluded from all aggregation (DATA-MODEL §2.1a) |
| Duplicate milestones | `playback_id` (≤64 chars) required for watch events; milestone dedupe per `(user, playback_id, milestone)` |
| session_id mismatch | **36 chars canonical** everywhere — resolves API(64) vs DB(100) conflict; UUID v4 |
| Client vs server authority | `source ∈ {client, server}` column; client-submitted server-authoritative types stored as `derived_candidate=true`, excluded from aggregates (DATA-MODEL §2.1a) |
| Timestamps/ordering | `occurred_at` (client, clamped −24h/+5min) vs `created_at` (server ingestion); delayed ≤24h accepted |
| Schema versioning | `version` envelope field, `unsupported_version` error |
| Sensitive taxonomy | `faith` removed; safe topic taxonomy (15 content descriptors + `other`) in DATA-MODEL §2.3a — zero identity attributes |

### C. Ranking mathematics (was: undefined params, conflicting values)

| Undefined term | Canonical definition |
|---|---|
| `k` (author-affinity scaling) | `k=4`; `A_author ∈ [0,1]` via `1−e^(−k·strength)` |
| Topic normalisation | `t(u,topic) = min(1, count_30d / 20)` — bounded saturation |
| `K = median(E)` empty-pool | `K = max(median(E_candidates), 1.0)`; empty pool → `E_vel=1.0` prior (no boost, no penalty) |
| Reels logistic `a,b,c,d` | Replaced by explicit bounded transform `S_reel` (RANKING-SPEC §4) — coefficients eliminated; all inputs/outputs/bounds defined |
| Engagement windows | **48h trailing velocity** canonical for ranking features; lifetime aggregates retained in `PostScore` for reference only |
| Watch-time normalisation | `watch_ratio = watch_ms / duration_ms`, clamped [0,1]; duration <3s posts excluded from reels pool |
| Completion vs rewatch | `watch_complete` = reached end; `replay` = second `watch_start` on same `playback_id`-family — distinct, both counted |
| Creator-quality cold start | `Q_author = 0.5` prior, Bayesian-updated `(pos+1)/(pos+neg+2)`; requires ≥30 impressions before leaving prior band |
| Feature clipping/missing | Every feature declares clip bounds + missing-value fallback (RANKING-SPEC §3 per-feature table); all scores clipped to declared ranges |
| Predicted satisfaction × observed engagement | `S_feed` = additive feature sum (satisfaction-leaning); engagement enters only via F3 velocity and F4 quality — no double-counting |

**Conflict resolutions (canonical):**

| Conflict | Was | Canonical |
|---|---|---|
| Session multiplier | 0.5–1.5 vs 0.75–1.25 | **`M_session ∈ [0.75, 1.25]`** — narrower bound limits session capture of long-term profile; rationale documented RANKING-SPEC §3 |
| `'less'` penalty | 0.6 vs 0.5 | **`n_author = 0.5`** — stronger demotion matches user intent signal strength; API-CONTRACTS feedback table aligned |
| Engagement window | 24h/7d aggregates vs 48h ranking | **48h velocity canonical** — matches Twitter/X ~48h candidate-window precedent; 24h/7d remain aggregation windows for affinity EMAs, not ranking features |

**Calibration honesty:** per-feature AUC is explicitly **not** a weight recipe (exposure bias, correlated features, selection effects — Joachims LTR literature cited). Four-stage path defined: heuristic weights → offline calibration → controlled A/B → learned ranker (Phase 3+). All weights carry `PROVISIONAL` status.

### D. Stable feed-session pagination (was: score+created_at+id cursor — unstable under score drift)

**Chosen: FeedSession materialisation** (RANKING-SPEC §8, API-CONTRACTS §5.2):

- First `algo=v2` request materialises ≤300 ordered candidate IDs into `FeedSession` row; cursor = HMAC-signed `v2|feed_sid|offset|config_version`.
- Subsequent pages slice IDs → per-page `visible_posts_for` + hidden/deleted revalidation → compose → next offset.
- 30min sliding TTL (2h absolute max); hourly purge task; config_version mismatch → `400 feed_session_expired` → client reset (existing `cursorReset` pattern).
- Alternatives evaluated and rejected: versioned profile snapshots (insufficient — candidate pool still drifts), bounded Redis session cache alone (not durable), pure recomputation (score drift = unstable ordering).
- Deleted/unavailable content: revalidation drops it; `has_more` accounts for shrinkage; no phantom positions.

### E. Reels distribution state machine (was: TEST→PROMOTE→SATURATED→SUPPRESS sketched)

**Completed** (RANKING-SPEC §5): full transition table with deterministic, fixture-testable conditions —

- TEST: seed audience 200 followers + 100 academic + 50 discovery, **unique impressions only**; min 300 unique impressions AND Wilson lower-bound satisfaction thresholds before evaluation.
- PROMOTE: Wilson 95% lower bound on satisfaction composite > author baseline (Bayesian-smoothed, ≥30 impressions) → SATURATED-eligible pool.
- SATURATED: steady-state scoring; per-author exposure cap (max 2 concurrent TEST reels/author, max 15% of page slots/author/day).
- SUPPRESS: Wilson upper bound < baseline → suppressed; **REVIEW** state for recovery path (transition rules corrected in second pass — canonical cooldowns/re-entry limits in RANKING-SPEC §5).
- Cold start: `Q_author=0.5` prior; new creators get reserved discovery slots (adaptive quota) — prevents popular-author monopoly of test audiences.
- Expired/deleted content: auto-transition to terminal, state row retained for audit.
- All thresholds labelled **PROVISIONAL** pending WP-G calibration; each transition is a pure function → unit-testable.

### F. Privacy, consent, sensitive inference (was: retention stated, consent absent)

- **`RecommendationConsent` model + GET/PUT endpoints** (DATA-MODEL §2.10, API-CONTRACTS §6); consent checked at ingest before any row written; withdrawal → immediate 403 + `purge_user_telemetry` (events, affinities, Redis keys, feed sessions).
- **WP-0 inserted before WP-A** — consent infrastructure precedes all telemetry collection (roadmap corrected).
- Operational security events (rate-limit counters, abuse signals) explicitly **separated** from recommendation telemetry — different retention, different access.
- `faith` and all identity-attribute categories removed from topic taxonomy; safe 15-topic content taxonomy defined.
- Backup/recovery: Postgres-authoritative → PITR covers telemetry; Redis loss → rebuild jobs; aggregation aggregates documented as rebuildable.

### G. Roadmap dependency correction (was: WP-F deps wrong, WP-D dep unclear, similarity unscoped)

| Was | Corrected |
|---|---|
| WP-F depended on WP-B only | **Split into WP-F1** (feedback/negatives: needs WP-A events + WP-B `UserNegativePreference`) **and WP-F2** (`'less'` enforcement + controls UI: needs WP-B models + WP-C v2 scorer — penalty only exists in v2) |
| WP-D dependency ambiguous | WP-D needs WP-A (reel watch events) + WP-B (`ReelDistributionState`, `PostScore`) — **not** WP-C |
| Similarity strategies in initial release | **Moved to Phase 2** — C5/C6 removed from WP-C scope; embeddings need `spark_vector` cross-app approval + data volume |
| Privacy absent from critical path | **WP-0 → WP-A → WP-B → WP-C → WP-G** is the corrected critical path |
| WP-H calendar-scheduled | WP-H is **trigger-driven** only (DATA-MODEL §6 T1–T8) |

Deliverables table with prerequisites/acceptance/verification now in ROADMAP §1–3.

### H. Capacity, storage, partitioning (was: conflicting thresholds/projections)

- **Unified assumption set:** ~90 events/user/day; scenarios at 1k/10k/50k/100k/1M DAU with explicit arithmetic (DATA-MODEL §6).
- **Consistent triggers T1–T8** for index changes, batch sizes, aggregation frequency, Redis capacity, Postgres partitioning, read replicas, streaming infra — all evidence-based, none calendar-based.
- Retention: events 90d via **range-scaled batch deletes** (batch size proportional to table size, not fixed small nightly batch); partition-drop path defined for when T2 triggers; feed sessions 30min; affinities indefinite-with-floor.
- All figures labelled **projections, not measurements**.

### I. Vasto product objectives (was: generic engagement maximisation)

- Feed objective = useful discovery (institutional, opportunities, academic, community, creator, social); Reels objective = satisfying video discovery.
- New requirements added: verified-source trust dimension (F11, gated on D13), opportunity relevance/expiry (F12, gated on D14), useful-action signals (save/share/open — save gated on D12), source credibility distinct from trustworthiness, freshness, creator discovery, information quality, diversity/repetition controls.
- Institutional accounts explicitly **not** given unlimited reach — trust and relevance are separate ranking dimensions.

### J. Evaluation & experimentation (was: present but under-specified)

- Metric taxonomy now separates: relevance, satisfaction, useful actions, discovery, diversity, creator exposure, freshness, negative feedback, safety, latency, ingestion latency, cost (RANKING-SPEC §9, ROADMAP WP-G).
- Offline eval → shadow ranking (`algo=shadow`) → controlled A/B → learned ranker, each with guardrail metrics and rollback criteria.
- Baseline capture on v1 **required before** v2 ramp.
- Watch time explicitly not sole success criterion; exposure-bias correction required for offline eval (Joachims LTR cited).

---

## 3. Decisions that remain open (founder approval required)

| ID | Decision | Why it can't be resolved from code |
|---|---|---|
| **D11** | Consent default: opt-in vs opt-out + legal copy | Product/legal choice; affects WP-0 acceptance and data-collection legality posture |
| **D1** | `recs` app vs `posts` extension | Architectural preference; both viable |
| **D12** | Server-side Save model | `save` is currently localStorage-only (`saved-posts.ts`); building Save is a product decision affecting taxonomy authority and a new feature surface |
| **D13** | `is_verified`/`is_institutional` author flag | Field doesn't exist (`users/models.py` has `email_verified` only); F11 ships honest-zero until decided |
| **D14** | Opportunity/internship content typing | No `Post.kind`/opportunity metadata exists; F12 ships honest-zero until representation is chosen |

All other amendment items are resolved canonically in the documents.

---

## 4. Source-code verification evidence

Re-verified during amendment (unchanged findings stand):

- Feed path: `posts/api_home.py:402` → `feed_service.py:63` → `feed_queries.py:18,104` — static SQL ordering confirmed.
- Reels: `feed_service.py:151` carousel (latest-40, Python `is_reel`); `api_home.py:449` + `feed_service.py:107` stream inherits feed scoring; `posts/models.py:224` `is_reel` is a Python property — **not DB-enforceable without denormalisation or expression index** (WP-D decision documented).
- `author_affinity` dead code: `feed_queries.py:68-72,101`.
- `AuthorPreference='less'` stored, never read by feed query: `author_preference_service.py:53-68`.
- `AuthorPreference='none'` enforced via `HiddenAuthor`/`visible_posts_for` (`users/services/privacy.py:112`).
- Celery Beat live: `settings/base.py:484-599`, queues `:504-547`; `pwaninet/celery.py`, `pwaninet/redis_client.py` pooled client.
- Redis cache: `FallbackRedisCache` `base.py:268-289`; channel layers `:472`.
- Video pipeline: `posts/tasks.py:257,838` → `video_transcript` + `search_vector`.
- `recommendations/services/` — `engine.py`, `user_recommender.py`, `group_recommender.py`, `document_recommender.py`; **no models file** (new persistence confirmed as new work).
- `spark_vector/app.py` — FastAPI e5-base 768d, internal-only, Spark-scoped.
- **New this amendment:** `saved-posts.ts` localStorage-only saves; no `is_verified`/`is_institutional` on User (`users/models.py:153-308` academic fields, `institution` FK `:164`); `Group.is_official` `groups/models.py:38`; `SharedPost.is_viewed` `models.py:852` unused by ranking.

**Assumptions requiring runtime verification:** actual DAU/event volumes (all capacity figures are projections); `is_reel` DB-enforcement mechanism choice; `spark_vector` cross-app reuse approval.

---

## 5. Cross-document consistency results

Consistency audit performed across all eight files. Verified:

- ✅ Event names identical across API-CONTRACTS/DATA-MODEL/RANKING-SPEC/ROADMAP (client-telemetry vs server-authoritative split consistent everywhere).
- ✅ Model fields ↔ API payloads aligned (`session_id` CharField(36) = API 36-char rule; `playback_id` ≤64; `source` enum; `event_id` UNIQUE).
- ✅ Every ranking feature F1–F12 has exactly one canonical definition in RANKING-SPEC; referenced consistently elsewhere.
- ✅ Parameters single-valued or marked PROVISIONAL: `k=4`, `n_author=0.5`, `M_session∈[0.75,1.25]`, 48h window, Wilson 95%, q∈[0.05,0.30].
- ✅ Reels state machine transitions identical in RANKING-SPEC §5 and ROADMAP WP-D.
- ✅ WP dependencies valid — no WP depends on undelivered work (graph in ROADMAP §2; WP-0→A→B→C critical path).
- ✅ Retention consistent: events 90d everywhere; sessions 30min; Redis reconcile hourly.
- ✅ Scale triggers unified to T1–T8 (DATA-MODEL §6) — ROADMAP WP-H references them, no competing thresholds remain.
- ✅ Privacy decisions (consent gate, taxonomy, purge) reflected in ROADMAP WP-0 and API-CONTRACTS §6.
- ✅ Every endpoint has auth/validation/error behaviour (API-CONTRACTS §7 catalog).
- ✅ Acceptance criteria objectively testable (checkboxed, measurable).

**Contradiction register (original → resolution):**

| # | Original conflict | Resolution | Sections affected |
|---|---|---|---|
| 1 | Session multiplier 0.5–1.5 vs 0.75–1.25 | 0.75–1.25 | RANKING-SPEC, ARCHITECTURE, ROADMAP WP-E |
| 2 | `'less'` penalty 0.6 vs 0.5 | 0.5 | RANKING-SPEC F8, API-CONTRACTS §3, ROADMAP WP-F2 |
| 3 | Engagement windows 24h/7d/48h mixed | 48h velocity canonical; 24h/7d = affinity windows only | RANKING-SPEC, DATA-MODEL, ARCHITECTURE |
| 4 | `watch_95` vs `watch_complete` | Both, distinct semantics, per-`playback_id` dedupe | DATA-MODEL, API-CONTRACTS, RANKING-SPEC |
| 5 | `share_dm` vs `send_in_chat` | `share_dm` only | All event references |
| 6 | session_id 64 (API) vs 100 (DB) | 36 canonical | API-CONTRACTS, DATA-MODEL |
| 7 | Score+id cursor "stable pagination" claim | FeedSession materialisation; claim now technically valid | RANKING-SPEC §8, API-CONTRACTS §5, ARCHITECTURE |
| 8 | WP-F single package w/ wrong deps | WP-F1 + WP-F2 split | ROADMAP |
| 9 | Similarity in initial release | Phase 2 | ROADMAP, RESEARCH-REFERENCES §4, ARCHITECTURE §3.3 |
| 10 | Partitioning thresholds inconsistent | Unified T1–T8 trigger model | DATA-MODEL §6, ROADMAP WP-H |
| 11 | `faith` in topic taxonomy | Removed; safe taxonomy | DATA-MODEL §2.3a |
| 12 | Consent absent | WP-0 + `RecommendationConsent` + ingest gate | All docs |

## 6. Cross-document decision register

| ID | Decision | Canonical definition | Documents | Status |
|---|---|---|---|---|
| CD-1 | Delivery semantics | At-least-once + idempotent (`event_id` UNIQUE) | API, DATA, ARCH | Canonical |
| CD-2 | Event authority | `source` field; mutations server-authoritative | API, DATA, ARCH | Canonical |
| CD-3 | Taxonomy | Client-telemetry vs server-authoritative enums | API, DATA, RANKING, ROADMAP | Canonical |
| CD-4 | Pagination | FeedSession materialisation + HMAC cursor | API, DATA, RANKING, ARCH | Canonical (proposed design) |
| CD-5 | Session bound | `M_session ∈ [0.75,1.25]` | RANKING, ARCH, ROADMAP | Canonical |
| CD-6 | `'less'` penalty | `n_author = 0.5` | RANKING, API, ROADMAP | Canonical |
| CD-7 | Ranking window | 48h velocity | RANKING, DATA, ARCH | Canonical |
| CD-8 | Reels lifecycle | TEST→PROMOTE→SATURATED→SUPPRESS→REVIEW(+terminal); Wilson bounds on `completion_prop`; canonical transitions per second pass (RANKING-SPEC §5) | RANKING, ROADMAP, DATA | Canonical; thresholds PROVISIONAL |
| CD-9 | Consent | `RecommendationConsent` gate before telemetry; WP-0 first | API, DATA, ROADMAP, EXEC | Canonical mechanism; **default = D11 open** |
| CD-10 | Capacity model | ~90 ev/user/day; T1–T8 triggers; projections not measurements | DATA, ROADMAP | Canonical |
| CD-11 | Product objectives | Feed=useful discovery; Reels=satisfying discovery; no watch-time-only | RANKING §7, EXEC §4 | Canonical |
| CD-12 | Outbox | Rejected v1; reconcile job instead | API §2.5 | Canonical |
| CD-13 | Similarity/embeddings | Phase 2+ | ROADMAP, RESEARCH, ARCH | Canonical deferral |
| CD-14 | Model home | `recs` app recommended | ARCH, DATA, ROADMAP | **Open — D1** |
| CD-15 | Consent default | — | EXEC, ROADMAP WP-0 | **Open — D11** |
| CD-16 | Server Save | — | DATA, API, EXEC | **Open — D12** |
| CD-17 | Verified-author flag | — | RANKING F11, EXEC | **Open — D13** |
| CD-18 | Opportunity typing | — | RANKING F12, EXEC | **Open — D14** |
| CD-19 | Ingest insert mechanism | `INSERT ... ON CONFLICT (event_id) DO NOTHING RETURNING event_id` (bulk_create rejected — no per-row counts) | API §2.4, DATA §7, ARCH | Canonical (2nd pass) |
| CD-20 | Playback authority | A1 server-authoritative / A2 validated client-observed trust tiers + playback validation | DATA §2.1b, RANKING F3/R1, API §2.7, ARCH §3.1 | Canonical (2nd pass) |
| CD-21 | Reels completion metric | Per-user best-outcome model → `completion_prop` ∈[0,1] + `satisfaction` mean; Wilson on proportion | RANKING §4/§5, DATA §2.8 | Canonical (2nd pass) |
| CD-22 | Reels re-entry policy | Performance-SUPPRESS→REVIEW auto @14d; REVIEW→TEST human-gated, ≤2 re-entries, 2nd suppression terminal; policy/media need human action | RANKING §5, DATA §2.8, ROADMAP WP-D | Canonical (2nd pass) |
| CD-23 | Save metrics | Reserved-inactive until D12; excluded from ranking weights, experiment metrics, objectives | DATA §2.1a/§2.7, RANKING F3/F12/§7, API §4, ROADMAP WP-G, EXEC §4 | Canonical gating (2nd pass) |

## 7. Updated dependency graph

```
WP-0 consent/privacy ──► WP-A events ──► WP-B models+aggregation
                              │                  ├──► WP-C feed v2 ──► WP-E session ──► WP-G experiments
                              │                  │         └──► WP-F2 'less'+UI (needs C)
                              │                  ├──► WP-D reels (parallel)
                              │                  └──► WP-F1 feedback/negatives (parallel)
WP-H: trigger-driven only (T1–T8)
Phase 2: similarity C5/C6, bandits, embeddings — after WP-G
```

Critical path: **WP-0 → WP-A → WP-B → WP-C → WP-G**. No WP depends on undelivered work.

## 8. Implementation-readiness assessment

| Criterion | Status |
|---|---|
| All seven docs amended | ✅ |
| Amendment report exists | ✅ (this file) |
| Durable + idempotent ingestion | ✅ designed (Postgres authority, `event_id` UNIQUE, failure matrix) |
| Unambiguous event semantics | ✅ canonical taxonomy + authority split |
| Ranking formulas fully defined | ✅ all params bounded/defaulted; weights PROVISIONAL-labelled |
| Pagination technically valid | ✅ FeedSession materialisation — stability is real, not claimed |
| Reels transitions testable | ✅ pure-function transitions, fixture-testable |
| Privacy precedes telemetry | ✅ WP-0 → WP-A ordering enforced |
| Roadmap deps valid | ✅ corrected graph, no forward references |
| Consistent scale assumptions | ✅ single model, T1–T8 triggers |
| Product objectives represented | ✅ Feed/Reels objective split explicit |
| Cross-doc consistency | ✅ audit passed (§5) |
| Evidence-backed claims | ✅ file:line citations + primary docs |
| No code/config changed | ✅ docs only (verified via git status/diff) |

**Verdict: READY FOR FOUNDER REVIEW** — pending D11–D14 decisions and scoped backend approval. WP-A remains unauthorised.

---

*End of amendment report.*
