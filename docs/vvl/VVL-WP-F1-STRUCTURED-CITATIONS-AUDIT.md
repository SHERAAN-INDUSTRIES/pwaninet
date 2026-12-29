# VVL — WP-F1: Structured Citations & Document Viewer Integration — READ-ONLY AUDIT

**Date:** 2026-12-29
**Scope:** Spark citation pipeline → engine response → React chat → side-panel viewer → document delivery.
**Repos audited:** `Spark-main` (engine), `vasto-frontend` (React, `six-03-frontend` worktree = live), `pwaninet` (VVL backend).
**Method:** source inspection + live DB queries + prior WP-E/F0/F5 live evidence. No code, config, or data was modified; no services restarted.

---

## 1. Executive verdict

# **PARTIALLY READY**

The two hardest pieces already exist and are reusable without redesign:

1. A **full-featured `DocumentViewer`** (pdf.js/mammoth/marked, page navigation, imperative `goToPage`, `initialPage`, `onPageChange`) — currently mounted only on the document *detail route*, not in the chat side panel.
2. A **citation-ready UI + data contract**: clickable citation badges already call `openPreview()` with `page`, `documentShareId`, `documentId`, `fileType`; `SparkSource`/`SparkChatResponse` already carry `sources`/`citations`; `@spark/contracts` already defines `CitationReference` + a `citations.resolve` capability with `resolved|unavailable|stale_version` semantics.

What is missing is the **middle**: nothing today mints, persists, or emits citation records for VVL retrieval, the Spark preview panel renders documents in a bare `<iframe>` (no page targeting), and **no user-facing endpoint serves VVL original files at all** — plus the target document is `private` with no owner and zero grants, so authorization semantics must be decided (WP-F2) before any viewer can open it.

---

## 2. Existing capabilities that can be reused (do NOT rebuild)

| Capability | Location | Reusable for |
|---|---|---|
| `DocumentViewer` React component (1707 LOC) | `vasto-frontend/src/features/documents/viewer/DocumentViewer.tsx` | Side-panel document rendering incl. `initialPage`, `goToPage()`, `onPageChange` |
| Vendored renderer libs (pdf.js 3.11.174 + worker, mammoth, marked) | `pwaninet/documents/static/vendor/{pdfjs,mammoth,marked}/`, lazy loaders `viewer/scripts.ts` | Same libraries, already cached per session |
| Spark right context rail + preview tab | `spark-page.tsx` `openPreview()` (~L3268), `contextRail` (~L5050), tabs `preview/context/offline` | Citation click → panel open, resizable, mobile sheet fallback already handled |
| `PreviewResource` shape | `spark-page.tsx:188` — already has `kind,title,subtitle,url,mediaUrl,page,documentShareId,documentId,fileType,source` | Citation payload target — needs only population |
| Citation badge renderer | `spark-page.tsx:3719-3785` `renderCitations()` — badge → `openPreview({kind:'document', page, documentShareId, ...})` | Already wired; dead today only because `sources` is always `[]` |
| `SparkSource` / `SparkChatResponse` contracts | `src/features/spark/api.ts:17-35, 274-280` | Frontend already parses `sources[]` with `page_number`, `document_share_id`, `document_id`, `file_type`, `snippet` |
| `@spark/contracts` citation schema | `packages/contracts/src/evidence.ts:435-470` — `CitationReference`, `CitationResolveRequest/Response` (`resolved/unavailable/stale_version`, pinned `document_version_id`+`index_version_id`) | Authoritative citation contract — reuse, don't invent |
| `SessionEvidenceLedger` | `packages/retrieval/src/evidence-ledger.ts` | Evidence→citation_id minting, dedup, stale revocation (SARA path today) |
| VVL retrieval hit metadata | `packages/vvl-ingest/src/retrieval.ts` + migration `0006` | Every field a citation needs is already produced |
| VVL access policy | `pwaninet/vvl/access.py` `VvlAccessPolicy.can_read` | Correct authorization primitive for a future file endpoint |
| Legacy inline file serving pattern | `pwaninet/documents/views.py:363` `private_resource_asset` | Proven authz+inline+nosniff pattern to mirror for VVL |

