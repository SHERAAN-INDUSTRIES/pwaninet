# 01 — Retrieval Architecture

## Pipeline

```
SARA capability request (documents.retrieve etc.)
        │
        ▼
SaraCapabilityService.execute()          pwanimate/retrieval/capabilities/service.py
  • envelope (contract_version, request_id, provenance)
  • reject server-derived payload fields (principal, consent, scopes…)
        │
        ▼
HybridRetrievalService.retrieve()        pwanimate/retrieval/hybrid/service.py
  1. resolve_retrieval_scope()           hybrid/scope.py
       DocumentAccessPolicy.authorized_documents(user)
       ∩ scope kind (explicit/academic_unit/collection/corpus)
       ∩ filters (category, programme, year…)
       → RetrievalScopeResult{document_ids, documents, version_pins, gaps}
  2. doc-first discovery (optional)       hybrid/discovery.py
       cheap per-doc signals: semantic max-chunk, lexical hits,
       title/author/unit/edition + capped personalization
       → top doc set scopes the passage legs
  3. legs                                hybrid/legs.py
       lexical_leg(): FTS (search_vector) + exact-match fallback
       semantic_leg(): pgvector cosine, live index_version, model-pinned
  4. fusion                              hybrid/fusion.py
       RRF(k=60) → dedupe_and_bound (no rigid per-doc cap)
  5. expansion (optional)                hybrid/expansion.py
       ±window neighbors / parent section, item+token budgeted,
       same (doc_version, index_version) only
  6. disclosure re-check + format        RetrievalResult list
  7. coverage + sufficiency              hybrid/sufficiency.py
```

## Module map

| Module | Responsibility |
|---|---|
| `hybrid/scope.py` | Authorized candidate scope, version-pin resolution, chunk queryset |
| `hybrid/legs.py` | Independently testable lexical/semantic legs, safe embed helper |
| `hybrid/fusion.py` | `rrf_fuse`, `dedupe_and_bound`, `FusedHit` |
| `hybrid/discovery.py` | Document-first candidate ranking with bounded personalization |
| `hybrid/expansion.py` | Budgeted hierarchical evidence expansion |
| `hybrid/traversal.py` | Deterministic ordered windows + cursor state |
| `hybrid/cursors.py` | HMAC-signed opaque cursors (`trv`/`ret`/`lst` kinds) |
| `hybrid/sufficiency.py` | Evidence sufficiency / abstention signals |
| `hybrid/service.py` | Orchestration, filters, formatting, budget accounting |
| `capabilities/{ids,serializers,service}.py` | SARA contract IDs, payload serializers, dispatch |
| `api/sara_capabilities.py` | HTTP adapter (`/api/pwanimate/sara/capabilities/<cap>/`) |

## Data flow invariants

1. **Authorization before ranking**: no leg ever sees an unauthorized chunk.
2. **Version pinning**: retrieval/traversal/expansion all pin
   `(document_version_id, index_version)`; legacy chunks use `index_version=0`
   (the live generation until RAG-I01 manifests activate a successor).
3. **Disclosure re-check**: formatted results re-verify chunk → document →
   access policy before returning (revocation during retrieval cannot leak).
4. **Degradation, never fabrication**: embedding failure → lexical-only +
   `degraded=['semantic']` + explicit gap; empty scope → `insufficient`.

## Integration points

- `UnifiedRetrievalService` (legacy path) delegates DOCUMENT+HYBRID to the new
  service when `PWANIMATE_HYBRID_RETRIEVAL_ENABLED=1`; any hybrid exception
  falls back to the legacy merge/dedup path.
- `pwanimate/services/coverage.py::live_index_version` (RAG-I01) supplies the
  live index generation per document version.
