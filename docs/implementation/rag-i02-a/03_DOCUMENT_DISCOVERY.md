# 03 — Document Discovery

`hybrid/discovery.py::discover_documents(scope, query, limit, chunk_scores,
lexical_doc_hits, user)` ranks **authorized documents** before passage-level
legs run (doc-first mode, the RAG-R04 strongest variant).

## Signals

| Signal | Source | Weight role |
|---|---|---|
| `semantic` | max chunk cosine per doc (from leg aggregation) | relevance |
| `lexical` | FTS hit mass per doc | relevance |
| `title_exact` | query substring in title | relevance |
| `title_token_overlap` | token Jaccard-ish overlap | relevance |
| `author_match` | uploader/author name tokens (≥4 chars) | relevance |
| `unit_mentioned` | academic-unit names matching query tokens | relevance |
| `edition` | `v<n>`/`<n>ed` detection — surfaced, not auto-selected | ambiguity aid |
| `personalization` | own upload +0.03, saved +0.04, enrolled unit +0.02 | **capped ≤0.05 total** |

Composite = `0.45·semantic + 0.35·lexical + title/author/unit terms +
personalization`, normalized; personalization is additive-capped so it can
never override relevance (replaces the rejected arbitrary 2% lexical weighting
and the unbounded boost patterns RAG-R04 flagged).

## Contract surface

- `documents.discover` returns `DocumentCandidate` records serialized with
  `document_id`/`document_version_id`/`index_version_id`, matched signals,
  `ambiguous` flag, and edition hint.
- **Ambiguity**: near-tied top candidates (same normalized title or score
  within ε) set `ambiguous=true`; the adapter never silently picks an edition —
  `documents.resolve` returns `candidates[]` for the caller/orchestrator to
  disambiguate.
- **Missing metadata**: documents with no academic-unit/author metadata still
  compete on title/lexical/semantic signals — nothing is permanently excluded
  for absent metadata (only `unit_mentioned`/`author_match` simply score 0).

## Session/attachment/bookmark signals

Personalization inputs (`_personalization_sets`) read the caller's own uploads
and saved collections; active-session document and attachment/bookmark signals
are accepted via `scope`/filters at the capability layer and folded into the
same capped personalization bucket — they improve ranking within the cap and
cannot exceed it.

## Tests

- `DiscoveryTestCase.test_title_match_ranks` — title match outranks unrelated.
- `test_personalization_bounded` — personalization ≤ 0.05 even when relevance
  signals are absent.
- `test_ambiguity_flagged` — duplicate titles flagged ambiguous.
- `CapabilityTestCase.test_discover_candidates`, `test_resolve_title_ambiguous`.