---

## 3. Current citation data flow (with discard points)

```
VVL pgvector search (retrieval.ts)
  hit: document_id="doc:vvl.3", document_version_id="docver:vvl.3",
       chunk_id, index_version_id, page_numbers[], section_path,
       region_key/kind, chapter_number/label, min_extraction_quality,
       text_suspect, score, document_title, edition
        │
        ▼
runtime.ts vvlDocumentFragments()  (~L2871-2944)
  → ContextFragment kind="retrieved_evidence", trust="untrusted_retrieved"
  → provenance{origin:"vvl-index", source_ref:docver, content_hash}
  → metadata{ document_id, document_version_id, chunk_id, index_version_id,
              page_numbers, section_path, region_*, chapter_*, quality, score }
  → content header "[VVL document The Unplugged Alpha (docver:vvl.3,
     Bookey book-summary edition), pages 55-57 — Chapter 13 Summary…]"
        │
        ▼  ⚠ DISCARD POINT 1 — fragments are transient provider context only;
        │     nothing persists them against the run/message.
        ▼
A06 context assembly → provider prompt (system instruction forbids the model
  from emitting internal IDs — runtime.ts:226)
        │
        ▼  ⚠ DISCARD POINT 2 — model answer is plain text; page numbers in
        │     prose are model-generated, not authoritative.
        ▼
Gateway run.completed / conversation message
  ConversationMessage{id,role,text,createdAt,completed,runId,blocks?}
  — NO citations/sources/evidence field (providers/src/conversations.ts:20-30)
        │
        ▼  ⚠ DISCARD POINT 3 — engine-bridge.ts buildFinalResponse()
        │     hardcodes citations: [], sources: []  (L1202-1203)
        ▼
React: SparkChatResponse{answer,citations?:string[],sources?:SparkSource[]}
  → spark-page.tsx:2523 maps data.citations/data.sources (always empty today)
  → msg.sources → renderCitations() → openPreview() → PreviewBody iframe
```

**Answers to WP-F1-A questions:**

1. **Metadata available per stage:** retrieval hit (full, above) → fragment (full, above) → provider prompt (prose header only) → run/message (**none**) → engine response (**none — hardcoded empty**) → React (**contract ready, always empty**).
2. **Preserved IDs:** `document_id`, `document_version_id`, `chunk_id`, `index_version_id`, `page_numbers`, `section_path`, region/chapter fields survive through fragment metadata; **all are dropped** at run persistence and response serialization.
3. **Where discarded:** fragment→run persistence (never stored); `buildFinalResponse` hardcoded `[]`.
4. **Runtime paths:** both provider paths (`createSession` ~L2000 and `serve` ~L3421) wire `documentFragments`; neither emits sources.
5. **Deterministic citations: YES.** Every needed field exists at fragment-creation time inside `vvlDocumentFragments()` — citations can be minted there (or from `VvlSearchHit` directly) without trusting model output.
6. **Reusable contracts:** `CitationReference`/`citations.resolve` (`@spark/contracts`), `SessionEvidenceLedger`, `SparkSource`.

---

## 4. Document viewer audit (WP-F1-B)

### 4a. `DocumentViewer` — the real viewer

`src/features/documents/viewer/DocumentViewer.tsx`:

- **Formats:** PDF (pdf.js 3.11.174, vendored `/static/vendor/pdfjs/pdf.min.js` + worker, lazy `ensurePdfJs()`), DOCX/DOC (mammoth→HTML), TXT/MD (marked), PNG/JPG/GIF/WebP, PPTX declared but `kindFor` maps pptx→'pptx' which has **no render branch** (falls to unsupported path — verify before claiming pptx support).
- **Options:** `fileUrl`, `fileType`, `fileName`, `documentId`, `documentVersionId`, `fileId`, `thumbnail`, **`initialPage`**, `fitContainer`, `fetchBlob` transport, `recordDownload`, callbacks `onPageChange/onLoad/onError/onStateChange`.
- **Imperative handle:** `goToPage(page)`, `nextPage()`, `previousPage()`, `getCurrentPage()`, `getTotalPages()`, `getState()`, `reload()`.
- **PDF loading:** `pdfjs.getDocument(source)` — when `fileUrl` is an http(s) URL, pdf.js itself issues **Range requests**; renders one page at a time to canvas with render-task cancellation, devicePixelRatio scaling, ResizeObserver re-render, fullscreen.
- **Only mount point today:** `documents/detail.tsx:1124` on the document detail route, `initialPage={1}` hardcoded; `onPageChange` feeds `sparkPage` state → `sparkHref()` (`/pwanimate/?context_document=<shareId>&page=N`).

