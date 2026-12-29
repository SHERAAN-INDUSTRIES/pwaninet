# VVL — WP-F2: Multi-User Authorization & Public/Private Library Architecture — READ-ONLY AUDIT

**Date:** 2026-12-29
**Scope:** VVL ownership/visibility, sharing, uploads, retrieval isolation, streaming/downloads, citations, migrations, test design.
**Repos:** `pwaninet` (VVL backend), `Spark-main` (engine), `vasto-frontend` (React).
**Method:** source inspection, live DB queries (`pwninet_db`, `spark`), prior WP-F1 audit. Nothing modified; no services restarted; no commits.

---

## 1. Executive verdict

# **PARTIALLY READY — with one critical, confirmed leak**

The *authorization model* is unusually well-designed already: `VvlAccessPolicy` (visibility + owner + grants + share_ref + moderation, fail-closed), `VvlAccessGrant` (user/group subjects, version-scoped, expiring), a delegated-user capability API (`documents.list/resolve` implemented, `citations.resolve` contracted), control-lane events (`access_changed/unpublished/deleted`), and `VvlMetadataAssertion` provenance. Identity propagation to Spark exists (`x-spark-user` HMAC assertion → `principal.userId`).

**But the security boundary that matters most is absent:**

> **Spark retrieval is global and the ingestion pipeline has no visibility gate.** `vvl.chunks`/`vvl.index_versions` carry no owner/visibility columns; `mark_ready` announces every READY version regardless of `visibility`; the consumer indexes everything; `VvlDocumentRetriever` queries all `status='active'` indexes for every user. **All 3 live VVL documents — including private, ownerless, unreviewed ones — are globally retrievable today.** This is verified, not theoretical.

Secondary gaps: no VVL upload endpoint exists at all; no user-facing VVL file/download endpoint; `public` visibility does not require `moderation_state=approved`; control-lane events have no consumer; no Range/ETag on file serving.

---

## 2. Existing authorization architecture (WP-F2-A)

### Models (`pwaninet/vvl/models.py`)

| Model | Key fields | Notes |
|---|---|---|
| `VvlDocument` | `title`, `share_ref` UUID (unique, nullable), `owner` FK→AUTH_USER (nullable, PROTECT), `visibility` ∈ {public, unlisted, restricted, private}, `status` lifecycle, `moderation_state` ∈ {unreviewed, approved, quarantined, removed}, `current_version` FK | Stable identity across versions |
| `VvlDocumentVersion` | `document` FK, `version_number`, `source_files_hash`, `canonical_document_hash`, `status`, `spark_eligible` bool, `published_at` | Immutable snapshots; **no own visibility/owner — inherits document's** |
| `VvlAccessGrant` | `document` FK, `version` FK nullable (null=all versions), `subject_kind` ∈ {user, group, institution}, `subject_id`, `permission` ∈ {read, write, admin}, `granted_by`, `expires_at` | Exception grants; institution never matches (fail-closed) |
| `VvlOriginalFile` | `version` FK, `storage_key`, `checksum`, `mime_type`, `size_bytes` | Original binaries |
| `VvlDerivedArtifact` | `version` FK, `kind` (page_image/thumbnail/preview/extracted_text/canonical_json/…), `storage_key` | Currently only extracted_text+canonical_json produced |
| `VvlSparkIngestionState` | `version` FK, `index_version_id`, `ack_status` ∈ {announced, acked, failed, partial, gone}, hashes | VVL-side ingestion ledger |
| `VvlMetadataAssertion` | field/value/source/confidence/`verification_status` | Provenance for metadata |

### `VvlAccessPolicy.can_read(user, document, version, share_ref)` — `vvl/access.py:96`

Decision order (first match): deleted→deny · owner→allow · moderation removed/quarantined→deny · active grants→allow · `public`→allow (any user incl. anonymous) · `unlisted`→share_ref only · `restricted`→grants only · `private`→owner/grants only. Version deleted/revoked→deny. Grants honor `expires_at`, optional version pin, and subject resolution (user pk / real Group membership; institution fails closed).

