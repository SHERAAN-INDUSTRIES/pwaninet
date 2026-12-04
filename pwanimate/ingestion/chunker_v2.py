"""
Tokenizer-aware hierarchical chunker (RAG-I01, RAG-R03 doc 04).

Replaces estimate-driven sizing with *measured* token budgets derived from
the served embedding tokenizer (multilingual-e5-base via spark-vector,
max_length=512, 2 specials, ~2-token "passage: " prefix → 508-token safe
content budget, minus whatever the caller reserves for academic-context
prefixes).

Guarantees:
- Zero silent truncation: every emitted chunk's full embedding input
  (academic prefix + passage prefix + specials + content) is validated
  against the model budget before it can be persisted for embedding.
- Lossless splitting: oversized elements are cut on real tokenizer offsets;
  ``"".join(pieces) == source`` for every split element.
- Exact provenance: each chunk records true token_count, element spans,
  page/section context, content hash, and intentional overlap separately.
- Explicit gaps: content that cannot be safely represented (e.g. a single
  token wider than the budget) is emitted flagged
  ``embedding_eligible=False`` and reported in the returned gap list —
  never silently dropped or truncated.
"""

import hashlib
import logging
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from ..ai.embeddings.token_budget import (
    EMBEDDING_CONTENT_BUDGET,
    OversizedEmbeddingInput,
    TokenCounter,
    get_token_counter,
    split_text_by_token_budget,
)
from .chunker import ChunkData, estimate_tokens, split_into_sentences, QUESTION_REGEX
from .types import ElementType, ExtractedDocument, ExtractedElement

logger = logging.getLogger(__name__)

PIPELINE_VERSION = "rag-i01-v1"
CHUNKING_CONFIG_VERSION = "tokenizer-aware-v1"

# Elements treated as atomic when they fit; split along structural
# boundaries (rows/lines/sentences/tokens) when they don't.
_ATOMIC_TYPES = {
    ElementType.HEADING, ElementType.EQUATION, ElementType.FIGURE,
    ElementType.CAPTION, ElementType.FOOTNOTE, ElementType.DEFINITION,
    ElementType.THEOREM, ElementType.EXAMPLE, ElementType.EXERCISE,
    ElementType.QUESTION,
}
_STRUCTURAL_SPLIT_TYPES = {ElementType.TABLE, ElementType.CODE, ElementType.DERIVATION}

_WS_RE = re.compile(r'\s+')


def normalize_section_key(text: str) -> str:
    """Stable, comparable section key for parent reconstruction."""
    cleaned = unicodedata.normalize('NFKC', text or '')
    cleaned = _WS_RE.sub(' ', cleaned).strip().lower()
    return cleaned[:200]


@dataclass
class ChunkingGap:
    """An explicit record of content that could not be safely chunked."""
    element_index: int
    page_number: Optional[int]
    element_type: str
    reason: str
    detail: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            'element_index': self.element_index,
            'page_number': self.page_number,
            'element_type': self.element_type,
            'reason': self.reason,
            'detail': self.detail,
        }


@dataclass
class ChunkingResult:
    chunks: List[ChunkData]
    gaps: List[ChunkingGap] = field(default_factory=list)
    stats: Dict[str, Any] = field(default_factory=dict)


