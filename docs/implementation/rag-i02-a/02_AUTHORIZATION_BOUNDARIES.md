# 02 — Authorization Boundaries

## Single authoritative source

All candidate retrieval begins at
`documents.access_policy.DocumentAccessPolicy.authorized_documents(user)`
(`hybrid/scope.py::_authorized_queryset`). This is the same policy used by the
existing document views/search — no alternate access path was introduced.

The queryset already enforces: `status='ready'`, `is_available=True`,
visibility rules (public / owner-private / restricted-by-enrollment-or-unit),
and excludes soft-deleted documents.

## Ordering of checks

1. **Scope resolution** (`resolve_retrieval_scope`) intersects the contract
   scope with the authorized queryset *before* any ranking signal is computed.
2. **Legs** only ever query `authorized_chunk_queryset(scope_res)` — chunks
   whose `(document_version, index_version)` are inside the resolved scope.
3. **Disclosure re-check** (`service.py` step 6 + capability serializers)
   re-validates each returned chunk's document against the access policy at
   format time, closing the revocation-during-retrieval window.
4. **Traversal/expansion** take `authorized_doc_ids` explicitly; unauthorized
   documents surface `version_unavailable` / are filtered — existence is not
   confirmed or denied beyond what the principal could already enumerate via
   `documents.list`.

## Anti-oracle behavior

- `documents.resolve` on an inaccessible document returns `not_found`
  (indistinguishable from a nonexistent ID).
- `explicit_documents` scope pins that fail authorization are counted in
  `excluded_document_ids` for the *caller's own supplied* pins only — the
  caller already knew those IDs; no new information leaks.
- Cursor bindings embed principal + scope; a cursor minted for user A fails
  verification for user B (`invalid_cursor`), not `forbidden` — no signal about
  whether the underlying document exists.

## Test coverage (`test_rag_i02a.py`)

| Case | Test |
|---|---|
| Cross-user private doc invisible | `ScopeTestCase.test_private_only_owner`, `CapabilityTestCase.test_cross_user_no_oracle` |
| Unavailable document excluded | `ScopeTestCase.test_unavailable_excluded` |
| Unauthorized explicit pin dropped | `ScopeTestCase.test_explicit_documents_drops_unauthorized` |
| Version pin honored over latest | `ScopeTestCase.test_version_pin_resolution` |
| Traversal on unauthorized doc | `TraversalTestCase.test_unauthorized_doc_sanitized` |
| Cursor replay across principals | `TraversalTestCase.test_cursor_bound_to_principal` |
| Identity-field injection rejected | `CapabilityTestCase.test_identity_fields_rejected` |

Enrollment-change and mid-retrieval revocation are covered structurally:
authorization is re-evaluated at disclosure, and `resolve_retrieval_scope`
reads enrollment state at request time (no cached grants).

## Deliberate non-goals

- No row-level security bypass, no raw SQL candidate paths, no
  `is_staff` shortcuts inside retrieval (staff see only what the policy
  already grants).
- Post-ranking filtering is never the *only* boundary — it is a second check.
