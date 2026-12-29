"""Stage S6 — structure: IR blocks → canonical element stream + sections.

Deterministic, adapter-agnostic. Blocks carry ``kind``/``source``/
``confidence``/``bbox``; this module owns:

- element typing (block kind → ``vvl-canonical/1.0`` element_type)
- reading-order assignment (document order across pages/files)
- section tree derivation from heading elements
- provenance mapping to SARA enums at the boundary
- confidence propagation (native=1.0, OCR=engine score)

Nothing here invents content: a block becomes exactly one element (lists
pre-grouped by adapters), tables keep their row grid, figures stay empty
text + ``description``.
"""

import re

from .. import hashing, ids

# WP-F5: PDF-derived heading levels are unreliable for major divisions —
# Bookey-style "Chapter N Summary" headings arrive at arbitrary depths
# and were observed to parent entire chapter runs under "Disclaimer".
# Headings that explicitly declare a chapter number are always treated
# as top-level (level 1) divisions; their true sub-headings keep their
# relative nesting beneath them.
_CHAPTER_HEADING_RE = re.compile(r'^\s*chapter\s+\d+', re.IGNORECASE)

# block.kind → canonical element_type
_KIND_MAP = {
    'heading': 'heading',
    'text': 'paragraph',
    'ocr_text': 'paragraph',
    'list': 'list',
    'list_item': 'list_item',   # consecutive items grouped into 'list'
    'table': 'table',
    'figure': 'figure',
    'caption': 'caption',
    'code': 'code',
    'quote': 'quote',
    'footnote': 'footnote',
    'endnote': 'endnote',
    'reference': 'reference_entry',
    'page_furniture': 'page_furniture',
    'formula': 'formula_inline',
}

_OCR_HIGH_THRESHOLD = 0.80


def _provenance(block: dict, extractor: str, processing_version: str,
                source_file: str, ocr_engine: str) -> dict:
    source = block.get('source', 'native')
    kind = block.get('kind', '')
    prov = {
        'extractor': extractor,
        'processing_version': processing_version,
        'source_file': source_file,
    }
    if source == 'ocr':
        conf = block.get('confidence')
        prov.update({
            'source_kind': 'ocr',
            'extraction_method': 'ocr_engine',
            'extraction_quality': ('ocr_high'
                                   if (conf or 0) >= _OCR_HIGH_THRESHOLD
                                   else 'ocr_low'),
        })
        if ocr_engine:
            prov['adapter_detail'] = ocr_engine
        return prov
    if kind == 'table':
        prov.update({
            'source_kind': 'table_struct',
            'extraction_method': 'table_extraction',
            'extraction_quality': 'verified',
        })
        return prov
    if kind == 'figure':
        prov.update({
            'source_kind': 'unknown',
            'extraction_method': 'native_parser',
            'extraction_quality': 'verified',
        })
        return prov
    prov.update({
        'source_kind': 'native_text',
        'extraction_method': 'native_parser',
        'extraction_quality': 'verified',
    })
    return prov


def _confidence(block: dict) -> float:
    conf = block.get('confidence')
    if conf is None:
        return 1.0 if block.get('source', 'native') == 'native' else 0.5
    return max(0.0, min(1.0, float(conf)))


def _bbox_norm(block: dict, page: dict) -> dict | None:
    bbox = block.get('bbox')
    if not bbox or len(bbox) != 4:
        return None
    w = (page.get('size') or {}).get('width') or 0
    h = (page.get('size') or {}).get('height') or 0
    if not w or not h:
        return None
    # OCR bboxes are pixels at render dpi — denormalize via meta.dpi.
    dpi = (block.get('meta') or {}).get('dpi')
    if dpi:
        scale = float(dpi) / 72.0
        w_px = w * scale
        h_px = h * scale
        if w_px and h_px:
            w, h = w_px, h_px
    x0, y0, x1, y1 = bbox
    nx0 = max(0.0, min(1.0, x0 / w))
    ny0 = max(0.0, min(1.0, y0 / h))
    nx1 = max(0.0, min(1.0, x1 / w))
    ny1 = max(0.0, min(1.0, y1 / h))
    out = {'x': round(nx0, 4), 'y': round(ny0, 4),
           'w': round(max(0.0, nx1 - nx0), 4),
           'h': round(max(0.0, ny1 - ny0), 4)}
    return out if out['w'] > 0 and out['h'] > 0 else None


