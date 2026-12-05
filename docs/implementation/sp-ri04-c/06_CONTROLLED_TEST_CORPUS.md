# 06 — Controlled Test Corpus

Three testing modes per the milestone brief. Status of each:

## Mode A — Deterministic synthetic corpus ✅ implemented

Reuses the RAG-I02-A/RAG-R04 frozen synthetic corpus
(`docs/implementation/rag-i02-a/experiments/{seed_corpus.py,
corpus_content.py}`, manifest `fixtures/corpus_manifest.json`):

- **39 documents / 179 chunks**, mathematics + computer science +
  physics + edge cases (OCR-style notes, adversarial, restricted,
  private, ambiguous same-title pairs for resolve testing).
- Seeded into isolated DB `pwaninet_spri04c` via
  `scripts/sp-ri04-c-dev.sh --seed-corpus` (or the seeder directly with
  `DB_NAME=pwaninet_spri04c`).
- Embeddings produced by the real `spark_vector` service
  (`multilingual-e5-base` on `127.0.0.1:18100`) through
  `SelfHostedEmbeddingProvider`; oversized/failed batches recorded as
  explicit gaps, never silently skipped.
- Enrollments created for `rag_i02a_student_a/b` (SMA B203, SCS B207) —
  private/restricted docs remain authorization-gated for cross-user
  tests.

Verified: `documents.list` returned all 39 authorized docs with contract
2.0 pins; `documents.discover`/`retrieve`/`coverage` exercised live.

## Mode B — Controlled academic corpus ⚠️ path ready, founder action needed

Requirements: legitimately available, founder-approved math/CS
documents — structured textbook-equivalent, lecture notes, equations,
tables/diagrams, a scan, multiple editions for ambiguity.

**Blocker**: no founder-approved document files were present in the
worktree or provided. The ingestion path is identical to Mode A
(`Document`/`DocumentVersion`/`DocumentFile` + extraction pipeline +
`DocumentAcademicUnit` links); any approved files dropped into the dev
media store and registered through the normal upload flow will flow
through the same bridge with no code changes.

**Founder action required**: place approved files under the dev
instance's document storage (or upload via the Vasto UI on the dev
server), tag them to SMA B203/SCS B207, then re-run the seeder's
post-steps or trigger the standard indexing pipeline. Sanitized
fixtures only — no copyrighted downloads.

## Mode C — Authorized Vasto development account ⚠️ path proven, real account pending

A dedicated dev account path is proven end-to-end: `sp_ri04c_student`
was created by `scripts/sp_ri04c_dev_seed.py`, enrolled in SMA B203 +
SCS B207, logged in through the real CSRF→session→delegation flow, and
received only its own authorized data.

**Founder action required**: point `VASTO_BASE_URL` at a dev instance
holding a founder-approved account's real enrollments/documents and run
`spark vasto login` with those credentials. No artificial grants were
made; enrollment records were not altered beyond the synthetic dev
account.

## Isolation guarantees

- Dev DB `pwaninet_spri04c` is separate from `pwaninet_db` (shared dev)
  and all `pwaninet_ragi*`/`spri04d` databases.
- `edge_private_notes` / `edge_restricted_compendium` docs verify
  private-document isolation through `DocumentAccessPolicy`.
- No production database touched; no corpus-wide reindex.
