# 01 — Existing Vasto Integration Audit

Audit of the surfaces SP-RI04-C builds on. All paths relative to the
`pwaninet-sp-ri04-c` worktree unless noted.

## Authentication infrastructure (existing, reused)

| Component | Location | Use in bridge |
|---|---|---|
| Session auth (`IsAuthenticated`) | `users/`, `pwaninet/urls.py` (`accounts/`, `/api/v1/auth/*`) | Mints delegations; rejected as a service credential |
| `rest_framework.authtoken` Tokens | `authtoken` app | Service credential for Spark (`spark-cli`) |
| `ServiceAccount` model | `users/models.py:1016` | Allowlist binding (`SPARK_BRIDGE_SERVICE_ACCOUNTS`) |
| django-oauth-toolkit provider | `/o/` (authorization_code + refresh, PKCE) | Audited; **not** used for the service hop — see doc 02 |
| `VASTO_SERVICE_TOKEN` / internal API | `users/api_internal_views.py`, `pwaninet/settings/base.py` | Separate Workspaces mechanism; not reused (different trust domain) |
| `FallbackRedisCache` | `pwaninet/cache_backends.py` | `sparkbridge` cache alias for the delegation registry |

## Capability layer (existing, extended)

- `pwanimate/retrieval/capabilities/service.py` — `SaraCapabilityService`
  already implemented all 10 capabilities behind `DocumentAccessPolicy`.
  Upgraded in this milestone to emit contract 2.0 payloads.
- `pwanimate/retrieval/capabilities/serializers.py` — contract 2.0
  serializers (`chunk_to_evidence_item`, coverage report, gap taxonomy).
- `pwanimate/api/sara_capabilities.py` — pre-existing session-authed SARA
  endpoint; left untouched (legacy path preserved).
- `pwanimate/retrieval/hybrid/{scope,discovery,traversal,expansion,
  sufficiency,fusion,legs,cursors}.py` — RAG-I02-A retrieval internals.
  `discovery.py` unit handling fixed to emit contract-safe `unit:<pk>` ids;
  `scope.py` resolver extended to accept `unit:<pk>` and `unit:<code>`.

## Academic data (existing, projected)

| Section | Source |
|---|---|
| profile/units/semester | `documents.academic.services.StudentAcademicEnrollmentService.get_student_academic_summary` |
| documents | `DocumentAccessPolicy.authorized_documents` + `DocumentAcademicUnit` |
| textbooks | same, filtered `category__code='book'`, explicit uncertainty |
| timetable | `documents.academic.timetable_service.ProgrammeTimetableManager` |
| planner | `pwanimate.models.SparkStudyPlan` / `SparkStudyBlock` |

## Gaps found and closed

1. No service-to-service auth path existed for capabilities → new
   `spark_bridge.py` + `spark_delegation.py`.
2. Capability payloads were contract-1.0-shaped → reconciled to 2.0.
3. `documents.discover` `matched_units` contained raw codes/names with
   spaces — invalid per contract id charset → now `unit:<pk>`.
4. Enrolled-unit personalization signal compared string unit labels against
   pk sets — never fired → fixed alongside the id change.
5. `local.py` `DummyCache` silently broke the delegation jti registry →
   dedicated `sparkbridge` cache resolution in `spark_delegation.py`.

## Explicitly out of scope (verified absent, not fabricated)

- No authoritative prescribed-textbook designation exists in the schema.
- No VLM/diagram/OCR-region inspection capability exists →
  `documents.inspect` returns explicit `unsupported_inspection` errors for
  non-`layout` modes.
- No new protected write capabilities added.