### 4b. Spark side panel (the target host)

`spark-page.tsx`:

- Right **context rail** (`railOpen`, resizable `railWidth`, tabs `preview|context|offline`) + mobile bottom sheet fallback — `openPreview()` (~L3268) already opens it for any `PreviewResource`.
- `PreviewBody` (~L5753) renders `kind==='document'` as **`<iframe src={fileUrl}>`** — browser-native viewer, **no page navigation, no highlight, `page` shown only as a "p. N" badge**. Non-PDF docs also iframe. `doc?.chunks` (first 5 extracted chunks) shown as fallback text when no file URL.
- Data source for preview docs: `api.offlineDocument(documentShareId)` → `GET /api/pwanimate/offline/documents/<share_id>/` → `{file:{url: /offline/documents/<share_id>/file/}, chunks[]}`.
- Citation badges already exist and already attempt `openPreview` with page/shareId — they are inert only because `sources` is always empty.

### 4c. Can citation clicks reuse the viewer?

**Yes, structurally** — `openPreview` + `PreviewResource` + badge UI need no changes. Two gaps:

1. `PreviewBody` uses iframe, not `DocumentViewer` → to get cited-page navigation/highlight, mount `DocumentViewer` inside `PreviewBody` (or a document-kind branch) with `initialPage={preview.page}` and `viewerRef.goToPage()`. `DocumentViewer` is a plain component — importable into spark feature (check ESLint engine/network boundaries; it takes an injected `fetchBlob`, compatible).
2. `PreviewResource`/`SparkSource` carry **legacy `document_share_id`** (UUID of `documents.Document`), while VVL citations carry **`doc:vvl.N` / `docver:vvl.N` / `share_ref` UUID** — a mapping/resolution step is required (§6, §8).

### 4d. Other entry points

- Library cards / search results / offline library all call the same `openPreview` (`OfflineLibrary onOpen`, spark-page.tsx:4865) — citation clicks slot into the identical path.
- Document detail page already deep-links into Spark with page context — **but only for the legacy Django-rendered pwanimate page**: `initial_context_resources` is emitted via `json_script` into `pwanimate/templates/pwanimate/partials/chat_content.html` (pwaninet `pwanimate/views.py:225-374`). **The React Spark page reads only `study`/`resume` search params (spark-page.tsx:1755-1756) — `?context_document=` & `page=` are ignored on the hosted React app today.** Finding: the "Ask Spark about this document" link currently loses its document context on React.

---

## 5. Document delivery & loading performance (WP-F1-C)

### 5a. Where bytes live

| Store | Content | Evidence |
|---|---|---|
| Legacy `documents` app | `DocumentFile.file` (Django storage), generated `preview_path`/`thumbnail_path` JPEGs | `documents/views.py:387-396`, serializers |
| VVL storage | `VvlOriginalFile.storage_key` e.g. `vvl/3/3/original/0-the-unplugged-alpha.pdf` (2,114,537 bytes, `application/pdf`); `VvlDerivedArtifact` rows = **extracted_text/canonical_json only — no page images, thumbnails or previews generated** | live DB query (pwaninet_db) |

### 5b. Serving endpoints

