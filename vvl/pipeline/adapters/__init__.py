"""Adapter registry — (family → ordered extract adapters) + OCR providers.

Fallback chains are ordered; the first adapter whose ``supported_mime``
covers the file's detected MIME and whose ``extract()`` succeeds wins.
Selections are recorded into checkpoint payloads / provenance so runs are
auditable and rollback-able (adapter-architecture §2.8).

Imports are lazy inside functions so Celery workers for non-extraction
stages never pay heavy import costs (adapter-architecture §2.3).
"""

_EXTRACT_REGISTRY = {
    'pdf': ('vvl.pipeline.adapters.pdf:PdfAdapter',),
    'docx': ('vvl.pipeline.adapters.office:DocxAdapter',),
    'pptx': ('vvl.pipeline.adapters.office:PptxAdapter',),
    'xlsx': ('vvl.pipeline.adapters.office:XlsxAdapter',),
    'text': ('vvl.pipeline.adapters.text:PlainTextAdapter',),
    'html': ('vvl.pipeline.adapters.text:HtmlAdapter',),
    'csv': ('vvl.pipeline.adapters.text:CsvAdapter',),
    'image': (),   # images have no text layer; handled by OCR path
}

_OCR_PROVIDERS = {
    'rapidocr': 'vvl.pipeline.adapters.ocr:RapidOCRProvider',
    'tesseract': 'vvl.pipeline.adapters.ocr:TesseractProvider',
}


def _load(path: str):
    import importlib
    module_name, cls_name = path.rsplit(':', 1)
    return getattr(importlib.import_module(module_name), cls_name)


def extract_adapters(family: str) -> list:
    """Ordered adapter instances for a detect.py family."""
    return [_load(p)() for p in _EXTRACT_REGISTRY.get(family, ())]


def ocr_providers():
    """All OCR provider instances (availability checked per provider)."""
    return [_load(p)() for p in _OCR_PROVIDERS.values()]


def select_ocr_provider():
    """Pick the OCR provider per ``settings.VVL_OCR_PROVIDER``.

    Returns (provider_instance, name) or (None, reason).
    """
    from django.conf import settings
    pref = getattr(settings, 'VVL_OCR_PROVIDER', 'auto')
    providers = {p.name: p for p in ocr_providers()}
    if pref == 'none':
        return None, 'disabled'
    if pref in providers:
        p = providers[pref]
        return (p, p.name) if p.available() else (None, f'{pref}_unavailable')
    # auto: first available in declaration order
    for name in _OCR_PROVIDERS:
        p = providers[name]
        if p.available():
            return p, name
    return None, 'no_ocr_provider_available'
