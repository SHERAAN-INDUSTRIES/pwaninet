# 09 — Security and Isolation Tests

Evidence: `pwanimate/tests/test_spark_bridge.py` (**25 tests, all
pass**), `pwanimate/tests/test_rag_i02a.py` (**49 tests, all pass** —
includes HMAC cursor tamper/expiry/kind tests), Spark
`tests/vasto-bridge.test.ts` (**10 tests**). Live E2E on
`pwaninet_spri04c` (doc 13).

## Requirement → evidence matrix

| Requirement | Evidence | Status |
|---|---|---|
| Cross-user access rejection | `test_cross_user_isolation` — delegation for user A resolves only A's `user_id`; `test_cannot_revoke_other_users_token` | ✅ |
| Cross-tenant access rejection | Single-tenant deployment; tenant binding = `app:'spark'` claim + service-account allowlist. `test_wrong_app_token_rejected`, `test_wrong_app_header_rejected` | ✅ (app-level; no multi-tenant schema exists to test beyond this) |
| Private document isolation | `edge_private_notes`/`edge_restricted_compendium` seeded docs; all retrieval flows through `DocumentAccessPolicy.authorized_documents`; `_unit_document_associations` double-checks `can_read` per doc | ✅ |
| Enrollment revocation | Authorization resolved per request from live `StudentUnitEnrollment`; no caching of enrollment in tokens | ✅ by construction + suite |
| Deleted/unpublished documents | `authorized_documents` filters `status`/`is_available`; `DocumentAccessPolicy` is the single gate | ✅ by construction |
| Version retirement | pins resolve through `DocumentVersion`/`index_version`; `version_unavailable` → 404 | ✅ suite |
| Cursor tampering/replay | HMAC-signed cursors in `hybrid/cursors.py`; tamper/expiry/kind tests in `CursorTestCase`; `invalid_cursor` → 400 | ✅ |
| Expired delegated credentials | `test_expired_claims_rejected` (`token_expired`), `max_age` in `signing.loads` | ✅ |
| Unauthorized citation resolution | `citations.resolve` requires `documents:read` scope + same `DocumentAccessPolicy` path | ✅ |
| Cache invalidation | jti registry in `sparkbridge` cache (`FallbackRedisCache`→Redis in dev, locmem fallback); revocation deletes the key | ✅ |
| Revocation during retrieval | every request re-verifies jti + session + `is_active`; `test_revoke_single_token`, `test_logout_ends_delegation` | ✅ |
| Sanitized errors | `_delegation_error_response`/`_ERROR_HTTP` emit `{code,message}` only; `test_delegation_in_response_has_no_secrets`; Spark `sanitizeServerError` strips internals | ✅ |
| No sensitive content in logs | bridge logs only `section`, `jti`, `uid`; delegation service logs `jti`/`uid` — never tokens, cookies, or document content | ✅ |
| No model-controlled authorization | identity fields rejected by strict contract schemas (`test_identity_fields_rejected`); scope checks server-side only | ✅ |
| Service credential hygiene | session auth rejected on bridge (`test_session_auth_rejected_on_bridge`); non-service/plain tokens rejected; inactive/unlisted service accounts rejected; flag off → 403/404 | ✅ |
| Scope least-privilege | `test_insufficient_scope_rejected`, `test_documents_scope_blocks_academic`, `test_academic_scope_allows_profile` | ✅ |
| Unsupported capability/inspect | `test_unsupported_capability_explicit_error` → 400 `invalid_request`; inspect non-layout modes → `unsupported_inspection` | ✅ |

## Notes / residual risks

- **Replay within TTL**: a stolen *delegation* token is usable until
  expiry/revocation — mitigated by ≤900 s default TTL, jti registry, and
  session binding. Itsdangerous tokens are bearer credentials by design.
- **CSRF on delegation issuance**: session-auth POSTs go through Django
  CSRF (Spark client obtains `csrftoken` first); verified in E2E.
- **Locmem fallback**: without `REDIS_URL`, the jti registry is per-process
  — fine for single-process dev; production must run Redis (documented
  in doc 02).
- Agent 2/4 coordination points (evidence invalidation, cache behavior)
  are interface-level: this milestone adds no new cache keys beyond the
  `sparkbridge` jti registry.