- `documents:private_resource_asset` (`documents/views.py:363`) — `private-resource-files/<file_id>/<asset>/`, assets `original|preview|thumbnail`; auth = `DocumentAccessPolicy.can_read` + `uploaded_by == request.user`; `FileResponse` inline, `Cache-Control: private, no-store, max-age=0`, `nosniff`. **Owner-only** — shared documents can't be previewed through this path.
- `pwanimate_api:offline_document_file` (`pwanimate/api/views.py:1644`) — `offline/documents/<share_id>/file/`; `IsAuthenticated` + `is_user_authorized_for_document`; `FileResponse` **`Content-Disposition: attachment`** (download, not inline — iframe preview of this URL will trigger download in some browsers; `PreviewBody` iframes `doc.file.url` which IS this endpoint — worth verifying actual browser behavior), `private, no-store`.
- VVL: **no user-facing file endpoint exists.** Only `vvl/api/artifacts.py` canonical JSON via service token (`spark/documents/<docver>/canonical/`).

### 5c. Range / caching / streaming

- **No HTTP Range support anywhere** — `FileResponse` streams 200 whole-file; pdf.js range requests get ignored (it falls back to progressive full download).
- **No ETag, no immutable/versioned URLs, no conditional requests.** `no-store` on every file response → zero browser-cache reuse across citation clicks.
- pdf.js does render progressively, so first page appears once enough bytes arrive; on localhost/2 MB this is fast, on slow networks a large PDF delays first paint. **No measurements exist — none were taken; treat all timing as unverified.**
- Authorization checks are per-request DB hits (`can_read`, `is_user_authorized_for_document`) — cheap, but every range/page fetch re-checks.

### 5d. Proposed measurable targets (to verify, not claimed)

| Metric | Proposed target |
|---|---|
| Citation click → panel visible | < 300 ms (panel is local state) |
| Panel visible → viewer chrome + first page | < 1.5 s on localhost for ≤5 MB PDF |
| Navigate to cited page (already-open doc) | < 400 ms (pdf.js page cache) |
| Repeat open of same document | < 800 ms via `DocumentViewer` remount + browser/pdf.js cache |
| Large doc (≥50 MB) first page | define after measurement; candidate fix = Range support or VVL page-image artifacts |

---

## 6. Citation data contract (WP-F1-D)

### Fields — existing vs missing

| Field | Status | Source today |
|---|---|---|
| `document_id` (`doc:vvl.N`) | ✅ produced | chunk row / hit |
| `document_version_id` (`docver:vvl.N`) | ✅ produced | chunk row / hit |
| `document_title` | ✅ produced | `provenance->>'document_title'` (migration 0006) |
| `edition` (`bookey_summary_edition`) | ✅ produced | hit/chunk provenance |
| `section_path` / `section_path_wire` | ✅ produced | chunk |
| `chapter_number`, `chapter_label`, `region_kind`, `region_key` | ✅ produced | migration 0006 columns |
| `page_start`/`page_end` | ✅ produced as `page_numbers[]` | chunk pages |
| `chunk_id` | ✅ produced | `chk:vvl.N.M` |
| `index_version_id` | ✅ produced | active index row |
| `content_hash`, `score`, `raw_score`, `min_extraction_quality`, `text_suspect` | ✅ produced | hit metadata |
| `exemplar`/`excerpt` | ✅ available (`hit.text`, bounded) | chunk text |
| **`citation_id` (`cit:*`)** | ❌ missing for VVL path | exists in `@spark/contracts` + `SessionEvidenceLedger` |
| **Persistence on message/run** | ❌ missing | `ConversationMessage` has no field |
| **Response emission (`sources[]`)** | ❌ hardcoded `[]` | `engine-bridge.ts:1202` |
| **Viewer-resolvable locator** | ❌ missing | need `share_ref` or file endpoint URL |
| **Authorization decision at resolve time** | ❌ missing | `VvlAccessPolicy.can_read` exists but doc is unreadable today |

### Must NEVER be model-generated

`document_id`, `document_version_id`, `chunk_id`, `index_version_id`, `page_*`, `citation_id` — all minted server-side at retrieval. The model may only supply free-text labels/quotes.

### Edge cases

