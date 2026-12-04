# 03 — Structured Academic Extraction

## Types (`pwanimate/ingestion/types.py` — additive)

New `ElementType` values (existing values untouched):

`LIST`, `EQUATION`, `DERIVATION`, `FIGURE`, `CAPTION`, `FOOTNOTE`,
`DEFINITION`, `THEOREM`, `PROOF`, `EXAMPLE`, `EXERCISE`, `QUESTION`, `UNKNOWN`.

`ExtractedElement` gains optional fields (all backward-compatible, `to_dict`/
`from_dict` round-trip):

- `source_kind` — `SourceKind` enum (`NATIVE_TEXT`, `OCR`, `HYBRID`, …)
- `quality` — `ExtractionQuality` enum (`GOOD`, `LOW_TEXT`, `SCANNED`,
  `FAILED`, `UNCERTAIN`)
- `confidence` — float where the engine provides one
- `bbox` — page-region coordinates where available

## Classification (`pwanimate/ingestion/classify.py` — new)

Heuristic, conservative classifier mapping extracted text → academic element
type (heading levels, list markers, `$…$`/`\[…\]`/Unicode-math patterns for
equations, "Figure/Table N:" captions, "Theorem/Proof/Example/Exercise"
markers, derivation arrows, code fences). Anything ambiguous →
`PARAGRAPH`/`UNKNOWN` with `quality=UNCERTAIN`. **No fabrication**: an element
is only typed when the source text supports it; OCR is never invented for
missing content.

## Extractor upgrades

- **PDF** (`extractors/pdf.py`): per-page text-yield statistics
  (chars, text blocks, image blocks, drawings), scan/low-text detection →
  selective OCR routing (see doc 04), element typing via `classify_element_text`,
  page numbers + bboxes propagated into element metadata.
- **DOCX** (`extractors/docx.py`): heading styles → heading hierarchy; list
  styles → `LIST`; tables → `TABLE`; preserved `source_kind=NATIVE_TEXT`.
- **PPTX** (`extractors/pptx.py`): slide-level provenance; shape text typed.
- **Text** (`extractors/text.py`): unchanged path, provenance stamped.

## Hierarchy & provenance

- Chapter/section hierarchy maintained via heading stack →
  `parent_section_key` in element/chunk metadata (chunker propagates it into
  `ChunkData.metadata['parent_section_key']`).
- Original extracted content is stored **independently** of normalized
  retrieval representations: `DocumentChunk.content` keeps the exact extracted
  span; `search_vector` is a separate generated column; embedding input is
  built at embed time from content + recorded prefixes.
- Every chunk carries `source_offsets` (element index, page, char offsets)
  enabling exact reconstruction of what was indexed from what was extracted.

## Tests

`ChunkerV2TestCase.test_hierarchy_propagated`, extractor-level tests in
`test_rag_i01.py` cover typed elements, page provenance, and that math/code
content round-trips byte-exact.
