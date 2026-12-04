# 08 — Ordered Traversal

`hybrid/traversal.py::traverse(user, document_id, document_version_id,
index_version, scope, cursor_token, window, max_window_tokens,
max_bytes, authorized_doc_ids)` delivers deterministic, bounded windows over
a document's chunk sequence.

## Ordering

Chunks are grouped into sections by `section_path`/`parent_section_key`
metadata (falling back to `section_heading`, then page, then `chunk_index`),
ordered deterministically — the same input always yields the same section
sequence regardless of leg rankings.

## Scopes

| Scope | Behavior |
|---|---|
| `{'type':'document'}` | all sections |
| `{'type':'range','page_from','page_to'}` | page-bounded chunks (page_number/page_end overlap) |
| `{'type':'section','section_path'}` / chapter | single section subtree |

## Cursors (`hybrid/cursors.py`)

Format: `<kind>v<ver>.<payload_b64url>.<hmac_b64url>` — kinds `trv` (traverse),
`ret` (retrieve resume), `lst` (list).

- Payload: `iat`, `exp` (TTL 30 min default), `binding`, `state`.
- `binding` pins principal id, document_version_id, index_version, scope
  hash — replay under a different principal/scope/version fails closed.
- Verification checks: structure, kind match, HMAC signature (constant-time),
  expiry, binding equality → any failure = `CursorError` → `invalid_cursor`.
- Cursor state tracks `next_section_index`, `processed_sections`,
  `pending_sections`, `failed_sections`, `state` — delivered vs. analyzed
  content are counted separately (`coverage.processed/pending/failed`).

## Bounds & honesty

- `window` caps sections per call; `max_window_tokens`/`max_bytes` cap payload
  — overflow sets `partial=True` + `budget_truncated` gap.
- `done=true` only when all sections delivered; `completed_at` stamped.
- **Version pinning**: traversal never mixes index versions — queryset filters
  `(document_version_id, index_version)` exactly; a retired generation returns
  `version_unavailable` rather than silently falling back.
- Unauthorized document → `version_unavailable` (same class as a genuinely
  missing version — no existence oracle).

## Tests

- `test_full_traversal_windows` — 6 sections, window=3, cursor resume → done.
- `test_tampered_cursor_rejected` — bit-flip → `invalid_cursor`.
- `test_cursor_bound_to_principal` — cross-user replay rejected.
- `test_unauthorized_doc_sanitized`, `test_page_range_scope`,
  `test_version_pinning_no_mix`.
- `CapabilityTestCase.test_traverse_via_capability` — end-to-end contract.