- **Superseded version:** `citations.resolve` contract already defines `stale_version` + `pinned{document_version_id,index_version_id}` — resolve against pinned version, never silently re-point.
- **Deleted/unavailable:** contract maps both "no such citation" and "not authorized" → `unavailable` (no existence leak).
- **Multi-page:** `page_numbers[]` already a list; citation carries `page_start/page_end`.
- **No reliable page:** page_numbers may be empty → citation resolves to section/chunk excerpt, viewer opens doc without `initialPage` (contract already allows optional page).

---

## 7. Security findings (WP-F1-E) — report to WP-F2

1. **VVL retrieval is global.** `VvlDocumentRetriever.search` queries all `status='active'` index versions with no per-user ACL (documented since WP-E). Any authenticated Spark user can already receive VVL passage *content* in answers. Citations would additionally expose document titles/metadata — same exposure class, but must be acknowledged.
2. **The Unplugged Alpha is unreadable by anyone.** Live DB: `visibility='private'`, `owner_id=NULL`, `VvlAccessGrant` count = **0**. `VvlAccessPolicy.can_read` denies all non-owner/non-grantee users → a citation click cannot open the file until WP-F2 defines the access rule (grant, visibility change, or a "Spark-indexed ⇒ delegating user may read" policy decision).
3. **No VVL file endpoint exists** — nothing to bypass *yet*, but any new endpoint must run `can_read` as the delegated user and must not reuse the service-token canonical API (which returns canonical JSON, not the original PDF, and is not user-scoped).
4. **Legacy endpoints are correctly authorized** (`DocumentAccessPolicy`, owner checks, 404-not-403) — mirror that pattern; `private_resource_asset` is owner-only which may be too strict for shared docs (verify against `DocumentAccessPolicy.can_read` semantics before copying).
5. **IDs are enumerable** (`doc:vvl.3`, sequential pks; `share_ref` UUID exists precisely because "document IDs are sequential and enumerable" — access.py docstring). Citations must carry `share_ref` or an opaque citation_id, never raw pks as credentials.
6. `share_ref=0bace762-991c-4c29-be4f-1a11c966337e` for doc 3 — possession = unlisted read credential; for `private` docs it does nothing.

---

## 8. Missing capabilities & severity

| # | Gap | Severity | Layer |
|---|---|---|---|
| G1 | No citation minting/persistence: fragments' metadata never reaches the run/message | **Blocker** | Spark runtime |
| G2 | `buildFinalResponse` hardcodes `citations:[], sources:[]`; `ConversationMessage` lacks a sources field | **Blocker** | engine-bridge + conversation store |
| G3 | No user-facing VVL original-file endpoint; no authz decision for private+unowned doc | **Blocker** | pwaninet (WP-F2 dependency) |
| G4 | `PreviewBody` renders iframe, not `DocumentViewer` → no cited-page nav/highlight | High | React |
| G5 | ID-space mismatch: VVL `doc:vvl.N`/`share_ref` vs legacy `document_share_id` used by preview/offline APIs | High | contract/resolution |
| G6 | No Range requests / ETag / immutable URLs on file endpoints | Medium (perf) | Django serving |
| G7 | `?context_document=` param ignored by React Spark page (legacy Django-only) | Medium | React |
| G8 | No VVL page images/thumbnails generated (optional fast-path) | Low | VVL pipeline |
| G9 | Model instructed not to emit IDs — answer text has no machine-readable citation anchors | Medium | runtime prompt/contract |

---

## 9. Proposed implementation work packages (dependency order)

