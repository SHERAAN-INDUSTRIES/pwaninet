# 14 — Remaining Blockers

## Founder actions required

1. **Mode B corpus** — supply legitimately available, founder-approved
   mathematics/CS documents (structured text, equations, tables/diagrams,
   a scan, multiple editions). Upload through the normal Vasto flow on a
   dev instance tagged to the relevant units. No unauthorized downloads
   were used; none should be.
2. **Mode C account** — designate the founder-approved development
   account and the dev instance holding its real enrollments/documents;
   then `spark vasto login` with those credentials. The synthetic
   `sp_ri04c_student` path is proven but is not a substitute.

## Known limitations (documented, not blocking)

- `coverage_state: "unknown"` for documents lacking
  `DocumentCoverageManifest` rows (all synthetic seeds). Real ingestion
  writes manifests; the contract reports `unknown` honestly.
- `documents.inspect` supports only `layout`; `render`, `ocr_region`,
  `vlm_describe` return explicit `unsupported_inspection` — no VLM
  inspection exists to pretend otherwise.
- `academic textbooks` has no authoritative prescribed designation →
  candidates + uncertainty only.
- Delegation jti registry uses the `sparkbridge` cache: Redis when
  `REDIS_URL` is configured, per-process locmem otherwise (single-process
  dev OK; multi-process dev/prod needs Redis).
- `@spark/bridge` is on the global workspace allowlist (same as
  config/contracts) — acceptable for dev; tighten per-package if the
  boundary policy is revised.
- Spark CLI `vasto` commands live in `apps/cli`; packaging as a `spark`
  binary is unchanged legacy scope.

## Coordination notes

- Agent 2 (evidence invalidation): bridge introduces no new evidence
  stores; `ev:` ids are content-hash-derived and resolve through the
  existing capability path.
- Agent 4 (cache): only new cache usage is the `sparkbridge` jti
  registry (`pwaninet:sparkbridge` prefix); TTL-bounded, revocation-safe.
