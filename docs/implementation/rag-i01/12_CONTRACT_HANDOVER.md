# 12 — Contract Handover (SARA-C01)

## Status

The SARA-C01 interface snapshot was **not found in the repository** at
implementation time (searched `docs/`, `Spark/docs/architecture/rag-r03/`,
and repo roots). Per the brief, SARA-C01 owns shared contract schemas; this
work implements **internal Python types and adapters** designed to map onto
the agreed shapes, and reports required amendments rather than modifying Spark
contracts.

## Internal types exposed for handover

| Internal type | Location | Maps to contract concept |
|---|---|---|
| `DocumentCoverageManifest` | `documents/intelligence/models.py` | Coverage/index-readiness record per `(document_version, index_version)` |
| `ExtractedElement` (+ `source_kind`, `quality`, `confidence`, `bbox`) | `pwanimate/ingestion/types.py` | Typed extracted element with provenance |
| `ChunkData` (`index_version`, `source_offsets`, `embedding_eligible`, overlap metadata) | `pwanimate/ingestion/chunker_v2.py` | Versioned chunk with exact source spans |
| Manifest `state` machine | `pwanimate/services/coverage.py`, `index_lifecycle.py` | Index lifecycle states |

## Fields the contract likely needs (proposed amendments)

1. **Per-page outcome lists** — `blank_pages`, `scanned_pages`, `ocr_pages`
   (with `engine`/`confidence`/`provenance`), `failed_pages`,
   `uncertain_regions`. These are JSON lists of `{page, ...}` — recommend the
   contract formalize a `PageOutcome` union rather than free-form JSON.
2. **Dual completeness** — separate `extraction_*` vs `indexing_*` counters;
   a manifest can be extraction-complete yet indexing-incomplete.
3. **Provenance triple** — `pipeline_version`, `chunking_config_version`,
   `embedding_model`, `tokenizer_revision` per index generation (needed to
   detect mixed-model indexes).
4. **`index_version` on chunks** — retrieval snapshots must pin a single
   `(document_version, index_version)` to avoid mixed generations.
5. **Explicit gap representation** — `complete_with_gaps` terminal state +
   per-element `embedding_eligible=False` reason, so consumers can distinguish
   "fully indexed" from "indexed with recorded holes".

## Adapter guidance

- Manifest → contract read model: serialize the model directly; all outcome
  lists are JSON-safe.
- `ChunkData` → contract chunk: `content`, `chunk_type`, `source_offsets`,
  `metadata.parent_section_key`, `content_sha256`.
- No Spark-native harness, context engine, or retrieval orchestrator was
  modified (per brief).

## Action for SARA-C01 owner

Confirm/amend the five points above against the authoritative interface
snapshot; once available, add a thin serializer in
`pwanimate/services/` (not yet written — intentionally deferred until the
contract is fixed, to avoid guessing wire shapes).
