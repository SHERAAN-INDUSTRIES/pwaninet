"""Stage S7 — canonicalize: IR + structure output → vvl-canonical/1.0.

Assembles the schema document, computes ``canonical_document_hash`` via
the Phase-1 recipe (volatile fields self-excluded), and returns the dict
for ``services.store_canonical``. Also emits the ``extraction_quality``
block required by the schema.
"""

from django.utils import timezone

from .. import hashing, ids
from .stages import PIPELINE_VERSION
from . import ir as ir_mod

_CONF_BUCKETS = ('verified', 'ocr_high', 'ocr_low', 'reconstructed',
                 'uncertain')


def build_canonical(ir: dict, structure: dict, version, document) -> dict:
    """``version``/``document`` are the ORM rows (read-only use)."""
    docver_pk = version.pk
    doc_pk = document.pk
    processing_version = ir.get('pipeline_version', PIPELINE_VERSION)

    elements = structure['elements']
    sections = structure['sections']

    # ---- pages -------------------------------------------------------------
    element_refs_by_page = {}
    for el in elements:
        element_refs_by_page.setdefault(el['page_number'], []).append(
            el['element_id'])
    pages = []
    for p in ir.get('pages') or []:
        pno = p['number']
        page = {
            'page_id': ids.mint_page_id(docver_pk, pno),
            'number': pno,
        }
        size = p.get('size') or {}
        if size.get('width') and size.get('height'):
            page['size'] = {'width': size['width'],
                            'height': size['height'],
                            'unit': size.get('unit', 'pt')}
        refs = element_refs_by_page.get(pno) or []
        if refs:
            page['element_refs'] = refs
        pages.append(page)

    # ---- source_files --------------------------------------------------------
    source_files = []
    for sf in ir.get('source_files') or []:
        source_files.append({
            'source_file_id': ids.mint_source_file_id(docver_pk,
                                                      sf['ordinal']),
            'ordinal': sf['ordinal'],
            'original_filename': sf.get('filename', ''),
            'mime_type': sf.get('mime', ''),
            'size_bytes': sf.get('size', 0),
            'checksum': sf.get('checksum', ''),
        })

    # ---- document block ------------------------------------------------------
    meta = ir.get('doc_metadata') or {}
    title = (meta.get('title') or document.title or '').strip() \
        or document.title
    # 'language' must match ^[a-z]{2,3}(-…)?$ when present — omit when
    # empty/invalid rather than emit a schema violation.
    language = (document.language or meta.get('language') or '')
    if not _lang_ok(language):
        language = ''
    kind = document.kind or meta.get('kind') or ''
    doc_block = {
        'document_id': ids.mint_document_id(doc_pk),
        'document_version_id': ids.mint_version_id(docver_pk),
        'title': title,
        'kind': kind,
        'page_count': len(pages),
        'source_files': [s['source_file_id'] for s in source_files],
        'source_files_hash': version.source_files_hash,
        'processing_version': processing_version,
        'created_at': version.created_at.isoformat()
        .replace('+00:00', 'Z') if version.created_at else '',
        'published_at': None,
    }
    if language:
        doc_block['language'] = language

    canonical = {
        'schema': 'vvl-canonical/1.0',
        'document': doc_block,
        'source_files': source_files,
        'pages': pages,
        'elements': elements,
        'sections': sections,
        'assets': structure.get('assets') or [],
        'extraction_quality': _extraction_quality(ir, elements,
                                                processing_version),
    }
    # canonical_document_hash is volatile-excluded from its own hash;
    # compute then embed so store_canonical's declared-hash check passes.
    canonical['document']['canonical_document_hash'] = \
        hashing.canonical_document_hash(canonical)
    return canonical


def _lang_ok(lang: str) -> bool:
    import re
    return bool(re.match(r'^[a-z]{2,3}(-[A-Za-z0-9]+)?$', lang or ''))


def _extraction_quality(ir: dict, elements: list,
                        processing_version: str) -> dict:
    pages = ir.get('pages') or []
    total = len(pages)
    with_text = ocr_only = empty = 0
    outcomes = []
    min_chars = 20
    try:
        from django.conf import settings
        min_chars = int(getattr(settings, 'VVL_OCR_MIN_CHARS_PER_PAGE', 20))
    except Exception:  # noqa: BLE001
        pass

    for p in pages:
        outcome = ir_mod.ir_page_outcome(p, min_chars)
        blocks = p.get('blocks') or []
        has_native = any(b.get('source') == 'native' and
                         (b.get('text') or '').strip()
                         and b.get('kind') != 'figure' for b in blocks)
        has_ocr = p.get('ocr_applied') and any(
            b.get('source') == 'ocr' and (b.get('text') or '').strip()
            for b in blocks)
        if has_native and has_ocr:
            with_text += 1
            via = 'native+ocr'
        elif has_ocr:
            ocr_only += 1
            via = (ir.get('ocr') or {}).get('engine', 'ocr')
        elif has_native:
            with_text += 1
            via = 'native'
        else:
            empty += 1
            via = ''
        entry = {'page': p['number'], 'outcome': outcome}
        if via:
            entry['via'] = via
        warn = p.get('warnings') or []
        if warn:
            entry['reason'] = '; '.join(str(w) for w in warn[:3])
        outcomes.append(entry)

    confs = [e['confidence'] for e in elements
             if isinstance(e.get('confidence'), (int, float))]
    overall = (sum(confs) / len(confs)) if confs else 0.0

    by_conf = {k: 0 for k in _CONF_BUCKETS}
    for e in elements:
        q = ((e.get('provenance') or {}).get('extraction_quality'))
        if q in by_conf:
            by_conf[q] += 1

    adapters = (ir.get('extraction') or {}).get('adapters') or []
    primary = adapters[0] if adapters else {}
    warnings = []
    for w in ir.get('warnings') or []:
        warnings.append({'code': str(w.get('code', 'warning')),
                         'detail': str(w.get('file', ''))})
    for p in pages:
        for w in p.get('warnings') or []:
            warnings.append({'code': 'page_warning', 'page': p['number'],
                             'detail': str(w)[:200]})

    return {
        'overall_confidence': round(overall, 4),
        'pages': {'total': total, 'with_text_layer': with_text,
                  'ocr_only': ocr_only, 'empty': empty},
        'page_outcomes': outcomes,
        'elements_by_confidence': by_conf,
        'warnings': warnings[:200],
        'adapter': f"{primary.get('adapter', '')}/"
                   f"{primary.get('adapter_version', '')}",
        'fallback_stages_used': [],
    }