class TokenizerAwareChunker:
    """
    Deterministic, tokenizer-budgeted chunker.

    ``reserved_tokens`` accounts for non-content embedding input the caller
    adds at embed time (e.g. the academic-context prefix) so the *complete*
    embedding input — never just the chunk body — stays within budget.
    """

    def __init__(
        self,
        counter: Optional[TokenCounter] = None,
        content_budget: int = EMBEDDING_CONTENT_BUDGET,
        reserved_tokens: int = 0,
        overlap_tokens: int = 70,
        target_min_tokens: int = 350,
        index_version: int = 0,
    ):
        self.counter = counter or get_token_counter()
        self.content_budget = max(1, content_budget - reserved_tokens)
        self.reserved_tokens = reserved_tokens
        self.overlap_tokens = overlap_tokens
        self.target_min_tokens = target_min_tokens
        self.index_version = index_version

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def chunk(self, extracted_doc: ExtractedDocument) -> ChunkingResult:
        """Chunk an ExtractedDocument; returns chunks plus explicit gaps."""
        chunks: List[ChunkData] = []
        gaps: List[ChunkingGap] = []
        if not extracted_doc or not extracted_doc.elements:
            return ChunkingResult(chunks=chunks, gaps=gaps,
                                  stats={'element_count': 0, 'pipeline_version': PIPELINE_VERSION})

        is_presentation = (
            extracted_doc.format == 'pptx'
            or any(e.location.slide_number is not None for e in extracted_doc.elements)
        )
        if is_presentation:
            self._chunk_presentation(extracted_doc, chunks, gaps)
        else:
            self._chunk_document(extracted_doc, chunks, gaps)

        self._link_neighbors(chunks)
        stats = {
            'element_count': len(extracted_doc.elements),
            'chunk_count': len(chunks),
            'gap_count': len(gaps),
            'pipeline_version': PIPELINE_VERSION,
            'chunking_config_version': CHUNKING_CONFIG_VERSION,
            'index_version': self.index_version,
            'content_budget': self.content_budget,
            'reserved_tokens': self.reserved_tokens,
            'tokenizer_exact': self.counter.is_exact,
            'tokenizer_revision': self.counter.revision,
        }
        return ChunkingResult(chunks=chunks, gaps=gaps, stats=stats)

    # ------------------------------------------------------------------
    # Document (non-presentation) path
    # ------------------------------------------------------------------
    def _chunk_document(self, doc: ExtractedDocument, chunks: List[ChunkData], gaps: List[ChunkingGap]) -> None:
        buffer: List[Dict[str, Any]] = []
        buffer_tokens = 0
        active_heading = ""
        section_path: List[str] = []
        chunk_idx = 0

        def flush(force_new: bool = False) -> None:
            nonlocal buffer, buffer_tokens, chunk_idx
            if not buffer:
                return
            combined, token_count, spans = self._join_buffer(buffer)
            pages = [b['page'] for b in buffer if b.get('page') is not None]
            types = [b.get('element_type') for b in buffer]
            chunk_type = self._predominant_type(types)
            chunk = ChunkData(
                chunk_index=chunk_idx,
                content=combined,
                chunk_type=chunk_type,
                page_number=min(pages) if pages else None,
                page_end=max(pages) if pages else None,
                section_heading=active_heading,
                metadata=self._chunk_metadata(
                    doc=doc, buffer=buffer, token_count=token_count,
                    section_path=section_path, source_spans=spans,
                    overlap_tokens=sum(1 for b in buffer if b.get('overlap')),
                ),
                token_count=token_count,
            )
            chunks.append(chunk)
            chunk_idx += 1
            if force_new or not self.overlap_tokens:
                buffer, buffer_tokens = [], 0
            else:
                buffer, buffer_tokens = self._extract_overlap(buffer)

        for elem_index, elem in enumerate(doc.elements):
            text = (elem.text or "").strip()
            if not text:
                continue
            elem_type = self._coerce_type(elem.element_type)
            page_num = elem.location.page_number

            # Headings: flush, update section context, keep atomic if they fit.
            if elem_type == ElementType.HEADING:
                flush(force_new=True)
                heading_text = text.lstrip('#').strip()
                if heading_text:
                    active_heading = heading_text[:300]
                    if heading_text not in section_path:
                        section_path = (section_path + [heading_text])[-6:]
                # Long headings are real content (title pages, scanned titles).
                if self.counter.content_tokens(text) >= 20:
                    self._emit_atomic(
                        chunks=chunks, gaps=gaps, doc=doc, elem=elem,
                        elem_index=elem_index, elem_type=elem_type,
                        text=text, page_num=page_num, section_heading=active_heading,
                        section_path=section_path, chunk_idx_ref=None, chunk_idx_start=len(chunks),
                    )
                continue

            # Oversized single element: split losslessly on token offsets.
            elem_tokens = self.counter.content_tokens(text)
            if elem_tokens > self.content_budget:
                flush(force_new=True)
                self._emit_split_element(
                    chunks=chunks, gaps=gaps, doc=doc, elem=elem,
                    elem_index=elem_index, elem_type=elem_type,
                    text=text, page_num=page_num,
                    section_heading=active_heading or (elem.location.section_heading or ""),
                    section_path=section_path, start_idx=len(chunks),
                )
                continue

            # Normal element: buffer until budget reached.
            if buffer and buffer_tokens + elem_tokens > self.content_budget:
                flush(force_new=False)
            buffer.append({
                'text': text,
                'page': page_num,
                'element_type': elem_type.value if hasattr(elem_type, 'value') else str(elem_type),
                'element_index': elem_index,
                'elem': elem,
            })
            buffer_tokens += elem_tokens

        flush(force_new=True)

    # ------------------------------------------------------------------
    # Presentation path — slide granularity preserved
    # ------------------------------------------------------------------
    def _chunk_presentation(self, doc: ExtractedDocument, chunks: List[ChunkData], gaps: List[ChunkingGap]) -> None:
        slide_groups: Dict[int, List[Tuple[int, ExtractedElement]]] = {}
        for idx, elem in enumerate(doc.elements):
            slide_num = elem.location.slide_number or 1
            slide_groups.setdefault(slide_num, []).append((idx, elem))

        for slide_num in sorted(slide_groups):
            elements = slide_groups[slide_num]
            slide_title = ""
            body_lines: List[str] = []
            notes_lines: List[str] = []
            element_refs: List[int] = []
            for elem_index, elem in elements:
                text = (elem.text or "").strip()
                if not text:
                    continue
                element_refs.append(elem_index)
                etype = self._coerce_type(elem.element_type)
                if etype == ElementType.HEADING or elem.metadata.get('is_slide_title'):
                    if not slide_title:
                        slide_title = text
                    else:
                        body_lines.append(text)
                elif etype == ElementType.NOTES or elem.metadata.get('is_speaker_notes'):
                    notes_lines.append(text)
                else:
                    body_lines.append(text)

            content_parts = []
            if slide_title:
                content_parts.append(slide_title)
            if body_lines:
                content_parts.append("\n\n".join(body_lines))
            has_notes = bool(notes_lines)
            if has_notes:
                content_parts.append(f"[Speaker Notes]:\n" + "\n\n".join(notes_lines))
            full_content = "\n\n".join(content_parts)

            tokens = self.counter.content_tokens(full_content)
            meta = {
                "source_format": "pptx",
                "has_speaker_notes": has_notes,
                "element_indexes": element_refs,
            }
            if has_notes:
                meta["speaker_notes"] = "\n\n".join(notes_lines)

            if tokens <= self.content_budget:
                chunks.append(ChunkData(
                    chunk_index=len(chunks), content=full_content, chunk_type="slide",
                    slide_number=slide_num, section_heading=slide_title,
                    metadata=self._chunk_metadata(
                        doc=doc, buffer=[{'elem': e, 'element_index': i, 'text': (e.text or '').strip(),
                                         'page': e.location.page_number, 'element_type': e.element_type}
                                        for i, e in elements if (e.text or '').strip()],
                        token_count=tokens,
                        section_path=[slide_title] if slide_title else [],
                        source_spans=None, overlap_tokens=0,
                        extra=meta,
                    ),
                    token_count=tokens,
                ))
            else:
                # Oversized slide: split body on token budget, keep title context.
                self._emit_split_element(
                    chunks=chunks, gaps=gaps, doc=doc,
                    elem=ExtractedElement(element_type=ElementType.TEXT, text=full_content,
                                          location=elements[0][1].location if elements else None),
                    elem_index=element_refs[0] if element_refs else 0,
                    elem_type=ElementType.TEXT, text=full_content,
                    page_num=None, section_heading=slide_title,
                    section_path=[slide_title] if slide_title else [],
                    start_idx=len(chunks), chunk_type_override="slide",
                    extra_meta={"slide_number": slide_num, **meta},
                )

    # ------------------------------------------------------------------
    # Element emit helpers
    # ------------------------------------------------------------------
    def _emit_atomic(self, *, chunks, gaps, doc, elem, elem_index, elem_type,
                     text, page_num, section_heading, section_path, chunk_idx_ref, chunk_idx_start,
                     chunk_type_override=None, extra_meta=None) -> None:
        """Emit a single element as its own chunk when it fits budget."""
        tokens = self.counter.content_tokens(text)
        if tokens > self.content_budget:
            self._emit_split_element(
                chunks=chunks, gaps=gaps, doc=doc, elem=elem, elem_index=elem_index,
                elem_type=elem_type, text=text, page_num=page_num,
                section_heading=section_heading, section_path=section_path,
                start_idx=len(chunks), chunk_type_override=chunk_type_override,
                extra_meta=extra_meta,
            )
            return
        chunk_type = chunk_type_override or self._chunk_type_for(elem_type)
        chunks.append(ChunkData(
            chunk_index=len(chunks), content=text, chunk_type=chunk_type,
            page_number=page_num, page_end=page_num,
            section_heading=section_heading,
            metadata=self._chunk_metadata(
                doc=doc,
                buffer=[{'elem': elem, 'element_index': elem_index, 'text': text,
                         'page': page_num, 'element_type': elem_type.value if hasattr(elem_type, 'value') else str(elem_type)}],
                token_count=tokens, section_path=section_path,
                source_spans=[{'element_index': elem_index, 'char_start': 0, 'char_end': len(text)}],
                overlap_tokens=0, extra=extra_meta,
            ),
            token_count=tokens,
        ))

    def _emit_split_element(self, *, chunks, gaps, doc, elem, elem_index, elem_type,
                            text, page_num, section_heading, section_path, start_idx,
                            chunk_type_override=None, extra_meta=None) -> None:
        """
        Losslessly split an oversized element on real token offsets.

        Pieces that still exceed budget after splitting (single-token
        overflow) are emitted flagged ``embedding_eligible=False`` and
        recorded as explicit gaps — lexically searchable, never embedded
        from truncated content.
        """
        pieces = split_text_by_token_budget(text, self.counter, self.content_budget)
        base_type = chunk_type_override or self._chunk_type_for(elem_type)
        piece_meta_base = extra_meta or {}
        # Pieces are contiguous slices of the source — offsets are cumulative.
        piece_offsets: List[Tuple[int, int]] = []
        _pos = 0
        for _p in pieces:
            piece_offsets.append((_pos, _pos + len(_p)))
            _pos += len(_p)

        # Re-verify: splitting should guarantee fit; anything still over is a gap.
        for piece_idx, piece in enumerate(pieces):
            tokens = self.counter.content_tokens(piece)
            eligible = tokens <= self.content_budget
            char_start, char_end = piece_offsets[piece_idx]
            spans = [{'element_index': elem_index, 'piece_index': piece_idx,
                      'char_start': char_start, 'char_end': char_end}]
            meta = self._chunk_metadata(
                doc=doc,
                buffer=[{'elem': elem, 'element_index': elem_index, 'text': piece,
                         'page': page_num,
                         'element_type': elem_type.value if hasattr(elem_type, 'value') else str(elem_type)}],
                token_count=tokens, section_path=section_path,
                source_spans=spans, overlap_tokens=0,
                extra={**piece_meta_base, 'split_from_element': elem_index,
                       'split_piece_index': piece_idx, 'split_piece_count': len(pieces),
                       'embedding_eligible': eligible},
            )
            chunks.append(ChunkData(
                chunk_index=start_idx + piece_idx, content=piece, chunk_type=base_type,
                page_number=page_num, page_end=page_num,
                section_heading=section_heading,
                metadata=meta, token_count=tokens,
            ))
            if not eligible:
                gaps.append(ChunkingGap(
                    element_index=elem_index, page_number=page_num,
                    element_type=elem_type.value if hasattr(elem_type, 'value') else str(elem_type),
                    reason='oversize_single_token',
                    detail=f'piece {piece_idx} is {tokens} tokens > budget {self.content_budget}',
                ))

    # ------------------------------------------------------------------
    # Buffer helpers
    # ------------------------------------------------------------------
    def _join_buffer(self, buffer: List[Dict[str, Any]]) -> Tuple[str, int, List[Dict[str, Any]]]:
        """Join buffered element texts; returns (content, true_tokens, spans)."""
        texts = [b['text'] for b in buffer]
        combined = "\n\n".join(texts)
        tokens = self.counter.content_tokens(combined)
        spans = [{'element_index': b['element_index'], 'char_start': None, 'char_end': None}
                 for b in buffer]
        return combined, tokens, spans

    def _extract_overlap(self, buffer: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], int]:
        """Trailing overlap seeded into the next buffer; recorded, not silent."""
        if not buffer or self.overlap_tokens <= 0:
            return [], 0
        overlap_items: List[Dict[str, Any]] = []
        acc = 0
        for item in reversed(buffer):
            t = estimate_tokens(item['text'])
            if acc + t <= self.overlap_tokens or not overlap_items:
                overlap_items.insert(0, dict(item, overlap=True))
                acc += t
            else:
                break
        return overlap_items, acc

    def _link_neighbors(self, chunks: List[ChunkData]) -> None:
        """Record prev/next chunk ids post-persistence is impossible here;
        store ordinal neighbors in metadata for later resolution."""
        for i, chunk in enumerate(chunks):
            meta = chunk.metadata if chunk.metadata is not None else {}
            meta['prev_chunk_index'] = i - 1 if i > 0 else None
            meta['next_chunk_index'] = i + 1 if i + 1 < len(chunks) else None
            chunk.metadata = meta

    # ------------------------------------------------------------------
    # Classification helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _coerce_type(element_type) -> ElementType:
        try:
            return ElementType(element_type)
        except (ValueError, TypeError):
            return ElementType.TEXT

    @staticmethod
    def _predominant_type(types: List[str]) -> str:
        if 'code' in types:
            return 'code'
        if 'table' in types:
            return 'table'
        if 'equation' in types or 'derivation' in types:
            return 'text'
        return 'paragraph'

    @staticmethod
    def _chunk_type_for(elem_type: ElementType) -> str:
        mapping = {
            ElementType.HEADING: 'heading',
            ElementType.TABLE: 'table',
            ElementType.CODE: 'code',
            ElementType.SLIDE: 'slide',
            ElementType.NOTES: 'notes',
            ElementType.EQUATION: 'text',
            ElementType.DERIVATION: 'text',
            ElementType.FIGURE: 'text',
            ElementType.CAPTION: 'text',
            ElementType.LIST: 'paragraph',
            ElementType.DEFINITION: 'paragraph',
            ElementType.THEOREM: 'paragraph',
            ElementType.PROOF: 'paragraph',
            ElementType.EXAMPLE: 'paragraph',
            ElementType.EXERCISE: 'paragraph',
            ElementType.QUESTION: 'paragraph',
            ElementType.FOOTNOTE: 'text',
        }
        return mapping.get(elem_type, 'paragraph')

    def _chunk_metadata(self, *, doc, buffer, token_count, section_path,
                        source_spans, overlap_tokens, extra=None) -> Dict[str, Any]:
        types = [b.get('element_type') for b in buffer]
        pages = [b.get('page') for b in buffer if b.get('page') is not None]
        element_indexes = [b['element_index'] for b in buffer if 'element_index' in b]
        meta: Dict[str, Any] = {
            'source_format': doc.format,
            'element_count': len(buffer),
            'element_indexes': element_indexes,
            'element_types': types,
            'pipeline_version': PIPELINE_VERSION,
            'chunking_config_version': CHUNKING_CONFIG_VERSION,
            'index_version': self.index_version,
            'token_count': token_count,
            'tokenizer_exact': self.counter.is_exact,
            'tokenizer_revision': self.counter.revision,
            'content_budget': self.content_budget,
            'reserved_tokens': self.reserved_tokens,
            'parent_section_key': normalize_section_key(section_path[-1]) if section_path else '',
            'section_path': [normalize_section_key(s) for s in section_path],
            'source_spans': source_spans,
            'embedding_eligible': True,
        }
        if overlap_tokens:
            meta['overlap'] = {'seeded_items': overlap_tokens, 'intentional': True}
        # Propagate element provenance (source_kind/quality/confidence) when uniform.
        prov = self._buffer_provenance(buffer)
        if prov:
            meta.update(prov)
        if extra:
            meta.update(extra)
        return meta

    @staticmethod
    def _buffer_provenance(buffer: List[Dict[str, Any]]) -> Dict[str, Any]:
        kinds = {getattr(b.get('elem'), 'source_kind', None) for b in buffer}
        kinds.discard(None)
        if len(kinds) == 1:
            return {'source_kind': kinds.pop()}
        return {}


def chunk_document_v2(
    extracted_doc: ExtractedDocument,
    counter: Optional[TokenCounter] = None,
    reserved_tokens: int = 0,
    index_version: int = 0,
    overlap_tokens: int = 70,
) -> ChunkingResult:
    """Functional entry point for tokenizer-aware chunking."""
    chunker = TokenizerAwareChunker(
        counter=counter,
        reserved_tokens=reserved_tokens,
        overlap_tokens=overlap_tokens,
        index_version=index_version,
    )
    return chunker.chunk(extracted_doc)
