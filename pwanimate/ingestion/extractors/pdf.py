"""
Page-aware PDF structural extractor using PyMuPDF (fitz).

RAG-I01: native text extraction first, selective OCR for scanned/low-text
pages, per-page coverage stats, typed academic elements, and explicit
uncertainty/gap recording. Original extracted content is preserved in
``ExtractedDocument.metadata['extraction']`` for the coverage manifest.
"""

import os
import re
import logging
from typing import Optional
from .base import BaseDocumentExtractor
from ..types import ExtractedDocument, ExtractedElement, ElementType, LocationMetadata, SourceKind, ExtractionQuality
from ..exceptions import CorruptFileError, EmptyDocumentError, ExtractionError
from ..ocr import analyze_pdf_page, get_ocr_engine, ocr_pdf_page
from ..classify import classify_element_text

logger = logging.getLogger(__name__)

# Heuristic patterns for academic and document headings
HEADING_REGEX = re.compile(
    r'^(?:chapter\s+\d+|section\s+\d+|unit\s+\d+|part\s+[a-z0-9]+|question\s+\d+|q\d+[\.:])',
    re.IGNORECASE
)

# Element types that should NOT be re-classified by the academic classifier
_KEEP_TYPE = {ElementType.HEADING, ElementType.TABLE, ElementType.CODE, ElementType.SLIDE, ElementType.NOTES}


