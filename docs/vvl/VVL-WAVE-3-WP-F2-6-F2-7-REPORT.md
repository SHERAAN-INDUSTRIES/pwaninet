# VVL Wave 3 — WP-F2.6 Authenticated Sharing + WP-F2.7 Publication Lifecycle

Status: **complete — implemented, tested (158 tests green), hosted-dev verified end-to-end.**
Scope: owner/admin grant management with independent READ/DOWNLOAD permissions, submit→approve→publish→unpublish moderation lifecycle, audit history, Spark control-lane propagation, React UI.
Prior guarantees (WP-F2.1 retrieval isolation, F2.2 control lane, F2.3 ingestion gate, F2.4 delivery, F2.5 uploads) verified intact — §9.

---

## 1. Initial architecture audit

| Component | Finding |
|---|---|
| `VvlAccessGrant` | Already version-scoped (`version` FK nullable = all versions), polymorphic subject (user/group/institution), `granted_by`, `expires_at`. Permission field existed but only READ/WRITE/ADMIN until WP-F2.4 added DOWNLOAD. |
| `VvlAccessPolicy` | `can_read`/`can_download` evaluate grants per request via `_active_grants` — live rows, no cache → revocation is inherently next-request. WP-F2.1 allowlist resolves per retrieval invocation. |
| `VvlModerationRecord` | Immutable audit model already existed (document, actor, action, reason, metadata, created_at) — reused for all lifecycle + grant events. No new audit model needed. |
| `ModerationState` | Only `unreviewed/approved/quarantined/removed` — **missing explicit pending-review and rejected states** → added `pending_review`, `rejected`. |
| Events/outbox | `access_changed`/`unpublished`/`deleted`/`restored` control lane + `VvlSparkIngestionState` watermark already implemented (WP-F2.2); payloads already carry `visibility`+`moderation_state`. |
| Eligibility | `access.indexing_eligible` + Spark `indexingEligibleFromPayload` already encode public⇒approved, quarantined/removed never — new states flow through unchanged (private pending/rejected docs remain index-eligible for owner/grantees, which is correct). |
| Moderator role | No VVL-specific role exists; project convention is `is_staff`/`is_superuser` (pwanimate, spark_engine) → reused. |
| Gap found | A new version on an `approved` document silently inherited publication — fixed (§5). |

## 2. Contracts (all under session-auth `/api/vvl/`)

| Endpoint | Actor | Behavior |
|---|---|---|
| `GET /api/vvl/documents/<doc>/grants/` | owner or ADMIN grantee | Lists grants with `subject_username` annotation. |
| `POST …/grants/` | same | `{username, permissions:[read|download|write|admin], version_id?, expires_at?}` → one row per permission; ceiling-checked; dedupes active duplicates. |
| `POST …/grants/<id>/revoke/` | same | Deletes the row; cross-document grant ids 404. |
| `POST …/submit/` | owner only | `unreviewed`/`rejected` → `pending_review`; requires READY current version; visibility untouched. |
| `POST …/moderation/history/` | owner or staff | Immutable `VvlModerationRecord` trail. |
| `GET /api/vvl/moderation/queue/` | staff only | `pending_review` + `approved`-unpublished docs. |
| `POST …/moderation/<action>/` | action ∈ approve/reject/publish (staff only), unpublish (staff or owner) | State transitions below. |

Document payloads now include `can_manage_grants` and `is_moderator`.

## 3. Authorization semantics (WP-F2.6)

- **Manager** = document owner OR holder of an active document-level ADMIN grant (`access.can_manage_grants`).
- **Delegation ceiling** (`access.grantable_permissions`): owner → all four permissions; non-owner ADMIN grantee → `{read, write, download}` — **cannot mint ADMIN** (no privilege propagation). Anyone else → none. Every requested permission must be ⊆ ceiling → `permission_denied` 403.
- `effective_permissions` expands grants through WRITE/ADMIN implication, mirroring the read/download axes.
- Version scope: optional `version_id` must resolve inside the same document — cross-version/document escalation impossible (FK + explicit check).
- Subject resolution by `username__iexact`; unknown → 404. Grant-to-owner is a no-op (ownership already covers).
- **Revocation** deletes the row; `_active_grants` reads live rows and the WP-F2.1 allowlist resolves per invocation → next-request denial everywhere (verified live).
- No anonymous paths added; all endpoints `IsAuthenticated`.

