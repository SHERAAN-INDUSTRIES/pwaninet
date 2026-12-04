# 13 — Security Regression

## Threat model checks implemented

| Threat | Control | Evidence |
|---|---|---|
| Cross-user document access | `DocumentAccessPolicy.authorized_documents` is the only candidate source; legs/traversal/expansion consume its output | `ScopeTestCase`, `CapabilityTestCase.test_cross_user_no_oracle` |
| Cross-tenant / enrollment change | Restricted docs require active `StudentUnitEnrollment`/unit association evaluated at request time | policy queryset (existing), `test_private_only_owner` |
| Private documents | `visibility='private'` → owner-only inside policy | `test_private_only_owner` |
| Unpublished/deleted | `status='ready'` + `is_available=True` in policy queryset | `test_unavailable_excluded` |
| Retained historical index versions | Chunks pinned to `(document_version_id, index_version)`; staged generations unreachable; `citations.resolve` marks superseded citations `stale` | `test_version_pin_resolution`, `test_version_pinning_no_mix`, `test_expansion_never_crosses_index_version` |
| Revocation during retrieval | Disclosure re-check at format time; cursors re-verify binding+expiry on every page | service step 6, `test_cursor_bound_to_principal` |
| Cursor forgery/replay | HMAC-SHA256 signature, kind/version/expiry/binding checks, constant-time compare | `CursorTestCase` (tamper, expiry, kind, binding) |
| Existence oracle | Unauthorized resolve → `not_found` identical to nonexistent; traversal → `version_unavailable` | `test_cross_user_no_oracle`, `test_unauthorized_doc_sanitized` |
| Model-supplied identity | `_FORBIDDEN_PAYLOAD_KEYS` rejects principal/scopes/consent/tenant/session/staff fields | `test_identity_fields_rejected` |
| Prompt-injection via content | Retrieved content is data (`untrusted_retrieved` trust label); no tool execution path from chunks | serializers set `trust`/`origin` on every evidence item |
| Unsupported inspection | `documents.inspect` → explicit `not_supported` error, no fallback to unsafe path | `test_inspect_unsupported_explicit` |
| Feature-flag bypass | `PWANIMATE_HYBRID_RETRIEVAL_ENABLED=0` restores legacy path entirely; hybrid exceptions fall back, never widen scope | unified_retrieval wiring |

## Regression vs. existing behavior

- Legacy `UnifiedRetrievalService` semantic/lexical modes untouched; hybrid
  delegation only for `RetrievalMode.HYBRID` and only when flag enabled.
- No new document access path: capabilities call the same services/policies.
- No secrets, student records, or private documents in fixtures — corpus is
  the synthetic RAG-R04 set (`*@rag-i02a.invalid` users).

## Known limitations (honest)

- Authorization matrix tests cover public/private/restricted-via-visibility;
  fine-grained per-document ACL revocation mid-request is covered by the
  disclosure re-check design but not fuzz-tested under concurrency.
- `documents.list` pagination cursor (`lst`) shares the cursor machinery;
  cross-caller replay is binding-checked the same way.
