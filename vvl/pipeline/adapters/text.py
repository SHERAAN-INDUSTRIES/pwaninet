"""Text-family adapters: TXT/Markdown, HTML, CSV.

All emit a single synthetic page (``page_model='document'``) with blocks
in reading order. CSV becomes a single ``table`` block (chunked if huge);
HTML is reduced to text blocks via BeautifulSoup; TXT is split into
paragraph blocks on blank lines.
"""

import csv
import io
import re

from .base import AdapterContext, AdapterError, Block, ExtractionResult, \
    PageExtraction

_MAX_CSV_ROWS = 5000


def _single_page(ctx: AdapterContext, meta=None) -> tuple:
    page = PageExtraction(number=ctx.page_offset + 1)
    page.unit = 'pt'
    page.width, page.height = 612.0, 792.0
    result = ExtractionResult(adapter='', adapter_version='',
                              doc_metadata=meta or {}, pages=[page])
    return result, page


class PlainTextAdapter:
    name = 'text'
    version = '1.0'
    supported_mime = frozenset({'text/plain'})
    covered_stages = frozenset({'extract', 'structure'})

    def extract(self, ctx: AdapterContext) -> ExtractionResult:
        raw = open(ctx.path, 'rb').read()
        text = raw.decode('utf-8', errors='replace')
        result, page = _single_page(ctx)
        result.adapter, result.adapter_version = self.name, self.version

        # Paragraph split on blank lines; heading-ish ALL-CAPS/short lines
        # are NOT promoted — honest text only.
        paragraphs = re.split(r'\n\s*\n', text)
        for para in paragraphs:
            para = para.strip()
            if not para:
                continue
            # Very long paragraphs split at ~2000 chars to bound elements.
            for chunk in _chunks(para, 4000):
                page.blocks.append(Block(kind='text', text=chunk,
                                         page=page.number, source='native'))
        if not page.blocks:
            raise AdapterError('no_extractable_content',
                               'text file produced no content blocks')
        return result


class HtmlAdapter:
    name = 'bs4'
    version = '4.15.0'
    supported_mime = frozenset({'text/html'})
    covered_stages = frozenset({'extract', 'structure'})

    def extract(self, ctx: AdapterContext) -> ExtractionResult:
        from bs4 import BeautifulSoup
        raw = open(ctx.path, 'rb').read()
        soup = BeautifulSoup(raw, 'lxml')
        for tag in soup(['script', 'style', 'noscript', 'template']):
            tag.decompose()

        title = (soup.title.string.strip() if soup.title
                 and soup.title.string else '')
        result, page = _single_page(ctx, {'title': title} if title else {})
        result.adapter, result.adapter_version = self.name, self.version

        # Walk body in document order; headings/tables/lists mapped.
        body = soup.body or soup
        for el in body.descendants:
            name = getattr(el, 'name', None)
            if name in ('h1', 'h2', 'h3', 'h4', 'h5', 'h6'):
                text = el.get_text(' ', strip=True)
                if text:
                    page.blocks.append(Block(
                        kind='heading', text=text, page=page.number,
                        level=int(name[1]), source='native'))
            elif name == 'table':
                rows = []
                for tr in el.find_all('tr'):
                    cells = [td.get_text(' ', strip=True)
                             for td in tr.find_all(['th', 'td'])]
                    if any(cells):
                        rows.append(cells)
                if rows:
                    text = '\n'.join(' | '.join(r) for r in rows)
                    page.blocks.append(Block(
                        kind='table', text=text, page=page.number,
                        table={'rows': rows, 'header_row': self._header(rows)},
                        source='native'))
            elif name == 'p':
                # Skip paragraphs inside tables/lists handled above.
                if el.find_parent('table') or el.find_parent(['ul', 'ol']):
                    continue
                text = el.get_text(' ', strip=True)
                if text:
                    for chunk in _chunks(text, 4000):
                        page.blocks.append(Block(
                            kind='text', text=chunk, page=page.number,
                            source='native'))
            elif name in ('ul', 'ol'):
                items = [li.get_text(' ', strip=True)
                         for li in el.find_all('li', recursive=False)
                         if li.get_text(' ', strip=True)]
                if items:
                    page.blocks.append(Block(
                        kind='list', text='\n'.join(f'- {i}' for i in items),
                        page=page.number, items=items, source='native'))
            elif name in ('pre', 'code') and name == 'pre':
                text = el.get_text('\n', strip=True)
                if text:
                    page.blocks.append(Block(
                        kind='code', text=text, page=page.number,
                        meta={'language': el.get('class', [''])[0]
                              .replace('language-', '')
                              if el.get('class') else ''},
                        source='native'))

        # Fallback: if structural walk found nothing, take body text.
        if not page.blocks:
            text = body.get_text('\n', strip=True)
            if text:
                for chunk in _chunks(text, 4000):
                    page.blocks.append(Block(kind='text', text=chunk,
                                             page=page.number,
                                             source='native'))
        if not page.blocks:
            raise AdapterError('no_extractable_content',
                               'HTML produced no extractable content')
        return result

    @staticmethod
    def _header(rows) -> bool:
        if not rows:
            return False
        first = rows[0]
        return bool(first) and all(
            c.strip() == c.strip().upper() for c in first if c.strip())


class CsvAdapter:
    name = 'csv'
    version = '1.0'
    supported_mime = frozenset({'text/csv'})
    covered_stages = frozenset({'extract', 'structure'})

    def extract(self, ctx: AdapterContext) -> ExtractionResult:
        raw = open(ctx.path, 'rb').read()
        text = raw.decode('utf-8-sig', errors='replace')
        try:
            dialect = csv.Sniffer().sniff(text[:8192])
        except csv.Error:
            dialect = csv.excel
        reader = csv.reader(io.StringIO(text), dialect)
        rows = []
        truncated = False
        for i, row in enumerate(reader):
            if i >= _MAX_CSV_ROWS:
                truncated = True
                break
            if any((c or '').strip() for c in row):
                rows.append([c.strip() for c in row])
        if not rows:
            raise AdapterError('no_extractable_content',
                               'CSV produced no rows')
        result, page = _single_page(ctx)
        result.adapter, result.adapter_version = self.name, self.version
        warnings = ['csv_truncated'] if truncated else []
        text_out = '\n'.join(' | '.join(r) for r in rows)
        page.blocks.append(Block(
            kind='table', text=text_out, page=page.number,
            table={'rows': rows[:_MAX_CSV_ROWS],
                   'header_row': HtmlAdapter._header(rows)},
            source='native'))
        result.warnings = warnings
        return result


def _chunks(text: str, size: int):
    for i in range(0, len(text), size):
        yield text[i:i + size]
