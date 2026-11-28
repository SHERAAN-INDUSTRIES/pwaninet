# WP2.1 — Document Authorization Parity Report

## Scope

WP0 finding 2 (High): document engagement endpoints bypassed the centralized
`documents/access_policy.py::DocumentAccessPolicy`, creating an authorization
parity gap — a known private document UUID could reach mutation/metadata paths
that the DRF API and detail view would refuse.

## Policy applied

All engagement endpoints now resolve the document and call
`DocumentAccessPolicy.can_read(request.user, document, require_ready=False)`
before any read of engagement state or mutation. `require_ready=False` matches
`document_detail` exactly: non-ready/deleted documents remain owner-only for
metadata purposes, while public/eligible documents behave as before.

Endpoints covered:

| Endpoint | Action | Policy check |
|---|---|---|
| `toggle_bookmark` | create/remove bookmark | `can_read` before mutation; anonymous → existing login redirect |
| `rate_document` | create/update rating | `can_read` before mutation |
| `share_document` | create share link / record share | `can_read` before mutation |
| `document_stats` | engagement counters | `can_read` before returning stats |
| `document_detail` / download paths | already policy-gated | verified unchanged parity |

Private, draft, deleted, and unrelated-account documents now return the same
not-found/forbidden surface as the detail view — UUID knowledge alone grants
nothing.

## Actor matrix verified by tests

`tests/wp2_1/test_csrf_and_document_access.py` exercises:

- Document **owner** — full engagement allowed.
- **Unrelated authenticated account** — denied on private document
  (bookmark/rate/share/stats all rejected, no side effects).
- **Anonymous** — redirected/denied; public documents retain anonymous-readable
  behavior where the policy allows it.
- **Eligible vs ineligible student** — academic-restricted documents follow the
  same eligibility decision as `document_detail`.
- **Revoked entitlement** — policy evaluated per request; revocation denies
  subsequent engagement.
- **Staff** — staff bypass semantics identical to the detail view (inherits
  policy behavior, no new grant invented).
- **UUID-only knowledge** — fetching by `share_id`/UUID without policy-granted
  access yields no mutation and no stats disclosure.

## Pre-existing defect fixed in the same area

`share_post_view` (posts) redirected with `share_share_id=` while the target
URL pattern requires `share_id=`; corrected. This was a functional bug surfaced
by the new tests, not a security grant.

## Files modified

- `documents/views.py` — `can_read` guards added to bookmark/rate/share/stats;
  CSRF exemptions removed (see CSRF report).

## Remaining limitations

- Policy parity is asserted at the view layer against `DocumentAccessPolicy`;
  object-storage/CDN bypass paths for private files were audited in WP0 and are
  unchanged — any signed-URL or storage-layer bypass remains a WP-verification
  item outside WP2.1.
- `require_ready=False` intentionally preserves the detail view's semantics;
  tightening non-ready visibility is a product decision deferred to engineering.
