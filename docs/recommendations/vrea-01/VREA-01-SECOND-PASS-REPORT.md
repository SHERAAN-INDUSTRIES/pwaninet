# VREA-01 — Second-Pass Engineering Corrections Report

**Scope:** six outstanding findings from founder review of commit `086416b`. Documentation-only; no implementation authorised. Reference commit: `086416b` → this pass.

---

## Finding 1 — Playback-event authority contradiction — **FIXED**

**Problem:** watch events were classified as client telemetry, yet F3 said engagement aggregates use "server-source events only" — an unresolvable contradiction, and no validation/anti-manipulation rules existed for observational telemetry.

**Resolution — canonical trust tiers (DATA-MODEL §2.1b, referenced everywhere):**

| Tier | Events | Aggregate treatment |
|---|---|---|
| **A1 — server-authoritative** (`source='server'`) | like, comment, repost, share_dm, share_external, follow_from_post, save*, hide | Full weight; emitted inside mutation paths; client copies never substitute |
| **A2 — validated client-observed** (`source='client'`) | impression, watch_*, replay, skip_fast, profile_tap, not_interested, dwell | Eligible only after playback validation; watch milestones count **once per (user,post,48h) at best outcome** — capped influence, never per-playback |

**Playback validation rules (§2.1b):** milestone monotonicity per `playback_id`; value/duration plausibility (ratio ∈[0,1], watched ≤1.5×duration, duration bounds); replay cap 2; best-outcome dedupe; suspicious playbacks flagged `metadata.suspicious` — **excluded from aggregates but retained** for audit (no silent corruption of legitimate users: only the offending playback is excluded, and users suspicious on >20% of playbacks in a window are dropped from that window's aggregates); `playback_id` cross-post reuse → dropped.

**Sections changed:** DATA-MODEL §2.1a/§2.1b (new)/§2.7; RANKING-SPEC F3; API-CONTRACTS §2.2/§2.7; ARCHITECTURE §3.1.

## Finding 2 — Reels completion mathematics — **FIXED**

**Problem:** `(watch_complete + 0.5·watch_95)/watch_start` can exceed 1 (one playback emits both milestones) and counts per-event, not per-user.

**Resolution — mutually exclusive per-playback outcomes → per-user best outcome (RANKING-SPEC §4 R1):**

```
Per playback_id (precedence): invalid → completed(≥99.5%/ended) →
  near_complete(≥95%) → partial(≥25%) → skipped(<25% or skip_fast)
Per (user, reel): user_outcome = best valid outcome (one outcome per user)

n_valid          = users with ≥1 valid outcome
completion_prop  = completed_users / n_valid              ∈ [0,1]  ← true binomial proportion
satisfaction     = (1.00·C + 0.75·NC + 0.35·P + 0·SK)/n_valid ∈ [0,1]
```

- **Bounded:** both metrics ∈ [0,1] by construction; denominator excludes invalid-only users.
- **Wilson CI now valid:** computed on `completion_prop` (independent per-user binary outcomes) — the old numerator/denominator mix violated binomial assumptions.
- **Anti-inflation:** one user = one outcome regardless of playback count.
- **Reconciled:** R1 `ψ_watch` uses `satisfaction_norm`; §5 TEST metrics, author baseline (median `completion_prop`), Bayesian cold-start prior `Beta(2,5)` on the proportion, PROMOTE/SUPPRESS Wilson conditions, and DATA-MODEL §2.8 `metrics` JSON (`completion_prop, satisfaction, ci_lower, ci_upper, n_valid, outcome_counts`) all use the same model.
- **Worked example (in spec):** user crosses 95% then completes → single `completed` outcome; a second skipped playback is ignored (best outcome wins).

**Sections changed:** RANKING-SPEC §4 (R1 rewritten), §5 (metrics/baseline/thresholds), DATA-MODEL §2.8.

## Finding 3 — Ingestion response accounting — **FIXED**

**Problem:** `bulk_create(ignore_conflicts=True)` cannot report which rows inserted, so `accepted`/`deduped` counts were unimplementable as specified.

**Resolution:** canonical mechanism is a single parameterized multi-row `INSERT INTO post_engagement_event (...) VALUES (...),(...) ON CONFLICT (event_id) DO NOTHING RETURNING event_id` on `connection.cursor()` inside `transaction.atomic()` (≤50 rows/batch, one round trip):

- `accepted` = `len(RETURNING event_id)` — exactly the new rows.
- `deduped` = valid submissions − accepted.
- `dropped` = pre-insert filters (schema, invisible post, cross-post `playback_id`, suspicious flags).
- Atomicity: any DB error → whole batch rolls back → `503 ingest_unavailable` (retryable; dedupe makes retry safe).
- Lost-response retry: resubmission yields `accepted:0, deduped:N` — accurate, zero duplicates.
- Postgres/Redis failure behaviour unchanged (failure matrix API §2.5); at-least-once + idempotency preserved, no exactly-once claims.

**Sections changed:** API-CONTRACTS §2.4/§2.6; DATA-MODEL §7; ARCHITECTURE §3.1 + diagrams; ROADMAP WP-A; RESEARCH-REFERENCES §2 (bulk_create row replaced with PostgreSQL RETURNING doc).

## Finding 4 — Reels state machine reconciliation — **FIXED**

**Problem:** conflicting SUPPRESS→REVIEW timing ("manual only" vs automatic) and REVIEW→TEST eligibility ("once per 30d" vs unbounded).

**Canonical policy (RANKING-SPEC §5 rules 1–5, mirrored in DATA-MODEL §2.8 and ROADMAP WP-D):**

1. **SUPPRESS → REVIEW:** automatic after `cooldown_until = state_changed_at + 14d`, **only for `suppression_kind='performance'`**. `policy`/`media` suppressions never auto-enter REVIEW — human moderation action required.
2. **REVIEW → TEST:** human approval required (moderator recorded in `reviewed_by`); eligible when `reentry_count < 2` and ≥30d since last SUPPRESS; fresh seed audience per re-entry.
3. **Repeated suppression terminal:** second performance suppression (or `reentry_count` exhaustion) → permanent SUPPRESS, `review_reason='repeat_failure'`, no outgoing transitions.
4. **REVIEW triggers** (automatic, any state): velocity anomaly >10× cohort median/hr; >50% early events from <24h accounts; moderation report; `skip_rate>0.8` in first 100 impressions — integrity signals, distinct from performance suppression.
5. **`suppression_kind`** (`performance|policy|media`) added to `ReelDistributionState` along with `reentry_count`, `cooldown_until`, `reviewed_by`.

**Sections changed:** RANKING-SPEC §5 (table + rules + TEST details), DATA-MODEL §2.8, ROADMAP WP-D acceptance, ARCHITECTURE §3.5 pointer, AMENDMENT-REPORT CD-8.

## Finding 5 — Capacity-trigger references — **FIXED**

**Audit result:** one stale reference found — DATA-MODEL §4.1 cited "capacity trigger T6" for partitioning; canonical trigger is **T2** (events table >50M rows / >100 GB heap). Corrected. All other T1–T8 references verified consistent: partitioning→T2 (DATA §4.1/§6, ROADMAP §6), read replicas→T6 (DATA §6), aggregation→T4, ingest→T3, Redis→T5, analytics→T7, streaming→T8, latency→T1. No other stale IDs found.

## Finding 6 — Save-related decisions — **FIXED (gated, not decided)**

D12 remains **open** — no decision made on the founder's behalf. Until approved:

- `save` is **reserved-inactive**: no events emitted, weight 5.0 reserved-but-zero (DATA §2.1a/§2.7, API §2.2/§4).
- Excluded from F3 velocity weights (RANKING-SPEC F3), F12 `action_rate` (shares+link_opens only), §7 objectives, and WP-G experiment metrics (**save rate reported `unavailable`** — ROADMAP WP-G).
- EXEC §4 objectives updated with explicit gating.

## Cross-document consistency results (post-correction)

- ✅ Event semantics identical across API/DATA/RANKING/ARCH (A1/A2 tiers, validation, suspicious handling).
- ✅ All ranking formulas bounded; completion metrics mutually exclusive and per-user deduped.
- ✅ Reels transitions identical in RANKING-SPEC §5, DATA-MODEL §2.8, ROADMAP WP-D.
- ✅ Ingest response mechanically implementable (`RETURNING` accounting specified).
- ✅ Consent still precedes telemetry (WP-0 → WP-A unchanged).
- ✅ Roadmap dependencies unchanged and valid.
- ✅ T1–T8 references consistent after T6→T2 fix.
- ✅ D11–D14 remain explicitly unresolved; D12 gating consistent everywhere.
- ✅ Naming collision resolved: trust tiers renamed A1/A2 to avoid confusion with capacity triggers T1–T8.

## Remaining unresolved decisions (unchanged)

**D11** consent default · **D1** model home · **D12** server Save · **D13** verified-author flag · **D14** opportunity typing — all still founder decisions.

## Issues not resolvable without founder input

None new. All six findings resolved within documentation scope. The only open items are the pre-existing founder decisions.

## Final implementation-readiness verdict

**READY FOR FOUNDER REVIEW (second pass).** All six findings fixed; specification internally consistent and mechanically implementable. WP-0/WP-A remain **unauthorised** pending explicit approval.