## 4. Publication state machine (WP-F2.7)

```
unreviewed/rejected ──submit(owner)──▶ pending_review ──approve(staff)──▶ approved ──publish(staff)──▶ public
       ▲                                │                                                      │
       └──────────── reject(staff) ◀─────┘                                              unpublish(staff|owner)
                                          rejected ◀── reject(staff, also from approved) ──┘
```

- `submit` never changes visibility — pending docs stay private (owner/grant-scoped only).
- `approve` records `metadata.moderation.approved_version = <current docver>`; stays private.
- `publish` requires `approved` AND `approved_version == current_version` → `stale_approval` 409 otherwise; sets `visibility=public`.
- `unpublish` → `private`; approval retained for the same version (re-publish is an explicit moderator act — nothing silently restores).
- `reject` allowed from `pending_review`/`approved`; if public, simultaneously unpublishes.
- Every transition writes `VvlModerationRecord` (actor/action/reason/metadata) and emits `document.version.access_changed` for every READY version in the same transaction.
- **New-version safety:** `create_version` on an `APPROVED` document resets `moderation_state→unreviewed` and `visibility public→private`, records `auto_unreviewed`, emits control events — new content can never inherit publication.

## 5. Files changed

### pwaninet
- `vvl/models.py` — `PENDING_REVIEW`, `REJECTED` moderation states.
- `vvl/migrations/0005_alter_vvldocument_moderation_state.py` — applied on hosted dev (choices-only, non-destructive).
- `vvl/access.py` — `effective_permissions`, `grantable_permissions`, `can_manage_grants`, `_PERMISSION_IMPLIED`, `_DELEGABLE_BY_ADMIN`.
- `vvl/services.py` — `record_moderation`, `_emit_access_changed_ready`, `submit_for_review`, `approve`, `reject`, `publish`, `unpublish`, `ModerationError`; `create_version` auto-reset.
- `vvl/api/web.py` — grant list/create/revoke, submit, moderation action, queue, history views; `can_manage_grants`/`is_moderator` in payloads; `subject_username` annotation.
- `vvl/api/web_urls.py` — 7 new routes.
- `vvl/tests/test_sharing_moderation.py` — **new, 23 tests**.
- `vvl/tests/test_retrievable_versions.py`, `test_indexing_eligible.py`, `test_reconcile.py` — fixture ordering corrected to approve *after* version creation (matches real lifecycle; required by the new-version reset rule).

### vasto-frontend (`six-03-frontend`)
- `src/features/vvl/types.ts` — `can_manage_grants`, `is_moderator`, `VvlGrant`, `VvlModerationRecord`.
- `src/features/vvl/api.ts` — grants/submit/moderate/history/queue client methods.
- `src/features/vvl/sharing.tsx` — **new** `VvlSharePanel`: grant list/add/revoke, submit-for-review, approve/reject/publish/unpublish (role-gated), moderation history.
- `src/features/vvl/library.tsx` — Share toggle per document, Moderation nav link for staff.
- `src/features/vvl/moderation.tsx` — **new** staff queue page.
- `src/features/vvl/integrated.tsx`, `src/app/router/{ownership,hosted-routes}.ts(x)` — `/vvl/moderation` route.
- `ops/hosted-dev/nginx.conf.template` — SPA location extended to `/vvl/moderation`.

### Spark-main — **no changes required** (verified compatible, §6).

## 6. Spark integration

- Every transition emits `access_changed` per READY version → control lane recomputes `indexingEligibleFromPayload` (`public⇒approved`, quarantined/removed never) — new states handled identically to existing ones.
- Private pending/rejected docs remain index-eligible (owner/grantee retrieval preserved); public exposure is governed solely by the WP-F2.1 per-invocation allowlist.
- Live evidence: after publish, B's allowlist gained `docver:vvl.7`; after unpublish it dropped to `docver:vvl.3` only — immediate, no cache.
- `docver_control` watermark for `docver:vvl.7` advanced through all 6 `access_changed` events; `suppressed=false`, index stays `active` (correct: private+approved remains eligible).

## 7. Test results (actual)