class PDFExtractor(BaseDocumentExtractor):
    """
    Extracts structured elements from PDF files page-by-page,
    preserving page numbers, reading order blocks, and section headings.

    Selective OCR (RAG-I01): pages whose native text layer is absent or
    below threshold but which contain images/drawings are routed to the
    configured OCR engine. Results carry provenance; failures are recorded
    as explicit gaps in ``metadata['ocr_gaps']`` / ``failed_pages``.
    """

    def __init__(self, max_pages: Optional[int] = None):
        self.max_pages = max_pages

    def extract(self, file_path: str, filename: Optional[str] = None,
                ocr_enabled: Optional[bool] = None, ocr_engine=None, **kwargs) -> ExtractedDocument:
        if not file_path or not os.path.isfile(file_path):
            raise CorruptFileError(f"PDF file not found: {file_path}", source_filename=filename or file_path, format="pdf")

        display_name = filename or os.path.basename(file_path)

        try:
            import fitz  # PyMuPDF
        except ImportError as e:
            raise ExtractionError("PyMuPDF (fitz) library is not installed", source_filename=display_name, format="pdf") from e

        if ocr_enabled is None:
            try:
                from django.conf import settings
                ocr_enabled = bool(getattr(settings, 'PWANIMATE_DOCUMENT_OCR_ENABLED', True))
            except Exception:
                ocr_enabled = True
        engine = ocr_engine or (get_ocr_engine() if ocr_enabled else None)

        doc = None
        elements = []
        current_section = None
        page_stats = []
        blank_pages = []
        scanned_pages = []
        ocr_pages = []
        failed_pages = []
        uncertain_regions = []
        ocr_gaps = []

        try:
            try:
                doc = fitz.open(file_path)
            except Exception as e:
                raise CorruptFileError(f"Cannot open PDF document: {e}", source_filename=display_name, format="pdf") from e

            total_pages = len(doc)
            if total_pages == 0:
                raise EmptyDocumentError(f"PDF document contains 0 pages: {display_name}", source_filename=display_name, format="pdf")

            limit = min(total_pages, self.max_pages) if self.max_pages else total_pages

            for page_idx in range(limit):
                page_num = page_idx + 1
                page = doc[page_idx]
                page_element_start = len(elements)

                try:
                    stats = analyze_pdf_page(page)
                except Exception as exc:  # noqa: BLE001
                    failed_pages.append({'page': page_num, 'error': f'stats_failed: {exc}'})
                    stats = None

                blocks = []
                try:
                    blocks = page.get_text("blocks") or []
                except Exception as exc:  # noqa: BLE001
                    failed_pages.append({'page': page_num, 'error': f'text_extraction_failed: {exc}'})

                native_chars = 0
                page_size = []
                try:
                    _rect = page.rect
                    page_size = [round(_rect.width, 2), round(_rect.height, 2)]
                except Exception:
                    page_size = []
                for block_idx, block in enumerate(blocks):
                    # block format: (x0, y0, x1, y1, text, block_no, block_type)
                    if len(block) >= 7 and block[6] != 0:
                        continue  # Skip image/non-text blocks

                    raw_text = block[4] if len(block) > 4 else ""
                    text = raw_text.replace('\x00', '').strip()
                    if not text:
                        continue
                    native_chars += len(text)

                    # Heuristic heading detection
                    is_heading = False
                    first_line = text.split('\n')[0].strip()
                    if (
                        HEADING_REGEX.match(first_line) or
                        (len(text) < 100 and (text.isupper() or text.istitle()) and not text.endswith('.'))
                    ):
                        is_heading = True
                        current_section = first_line[:120]

                    elem_type = ElementType.HEADING if is_heading else ElementType.PARAGRAPH
                    if elem_type != ElementType.HEADING:
                        elem_type = classify_element_text(text, elem_type)

                    bbox = [round(coord, 2) for coord in block[:4]] if len(block) >= 4 else []

                    elements.append(
                        ExtractedElement(
                            element_type=elem_type,
                            text=text,
                            location=LocationMetadata(
                                page_number=page_num,
                                block_index=block_idx,
                                section_heading=current_section,
                                extra={"bbox": bbox}
                            ),
                            metadata={"char_count": len(text)},
                            source_kind=SourceKind.NATIVE_TEXT,
                            quality=ExtractionQuality.VERIFIED,
                            confidence=1.0,
                            bbox={"x0": bbox[0], "y0": bbox[1], "x1": bbox[2], "y1": bbox[3]} if len(bbox) == 4 else None,
                        )
                    )

                # --- Page classification + selective OCR ---
                if stats is not None:
                    page_stats.append({
                        'page': page_num,
                        'char_count': stats.char_count,
                        'text_blocks': stats.text_block_count,
                        'image_blocks': stats.image_block_count,
                        'drawings': stats.drawing_count,
                        'page_size': page_size,
                    })
                    if stats.looks_blank:
                        blank_pages.append(page_num)
                    elif stats.is_scan_candidate:
                        scanned_pages.append(page_num)

                # OCR is selective: only scanned / low-text pages with visual
                # content are routed; native text always wins when sufficient.
                needs_ocr = stats is not None and stats.is_scan_candidate

                if needs_ocr:
                    if engine is None or not engine.is_available():
                        reason = 'ocr_engine_unavailable'
                        failed_pages.append({'page': page_num, 'error': reason})
                        ocr_gaps.append({'page': page_num, 'reason': reason})
                    else:
                        result, _ = ocr_pdf_page(page, engine=engine)
                        if result.ok:
                            confidence = result.confidence
                            quality = (ExtractionQuality.OCR_HIGH if (confidence or 0) >= 0.8
                                       else ExtractionQuality.OCR_LOW)
                            ocr_elements = self._ocr_text_to_elements(
                                result.text, page_num, current_section, quality)
                            elements.extend(ocr_elements)
                            ocr_pages.append({
                                'page': page_num,
                                'engine': result.engine,
                                'confidence': confidence,
                                'char_count': len(result.text),
                                'element_count': len(ocr_elements),
                            })
                        else:
                            failed_pages.append({'page': page_num,
                                                 'error': f'ocr_failed: {result.error}'})
                            ocr_gaps.append({'page': page_num,
                                             'reason': 'ocr_failed',
                                             'error': result.error})

                if page_element_start == len(elements) and page_num not in blank_pages \
                        and page_num not in [f.get('page') for f in failed_pages]:
                    # Page produced nothing and isn't confirmed blank/failed —
                    # record as uncertain rather than silently dropping it.
                    uncertain_regions.append({'page': page_num, 'reason': 'no_elements_extracted'})

        finally:
            if doc is not None:
                doc.close()

        if not elements:
            # Distinguish "genuinely empty/blank document" from extraction failure.
            if blank_pages and len(blank_pages) == limit:
                raise EmptyDocumentError(
                    f"PDF document contains only blank pages: {display_name}",
                    source_filename=display_name, format="pdf")
            raise EmptyDocumentError(f"No extractable text found in PDF: {display_name}", source_filename=display_name, format="pdf")

        return ExtractedDocument(
            source_filename=display_name,
            format="pdf",
            elements=elements,
            metadata={
                "total_pages": total_pages,
                "parsed_pages": limit,
                "element_count": len(elements),
                "page_stats": page_stats,
                "blank_pages": blank_pages,
                "scanned_pages": scanned_pages,
                "ocr_pages": ocr_pages,
                "failed_pages": failed_pages,
                "uncertain_regions": uncertain_regions,
                "ocr_gaps": ocr_gaps,
                "ocr_enabled": bool(ocr_enabled),
                "ocr_engine": getattr(engine, 'name', None) if engine else None,
            }
        )

    # ------------------------------------------------------------------
    @staticmethod
    def _ocr_text_to_elements(text: str, page_num: int,
                              current_section: Optional[str],
                              quality: ExtractionQuality) -> list:
        """Convert OCR page text into paragraph elements preserving line order."""
        out = []
        for para in re.split(r'\n\s*\n', text):
            cleaned = para.replace('\x00', '').strip()
            if not cleaned:
                continue
            etype = classify_element_text(cleaned, ElementType.PARAGRAPH)
            out.append(ExtractedElement(
                element_type=etype,
                text=cleaned,
                location=LocationMetadata(page_number=page_num,
                                          section_heading=current_section),
                metadata={'ocr': True},
                source_kind=SourceKind.OCR,
                quality=quality,
                confidence=None,
            ))
        return out