def _merge_ocr_paragraphs(blocks: list) -> list:
    """Group consecutive ``ocr_text`` blocks into paragraph units.

    A new paragraph starts on a vertical gap > 1.6× median line height or
    when a non-OCR block intervenes.
    """
    heights = [b['bbox'][3] - b['bbox'][1] for b in blocks
               if b.get('kind') == 'ocr_text' and b.get('bbox')]
    median_h = sorted(heights)[len(heights) // 2] if heights else 0

    out = []
    buf = []

    def flush():
        nonlocal buf
        if not buf:
            return
        text = ' '.join(b['text'].strip() for b in buf if b.get('text'))
        confs = [b['confidence'] for b in buf
                 if b.get('confidence') is not None]
        merged = dict(buf[0])
        merged['text'] = text
        merged['kind'] = 'ocr_text'
        if confs:
            merged['confidence'] = sum(confs) / len(confs)
        boxes = [b['bbox'] for b in buf if b.get('bbox')]
        if boxes:
            merged['bbox'] = [min(b[0] for b in boxes),
                              min(b[1] for b in boxes),
                              max(b[2] for b in boxes),
                              max(b[3] for b in boxes)]
        out.append(merged)
        buf = []

    for b in blocks:
        if b.get('kind') != 'ocr_text':
            flush()
            out.append(b)
            continue
        if buf and median_h and b.get('bbox'):
            prev_bottom = max(x['bbox'][3] for x in buf if x.get('bbox'))
            if b['bbox'][1] - prev_bottom > median_h * 1.6:
                flush()
        buf.append(b)
    flush()
    return out


def _make_element(seq, etype, text, page, block, extractor,
                  processing_version, docver_pk, ocr_engine):
    pno = page['number'] if page else block.get('page', 1)
    ordinal = page.get('source_ordinal', 0) if page else 0
    source_file = ids.mint_source_file_id(docver_pk, ordinal)
    el = {
        'element_id': ids.mint_element_id(docver_pk, seq),
        'element_type': etype,
        'reading_order': seq,
        'page_ref': ids.mint_page_id(docver_pk, pno),
        'page_number': pno,
        'page_end': None,
        'content_hash': hashing.element_content_hash(text or ''),
        'confidence': _confidence(block),
        'provenance': _provenance(block, extractor, processing_version,
                                  source_file, ocr_engine),
        'text': text or '',
    }
    if page:
        bn = _bbox_norm(block, page)
        if bn:
            el['bbox_norm'] = bn
    if etype == 'heading':
        el['level'] = max(1, int(block.get('level') or 1))
    if etype == 'list' and block.get('items'):
        el['items'] = block['items']
    if etype == 'table' and block.get('table'):
        el['rows'] = block['table'].get('rows') or []
        el['header_row'] = bool(block['table'].get('header_row'))
        el['linearized_text'] = text or ''
    if etype == 'figure':
        el['description'] = 'embedded image'
    if etype == 'code':
        el['code_text'] = text or ''
        lang = (block.get('meta') or {}).get('language')
        if lang:
            el['language_hint'] = lang
    return el


def build_elements(ir: dict, docver_pk: int):
    """IR → (elements, sections) — complete canonical-shaped dicts.

    ``ir['_docver_pk']`` may preset the version pk; the explicit arg wins.
    """
    docver_pk = docver_pk or ir.get('_docver_pk')
    processing_version = ir.get('pipeline_version', '')
    adapters = (ir.get('extraction') or {}).get('adapters') or []
    primary = adapters[0] if adapters else {}
    extractor = (f"{primary.get('adapter', '')}/"
                 f"{primary.get('adapter_version', '')}").strip('/')
    ocr_engine = (ir.get('ocr') or {}).get('engine', '')

    elements = []
    seq = 0
    pending_items = []
    pending_page = None

    def flush_items():
        nonlocal seq, pending_items, pending_page
        if not pending_items:
            return
        items = [b['text'] for b in pending_items]
        first = pending_items[0]
        seq += 1
        merged = dict(first)
        merged['items'] = items
        merged['text'] = '\n'.join(f'- {t}' for t in items)
        elements.append(_make_element(
            seq, 'list', merged['text'], pending_page, merged,
            extractor, processing_version, docver_pk, ocr_engine))
        pending_items = []
        pending_page = None

    for page in ir.get('pages') or []:
        for block in _merge_ocr_paragraphs(page.get('blocks') or []):
            kind = block.get('kind', 'text')
            if kind == 'list_item':
                if pending_items and pending_page is not page:
                    flush_items()
                pending_items.append(block)
                pending_page = page
                continue
            flush_items()
            etype = _KIND_MAP.get(kind)
            if etype is None or etype == 'list_item':
                continue
            seq += 1
            elements.append(_make_element(
                seq, etype, block.get('text', ''), page, block,
                extractor, processing_version, docver_pk, ocr_engine))
        flush_items()

    sections = _derive_sections(elements)
    return elements, sections


def _derive_sections(elements):
    """Single-pass heading→section tree; assigns section fields on both
    section rows and member elements."""
    sections = []
    stack = []  # open section dicts, outermost → innermost

    for el in elements:
        if el['element_type'] == 'heading':
            lvl = max(1, int(el.get('level') or 1))
            if _CHAPTER_HEADING_RE.match(el.get('text') or ''):
                lvl = 1
            title = el['text'].strip() or 'untitled'
            while stack and stack[-1]['level'] >= lvl:
                stack.pop()
            parent = stack[-1] if stack else None
            path = (parent['_path'] if parent else []) + [title]
            sec = {
                'section_id': ids.section_id_from_path(path),
                'title': title,
                'level': lvl,
                'section_path_wire': '/'.join(path),
                'parent_section_id': parent['section_id'] if parent else None,
                'page_range': [el['page_number'], el['page_number']],
                'element_range': [el['reading_order'],
                                  el['reading_order']],
                '_path': path,
            }
            sections.append(sec)
            stack.append(sec)
            _attach(el, sec)
            continue
        if stack:
            sec = stack[-1]
            sec['page_range'][1] = max(sec['page_range'][1],
                                       el['page_number'])
            sec['element_range'][1] = el['reading_order']
            _attach(el, sec)

    for sec in sections:
        sec.pop('_path', None)
    return sections


def _attach(el, sec):
    el['section_id'] = sec['section_id']
    el['section_path'] = list(sec['_path'])
    el['section_path_wire'] = sec['section_path_wire']
