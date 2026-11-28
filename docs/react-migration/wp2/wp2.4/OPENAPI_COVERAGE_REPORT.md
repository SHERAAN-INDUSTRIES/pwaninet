# WP2.4 — OpenAPI Coverage Report

## What exists

- `drf-spectacular` is installed and configured (`SPECTACULAR_SETTINGS` in
  `pwaninet/settings/base.py:389`): title "Vasto API", `AutoSchema` as
  `DEFAULT_SCHEMA_CLASS`, versioning `URLPathVersioning` v1.
- Routes: `/api/schema/` (SpectacularAPIView), `/api/docs/` (Swagger UI),
  `/api/redoc/` — all present in the runtime inventory.
- Evidence artifact: `evidence/openapi_drfx.yml` — generated under the
  isolated WP2.4 settings via `manage.py spectacular`.

## Generated coverage (measured, isolated)

| Metric | Value |
|---|---|
| Schema paths | 228 |
| Operations | 338 |
| Spectacular warnings | 199 (127 unique — mostly operationId collisions and serializer hints) |
| Spectacular validation errors | 528 (95 unique) — **pre-existing serializer/schema defects** in the DRF surface; generation still emits the document |
| `/api/v1/*` coverage | **0 paths** — plain Django function views are invisible to AutoSchema |

## Coverage by surface

- **Covered (DRF):** posts, comments, reports, author-preferences,
  shared-posts, releases viewsets; uploads lifecycle; calling; push;
  all of `/api/pwanimate/` (chat, agent-runs incl. stream/events/cancel/
  retry, memory, billing, academic, collections, attachments); documents
  `/documents/api/` viewsets; messaging `/messaging/v1/`; notifications
  `/notifications/api/`; groups `/groups/api/` ViewSet actions;
  users `/users/api/`; courses `/courses/api/`.
- **Not covered (by design):** `/api/v1/auth/*` (14 FBVs),
  `/api/v1/bootstrap/*` (2 FBVs), `/api/share/invite-data/`,
  `/offline/*-access/`, groups unread/activity FBVs, search suggest,
  health, schema/docs themselves.

## Supplementary contract (WP2.4 deliverable)

`evidence/api-v1-supplementary.openapi.json` — a hand-authored OpenAPI
3.0.3 fragment covering **all 16 `/api/v1/` endpoints** with request /
response schemas matching the WP2.2 `AUTH_API_CONTRACT.md` and WP2.3
`BOOTSTRAP_API_CONTRACT.md` prose contracts (error envelope, session
states, bootstrap v1 schema, `challenge_pending` semantics).

Rationale for supplementary rather than `@extend_schema` on the FBVs:
converting the WP2.2/WP2.3 function views to DRF `APIView` would change
CSRF/session semantics that were deliberately designed and tested;
Spectacular cannot introspect plain Django views. The fragment is
verified by `SchemaGenerationTests` — every fragment path is asserted
registered in the runtime resolver inventory.

## Known schema-quality gaps (pre-existing, documented not fixed)

1. 528 validation errors — serializers returning ad-hoc dicts
   (e.g., `{'detail': ..., 'likes_count': ...}`) that violate generated
   component schemas. Affects response fidelity for affected endpoints.
2. 127 unique operationId collisions — router `list`/`retrieve` pairs on
   similar basenames; Spectacular resolves with numeral suffixes.
3. Format-suffix router duplicates appear as schema noise.
4. Throttle/pagination annotations are DRF defaults; per-endpoint
   overrides (e.g., messaging custom pagination) are not yet annotated.

## Generation without production services

Verified: `manage.py spectacular` runs under `tests.wp2_4.settings`
(disposable PG, locmem cache, no external calls) — exit 0 without
`--validate`. `SchemaGenerator().get_schema()` is exercised directly in
`tests/wp2_4/test_contracts.py`.

## TypeScript readiness

The DRF schema alone is **not** safe for codegen: validation errors and
missing `/api/v1/` coverage mean generated types would silently omit the
auth/bootstrap contract and mis-type affected serializers. WP1 must
consume: (a) `openapi_drfx.yml` for DRF surfaces after the error backlog
is triaged, and (b) `api-v1-supplementary.openapi.json` merged or kept
alongside for the v1 contract. See `TYPESCRIPT_CLIENT_CONTRACT_GUIDE.md`.
