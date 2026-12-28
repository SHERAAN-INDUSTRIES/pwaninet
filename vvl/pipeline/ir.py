"""Normalized intermediate representation (Stage E).

The IR is the pipeline's canonical *working* document: plain JSON-safe
dicts assembled from per-file extraction artifacts + OCR artifacts. It is
stored as a ``VvlDerivedArtifact`` (``extracted_text`` kind) — never as a
DB JSON column — and consumed by ``structure``/``canonicalize``.

Shape::

    {
      'pipeline_version': str,
      'doc_metadata': {...},                 # merged adapter metadata
      'source_files': [{ordinal, filename, mime, size, checksum}],
      'pages': [PageExtraction dicts ...],   # global page numbers
      'extraction': {'adapters': [{name, version, per_file: [...]}]},
      'ocr': {'engine': str, 'engine_version': str,
              'pages': {page_number: OCRPageResult dict}},
      'warnings': [...],
    }
"""


def new_ir(pipeline_version: str) -> dict:
    return {
        'pipeline_version': pipeline_version,
        'doc_metadata': {},
        'source_files': [],
        'pages': [],
        'extraction': {'adapters': []},
        'ocr': {'engine': '', 'engine_version': '', 'pages': {}},
        'warnings': [],
    }


def merge_extraction(ir: dict, file_result: dict,
                     ordinal: int, filename: str) -> None:
    """Merge one file's ExtractionResult dict into the IR.

    ``file_result`` is ``ExtractionResult.to_dict()`` output. Adapter
    metadata merges (first non-empty wins per key); pages are appended —
    page numbers are already global via ``page_offset``.
    """
    adapter_name = file_result.get('adapter', '')
    adapter_version = file_result.get('adapter_version', '')
    ir['extraction']['adapters'].append({
        'ordinal': ordinal,
        'adapter': adapter_name,
        'adapter_version': adapter_version,
        'page_model': (file_result.get('doc_metadata') or {}).get(
            'page_model', ''),
    })
    for key, value in (file_result.get('doc_metadata') or {}).items():
        if value not in (None, '', {}, []) and key not in ir['doc_metadata']:
            ir['doc_metadata'][key] = value
    for warning in file_result.get('warnings') or []:
        ir['warnings'].append({'code': str(warning), 'file': filename})
    ir['pages'].extend(file_result.get('pages') or [])


def attach_ocr(ir: dict, engine: str, engine_version: str,
               page_results: list) -> None:
    """Attach OCR results: replaces page content for OCR'd pages.

    ``page_results``: list of ``OCRPageResult.to_dict()``. For each OCR'd
    page we append OCR-sourced blocks to the page's block list (native
    blocks, if any, are kept but flagged — mixed pages keep both with
    per-block ``source`` provenance).
    """
    ir['ocr']['engine'] = engine
    ir['ocr']['engine_version'] = engine_version
    by_page = {p['number']: p for p in ir['pages']}
    for res in page_results:
        pno = res.get('page')
        page = by_page.get(pno)
        ir['ocr']['pages'][str(pno)] = res
        if page is None:
            continue
        page['ocr_applied'] = True
        page['ocr_confidence'] = res.get('mean_confidence')
        if res.get('error'):
            page.setdefault('warnings', []).append(
                f"ocr_error: {res['error']}")
            continue
        # Convert OCR lines → blocks. Pixel bbox → normalized later at
        # canonicalize time; store raw pixel coords + render dpi in meta.
        for line in res.get('lines') or []:
            page['blocks'].append({
                'kind': 'ocr_text',
                'text': line.get('text', ''),
                'page': pno,
                'source': 'ocr',
                'confidence': line.get('confidence'),
                'bbox': line.get('bbox'),
                'meta': {'dpi': res.get('dpi', 200)},
            })
        page['blocks'].sort(key=lambda b: (
            (b.get('bbox') or [0, 0])[1], (b.get('bbox') or [0, 0])[0]))


def ir_page_outcome(page: dict, ocr_min_chars: int) -> str:
    """Classify a page for ``extraction_quality.page_outcomes``."""
    blocks = page.get('blocks') or []
    has_text = any(
        b.get('text', '').strip() and b.get('kind') != 'figure'
        for b in blocks)
    if page.get('ocr_applied') and has_text:
        return 'extracted'
    if page.get('needs_ocr') and not page.get('ocr_applied'):
        return 'skipped' if not blocks else 'pending'
    if has_text:
        return 'extracted'
    if any(b.get('kind') == 'figure' for b in blocks):
        return 'blank'
    return 'blank' if not blocks else 'extracted'