| Command | Result |
|---|---|
| `manage.py test vvl.tests.test_sharing_moderation` | **23/23 OK** |
| `… test_web_api test_access test_retrievable_versions test_indexing_eligible test_reconcile` | **106/106 OK** |
| `… test_services test_outbox test_api_contract` | **52/52 OK** |
| `npx tsc --noEmit` (frontend) | clean for all touched files |
| `npx eslint src/features/vvl …` | 0 errors (1 pre-existing warning elsewhere) |

Coverage includes: READ-only blocks download, DOWNLOAD-only blocks read+Spark retrieval, READ+DOWNLOAD both, revoke→next-request deny + allowlist removal, non-manager 403, admin-grantee ceiling (no ADMIN minting), cross-doc/version scope, dedupe, expired-grant semantics; submit gating, staff-only moderation, approve≠publish, stale-approval on new version, reject preserves owner access, unpublish immediate deny, retained-approval republish, auto-reset on new version, audit history.

## 8. Hosted-dev evidence (release `20261229T045229Z`, backend pid 1147034)

Real sessions: `f21_verify_a` (owner), `f21_verify_b` (recipient), `f37_moderator` (new staff user, pk 225). Document `doc:vvl.7`.

| Step | Result |
|---|---|
| A `POST …/grants/` `{username: f21_verify_b, permissions:[read]}` | 201, grant_id 3 |
| B read file | **200**; B `?disposition=attachment` | **404** (read≠download) |
| B delegated `documents.authorized_versions` | `docver:vvl.3` + `docver:vvl.7` (READ grant → retrieval) |
| A submits doc 7 | `pending_review` / `private` |
| B approve / A approve | **404** both (staff-only) |
| Mod approve | `approved` / `private`; B still denied |
| Mod publish | `approved` / `public` |
| B read + download public doc | **200 / 200**; anon → 403 |
| B allowlist after publish | `docver:vvl.3` + `docver:vvl.7` |
| Mod unpublish | `approved` / `private` |
| B read/download after unpublish | **404 / 404**; allowlist → `docver:vvl.3` only |
| Grant revoke (grant 3) | `{"revoked":true}` → B read/download 404, allowlist drops `vvl.7` |
| Moderation history | `grant_created, submitted, approved, grant_revoked, published, unpublished` with correct actors |
| Control lane | `docver_control` watermark advanced; `suppressed=false`; index `active` (private doc stays eligible) |
| Moderation queue | shows `doc:vvl.6`, `doc:vvl.7` as approved-private awaiting publish decision |
| `/vvl/moderation` SPA | 200 via regenerated nginx conf |
| Private-upload isolation | `doc:vvl.8` (spark_chat upload) remained `private`/`unreviewed` throughout — never publicly exposed |

## 9. WP-F2.1–F2.5 guarantees — confirmed intact

- `can_read`/`can_download` decision order unchanged; grant permission filtering only narrows. New states only add moderation values — `moderation_hold` still denies non-owners on quarantined/removed.
- Allowlist still resolved per invocation via delegated capability; live calls above show correct per-user results after every transition.
- Control lane semantics unchanged; Spark code untouched this wave.
- Delivery/upload endpoints unchanged; all 33 web-API tests still pass.
- No anonymous/public URLs for private content; submission never flips visibility.

## 10. Limitations / risks

- Grant subjects via API are user-only (group/institution grants remain model-supported but not browser-exposed — intentional).
- `expires_at` accepted but no UI for it yet.
- Moderation is document-level: approval covers the current version only (enforced via `approved_version`), but per-version moderation states remain future work.
- `subject_username` on POST response fixed post-deploy; GET annotates correctly.
- Re-publish after unpublish reuses retained approval for the *same* version — deliberate; a new version forces resubmission via auto-reset.
- Ordinary Spark chat path unchanged (verified alive in Wave 2; no retrieval-path changes this wave).

## 11. Compliance confirmations

- **No commits, no pushes, no production changes** — all work uncommitted on `main` (pwaninet, Spark-main) and `six-03-frontend` (vasto-frontend).
- **All prior uncommitted work preserved** — WP-F2.1–F2.5, WP-F5, vvl-ingest, admin/spark frontend work untouched.
- Hosted-dev only; migrations non-destructive (choices alter + no schema change); Celery/Redis/consumers left running (consumer processed all events live).

Stopping after WP-F2.6 + WP-F2.7 per instructions — WP-F2.8 not started.
