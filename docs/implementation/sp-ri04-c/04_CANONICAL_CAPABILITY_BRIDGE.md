# 04 — Canonical Capability Bridge

## Endpoint

`POST /api/spark/capabilities/<capability>/` →
`SparkCapabilityBridgeView` → `SaraCapabilityService.execute(capability,
payload, user=request.spark_user)`.

Envelope per SARA-C01/C02: `{contract_version, capability, request_id,
status, payload|error, provenance}`. Errors map through
`_ERROR_HTTP` to sanitized `{error:{code,message}}` bodies — no
tracebacks, no internals.

## Contract 2.0 reconciliation (this milestone)

`pwanimate/retrieval/capabilities/serializers.py` + `service.py`:

| Capability | 2.0 behavior |
|---|---|
| `documents.list` | `DocumentReference[]` with `doc:`/`docver:`/`idxver:` pins, real `coverage_state`, fallback to latest version |
| `documents.discover` | candidates `{document, score∈[0,1], signals, matched_units(unit:<pk>), edition}`, `scope_used` echo, ambiguity preserved |
| `documents.resolve` | share_ref/document_id/title targets; ambiguous → candidate list; version pinning |
| `documents.retrieve` | contract `EvidenceBundle`: echoed `scope_used`, `RetrievalCoverage[]`, `Sufficiency` with merged unresolved requirements, budget report, degraded legs surfaced as `ResultGap`s |
| `documents.coverage` | full `CoverageReport` — mutually-exclusive page outcomes, honest `chunking_complete`/`indexing_complete`/`extraction_complete` |
| `documents.structure` | section tree rooted at `/` |
| `documents.traverse` | flat + nested pin handling, contract `TraversalResponse` with signed `cursor`/`next_cursor` |
| `documents.expand` | `DocumentsExpandResponse` — sections, resolved anchors, unresolved refs |
| `documents.inspect` | only `layout` mode from `extraction_snapshot`; `render`/`ocr_region`/`vlm_describe` → explicit `unsupported_inspection` error |
| `citations.resolve` | contract citation + evidence resolution |

Evidence items (`chunk_to_evidence_item`) now carry full provenance:
`origin`, `extraction_method`, `extraction_quality`, `trust`,
`source_spans` in `unicode_codepoints`, `content_hash` = sha256 of the
*delivered* content, and `document_id`/`docver:`/`idxver:` pins.
Unrepresentable chunks return `None` → surfaced as gaps, never
mislabelled. `PROVIDER_PIPELINE='rag-i02-a-v2'`.

## Client-side contract enforcement

`packages/bridge/src/client.ts` validates **every** outbound payload
against `CAPABILITY_REQUEST_SCHEMAS` and every response envelope +
typed payload against `CAPABILITY_RESPONSE_SCHEMAS` before returning
data to callers. Violations → `BridgeError('contract_violation')` —
nothing malformed crosses into Spark.

## Error taxonomy (server → HTTP)

`invalid_request`/`invalid_scope` → 400 · `insufficient_scope`/`forbidden`
→ 403 · `not_found`/`version_unavailable` → 404 · `invalid_cursor` → 400 ·
`ambiguous` → 409 · `unavailable` → 503 · auth failures → 401.
Unsupported capability → 400 `invalid_request`; unsupported inspect
mode → `unsupported_inspection`.

## Verified live (E2E, doc 13)

`documents.list`, `documents.discover`, `documents.retrieve`,
`documents.coverage` exercised over real HTTP against the seeded dev
corpus; all other capabilities covered by the 49-test RAG-I02-A suite
which runs the same service code path.
