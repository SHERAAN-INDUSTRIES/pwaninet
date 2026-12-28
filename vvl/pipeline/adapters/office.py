"""Office-format adapters: DOCX (python-docx), PPTX (python-pptx),
XLSX (openpyxl).

Each produces the same per-page ``PageExtraction`` IR as the PDF adapter:
DOCX→one page per logical section is wrong — instead DOCX emits a single
page per ~N blocks? No: canonical pages for non-paginated formats map to
natural containers — DOCX: the whole document is page 1? That loses
provenance granularity.

Decision (documented): office documents emit one ``PageExtraction`` per
natural container —
  - DOCX: single page per document section is overkill; use page = 1 for
    the whole doc BUT keep block-level text. Hmm — page_count must be ≥1.
    Better: DOCX paragraphs don't carry page numbers; we emit a single
    synthetic page (number=1) containing all blocks in reading order.
    PPTX: one page per slide (slides ARE pages).
    XLSX: one page per sheet (sheet = section-ish container).
  - Images: one page per image file.

This is recorded in ``doc_metadata['page_model']`` so downstream knows
pages are synthetic containers, not physical pagination.
"""

import os
import zipfile

from .base import AdapterContext, AdapterError, Block, ExtractionResult, \
    PageExtraction


def _check_ooxml_zip(path: str):
    """Archive-bomb guard for OOXML (zip) containers."""
    from django.conf import settings
    try:
        with zipfile.ZipFile(path) as zf:
            infos = zf.infolist()
            max_members = int(getattr(settings, 'VVL_MAX_ZIP_MEMBERS', 2048))
            if len(infos) > max_members:
                raise AdapterError(
                    'validation_failed',
                    f'OOXML archive has {len(infos)} members '
                    f'(limit {max_members})')
            total = sum(i.file_size for i in infos)
            max_uncompressed = int(getattr(settings, 'VVL_MAX_FILE_BYTES',
                                           50 * 1024 * 1024)) * 20
            if total > max_uncompressed:
                raise AdapterError(
                    'validation_failed',
                    f'OOXML uncompressed size {total} exceeds limit '
                    f'{max_uncompressed}')
    except AdapterError:
        raise
    except zipfile.BadZipFile as exc:
        raise AdapterError('corrupt_document',
                           f'not a valid OOXML zip: {exc}') from exc


class _OfficeBase:
    page_model = 'container'

    def _result(self, adapter_version: str, meta: dict) -> ExtractionResult:
        meta = dict(meta or {})
        meta.setdefault('page_model', self.page_model)
        return ExtractionResult(adapter=self.name,
                                adapter_version=adapter_version,
                                doc_metadata=meta)


class DocxAdapter(_OfficeBase):
    name = 'python-docx'
    version = '1.2.0'
    supported_mime = frozenset(
        {'application/vnd.openxmlformats-officedocument'
         '.wordprocessingml.document'})
    covered_stages = frozenset({'extract', 'structure'})
    page_model = 'document'

    def extract(self, ctx: AdapterContext) -> ExtractionResult:
        import docx  # lazy heavy import
        _check_ooxml_zip(ctx.path)
        try:
            document = docx.Document(ctx.path)
        except Exception as exc:  # noqa: BLE001
            raise AdapterError('corrupt_document',
                               f'DOCX open failed: {exc}') from exc

        core = document.core_properties
        meta = {
            'title': core.title or '', 'author': core.author or '',
            'subject': core.subject or '', 'keywords': core.keywords or '',
            'created': str(core.created or ''), 'modified': str(core.modified or ''),
        }
        result = self._result(self.version, {k: v for k, v in meta.items() if v})

        page = PageExtraction(number=ctx.page_offset + 1)
        page.width, page.height = 612.0, 792.0  # letter-ish nominal
        page.unit = 'pt'

        # Tables are extracted at their document position by iterating
        # block items in order (docx keeps w:tbl as siblings of w:p).
        from docx.table import Table
        from docx.text.paragraph import Paragraph
        body = document.element.body
        for child in body.iterchildren():
            if child.tag.endswith('}p'):
                para = Paragraph(child, document)
                text = para.text.strip()
                if not text:
                    continue
                style = (para.style.name or '') if para.style else ''
                kind, level = self._para_kind(style)
                page.blocks.append(Block(
                    kind=kind, text=text, page=page.number,
                    level=level, source='native'))
            elif child.tag.endswith('}tbl'):
                table = Table(child, document)
                rows = [[(c.text or '').strip() for c in row.cells]
                        for row in table.rows]
                if not any(any(c for c in r) for r in rows):
                    continue
                text = '\n'.join(' | '.join(c for c in r if c) for r in rows)
                page.blocks.append(Block(
                    kind='table', text=text, page=page.number,
                    table={'rows': rows, 'header_row': self._header(rows)},
                    source='native'))
        result.pages.append(page)
        return result

    @staticmethod
    def _para_kind(style_name: str):
        s = (style_name or '').lower()
        if s.startswith('heading') or s.startswith('title'):
            # 'Heading 1'..'Heading 9', 'Title'
            level = 1
            digits = ''.join(ch for ch in s if ch.isdigit())
            if digits:
                level = min(int(digits), 6)
            if s == 'title':
                level = 0  # title → document title hint, still a heading
            return 'heading', level
        if 'list' in s:
            return 'list_item', 0
        if 'quote' in s:
            return 'quote', 0
        return 'text', 0

    @staticmethod
    def _header(rows) -> bool:
        if not rows:
            return False
        first = rows[0]
        filled = [c for c in first if c and c.strip()]
        return bool(filled) and all(
            c.strip() == c.strip().upper() for c in filled)


