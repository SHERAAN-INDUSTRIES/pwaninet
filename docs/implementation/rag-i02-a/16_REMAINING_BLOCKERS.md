# 16 — Remaining Blockers

1. **SARA-C02 canonical schemas absent on disk.** Adapters implement the
   SARA-C01 snapshot; conformance to the final C02 schema set is pending.
   Mitigation: all serialization isolated in `capabilities/serializers.py`;
   6 proposed amendments listed in doc 14.

2. **RAG-R04 corpus seeding differences.** The synthetic corpus was seeded
   into `pwaninet_ragi02a` with units/enrollments recreated locally
   (`SMA B203`, `SCS B207`). Baseline numbers came from RAG-R04's own DB;
   absolute metric deltas carry environment noise — comparisons are
   directional, per-category regressions are the reliable signal.

3. **HNSW not evaluated.** Deferred per brief until corpus-size/latency
   measurements justify; exact cosine is the correctness baseline. Trigger:
   doc 12 latency at target corpus scale.

4. **`documents.inspect` unsupported modes.** Returns explicit capability
   errors; actual VLM/page inspection is out of scope for I02-A.

5. **Adaptive widening thresholds.** Sufficiency signals are implemented but
   the widen/narrow decision policy belongs to Spark's orchestrator; initial
   thresholds need calibration on the dev split (not held-out).

6. **Production migration/ops.** None required — retrieval layer is additive;
   `PWANIMATE_HYBRID_RETRIEVAL_ENABLED=0` is the rollback switch. No corpus
   re-index, push, merge, or deploy performed (founder approval required).

7. **Test runtime.** `test_rag_i02a` is slow (~20+ min) because scope
   resolution exercises real authorization + FTS/pgvector on Postgres;
   acceptable for CI batching, noted for scheduling.
