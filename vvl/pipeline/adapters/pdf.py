"""PyMuPDF PDF adapter — primary working structure extractor (Phase 2).

Covers S3 (repair probe), S4 (text+layout) and feeds S6. Born-digital text
maps to ``source_kind=native_text`` / ``extraction_quality=verified``;
OCR-derived content is merged later by the ``ocr`` stage and carries
``source=ocr`` blocks instead.

Deliberately conservative: no semantic over-claiming. Heading detection is
font-size heuristic; tables come from ``page.find_tables()``; anything the
engine cannot place stays a ``text``/``paragraph`` block — never fabricated
structure.
"""

import pymupdf

from .base import AdapterContext, AdapterError, Block, ExtractionResult, \
    PageExtraction

HEADING_SIZE_RATIO = 1.18      # span size / page median → heading candidate
BODY_FLOOR = 6.0               # ignore spans below this (noise/artifacts)


class PdfAdapter:
    name = 'pymupdf'
    version = pymupdf.VersionBind if hasattr(pymupdf, 'VersionBind') else 'pymupdf'
    supported_mime = frozenset({'application/pdf'})
    covered_stages = frozenset({'preprocess', 'extract', 'structure'})

    # -- document-level probes -------------------------------------------------

    @staticmethod
    def probe(path: str):
        """Open + validate a PDF. Returns (doc, page_count).

        Raises AdapterError with machine-readable codes:
        ``encrypted_document``, ``corrupt_document``, ``too_many_pages``.
        """
        from django.conf import settings
        try:
            doc = pymupdf.open(path)
        except Exception as exc:  # noqa: BLE001
            raise AdapterError('corrupt_document',
                               f'PDF open failed: {exc}') from exc
        try:
            if doc.needs_pass:
                raise AdapterError('encrypted_document',
                                   'PDF requires a password')
            page_count = doc.page_count
            max_pages = int(getattr(settings, 'VVL_MAX_PAGES', 1000))
            if page_count > max_pages:
                raise AdapterError('too_many_pages',
                                   f'PDF has {page_count} pages '
                                   f'(limit {max_pages})')
            return doc, page_count
        except AdapterError:
            doc.close()
            raise
        except Exception:
            doc.close()
            raise

    # -- extraction ------------------------------------------------------------

    def extract(self, ctx: AdapterContext) -> ExtractionResult:
        doc, page_count = self.probe(ctx.path)
        try:
            result = ExtractionResult(
                adapter=self.name,
                adapter_version=str(getattr(pymupdf, 'VersionBind', '')),
                doc_metadata=self._doc_metadata(doc),
            )
            for pno in range(page_count):
                page = doc[pno]
                result.pages.append(
                    self._extract_page(page, ctx.page_offset + pno + 1))
            return result
        finally:
            doc.close()

    # -- internals -------------------------------------------------------------

    @staticmethod
    def _doc_metadata(doc) -> dict:
        meta = doc.metadata or {}
        out = {}
        for key in ('title', 'author', 'subject', 'keywords', 'creator',
                    'producer', 'creationDate', 'modDate'):
            value = meta.get(key)
            if value:
                out[key] = value
        return out

    def _extract_page(self, page, global_number: int) -> PageExtraction:
        pe = PageExtraction(number=global_number)
        rect = page.rect
        pe.width, pe.height = round(rect.width, 2), round(rect.height, 2)
        pe.unit = 'pt'
        pe.rotation = int(page.rotation or 0)

        # Tables first — their bboxes reserve the region so text blocks
        # inside them are not double-counted as paragraphs.
        table_rects = []
        try:
            tabs = page.find_tables()
            for tab in tabs.tables:
                rows = [[(c or '').strip() for c in row]
                        for row in tab.extract()]
                if not any(any(c for c in r) for r in rows):
                    continue
                x0, y0, x1, y1 = tab.bbox
                table_rects.append((x0, y0, x1, y1))
                pe.blocks.append(Block(
                    kind='table', text=self._table_text(rows),
                    page=global_number,
                    bbox=[round(v, 2) for v in tab.bbox],
                    table={'rows': rows,
                           'header_row': self._looks_header(rows)},
                    source='native'))
        except Exception:  # noqa: BLE001 — table detection is best-effort
            pass

        text_dict = page.get_text('dict')
        spans = []
        for block in text_dict.get('blocks', []):
            if block.get('type') != 0:  # type 0 = text; 1 = image
                continue
            for line in block.get('lines', []):
                for span in line.get('spans', []):
                    text = span.get('text', '')
                    if text.strip():
                        spans.append(span)
        pe.text_layer_chars = sum(len(s.get('text', '')) for s in spans)

        if not spans:
            # Image-only page: still record images as figure blocks.
            self._image_blocks(page, pe, global_number)
            return pe

        median_size = self._median([s.get('size', 0.0) for s in spans])

        # Group spans into block-level units by pymupdf 'blocks' grouping.
        for block in text_dict.get('blocks', []):
            if block.get('type') != 0:
                continue
            bbox = block.get('bbox')
            if not bbox or self._inside_any(bbox, table_rects):
                continue
            lines_text = []
            max_size = 0.0
            bold_votes = 0
            span_count = 0
            for line in block.get('lines', []):
                lt = ''.join(s.get('text', '') for s in line.get('spans', []))
                lines_text.append(lt)
                for s in line.get('spans', []):
                    max_size = max(max_size, s.get('size', 0.0))
                    span_count += 1
                    if s.get('flags', 0) & 16:  # bold flag
                        bold_votes += 1
            text = '\n'.join(t for t in lines_text if t.strip()).strip()
            if not text:
                continue
            kind = 'text'
            level = 0
            if median_size and max_size >= median_size * HEADING_SIZE_RATIO \
                    and max_size >= BODY_FLOOR:
                kind = 'heading'
                level = self._heading_level(max_size, median_size)
            elif span_count and bold_votes / span_count > 0.8 \
                    and len(text) < 200 and '\n' not in text:
                # Bold standalone line — weak heading signal, keep paragraph
                # unless font-size already said heading. Honest: leave text.
                pass
            pe.blocks.append(Block(
                kind=kind, text=text, page=global_number,
                bbox=[round(v, 2) for v in bbox],
                level=level, font_size=round(max_size, 2),
                source='native'))

        self._image_blocks(page, pe, global_number)
        return pe

    @staticmethod
    def _image_blocks(page, pe: PageExtraction, global_number: int):
        try:
            for img in page.get_images(full=True):
                xref = img[0]
                rects = page.get_image_rects(xref)
                for r in rects:
                    pe.blocks.append(Block(
                        kind='figure', text='', page=global_number,
                        bbox=[round(v, 2) for v in (r.x0, r.y0, r.x1, r.y1)],
                        image=True, source='native'))
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _inside_any(bbox, rects) -> bool:
        """True when block bbox center falls inside any reserved rect."""
        cx = (bbox[0] + bbox[2]) / 2
        cy = (bbox[1] + bbox[3]) / 2
        for (x0, y0, x1, y1) in rects:
            if x0 <= cx <= x1 and y0 <= cy <= y1:
                return True
        return False

    @staticmethod
    def _median(values):
        vals = sorted(v for v in values if v)
        if not vals:
            return 0.0
        mid = len(vals) // 2
        return vals[mid] if len(vals) % 2 else (vals[mid - 1] + vals[mid]) / 2

    @staticmethod
    def _heading_level(size: float, median: float) -> int:
        ratio = size / median if median else 1.0
        if ratio >= 1.8:
            return 1
        if ratio >= 1.5:
            return 2
        if ratio >= 1.3:
            return 3
        return 4

    @staticmethod
    def _looks_header(rows) -> bool:
        if not rows:
            return False
        first = rows[0]
        non_empty = sum(1 for c in first if c and c.strip())
        return non_empty > 0 and all(
            (c or '').strip() and (c or '').strip() == (c or '').strip().upper()
            for c in first if (c or '').strip()) and non_empty >= max(
                1, len(first) // 2)

    @staticmethod
    def _table_text(rows) -> str:
        return '\n'.join(' | '.join(c for c in row if c) for row in rows)