class PptxAdapter(_OfficeBase):
    name = 'python-pptx'
    version = '1.0.2'
    supported_mime = frozenset(
        {'application/vnd.openxmlformats-officedocument'
         '.presentationml.presentation'})
    covered_stages = frozenset({'extract', 'structure'})
    page_model = 'slide'

    def extract(self, ctx: AdapterContext) -> ExtractionResult:
        from pptx import Presentation
        _check_ooxml_zip(ctx.path)
        try:
            prs = Presentation(ctx.path)
        except Exception as exc:  # noqa: BLE001
            raise AdapterError('corrupt_document',
                               f'PPTX open failed: {exc}') from exc

        core = prs.core_properties
        meta = {'title': core.title or '', 'author': core.author or ''}
        result = self._result(self.version,
                              {k: v for k, v in meta.items() if v})

        for idx, slide in enumerate(prs.slides, start=1):
            page = PageExtraction(number=ctx.page_offset + idx)
            page.unit = 'pt'
            # slide dimensions live on the presentation, not the slide
            if prs.slide_width:
                page.width = prs.slide_width / 12700 * 72
            if prs.slide_height:
                page.height = prs.slide_height / 12700 * 72
            for shape in slide.shapes:
                self._shape_blocks(shape, page)
            result.pages.append(page)
        return result

    def _shape_blocks(self, shape, page: PageExtraction, depth=0):
        if depth > 4:
            return
        if shape.shape_type == 6:  # group
            try:
                for sub in shape.shapes:
                    self._shape_blocks(sub, page, depth + 1)
            except Exception:  # noqa: BLE001
                pass
            return
        if getattr(shape, 'has_table', False) and shape.has_table:
            rows = [[(c.text or '').strip() for c in row.cells]
                    for row in shape.table.rows]
            if any(any(c for c in r) for r in rows):
                text = '\n'.join(' | '.join(c for c in r if c) for r in rows)
                page.blocks.append(Block(
                    kind='table', text=text, page=page.number,
                    table={'rows': rows, 'header_row': False},
                    source='native'))
            return
        if getattr(shape, 'has_text_frame', False) and shape.has_text_frame:
            tf = shape.text_frame
            text = tf.text.strip()
            if not text:
                return
            # First paragraph style decides heading-ness.
            kind, level = 'text', 0
            try:
                first = tf.paragraphs[0]
                lvl = getattr(first, 'level', 0) or 0
                if lvl:
                    kind, level = 'heading', min(int(lvl), 6)
            except Exception:  # noqa: BLE001
                pass
            # Title placeholder → heading level 1
            try:
                if getattr(shape, 'is_placeholder', False) and \
                        shape.placeholder_format.idx in (0,):
                    kind, level = 'heading', 1
            except Exception:  # noqa: BLE001
                pass
            page.blocks.append(Block(kind=kind, text=text,
                                     page=page.number, level=level,
                                     source='native'))
            return
        # Pictures/charts without text → figure placeholder block
        try:
            if getattr(shape, 'shape_type', None) == 13:  # PICTURE
                page.blocks.append(Block(kind='figure', text='',
                                         page=page.number, image=True,
                                         source='native'))
        except Exception:  # noqa: BLE001
            pass


class XlsxAdapter(_OfficeBase):
    name = 'openpyxl'
    version = '3.1.5'
    supported_mime = frozenset(
        {'application/vnd.openxmlformats-officedocument'
         '.spreadsheetml.sheet'})
    covered_stages = frozenset({'extract', 'structure'})
    page_model = 'sheet'

    MAX_ROWS_PER_SHEET = 5000   # cap pathological sheets

    def extract(self, ctx: AdapterContext) -> ExtractionResult:
        import openpyxl
        _check_ooxml_zip(ctx.path)
        try:
            wb = openpyxl.load_workbook(ctx.path, read_only=True,
                                        data_only=True)
        except Exception as exc:  # noqa: BLE001
            raise AdapterError('corrupt_document',
                               f'XLSX open failed: {exc}') from exc
        try:
            props = wb.properties
            meta = {'title': getattr(props, 'title', '') or ''}
            result = self._result(self.version,
                                  {k: v for k, v in meta.items() if v})
            for sidx, ws in enumerate(wb.worksheets, start=1):
                page = PageExtraction(number=ctx.page_offset + sidx)
                page.unit = 'pt'
                rows_out = []
                for ridx, row in enumerate(
                        ws.iter_rows(values_only=True), start=1):
                    if ridx > self.MAX_ROWS_PER_SHEET:
                        page.warnings.append(
                            f'sheet {ws.title!r} truncated at '
                            f'{self.MAX_ROWS_PER_SHEET} rows')
                        break
                    vals = [('' if c is None else str(c)) for c in row]
                    while vals and vals[-1] == '':
                        vals.pop()
                    if any(v.strip() for v in vals):
                        rows_out.append(vals)
                if rows_out:
                    header = self._header(rows_out[0])
                    text = '\n'.join(' | '.join(r) for r in rows_out)
                    page.blocks.append(Block(
                        kind='table', text=text, page=page.number,
                        table={'rows': rows_out, 'header_row': header},
                        source='native'))
                    if ws.title:
                        page.blocks.insert(0, Block(
                            kind='heading', text=ws.title,
                            page=page.number, level=1, source='native'))
                result.pages.append(page)
            return result
        finally:
            wb.close()

    @staticmethod
    def _header(row) -> bool:
        filled = [c for c in row if c and c.strip()]
        return bool(filled) and all(
            c.strip() == c.strip().upper() or c.strip()[0].isdigit()
            for c in filled)
