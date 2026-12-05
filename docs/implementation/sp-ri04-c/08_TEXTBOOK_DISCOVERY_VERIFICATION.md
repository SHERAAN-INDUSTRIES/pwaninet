# 08 — Textbook Discovery Verification

Request pattern: *"Teach me Linear Algebra using our main course
textbook."*

## What Vasto can authoritatively provide

1. **Enrolled unit** — `academic units`/`profile` returns SMA B203
   "Linear Algebra" for the delegated user.
2. **Associated documents** — `academic documents` returns the
   unit↔document associations filtered by `DocumentAccessPolicy`.
3. **Document metadata** — `documents.discover` returns title, author
   signals, edition hints, document/version/index pins, coverage state.
4. **Structure & coverage** — `documents.structure`, `documents.coverage`,
   `documents.traverse` expose section trees and honest index state.

## What Vasto cannot provide

There is **no authoritative prescribed-textbook designation** in the
data model. Per the brief, the bridge therefore:

- returns `prescribed_textbook_designation: "none"` with an explicit
  `uncertainty` string on `academic textbooks`;
- returns *candidates* only (category `book` + unit association), each
  marked `designation: "candidate"`, `prescribed: false`;
- never ranks a "main" textbook by popularity or similarity alone.

## Verified live

- `vasto academic units` → SMA B203 + SCS B207 enrolled.
- `vasto academic documents` → unit-associated authorized docs with
  `is_primary` flags.
- `vasto academic textbooks` → `{prescribed_textbook_designation:"none",
  uncertainty:"…", candidates:[]}` — honest empty (corpus category is
  `rag_r04`, not `book`).
- `vasto call documents.discover '{"intent":"linear algebra vectors",
  "scope_hint":"enrolled"}'` → ranked candidates with `matched_units:
  ["unit:1"]`, scores, and signal breakdowns — enough for Spark to
  identify the relevant unit and candidate documents, with uncertainty
  preserved.

## Ambiguity handling

The corpus includes same-title pairs (`la_ambiguous_a/b`); `discover`
flags near-equal top scores via `ambiguous`, and `documents.resolve`
returns candidate lists rather than silently picking — both covered by
the RAG-I02-A suite and the live discover call above.
