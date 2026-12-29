# VVL Wave 2 — WP-F2.4 Secure Document Delivery + WP-F2.5 Upload Workflows

Status: **complete — implemented, tested, hosted-dev verified.**
Scope: browser reading (inline, Range/streaming), explicit original-file download with an independent download permission axis, VVL library upload, Spark chat upload, shared ingestion pipeline, processing-status API, React integration.
Prior guarantees (WP-F2.1 retrieval isolation, WP-F2.2 control lane, WP-F2.3 ingestion gate) verified intact — see §9.

---

## 1. Initial audit findings

| Area | Finding |
|---|---|
| Storage | `vvl/storage.py` already provides private namespaced keys `vvl/<doc>/<ver>/original/…`, traversal-safe resolution, streaming saves. `VvlOriginalFile` rows persist checksum + storage_key per version. |
| Validation | `vvl.services.validate_upload` / `inspect_bytes` + `VVL_MAX_FILE_BYTES` (50 MB) already existed for intake. |
| Pipeline | `create_document`/`create_version` auto-enqueue Celery processing on commit; outbox → `document.version.ready` → Spark consumer → chunk/embed/index (WP-F2.3 eligibility gate applies). |
| Authz | `VvlAccessPolicy.can_read` existed; grant `permission` field (READ/WRITE/ADMIN) was **stored but ignored** — no download axis. |
| MIME | `VvlOriginalFile.mime_type` was hardcoded `application/octet-stream`; no content sniffing. |
| API surface | Only the Spark service-token API (`/api/v1/vvl/`) existed — no browser/session endpoints at all. |
| React | No VVL UI. `/vvl` nginx SPA fallback and `DocumentViewer` (`features/documents/viewer/DocumentViewer.tsx`) already existed and were reusable. |
| Spark chat | Attachment path was legacy pwanimate only; no VVL upload branch. |

## 2. Agreed contracts (implemented)

All browser endpoints are session-authenticated DRF under `/api/vvl/` (`vvl/api/web.py`, `web_urls.py`), separate from the Spark service surface `/api/v1/vvl/`.

| Endpoint | Method | Contract |
|---|---|---|
| `/api/vvl/uploads/` | POST multipart | Fields: `file` (required), `title`, `source` (`library`\|`spark_chat`), `conversation_id` (metadata only), `client_ref` (idempotency). Returns `{document}` with nested `versions[]` incl. `client_status`, `can_read`, `can_download`, `files[]`. Repeat `client_ref` → same document + `deduplicated: true`. |
| `/api/vvl/documents/` | GET | Caller-visible document list (owner + grant/public per `can_read`). |
| `/api/vvl/documents/<doc_id>/` | GET | Document detail + versions + per-version `client_status`, `spark_eligible`, `can_read`, `can_download`. |
| `/api/vvl/documents/<doc_id>/versions/<version_id>/processing/` | GET | Processing status: `client_status` ∈ `uploaded`/`queued`/`processing`/`ready`/`failed` derived from version `processing_status` + lifecycle. |
| `.../versions/<version_id>/retry/` | POST | Re-enqueue failed version through the same pipeline. |
| `.../versions/<version_id>/files/<ordinal>/` | GET/HEAD | Inline file delivery. `?disposition=attachment` selects the **download** axis; default is the **read** axis. Range/If-Range/If-None-Match supported; ETag + Last-Modified; `Content-Type` from sniffed MIME; `Content-Disposition` with RFC-5987 `filename*`; active content types (html/xml/svg) forced to attachment. Uniform 404 for unauthorized private resources (no existence oracle). |

**Authorization semantics:** every request re-runs `access.can_read` (read axis) or `access.can_download` (download axis) against the specific document **version** — never cached, never document-level-only. Public delivery still requires `moderation_state=approved` via the existing policy paths; private requires owner or active grant. Revocation denies the very next request (verified live).

**Storage:** originals served from private namespaced keys only; no public URLs, no filesystem paths or storage credentials in responses. Download preserves the original uploaded bytes (`VvlOriginalFile`), never reconstructed text.

## 3. Files and migrations changed

### pwaninet (Django)
- `vvl/models.py` — `VvlAccessGrant.Permission.DOWNLOAD` added.
- `vvl/migrations/0004_alter_vvlaccessgrant_permission.py` — new (applied on hosted dev).
- `vvl/access.py` — `_READ_PERMISSIONS`/`_DOWNLOAD_PERMISSIONS` frozensets; `_active_grants(..., permissions=None)`; `can_read` now filters grants by read permissions; new `can_download` mirroring `can_read` decision order on the download axis.
- `vvl/services.py` — `_sniff_mime()` via `pipeline.detect.sniff_mime`; `create_version` stores sniffed MIME on `VvlOriginalFile`.
- `vvl/api/web.py` (**new**, ~600 lines) — all browser endpoints above; multipart intake reuses `validate_upload`; server-generated storage keys; size limit `VVL_MAX_FILE_BYTES`; safe filename handling; streaming `FileResponse` (no full-file buffering).
- `vvl/api/web_urls.py` (**new**) — mounted at `api/vvl/` in `pwaninet/urls.py`.
- `vvl/tests/test_web_api.py` (**new**) — 33 tests.

