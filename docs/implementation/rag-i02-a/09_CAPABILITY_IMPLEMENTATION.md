# 09 — Capability Implementation

`pwanimate/retrieval/capabilities/` implements the SARA-C01 capability
contracts as server-side adapters. SARA-C02 owns the canonical schemas; these
adapters target the SARA-C01 snapshot and are fixture-tested locally.

## Capabilities

| Capability | Behavior |
|---|---|
| `documents.list` | Authorized catalog page: `doc:`/`docver:`/`idxver:` IDs, title, authors, units, coverage state, `next_cursor` (`lst` kind) |
| `documents.discover` | `discover_documents` candidates with signals + ambiguity flags |
| `documents.resolve` | Resolve `by: document_id|title|author|unit|section` → single pin or `candidates[]`; unauthorized → `not_found` |
| `documents.retrieve` | Full hybrid pipeline → evidence bundle + sufficiency + diagnostics |
| `documents.coverage` | Coverage manifest state for pinned version/index (pending without manifest — explicit, not fabricated) |
| `documents.structure` | Section tree from chunk `section_path`/`parent_section_key` hierarchy |
| `documents.traverse` | `traversal.traverse` window + opaque cursor |
| `documents.expand` | `expansion.expand_around` on `ev:`/`cit:` IDs |
| `documents.inspect` | Explicit `not_supported` capability error for unimplemented modes (no silent fallback) |
| `citations.resolve` | `cit:` ID → `resolved` (live index) / `stale` (superseded index_version) / `unavailable` |

## Envelope

Every call returns the CapabilityResponseEnvelope shape:

```json
{
  "contract_version": "1.0",
  "capability": "documents.retrieve",
  "request_id": "…",
  "status": "ok|partial|error",
  "payload": {…} | "error": {"code","message","retryable","details"},
  "provenance": {"provider_id","capability","pipeline_revision","generated_at"}
}
```

## Identity & authorization

- Principal is **server-derived** (`request.user` → `principal:user:<pk>`).
- `_FORBIDDEN_PAYLOAD_KEYS` rejects model-supplied `principal`, `user_id`,
  `scopes`, `consent`, `tenant_id`, `session_id`, `is_staff`, … →
  `invalid_request`.
- All data access flows through `DocumentAccessPolicy` + pinned
  `(document_version, index_version)` — capabilities add no new access path.

## IDs (`capabilities/ids.py`)

`doc:<share_id>` · `docver:<share_id>:v<n>` · `idxver:<version_pk>:i<n>` ·
`ev:<share_id>:<hash16>` · `cit:<share_id>:<hash16>` · `sec:<share_id>:<h12>` ·
`col:<slug>` — opaque, stable, parseable server-side only.

## HTTP surface

`POST /api/pwanimate/sara/capabilities/<capability>/` —
`pwanimate/api/sara_capabilities.py`, DRF `IsAuthenticated`, JSON body =
payload, `X-Request-ID`/`X-Correlation-ID` headers propagated. Disabled flag →
503 `unavailable`. This is the local integration endpoint RAG-I02-B consumes.

## Fixtures

Contract-shaped request/response fixtures used by the test suite live in
`pwanimate/tests/test_rag_i02a.py` (`CapabilityTestCase`); a standalone
fixture dump for SARA-C02 is emitted by the evaluation script (doc 11).
