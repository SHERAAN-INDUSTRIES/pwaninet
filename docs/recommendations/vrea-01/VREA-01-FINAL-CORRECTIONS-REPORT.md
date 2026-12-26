# VREA-01 — Final Blocking Corrections Report

**Scope:** five remaining contradictions from the second-pass review. Documentation-only; no implementation authorised. Starting commit `c5bded0`.

---

## 1. Playback telemetry — **RESOLVED**

**Contradictions:** (a) `not_interested` existed as both a client-telemetry event and a `/feed/feedback/` kind — two authority paths; (b) `watch_95`/`watch_complete` could be read as two outcomes per playback; (c) the "A2 influence cap" was qualitative, not numeric.

**Canonical resolutions:**

- **Single feedback path:** `POST /feed/feedback/` is the *only* authoritative path for explicit negative feedback → writes `UserNegativePreference` + emits `source='server'` `not_interested` event (A1 tier). `not_interested` **removed from the client-telemetry enum** (DATA §2.1a/§2.1b, API §2.2/§3).
- **Exclusive outcome:** `watch_95`/`watch_complete` are raw milestone *signals*; each `playback_id` yields exactly one outcome by precedence `completed > near_complete > partial > skipped > invalid` (DATA §2.1a rules, RANKING-SPEC §4).
- **Numeric A2 cap:** per (user, post, 48h) a user contributes at most one watch outcome — `completed`→3.0, `near_complete`→2.0, else 0 — hard bound 3.0 watch-weight/user/post/window, mutually exclusive (DATA §2.1b rule 4, RANKING-SPEC F3 `U_cmp`/`U_near`).

**Sections changed:** DATA-MODEL §2.1a, §2.1b, §2.7; RANKING-SPEC F3, §4; API-CONTRACTS §2.2, §3; ARCHITECTURE §3.1.

## 2. Completion statistics — **RESOLVED**

**Contradiction:** raw proportion, Bayesian estimate and confidence interval were conflated into one `completion_prop`/`completion_rate`.

**Canonical three quantities (RANKING-SPEC §4, used identically in §5 and DATA §2.8):**

```
p_obs = C / n_valid                    raw observed proportion
p_est = (C + 2) / (n_valid + 7)        Beta(2,5) posterior mean — value compared to baselines
CI    = Wilson 95% on p_obs (n=n_valid) — valid: independent per-user binary outcomes
sat   = weighted outcome mean           feeds ψ_watch only
```

- **Zero-valid:** `n_valid=0` → `p_obs` undefined, `p_est=0.286` (prior mean), CI undefined → `insufficient_data=true` → TEST extends; never transitions on zero data (transition table row + rule).
- **Worked example:** C=40, NC=20, P=25, SK=15, n=100 → `p_obs=0.40`, `p_est≈0.393`, CI≈[0.31,0.50], `sat=0.6375`.
- Statistical assumptions now explicit: per-user independent binary outcomes for Wilson; Beta prior for smoothing; `sat` is a separate weighted mean, not a proportion.

**Sections changed:** RANKING-SPEC §4 (metrics block, ψ_watch, worked example, cold start), §5 (transition table, TEST details); DATA-MODEL §2.8 `metrics` JSON.

## 3. Ingestion accounting — **RESOLVED**

**Contradiction:** `dropped` ambiguously included suspicious-flagged events that were actually persisted.

**Canonical counts (API §2.4–2.6):**

| Count | Meaning | Mutually exclusive? |
|---|---|---|
| `accepted` | newly persisted (`INSERT...RETURNING`) | ✅ primary |
| `deduped` | previously persisted (`ON CONFLICT` skip) | ✅ primary |
| `dropped` | rejected **without persistence** (schema, invisible post, cross-post `playback_id`, unknown type) | ✅ primary |
| `suspicious` | persisted rows flagged `metadata.suspicious` — subset of accepted+deduped, excluded from aggregates | informational overlap |

`accepted + deduped + dropped = len(events)`. Worked example in API §2.6 (`accepted:46, deduped:2, dropped:2, suspicious:3`). SQL (`RETURNING`), response schema (added `suspicious` field) and definitions now agree.

**Sections changed:** API-CONTRACTS §2.4, §2.6; DATA-MODEL §2.1b rule 5.

## 4. Reels state machine — **RESOLVED**

**Contradiction:** "max 2 re-entries" vs "second suppression terminal" read as conflicting; SUPPRESS exits differed by suppression kind without one table.

**Canonical (RANKING-SPEC §5 — single transition table, all docs reference it):**

- TEST entries per reel: **max 3 total** (initial + `reentry_count` ≤ 2 re-entries via human-approved REVIEW).
- `SUPPRESS(performance)` → REVIEW **automatic** at `cooldown_until` (+14d); `SUPPRESS(policy|media)` → **no automatic exit**, human moderator → REVIEW only.
- REVIEW → TEST: human approval + `reentry_count<2` + ≥30d since last SUPPRESS → fresh seed.
- Terminal SUPPRESS: `reentry_count≥2`, human-denied REVIEW, or second performance failure → `repeat_failure`/`human_denied`, no exits.
- `n_valid=0` → `insufficient_data` → TEST extends, never transitions.

**Sections changed:** RANKING-SPEC §5 (new single table + rules 1–5, TEST details); DATA-MODEL §2.8 (`metrics` fields, `reentry_count` note); ROADMAP WP-D acceptance; ARCHITECTURE §3.5 pointer.

## 5. Suspicious activity — **RESOLVED**

**Contradiction:** playback-level vs user-window-level exclusion was described inconsistently across API, data model and ranking spec.

**Canonical two-level policy (identical wording in DATA §2.1b rule 5, API §2.7, ARCHITECTURE §3.1):**

- **Level 1 (playback):** failing playback → persisted with `metadata.suspicious=<reason>`, excluded from all aggregates.
- **Level 2 (user-window):** >20% of a user's playbacks suspicious in a window → **all** that user's A2 watch events for the window excluded; A1 server events unaffected; persisted rows untouched.
- Never whole-account exclusion; never silent deletion.

## Cross-document consistency result

All five areas now have single canonical definitions referenced identically across DATA-MODEL, RANKING-SPEC, API-CONTRACTS, ARCHITECTURE, ROADMAP. `not_interested` appears only as A1/server path; `p_obs`/`p_est`/`CI`/`sat` naming uniform; transition table is the sole state-machine source; suspicious policy wording aligned; ingest counts mutually exclusive with worked example.

## Remaining founder decisions (unchanged, still unresolved)

**D11** consent default · **D1** model home · **D12** server Save · **D13** verified-author flag · **D14** opportunity typing.

## Verdict

**READY FOR FOUNDER APPROVAL.** All five blocking contradictions resolved with canonical definitions, worked examples, and cross-document alignment. No contradictory definitions remain in the audited areas. WP-0/WP-A remain **unauthorised**.