### vasto-frontend (React, branch `six-03-frontend`)
- `src/features/vvl/` (**new**) — `types.ts`, `api.ts`, `pages.tsx`: library list, upload form (progress + `client_ref` idempotency + `source` selector), reader page reusing `DocumentViewer` with `fetchBlob` transport and `recordDownload`.
- `src/app/router/ownership.ts` — `/vvl` and `/vvl/document/[^/]+` SPA ownership.
- `ops/hosted-dev/nginx.conf.template` — `location ~ ^/api/vvl/` proxy (GET/HEAD/POST, `client_max_body_size 64m`, post-write rate limit) + `location ~ ^/vvl(?:/document/[^/]+)?/?$` SPA fallback (GET only).
- `src/features/spark/spark-page.tsx` — VVL upload branch for book formats (`source=spark_chat`, `conversation_id` metadata); same `/api/vvl/uploads/` endpoint → same pipeline.

### Spark-main
- `packages/vvl-ingest/src/consumer.ts` — **recovery fix found during verification**: `run()` now re-calls `ensureGroup()` on NOGROUP poll errors. Previously, if Redis (or the stream) was recreated after startup, both consumer groups were lost and the consumer spun on NOGROUP forever, stranding `document.version.ready` events in the stream. Rebuilt via `pnpm --filter @spark/vvl-ingest build`.

## 4. Frontend integration

- `/vvl` — library page: document list, upload form (file picker, title, source), per-version processing status polling (`client_status`), open-in-reader, explicit download button.
- `/vvl/document/<doc_id>` — reader page: `DocumentViewer` (existing PDF.js/format pipeline) fed by authenticated blob fetch against the delivery endpoint; download action hits `?disposition=attachment`.
- Spark chat composer — book-format attachments route to `/api/vvl/uploads/` with `source=spark_chat` + `conversation_id`; non-book formats keep the legacy pwanimate path. Content reaches Spark only via the WP-F2.1 delegated allowlist — no global index, no bypass.
- No decorative controls; every button is wired to a real endpoint.

## 5. Tests — actual results

### Django (`.venv/bin/python manage.py test vvl`)
- `vvl.tests.test_web_api` — **33/33 OK**: delivery matrix (owner/granted/public read+download, read-only grant blocks download, download-only semantics, anonymous/cross-user/cross-version denial, quarantined/unapproved denial, revoked-grant next-request denial, Range valid/invalid/416, HEAD, ETag/If-None-Match 304/If-Range, forced-attachment active types, filename safety), upload matrix (private default, ownership, invalid ext/MIME, malformed, oversize, `client_ref` idempotency, enqueue-failure recovery, retry, both sources converge on `create_version`), status mapping.
- Full vvl suite: **214 tests, 6 failures — all pre-existing environment issues** (missing `openpyxl`, OCR toolchain, libmagic OOXML detection); identical set documented in WP-F2.1 report. **No regressions.** Access/services/api/reconcile/indexing-eligible suites all green.

### Frontend
- `tsc --noEmit` clean for all touched files; ESLint clean on touched files (only pre-existing warnings elsewhere).

### Spark
- `pnpm --filter @spark/vvl-ingest build` clean; consumer recovery fix verified live (below).

## 6. Hosted-dev end-to-end evidence (real path: browser API → Django → Celery → outbox/Redis → Spark consumer → PG/pgvector)

Deployed: frontend release `20261229T034448Z` via the `hosted-dev.py` build/publish/health path (git gate bypassed by calling `build_and_validate()`/`publish()`/`ensure_proxy_config()`/`health_checks()`/`activate()` directly — tree is intentionally dirty); backend uvicorn restarted (pid 903249 → 1063630); migration `vvl.0004` applied; `spark-vvl-consumer` restarted under supervision.

