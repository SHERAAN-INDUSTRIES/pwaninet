# WP2.1 — CSRF Remediation Report

## Scope

WP0 finding 1 (High): ordinary authenticated mutation routes carried
`@csrf_exempt`, so cookie-authenticated cross-site requests could mutate state
without a CSRF token. SameSite=Lax mitigates but does not replace CSRF
validation, and the exemption also removed protection for same-site/subdomain
and non-browser-cookie scenarios.

## Routes remediated

| Route | View | Prior state | Change |
|---|---|---|---|
| `POST /documents/document/<share_id>/bookmark/` | `documents.views.toggle_bookmark` | `@csrf_exempt` + `login_required` | Exemption removed; `@require_POST` retained |
| `POST /documents/document/<share_id>/rate/` | `documents.views.rate_document` | `@csrf_exempt` + `login_required` | Exemption removed; `@require_POST` retained |
| `POST /documents/document/<share_id>/share/` | `documents.views.share_document` | `@csrf_exempt` + `login_required` | Exemption removed; `@require_POST` retained |
| `GET/POST /documents/document/<share_id>/stats/` | `documents.views.document_stats` | `@csrf_exempt` | Exemption removed; restricted to `@require_GET` (read-only analytics endpoint; no mutation surface remains) |
| `POST /messaging/create/` | `messaging.views.create_conversation` | `@csrf_exempt` + `login_required` | Exemption removed |

Legitimate exemptions were preserved: webhook/OAuth-style endpoints with their
own verification mechanisms (e.g., Google auth flow) were not touched.

## Caller compatibility audit

All existing Django-frontend callers were inspected before removing exemptions:

- `documents/templates/documents/partials/bookmark_button.html`,
  `rating_buttons.html`, share and stats callers — all issue `fetch()` with
  `credentials: 'same-origin'` and an `X-CSRFToken` header sourced from the
  `csrftoken`/`pwaninet_local_csrftoken` cookie.
- `messaging/templates/messaging/conversation_detail_refactored.html` — its
  inline CSRF lookup previously read only `csrftoken`; updated to also accept
  the local-environment `pwaninet_local_csrftoken` cookie so development
  sessions keep working.
- HTMX-driven fragments rely on Django's standard `X-CSRFToken` header
  injection from `django.csrf` cookie handling; no exemption-dependent caller
  was found.

## Verification (isolated suite)

`tests/wp2_1/test_csrf_and_document_access.py` and
`tests/wp2_1/test_messaging_csrf.py` execute against the disposable database:

- Authenticated POST **with** valid CSRF token → success (bookmark created,
  rating recorded, conversation created).
- POST **without** token → 403, no side effects (verified by re-reading state).
- POST with **malformed/incorrect-length** token → 403.
- Anonymous POST → redirect/403, no mutation.
- `document_stats` rejects non-GET methods.
- Cross-origin `Origin`/`Referer` mismatch → rejected by CSRF middleware.

Result: all CSRF regression tests pass (42/42 in the full WP2.1 suite).

## Files modified

- `documents/views.py` — removed 4 `@csrf_exempt` decorators; added
  `@require_GET` to `document_stats`.
- `messaging/views.py` — removed `@csrf_exempt` from `create_conversation`.
- `messaging/templates/messaging/conversation_detail_refactored.html` — CSRF
  cookie lookup accepts both cookie names.

## Remaining limitations

- CSRF enforcement is proven for the Django test client and the audited JS
  callers; a full browser click-through of every engagement control was not
  re-run (Playwright coverage of these specific controls is a WP-verification
  follow-up, not a WP2.1 gate).
- Any third-party integration posting to these endpoints without a session
  cookie was already broken by `login_required`; no such caller exists in the
  audited source.