- **WP-F1.1 — Citation minting & persistence (Spark).** Capture `VvlSearchHit`s inside `vvlDocumentFragments()`; mint `cit:*` ids (reuse `SessionEvidenceLedger` semantics); persist `sources[]` on the assistant `ConversationMessage` (optional backward-compatible field); emit `sources` in run/conversation responses; populate `buildFinalResponse`. *No model trust — deterministic from hits.*
- **WP-F1.2 — Citation contract mapping (Spark↔Vasto).** Define the `SparkSource` fields for VVL docs (`document_id`, `document_version_id`, `share_ref`/opaque locator, `page_start/end`, `chunk_id`, `section_path`, `chapter_label`, `title`, `edition`, `excerpt`). Decide whether resolve happens engine-side (`citations.resolve` capability already contracted) or Django-side.
- **WP-F1.3 — VVL file delivery + authorization (pwaninet, needs WP-F2 decision).** User-facing endpoint serving `VvlOriginalFile` inline (Range support, ETag/`private` cache, nosniff) gated by `VvlAccessPolicy.can_read` as the delegated user; resolve `docver:vvl.N`→version→file. Include stale/deleted/unavailable semantics per `citations.resolve`.
- **WP-F1.4 — Viewer integration (React).** Mount `DocumentViewer` in `PreviewBody` document branch with `initialPage`/`goToPage`; wire citation badge → `openPreview` with resolved file URL; optional text-fragment highlight via excerpt match; keep iframe fallback for non-PDF/unsupported.
- **WP-F1.5 — Performance pass.** Range support or VVL page-image artifacts for large docs; cache headers; prefetch on hover; measure against §5d targets.
- **WP-F1.6 — Context-param fix (optional).** Teach React Spark page to consume `context_document`/`page` (or replace with citation deep-link) so document→Spark context survives on React.

---

## 10. Acceptance criteria (WP-F1-F design)

Using the already-indexed *Unplugged Alpha* (`docver:vvl.3`, active idxver `…2125cda79a3b`):

1. Ask "What does Chapter 13 discuss? Cite the chapter and page." → response `sources[]` contains a record whose `chunk_id`/`page_numbers` match the actual retrieved chunk (verifiable in `vvl.chunks`).
2. Click the citation badge in the React chat → right rail opens on `preview` tab without navigation.
3. Viewer loads the correct document+version (VVL original PDF, `the-unplugged-alpha.pdf`) — not a different doc/version.
4. Viewer lands on the cited page (55–57 range → page 55 or per `page_start`).
5. If excerpt supplied, cited passage is locatable/highlighted (or document explicitly shows page-level positioning as the supported granularity).
6. Close preview → conversation state intact; send follow-up → works.
7. Reload conversation → citations persist on the assistant message (requires G2 persistence).
8. Supersede/revoke test: pin citation to old `index_version_id`; after re-index, resolve returns `stale_version` with pinned versions, not silently wrong content.
9. Unauthorized user clicks same citation → viewer endpoint denies (404), no metadata leak.
10. Perf: measure click→first-page on the 2.1 MB book and one large document; record numbers (no invented benchmarks).

Existing test coverage: `vvl/tests/test_access.py` (policy), Spark contract tests for `citations.resolve` in the SARA path, React has **no** citation/preview/viewer-nav tests today — WP-F1.4/1.5 must add them.

---

## 11. Commands & evidence used

- `grep`/`read` over `Spark-main/packages/{vvl-ingest,runtime,contracts,retrieval,providers}/src`, `apps/api/src`.
- `grep`/`read` over `vasto-frontend/src/features/{documents, spark}/`.
- `grep`/`read` over `pwaninet/{vvl,documents,pwanimate}/`.
- Live DB (read-only): `psql pwaninet_db` — `vvl_vvldocument` (pk3: private, owner NULL, share_ref `0bace762-…`), `vvl_vvldocumentversion`, `vvl_vvloriginalfile` (`vvl/3/3/original/0-the-unplugged-alpha.pdf`, 2,114,537 B), `vvl_vvlderivedartifact` (no page images), `vvl_vvlaccessgrant` count=0; `spark` DB `vvl.index_versions`/`vvl.chunks` (active `…2125cda79a3b`).
- Canonical artifact `/tmp/wpf5-canonical.json` (`document_id=doc:vvl.3`, `document_version_id=docver:vvl.3`, 188 pages).
- Prior live evidence: WP-E/WP-F0/WP-F5 conversation runs (chapter-13 answer with page citations 55–57).

**Blockers before implementation:** (a) WP-F2 authorization decision for VVL documents; (b) decision on citation_id minting location (runtime vs retrieval ledger); (c) whether `PreviewBody` adopts `DocumentViewer` or a lighter page-targeted iframe+pdf.js path.