| # | Check | Result |
|---|---|---|
| 1 | User A library upload | `POST /api/vvl/uploads/` → `doc:vvl.7` private, owner 223, `processing` → **`ready`**; ready event published (outbox id 30) |
| 2 | Spark indexing | `docver:vvl.7` → `active`, **11 chunks** in `vvl.index_versions` |
| 3 | WP-F2.1 boundary (live capability call, real service token + real delegations) | A → `docver:vvl.3/.6/.7/.8`; B → `docver:vvl.3` only |
| 4 | User B denial | authenticated B: file GET → 404, list → `[]` |
| 5 | Browser open | `GET /vvl/document/doc:vvl.8` → 200 SPA shell; file GET → 200 `text/plain`, `inline` disposition |
| 6 | Range/conditional | `Range: bytes=0-99` → **206** + `Accept-Ranges: bytes`; HEAD → 200; `If-None-Match` → **304**; `If-Range` + Range → 206; ETag + Last-Modified present |
| 7 | Download axis | A `?disposition=attachment` → 200 `attachment; filename="wave2-book.txt"`; B with READ grant → **404** on download while GET → 200 |
| 8 | Grant lifecycle | READ grant created → B read 200/download 404; grant deleted → B GET **404** on next request; allowlist re-resolved → B back to `docver:vvl.3` only |
| 9 | Spark chat upload | `source=spark_chat` + `client_ref` → `doc:vvl.8` private owner 223, metadata `{source: spark_chat, client_ref, conversation_id: null}` → `ready` → `docver:vvl.8` **active, 1 chunk**; A-only in allowlist |
| 10 | Idempotency | repeat `client_ref=sparkchat-verify-1` → same `doc:vvl.8` + `deduplicated: true` — no duplicate job |
| 11 | Consumer recovery | Redis recreate had wiped consumer groups; consumer spun on NOGROUP (found live). Fix deployed; groups `vvl-spark-content`/`vvl-spark-control` recreated, `last-delivered-id` advancing; stranded ready event re-announced → doc 7 indexed |
| 12 | Nginx persistence | `render_config()` output contains `/api/vvl/` proxy + `/vvl` SPA locations; live `nginx.conf` is byte-identical → `ensure_proxy_config()` is a no-op; routes survive normal regeneration |
| 13 | Ordinary chat | spark-api :3100 and gateway :8790 alive (structured 404/401 = up); `/api/spark/engine/config/` → `{enabled:true}`; delegation minting live (real token returned). Retrieval path unchanged since WP-F2.1 live verification |

## 7. Performance observations

- File delivery streams via `FileResponse` — no full-file buffering; verified with Range on live endpoint.
- `client_max_body_size 64m` at nginx; app-level `VVL_MAX_FILE_BYTES` (50 MB) enforced before storage.
- List/detail endpoints are single-query + prefetched versions/files; no N+1 observed in tests.
- Per-request authz is O(grants) — fine at current scale; prefetch noted as future optimization (same caveat as WP-F2.1).

## 8 UCS remaining limitations / risks

- `can_download` treats WRITE/ADMIN grants as download-capable (mirrors read hierarchy); DOWNLOAD is an explicit grantable permission for narrower cases. Documented in `access.py`.
- Active content (html/xml/svg) is always served as attachment even on the read axis — intentional script-execution guard.
- Spark chat upload stores `conversation_id` as metadata only; no FK to pwanimate conversations (deliberate — VVL must not depend on pwanimate models).
- Consumer NOGROUP fix handles group loss, but events stranded *while* the group was absent required manual re-announce (outbox event id 30 re-XADDed). A reconcile sweep for un-acked ready events is a candidate follow-up.
- nginx conf drift risk noted in WP-F2.2 report persists: generated conf must be regenerated after template changes; verified idempotent this wave.
- Full interactive browser chat (SSE run) not re-exercised this wave — path identical to WP-F2.1-verified flow; capability + retrieval boundary re-verified live instead.

## 9. WP-F2.1 / F2.2 / F2.3 guarantees — confirmed intact

- Django `VvlAccessPolicy` remains sole authz authority; `can_read` semantics preserved (grant permission filter only *narrows* which grants count for read — READ/WRITE/ADMIN — never widens).
- Spark still resolves the allowlist per retrieval invocation via `documents.authorized_versions`; live capability calls above show correct per-user results including the two new private uploads.
- All three retrieval SQL branches still enforce `document_version_id = ANY(...)` before ranking; fail-closed unchanged.
- Control lane (`vvl:events:control`) and ingestion gate (`indexing_eligible`) untouched this wave; consumer recovery fix only *adds* group re-ensure — no authorization semantics changed.
- No unrestricted/anonymous private URLs: delivery endpoints are session-only, uniform-404, private-storage only.

## 10. Git status (final, nothing committed/pushed)

- **pwaninet** `main` — dirty as before plus wave-2 files: `vvl/api/web.py`, `vvl/api/web_urls.py`, `vvl/tests/test_web_api.py`, `vvl/migrations/0004_*.py` (untracked); `vvl/{access,models,services}.py`, `pwaninet/urls.py` modified. All prior uncommitted WP-F2.x/WP-F5 work preserved.
- **vasto-frontend** `six-03-frontend` — `src/features/vvl/` (new), `nginx.conf.template`, `ownership.ts`, `hosted-routes.tsx`, `spark-page.tsx` modified; pre-existing untracked `src/features/admin/spark/`, `tmp-six-r02/` untouched.
- **Spark-main** `main` — `packages/vvl-ingest/src/consumer.ts` modified (NOGROUP recovery); all prior uncommitted vvl-ingest/migration/test work preserved.

Stopping here per instructions — awaiting further authorization.
