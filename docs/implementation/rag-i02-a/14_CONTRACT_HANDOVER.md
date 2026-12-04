# 14 — Contract Handover (SARA-C02 / RAG-I02-B)

## Status of canonical schemas

SARA-C02 worktrees/schemas are **not present on disk** at implementation time.
Adapters target the SARA-C01 snapshot at
`/home/zayne/projects/Spark/Spark-sara-c01/docs/implementation/sara-c01/schemas/`
(+ `packages/contracts/`). All contract-shaped payloads are produced by
`capabilities/serializers.py` so a schema revision is a serializer change,
not a service change.

## Provided to consumers

- **Local integration endpoint**: `POST /api/pwanimate/sara/capabilities/<cap>/`
  (session-authenticated; envelope responses; `X-Request-ID` propagation).
- **In-process adapter**: `SaraCapabilityService().execute(cap, payload, user,
  request_id=…)` for RAG-I02-B / Spark-side tests without HTTP.
- **Fixtures**: `CapabilityTestCase` in `pwanimate/tests/test_rag_i02a.py`
  exercises every capability with contract-shaped payloads; eval fixtures in
  `docs/implementation/rag-i02-a/experiments/` + `fixtures/corpus_manifest.json`.

## ID namespaces (stable contract)

`doc:` `docver:` `idxver:` `ev:` `cit:` `sec:` `col:` `principal:` `provider:` `app:`
— opaque to clients, server-parseable, versioned by `contract_version: "1.0"`.

## Proposed schema amendments (for SARA-C02 owner)

1. `documents.retrieve` response: add optional `sufficiency` object
   (state/score/unresolved/gaps) — implemented, needs canonical schema slot.
2. `documents.retrieve` evidence items: confirm `origin`, `trust`,
   `provenance{content_hash,source_spans,hash_algorithm,index_version,
   embedding_model}` field names.
3. `documents.traverse`: confirm cursor field name (`next_cursor`) and
   `coverage{processed,pending,failed,fraction}` shape.
4. `citations.resolve`: confirm `status ∈ {resolved, stale, unavailable}`
   enum and `citation` payload on resolved.
5. `documents.inspect`: confirm explicit-error contract for unsupported
   inspect modes (`error.code='not_supported'`).
6. Cursor binding fields are server-internal; contract only needs opacity +
   `invalid_cursor` error code — confirm no client-visible binding required.

## Non-goals / boundaries respected

- No shared-schema edits made (SARA-C02 owns them).
- No Spark harness/context-engine changes.
- RAG-I03 caching/scheduling untouched; `embed_query_safe` is the single
  embedding-call seam where a cache can later be inserted.
