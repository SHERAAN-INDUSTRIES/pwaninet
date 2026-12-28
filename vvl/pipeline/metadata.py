"""Stage S8 — document metadata extraction → candidate assertions.

Produces candidate metadata (title/author/date/subject/language/kind)
with source + confidence. Candidates are *assertions*, never verified
facts — ``classify`` persists them as ``VvlMetadataAssertion`` rows.
"""

import re

_PDF_DATE_RE = re.compile(r'^D:(\d{4})(\d{2})?(\d{2})?')


def _pdf_date(value: str):
    """'D:YYYYMMDDHHmmSSOHH'mm' → ISO date or None."""
    if not value:
        return None
    m = _PDF_DATE_RE.match(value.strip())
    if not m:
        return None
    y, mo, d = m.group(1), m.group(2) or '01', m.group(3) or '01'
    try:
        return f'{y}-{mo}-{d}'
    except Exception:  # noqa: BLE001
        return None


def _guess_language(text: str) -> tuple:
    """Deterministic Unicode-range language guess → (code, confidence).

    Deliberately small: enough for provenance-honest 'en' vs obvious
    non-Latin scripts. Anything ambiguous returns ('', 0.0) — no guessing.
    """
    if not text:
        return '', 0.0
    sample = text[:20000]
    counts = {'ja': 0, 'ko': 0, 'ru': 0, 'ar': 0, 'zh': 0, 'latin': 0}
    for ch in sample:
        o = ord(ch)
        if 0x3040 <= o <= 0x30FF:
            counts['ja'] += 1
        elif 0xAC00 <= o <= 0xD7AF or 0x1100 <= o <= 0x11FF:
            counts['ko'] += 1
        elif 0x0400 <= o <= 0x04FF:
            counts['ru'] += 1
        elif 0x0600 <= o <= 0x06FF:
            counts['ar'] += 1
        elif 0x4E00 <= o <= 0x9FFF:
            counts['zh'] += 1
        elif ch.isalpha() and o < 0x2500:
            counts['latin'] += 1
    total = sum(counts.values())
    if not total:
        return '', 0.0
    best = max(counts, key=counts.get)
    if best == 'latin':
        return 'en', 0.55 if counts['latin'] / total > 0.7 else 0.3
    if counts[best] / total > 0.3:
        return {'ja': 'ja', 'ko': 'ko', 'ru': 'ru', 'ar': 'ar',
                'zh': 'zh'}[best], 0.6
    return '', 0.0


def extract_candidates(ir: dict, document, version,
                       structure: dict) -> list:
    """IR → list of candidate dicts for S9 persistence.

    Each: {field, value, source, confidence}
    """
    cands = []
    meta = ir.get('doc_metadata') or {}
    filename = ''
    source_files = ir.get('source_files') or []
    if source_files:
        filename = source_files[0].get('filename', '')

    def add(field, value, source, confidence):
        value = (value or '').strip() if isinstance(value, str) else value
        if value in (None, ''):
            return
        cands.append({'field': field, 'value': str(value)[:2000],
                      'source': source, 'confidence': confidence})

    # -- direct metadata fields ------------------------------------------------
    add('title', meta.get('title'), 'document_metadata', 0.9)
    add('author', meta.get('author'), 'document_metadata', 0.9)
    add('subject', meta.get('subject'), 'document_metadata', 0.8)
    add('keywords', meta.get('keywords'), 'document_metadata', 0.7)

    created = _pdf_date(meta.get('creationDate') or meta.get('created') or '')
    modified = _pdf_date(meta.get('modDate') or meta.get('modified') or '')
    add('published_at', created or modified, 'document_metadata', 0.7)

    # -- filename-derived title (only when no metadata title) ------------------
    if not meta.get('title') and filename:
        stem = filename.rsplit('.', 1)[0].replace('_', ' ').replace('-', ' ')
        stem = ' '.join(w.capitalize() for w in stem.split())
        if stem:
            add('title', stem, 'filename', 0.4)

    # -- first heading as title fallback ----------------------------------------
    if not any(c['field'] == 'title' for c in cands):
        for el in (structure.get('elements') or []):
            if el.get('element_type') == 'heading' and el.get('text'):
                add('title', el['text'], 'structure', 0.5)
                break

    # -- language heuristic ------------------------------------------------------
    sample = ' '.join(
        (el.get('text') or '')[:500]
        for el in (structure.get('elements') or [])[:50])
    lang, lang_conf = _guess_language(sample)
    if lang:
        add('language', lang, 'heuristic', lang_conf)

    # -- kind from MIME family ---------------------------------------------------
    family = ''
    if source_files:
        mime = source_files[0].get('mime', '')
        family = _family_of_mime(mime)
    kind_map = {'pdf': 'document', 'docx': 'document', 'pptx': 'presentation',
                'xlsx': 'spreadsheet', 'html': 'webpage', 'csv': 'dataset',
                'text': 'document', 'image': 'scanned_document'}
    if family in kind_map:
        add('kind', kind_map[family], 'mime_family', 0.6)

    # -- institutional fields: never guessed ------------------------------------
    # institution/faculty/department/course require Phase-5 taxonomy or
    # explicit verified metadata — deliberately not inferred here.
    return cands


def _family_of_mime(mime: str) -> str:
    from .detect import SUPPORTED_MIMES
    return SUPPORTED_MIMES.get(mime, '')