**Verified enforcement points:** `vvl/api/artifacts.py:83` (canonical artifact GET — indexer mode `can_index` OR delegated user `can_read`, denials→404), `vvl/api/capabilities.py:_authorize` (all capabilities), `_cap_documents_list` filters per-user via `can_read`. **No bypass found** — every VVL API surface routes through the policy or `can_index`.

### Live DB evidence (`pwninet_db`)

```
doc 1  "VVL worker smoke test"   private  unreviewed  owner=NULL  ver1 ready spark_eligible=t
doc 2  "VVL Runtime Recovery"    private  unreviewed  owner=NULL  ver2 ready spark_eligible=t
doc 3  "The Unplugged Alpha"     private  unreviewed  owner=NULL  ver3 ready spark_eligible=t
vvl_vvlaccessgrant: 0 rows
```

All three are ownerless, private, unreviewed — and all three are **indexed and globally retrievable in Spark today** (active idxver `…2125cda79a3b` for docver:vvl.3).

### Answers to WP-F2-A questions

1. Ownership: `VvlDocument.owner` FK (nullable); versions inherit via document. 2. Visibility: 4-state field on document. 3. Version inheritance: yes (no per-version visibility). 4. Ownership change: FK mutable; no transfer workflow/audit. 5. Ownerless: `owner_id=NULL` valid — current state for all docs. 6. Grants: table exists, **0 rows live**. 7. Policy correctness: sound, fail-closed; tested (`test_access.py`, 11 tests). 8. Bypasses: none found in VVL API. 9. Public/private distinguishable: yes via `visibility`+`moderation_state`. 10. Cache invalidation: **none** — see §9.

---

## 3. Required product access model vs current schema (WP-F2-B)

| Requirement | Supported today? | Gap |
|---|---|---|
| Public: discoverable/readable/downloadable by all | Read: yes (`visibility=public`). Discover: `documents.list` returns public docs to any delegated user. Download: **no VVL download endpoint exists** | Download endpoint |
| Public: available to Spark retrieval for all | **No** — retrieval is global for *everything*, not selectively public | Ingestion visibility gate + retrieval allowlist |
| Private: owner-only default | `can_read` enforces — but nothing propagates it to Spark | Same as above |
| Private: shared via grants | `VvlAccessGrant` user/group + `expires_at` + version pin — **read permission only; no separate download permission** | `Permission` has read/write/admin — no `download` |
| Private: Spark retrieval only in authorized context | **No** — see §9 | Retrieval isolation |
| Private: never public via ingestion | **Violated by design today** — `mark_ready` announces all versions; `spark_eligible` is unrelated to visibility | Visibility-aware eligibility |
| Share ≠ ownership transfer | Holds — grants are exceptions, owner unchanged | — |

**Minimum schema/policy changes needed:** (a) propagate `visibility`/`owner`/`share_ref` (or an authz digest) into Spark-side storage or an allowlist contract; (b) decide `download` as distinct permission (recommend new grant permission or policy flag); (c) gate `mark_ready`/reconcile on an explicit `spark_indexable` predicate = `spark_eligible AND visibility-policy-allowed`; (d) require `moderation_state=approved` for public visibility to take effect.

---

## 4. Private book sharing (WP-F2-C)

### What exists

