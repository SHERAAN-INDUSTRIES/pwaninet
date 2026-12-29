# VVL WP-A — Canonical Artifact Retrieval API

**Status:** implemented, tested, uncommitted. No deployment, no commits,
no pushes. `VVL_SPARK_ENABLED` remains `false` in every environment.

## Files changed

| File | Change |
|---|---|
| `vvl/api/artifacts.py` | **New** — `VvlCanonicalArtifactView` |
| `vvl/api/urls.py` | Added `spark/documents/<docver>/canonical/` route |
| `vvl/tests/test_artifacts.py` | **New** — 25 tests |
| `docs/vvl/VVL-PHASE-2-OPERATIONS.md` | Documented endpoint contract + clarified Phase-3 scope |

## Endpoint contract

```
GET /api/v1/vvl/spark/documents/<document_version_id>/canonical/
    ?artifact=canonical            (optional; only supported value)
```

- `<document_version_id>` = `docver:vvl.<pk>` — the same stable ID
  emitted in `document.version.ready` events and ack payloads.
- **200** — body is the `vvl-canonical/1.0` JSON document verbatim
  (elements, sections hierarchy, page refs, element ranges, content
  hashes, provenance, extraction quality — everything the chunker
  contract needs). Headers: `X-VVL-Canonical-Hash` (sha256),
  `X-VVL-Schema-Version`, `X-VVL-Document-Version-Id`,
  `Cache-Control: private, no-store`.
- **Errors** — `{"error": {"code", "message"}}`:
  `invalid_request` 400 · `not_found` 404 · `forbidden` 403 ·
  `version_unavailable` 409 · `canonical_unavailable` 404 ·
  `integrity_error` 500.

## Security decisions

- **Auth** reuses `VvlIndexerOrDelegated` (service token via DRF
  `TokenAuthentication` + `ServiceAccount` allowlist +
  `X-Spark-App: spark`). The view declares
  `capability='documents.retrieve'` so the shared permission resolves
  `documents:read` scope for delegations and indexer eligibility —
  no new scope or credential type invented.
- **Indexer path** (`X-VVL-Indexer: service`): `access.can_index` —
  `spark_eligible` + `READY` only (ADR-015 semantics, same as
  capabilities endpoint).
- **Delegated path**: `access.can_read` through `VvlAccessPolicy`;
  denials return the same 404 as unknown IDs — no existence oracle.
- **No storage exposure:** the payload comes from the immutable
  `VvlCanonicalDocument.canonical_json` DB row. Storage backends,
  `storage_key`s and filesystem paths are never touched or returned.
- **Artifact allowlist:** only `canonical` is servable; any other
  `?artifact=` value → 400. Future artifact kinds require a deliberate
  contract change.
- **Integrity before release:** schema must equal
  `vvl-canonical/1.0`; `canonical_document_hash` is recomputed over the
  payload and compared to the stored hash — mismatch → 500
  `integrity_error` (verified by tamper test).
- **Flag gate:** `VVL_SPARK_ENABLED=false` → 403, same as ack and
  capabilities surfaces.

## Test results

`vvl.tests.test_artifacts` — **25/25 pass**; full `manage.py test vvl`
— **145/145 pass**; `manage.py check` clean.

Coverage: authorized indexer + delegated retrieval, public/private
visibility enforcement, owner vs outsider delegation, unknown/malformed/
non-numeric/cross-kind IDs, pending/ineligible/missing-canonical
versions, invalid artifact types, disabled flag, wrong/missing service
tokens, wrong app header, missing delegation, insufficient delegation
scope, tampered-canonical fail-closed, hash-header recomputation match,
cache headers, no storage-path leakage.

## Evidence Spark can retrieve a real canonical artifact

Tests exercise the real URLconf → permission classes → DB → response
path (DRF `APIClient`, real tokens, real delegation tokens, real
canonical rows). Example verified flow: `docver:vvl.<pk>` → 200 →
`vvl-canonical/1.0` body whose `document.canonical_document_hash`
equals `X-VVL-Canonical-Hash` equals the recomputed hash.

**Caveat:** the running hosted-dev uvicorn (pid 501923, started before
this code) does not yet serve the route — it returns Django's generic
404 until the next `hosted:backend` restart. Route registration is
proven by the test suite; a live 200 requires that restart plus
`VVL_SPARK_ENABLED=true` (deliberately not done — flag stays off until
the consumer ships).

## Remaining blockers

1. Backend restart needed to load the route on :8010 (not performed —
   outside WP-A scope).
2. `VVL_SPARK_ENABLED=true` required before Spark can call it (held
   until SW-4 consumer exists).
3. Hosted-dev nginx has no `/api/v1/vvl/` location — the endpoint is
   reachable on :8010 directly; public exposure needs an nginx rule in
   `vasto-frontend` `hosted-dev.py` when the consumer goes live.
4. Byte-level artifact download (originals, extract/ir/structure JSON)
   remains Phase-3 scope per OPERATIONS.md — this endpoint serves only
   the canonical document, which is all the chunker needs.

## Cover/thumbnail pipeline investigation (requested addendum — not implemented)

| Capability | Status | Evidence |
|---|---|---|
| PDF first-page rendering | ⚠️ exists in-memory only | `_open_renderer` (runner.py:540) renders pages via PyMuPDF `get_pixmap`→PIL **solely as OCR input** — never persisted |
| Embedded cover-image extraction | ❌ missing | PDF adapter emits `figure` blocks with bbox only (`pdf.py:186`); no `page.get_image()`/`extract_image` bytes extraction; `assets[]` in canonical is always empty (`canonicalize.py:96`) |
| Cover-page detection | ❌ missing | no logic in pipeline/classify/structure for cover vs content pages |
| Thumbnail generation/resizing | ❌ missing in VVL | `VvlDerivedArtifact.Kind` has `PAGE_IMAGE`/`THUMBNAIL`/`PREVIEW` enum values — **no producer exists** |
| Persistent thumbnail storage | ❌ missing | storage abstraction ready (`storage_key` namespacing supports it) |
| Thumbnail URLs / retrieval | ❌ missing | no endpoint; Phase-3 user-facing artifact API still undesigned |
| Regeneration on new version | n/a — versions immutable | per-version artifact model makes this natural once built |
| Fallback covers | ❌ missing | — |

**Reusable precedent:** legacy `documents/tasks/processing.py::
generate_thumbnail` renders PDF page-1 → JPEG under
`MEDIA_ROOT/thumbnails` → `DocumentFile.thumbnail_path` (served via
`private-resource-files` asset route). DOCX/PPTX "thumbnails" there are
PIL-drawn placeholders, not real renders.

**Smallest implementation (future WP):** new pipeline stage (or
post-ready task) that renders page 1 via the existing PyMuPDF renderer
pattern → PIL resize (~400px) → `_save_artifact(kind='thumbnail',
mime='image/jpeg')` under `vvl/<doc>/<ver>/artifact/`; plus an
authenticated retrieval endpoint reusing the WP-A auth pattern.
Embedded-cover extraction would be a separate enhancement (PDF
`get_image` on page 1, DOCX media parts). Estimated scope: ~1 stage +
1 endpoint + tests; no schema changes needed (`VvlDerivedArtifact`
kinds already exist).