- **Direct grants:** `VvlAccessGrant` — named users (`subject_kind=user`, `subject_id=user.pk`), groups (real Django Group membership), version-scoped or all-versions, `expires_at` revocation-by-time, `granted_by` audit field. Permission ∈ {read, write, admin} — **no download/read-online split**.
- **Share links:** `VvlDocument.share_ref` UUID — but only meaningful for `visibility=unlisted` (read for anyone presenting it, anonymous included). For `private` docs share_ref does nothing. **No link objects, no per-link permissions, no link revocation, no link audit** — share_ref is a static document attribute, not a managed credential.
- **Revocation:** grant `expires_at` + row deletion; document `visibility`/`moderation_state` changes emit `access_changed` control events (unconsumed — §9). **No "revoke now" semantics test for in-flight citations** (resolve-time re-check handles it if implemented).
- **Audit:** `granted_by`/`created_at` on grants; `VvlDocumentVersion.created_by`; no access-log table for reads/downloads (legacy `DocumentDownload` exists for the other system only).
- **ID guessing:** mitigated by design — `share_ref` UUID "possession is the read credential"; `doc:vvl.N` pks are enumerable but every endpoint re-checks `can_read` and returns 404 (no oracle). `documents.resolve` by `document_id` still requires `can_read` post-resolution.

### Recommended model (for WP implementation, not now)

1. **Primary: direct grants** for private sharing — already implemented, auditable, expiring. Add `download` permission (or `Permission.DOWNLOAD`) if download gating is required.
2. **Secondary: managed share links** — new `VvlShareLink` table (token hash, document, optional version pin, permissions {read, download}, `expires_at`, `max_uses`, `revoked_at`, `created_by`) rather than overloading `share_ref`. Require authentication for private docs even via link (anonymous only for explicitly-public/unlisted docs). This preserves owner control and enables revocation/audit.
3. **Anonymous access:** keep restricted to `unlisted`+share_ref today; recommend authenticated-only for anything beyond public discovery.

---

## 5. Upload sources & private storage (WP-F2-D)

### Current state — **no VVL upload path exists**

- `vvl/api/urls.py` exposes only: `spark/capabilities/`, `spark/ingestion/ack/`, `spark/documents/<docver>/canonical/` — **all service/delegation-auth, none accept uploads**.
- `VvlDocument`/`Version`/`OriginalFile` are created only via `vvl/services.py:create_document/create_version` — called by tests and (for the 3 live docs) ad-hoc scripts. No view, form, or task invokes it in production paths.
- Legacy `documents` upload (`documents/views.py:620` `service.create_document_version`) feeds the **separate** legacy Document/chunk pipeline (`pwanimate`), not VVL.
- Spark chat attachments (`pwanimate` attachment pipeline) likewise never reach VVL.

### Storage

- `vvl/storage.py`: `VVL_STORAGE_BACKEND` = `local` (`LocalVvlStorage`) or `django` (`DjangoStorageVvlBackend` over `default_storage`). Keys namespaced `vvl/<doc_id>/<version_id>/{original,artifact}/…`. Checksum-verified (`sha256:`), size tracked. Originals buffered in memory in `create_version` (Phase-1 sizes; streaming is documented deferral).
- **No physical separation needed** — recommend logical separation: private docs keep `visibility=private`+owner; public-library docs get `visibility=public` only through the approval workflow (§8). Same storage backend is safe *if* every read path enforces `can_read` — which today only the API does; **no file-serving path exists yet, so the enforcement point is still open**.

### Ownership through the pipeline — where it survives / is lost

```
Upload → VvlDocument(owner, visibility=private) → VvlDocumentVersion
  → VvlOriginalFile(storage_key) → pipeline stages → VvlCanonicalDocument
  → outbox ready event → Spark consumer → vvl.chunks(document_id, docver)
```

- **Survives:** Django side end-to-end (FK chain + `created_by`).
- **Lost at the Spark boundary:** `vvl.index_versions`/`vvl.chunks` store only `document_id`/`document_version_id` strings — **no owner_id, visibility, share_ref, or authz digest**. The `ready` event payload carries hashes + `eligibility` but no authz fields. Once indexed, Spark cannot distinguish a private book from a public one.
- Also: `mark_ready` emits `document.version.ready` for **every** version — `spark_eligible` is advertised in payload but the consumer ignores it (`HANDLED_EVENT_TYPES` = ready only; payload fields other than `canonical_document_hash` unused). Eligibility is effectively unenforced at ingest.

---

## 6. Public library submission & approval (WP-F2-E)

Existing primitives:

- `visibility` (public/unlisted/restricted/private), `moderation_state` (unreviewed/approved/quarantined/removed), `status` lifecycle — all present.
- `vvl/admin.py` registers documents with `spark_eligible`/status filters — admin surface exists.
- `can_read` denies removed/quarantined for non-owners; **`public` does NOT require `approved`** — a doc flipped to `public` while `unreviewed` is immediately readable and (once the isolation gap is fixed) indexable. This is the moderation hole to close.
- Provenance: `source_files_hash`, checksums per file, `VvlMetadataAssertion` (unverified-by-default), `created_by` — enough to record submission source, but **no submission/review workflow tables** (no reviewer, decision, timestamp, reason).

**Recommended workflow (design only):** upload → `private`+`unreviewed` (ingestion may proceed for owner's own Spark use) → submit-for-review → moderator approves → `visibility=public`+`moderation_state=approved` → public discovery/indexing eligibility recomputed → emit `access_changed`. Reject/quarantine → `moderation_state=quarantined|removed` + control event → Spark must de-index (currently impossible — §9). Duplicate detection: `source_files_hash` exists per version; recommend a document-level hash index for "same book already in library" review hints — not implemented.

**Copyright/moderation:** product requirement only — the schema supports states; DMCA/takedown = `removed` + deletion pipeline (`emit_deleted` exists). Do not implement here.

---

## 7. Spark retrieval isolation (WP-F2-F) — the critical boundary

### Traced path

```
React → Django SparkEngineProxyView (session auth)
  → HMAC assertion headers: x-spark-app, x-spark-user=<user.pk>,
    x-spark-exp/nonce/meta/assertion (spark_engine.py:286)
  → spark-api :3100 → gateway :8790  → Principal{appId:'spark', userId}
  → UserSession (per-user, ownerFor) → runtime serve/createSession
  → ContextAssemblyProvider.documentFragments = vvlDocumentFragments()
      ↑ closure built per runtime; retriever = this.vvlRetriever (SHARED,
        cached across ALL users — runtime.ts:2852)
  → VvlDocumentRetriever.search() → pgvector over vvl.chunks
      WHERE index_version_id IN (active idxvers)  ← NO user/visibility filter
  → fragments → provider context → answer
```

### Findings

1. **User identity IS available** at gateway (`principal.userId`, verified HMAC, session-bound, revocable via `spark_delegation`) — but **does not reach retrieval**: `documentFragments` signature is `(query: string) => …`; the retriever is a process-wide singleton.
2. **Filtering cannot happen in Spark DB today** — chunks/index_versions have no authz columns. Spark cannot evaluate `can_read` (that policy lives in Django).
3. **Post-retrieval filtering is insufficient AND currently absent** — nothing filters at all.
4. **No caching of retrieval results** across users (each query re-embeds+searches) — no cross-user cache leak today; but any future fragment cache MUST key by (user, authz-set).
5. **Old/inactive indexes:** retrieval already restricts to `status='active'` per docver (verified WP-F5) — superseded indexes can't leak via search; **but deletion/revocation never deactivates anything** (see 8).
6. **Multi-doc queries:** unfiltered — every active index competes equally.
7. **Revocation/deletion:** `access_changed`/`unpublished`/`deleted`/`restored` events exist on `vvl:events:control` — **no consumer group exists for the control stream**; `HANDLED_EVENT_TYPES` = `{document.version.ready}` only. Deleted docs' chunks stay `active` and retrievable indefinitely. **Confirmed gap.**

### Recommended enforcement point (safest, minimum change)

**Pre-retrieval allowlist, computed in Django, enforced in Spark SQL.** Concretely:

- Django resolves the delegated user's readable `document_version_id` set (public+approved ∪ owner ∪ active grants — `can_read` already expresses this) and passes it to Spark per request (assertion metadata or a `documents.list`-style capability call — the endpoint exists).
- `VvlDocumentRetriever.search` gains a required `allowedDocvers` filter (`AND c.document_version_id = ANY($n)`) applied **in SQL before ranking** — unauthorized content never enters candidate pool, context, or model.
- Empty allowlist → return no fragments (fail closed).
- Alternative (heavier): replicate an authz table into Spark DB via control-lane consumer — better for scale, more moving parts. Recommend allowlist first; control-lane consumer is required anyway for deletion/revocation de-indexing.

The `documentFragments` hook signature must be extended to receive the run's user identity (plumb `profile.userId`/principal through `createSession`/`serve` — precedent exists: `memoryBinding`, `salsOwnerRefForSession` are already per-user closures).

---

## 8. Streaming & downloads (WP-F2-G)

### Findings (extends WP-F1-C)

- **No VVL file endpoint exists** — originals sit in `vvl/<doc>/<ver>/original/` storage keys; only canonical JSON is served (service token or delegated `can_read` via artifacts API).
- Legacy serving (`private_resource_asset`, `offline_document_file`): `FileResponse` whole-file stream, `inline`/`attachment`, `private, no-store`, **no Range, no ETag, no conditional requests, no signed URLs** (`vvl/storage.py` docstring mentions "signed-URL capable" for the django backend but nothing implements it).
- pdf.js issues Range requests; Django ignores them → progressive full download. Acceptable for 2 MB; poor for large books.
- `VvlDerivedArtifact.Kind` already reserves `PAGE_IMAGE`/`THUMBNAIL`/`PREVIEW` — the schema anticipates fast preview artifacts, none generated yet.
- Version integrity: `canonical_document_hash` + per-file `checksum` + immutable version rows give strong integrity primitives; citation pinning (`stale_version`) already contracted.

### Recommended delivery architecture (reuse, don't rebuild)

- **Online reading:** new authenticated VVL file endpoint mirroring `private_resource_asset` pattern — `can_read` as delegated user → `FileResponse` inline PDF with **Range support** (Django `FileResponse` doesn't do Range; add `django-range-response` or nginx `X-Accel-Redirect`/`auth_request` — decide at implementation), `ETag` from `checksum`, `Cache-Control: private, max-age=…` for authorized users (private docs: short/private; public docs: longer shared cache OK). Feed `DocumentViewer.fileUrl` directly — pdf.js handles the rest.
- **Explicit download:** same endpoint with `?download=1` or separate route → `attachment` disposition, gated by download permission (new grant permission or policy flag — §4).
- **Public docs:** may use longer cache/immutable versioned URLs (`docver` is immutable — safe cache key).
- **Private docs:** `private, no-store` or short max-age; never shared caches.

---

## 9. Citations & viewer authorization (WP-F2-H)

From WP-F1 audit + this audit:

- Citation resolve must re-check `can_read` **at resolve time and at file-fetch time** — a citation is a locator, never a credential. `citations.resolve` contract already returns `unavailable` for both missing and unauthorized (no oracle) and `stale_version` with pinned versions.
- Recommended behavior matrix:

| Event | Citation behavior |
|---|---|
| User loses access (grant revoked/expired, visibility→private) | resolve → `unavailable`; file endpoint → 404; in-flight viewer session re-validates per request (Range requests re-auth) |
| Document deleted | `deleted` control event → de-index + resolve → `unavailable`; file → 404 |
| New version published | citation pinned to `document_version_id`+`index_version_id` → `stale_version` with pinned info; viewer may offer "open latest" only if `can_read` current version |
| Share link expires/revoked | link-gated resolve → `unavailable` |
| Document still public | resolve normally; file endpoint public-readable |

- The missing piece is enforcement: today nothing de-indexes on control events and nothing re-checks authz at file-fetch (no file endpoint exists). Both land in the WP-F1.3/WP-F2 implementation scope.

---

## 10. Database & migration implications (WP-F2-I)

Existing: `vvl_vvldocument` (visibility/owner/share_ref/status/moderation), `vvl_vvldocumentversion`, `vvl_vvlaccessgrant`, `vvl_vvloriginalfile`, `vvl_vvlderivedartifact`, `vvl_vvlcanonicaldocument`, `vvl_vvlspark ingestionstate`, `vvl_vvloutboxevent`, `vvl_vvlmetadataassertion`. Migrations: `0001_initial`, `0002_share_ref`, `0003_metadataassertion` — clean, additive history.

Spark side: `vvl.index_versions`/`vvl.chunks` lack authz columns — either (a) add `visibility`/`owner_ref`/`share_ref` columns replicated via control events (requires consumer), or (b) keep authz exclusively in Django and pass per-request allowlists (recommended first step — **no Spark migration needed for the allowlist approach**).

**Ownerless documents:** all 3 live docs have `owner_id=NULL`. Do NOT auto-classify: they are currently `private`+`unreviewed` → under `can_read` they are readable by **no one** (owner check requires non-null owner). Recommended reconciliation: explicit admin decision per doc — assign owner (the uploading user), mark `public`+`approved` if intended for the library, or leave private+ownerless (readable by nobody, still indexed until isolation ships). The Unplugged Alpha is presumably intended public-library content → candidate for `public`+`approved`+moderation review, which also fixes its citation-click path legitimately.

Backward compatibility: all changes additive; `visibility`/`moderation_state` already have safe defaults (private/unreviewed = most restrictive). No destructive migration needed.

---

## 11. Security test matrix (WP-F2-J) — design + existing coverage

| # | Test | Existing coverage | Gap |
|---|---|---|---|
| 1 | A↛B private doc | `test_access.py` (policy unit) | Endpoint-level test exists in `test_api_contract.py` (34 tests) — verify coverage of cross-user 404 |
| 2 | A↛B private chunks via Spark | **none** | New — retrieval allowlist test |
| 3 | Guessed file URL | partial (404-no-oracle pattern in artifacts) | New — file endpoint test |
| 4 | Citation bypass | contract tests for `citations.resolve` (SARA path) | New — VVL citation resolve test |
| 5 | Shared user reads when granted | `test_access.py` grant cases | Extend to endpoint |
| 6 | Shared user denied download w/o permission | n/a — no download permission yet | New — requires schema decision |
| 7 | Revocation immediate | grant expiry tested at policy level | New — end-to-end (grant delete → next request 404) |
| 8 | Expired share links | share_ref has no expiry today | New — requires link table |
| 9-10 | Public discoverable/readable/downloadable | `documents.list` public path tested? verify | Download endpoint missing |
| 11 | Private never in public discovery | `documents.list` filters via `can_read` — tested implicitly | Explicit test |
| 12 | Private stays private through ingestion/indexing | **none — currently FALSE** | New — visibility gate test (will fail until fixed) |
| 13 | Authz on all versions | version pin + `can_read(version)` tested | Extend |
| 14 | No cross-user cache | no fragment cache exists | Regression guard for future cache |
| 15 | Ownerless denied until resolved | implicitly true (owner NULL → private deny) | Explicit test + reconciliation runbook |

Existing suites: `vvl/tests/` 2136 LOC across 12 files (access 11, api_contract 34 tests); Spark `vvl-ingest` tests cover consumer/pipeline/retrieval (no authz); React has no authz-viewer tests.

---

## 12. Missing capabilities ranked by severity

| Sev | Gap |
|---|---|
| **Critical** | Spark retrieval has no per-user authorization — private content globally retrievable (§7) |
| **Critical** | Control-lane events unconsumed — deletion/revocation never de-indexes |
| **Critical** | Ingestion ignores visibility — `mark_ready` announces all versions; `spark_eligible`≠visibility |
| High | No VVL upload endpoint (library UI or Spark chat) — private upload entry points don't exist |
| High | No VVL file/download endpoint — citations can't open originals; no Range/ETag |
| High | `public` doesn't require `moderation_state=approved` |
| Medium | No download-vs-read permission split in grants |
| Medium | No managed share links (share_ref is static, unrevocable, no per-link perms) |
| Medium | `documentFragments` hook lacks user identity; retriever is process-global |
| Medium | No authz metadata in Spark chunk/index store (needed for SQL-level filtering at scale) |
| Low | No submission/review workflow tables; no duplicate detection; no access audit log |
| Low | Ownerless-document reconciliation runbook |

---

## 13. Proposed implementation work packages (dependency order)

1. **WP-F2.1 — Retrieval isolation (Spark+Django).** Plumb user identity into `documentFragments`; Django computes readable-docver allowlist (via existing `can_read`/`documents.list` semantics); `VvlDocumentRetriever.search` requires `allowedDocvers` SQL filter; fail closed on empty. *Unblocks everything; highest severity.*
2. **WP-F2.2 — Control-lane consumer (Spark).** Consume `vvl:events:control`: `deleted`/`unpublished`→deactivate index versions; `access_changed`→invalidate/flag; `restored`→re-announce. Makes revocation real.
3. **WP-F2.3 — Ingestion visibility gate (pwaninet).** `mark_ready`/reconcile emit ready only when `spark_eligible AND visibility-policy permits indexing` (decide: index private docs for owner-only retrieval vs index only public — recommend indexing all eligible but carrying authz metadata, since allowlist filtering makes private-indexing safe *if* WP-F2.1 lands first; otherwise gate to public+approved only until then).
4. **WP-F2.4 — VVL file delivery (pwaninet).** Authenticated original-file endpoint (`can_read` delegated user), Range support, ETag/checksum, inline+download modes, download-permission check.
5. **WP-F2.5 — Upload paths (pwaninet).** VVL library upload view + Spark-chat upload bridge → `services.create_document(owner=request.user, visibility=private)` → existing pipeline. Ownership preserved end-to-end.
6. **WP-F2.6 — Sharing UX (pwaninet).** Grant management UI/API (user/group, expiry, read/download perms); optional `VvlShareLink` table if link-sharing is wanted.
7. **WP-F2.7 — Public submission workflow (pwaninet).** Review queue, approve→public+approved, quarantine/remove→control events; moderation_state=approved prerequisite for public readability.
8. **WP-F2.8 — Ownerless reconciliation + test matrix execution.**

**Product-owner decisions required:** (a) should private docs be indexed at all (owner-scoped retrieval) or only public+shared-explicit? (b) download as separate permission? (c) anonymous share links allowed? (d) who owns the 3 ownerless docs / is Alpha public-library content? (e) acceptable staleness window for revocation (control-lane consumer latency).

---

## 14. File/function references & commands used

- `pwaninet/vvl/{models,access,services,events,tasks,reconcile,storage,ids,aliases,observability}.py`, `vvl/api/{urls,artifacts,capabilities,permissions}.py`, `vvl/pipeline/{runner,stages}.py`, `vvl/admin.py`, `vvl/migrations/0001-0003`
- `pwaninet/pwanimate/api/{spark_engine.py,views.py,urls.py}`, `pwanimate/services/spark_delegation.py`
- `pwaninet/documents/{views.py,serializers.py,urls.py,private_storage.py}` (legacy comparison)
- `Spark-main/packages/vvl-ingest/src/{retrieval,consumer,ingest,envelope,run,index-store,pipeline}.ts`, `infra/migrations/0005-0006`, `packages/runtime/src/runtime.ts` (`vvlDocumentFragments` ~L2846-2944, serve path ~L3404-3480), `packages/providers/src/conversations.ts`
- DB: `psql pwninet_db` (vvl_* tables), `psql spark` (`vvl.index_versions`, `vvl.chunks`)
- Tests: `vvl/tests/test_{access,api_contract,api,artifacts,reconcile,services,storage,pipeline,canonical,outbox,hashing}.py`

**No modifications were made. Awaiting authorization.**
