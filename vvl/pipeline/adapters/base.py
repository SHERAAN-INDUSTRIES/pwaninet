"""DocumentAdapter protocol + shared result types (processing spec §6).

Adapters are pure extraction engines: they read file bytes/paths and return
result objects. They NEVER import Django models, never write VVL storage,
never emit events — ``vvl.pipeline.runner`` owns persistence.

All results are JSON-serializable dicts/dataclasses so they can be stored
verbatim as stage artifacts.
"""

from dataclasses import dataclass, field
from typing import Optional, Protocol, runtime_checkable


class AdapterError(Exception):
    """Adapter failure with machine-readable code + retry policy."""

    def __init__(self, code: str, message: str, *, retryable: bool = False):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable


@dataclass
class AdapterContext:
    """Everything an adapter needs for one original file."""

    path: str                 # local filesystem path of the original
    mime: str                 # detected MIME (content-sniffed)
    family: str               # detect.py family key
    ordinal: int              # VvlOriginalFile.ordinal
    workdir: str              # per-run temp dir (adapter may write here)
    page_offset: int = 0      # global page-number offset for multi-file docs
    limits: dict = field(default_factory=dict)


@dataclass
class Block:
    """One extracted content block on a page (internal IR unit)."""

    kind: str                 # text|heading|list_item|table|figure|caption|
                              # code|quote|footnote|page_furniture|formula
    text: str
    page: int
    bbox: Optional[list] = None        # [x0,y0,x1,y1] in page points
    level: int = 0                     # heading level (1..6)
    font_size: float = 0.0
    source: str = 'native'             # native|ocr
    confidence: Optional[float] = None
    table: Optional[dict] = None       # {'rows': [[str]], 'header_row': bool}
    items: Optional[list] = None       # grouped list items (structure stage)
    image: bool = False
    meta: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        d = {'kind': self.kind, 'text': self.text, 'page': self.page,
             'source': self.source}
        if self.bbox is not None:
            d['bbox'] = self.bbox
        if self.level:
            d['level'] = self.level
        if self.font_size:
            d['font_size'] = round(self.font_size, 2)
        if self.confidence is not None:
            d['confidence'] = round(self.confidence, 4)
        if self.table is not None:
            d['table'] = self.table
        if self.items is not None:
            d['items'] = self.items
        if self.image:
            d['image'] = True
        if self.meta:
            d['meta'] = self.meta
        return d


@dataclass
class PageExtraction:
    """Per-page extraction output — the checkpoint/provenance unit."""

    number: int               # global page number (1-based)
    width: float = 0.0
    height: float = 0.0
    unit: str = 'pt'
    rotation: int = 0
    blocks: list = field(default_factory=list)   # list[Block]
    text_layer_chars: int = 0    # native text chars found (pre-OCR)
    needs_ocr: bool = False
    ocr_applied: bool = False
    ocr_confidence: Optional[float] = None
    warnings: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            'number': self.number,
            'size': {'width': self.width, 'height': self.height,
                     'unit': self.unit},
            'rotation': self.rotation,
            'blocks': [b.to_dict() for b in self.blocks],
            'text_layer_chars': self.text_layer_chars,
            'needs_ocr': self.needs_ocr,
            'ocr_applied': self.ocr_applied,
            'ocr_confidence': self.ocr_confidence,
            'warnings': self.warnings,
        }


@dataclass
class ExtractionResult:
    """Adapter extract() output for one original file."""

    adapter: str
    adapter_version: str
    pages: list = field(default_factory=list)        # list[PageExtraction]
    doc_metadata: dict = field(default_factory=dict)  # raw metadata hints
    warnings: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            'adapter': self.adapter,
            'adapter_version': self.adapter_version,
            'doc_metadata': self.doc_metadata,
            'warnings': self.warnings,
            'pages': [p.to_dict() for p in self.pages],
        }


@dataclass
class OCRLine:
    """One OCR text line with geometry + confidence."""

    text: str
    bbox: list                   # [x0,y0,x1,y1] pixels at OCR render scale
    confidence: float            # 0..1


@dataclass
class OCRPageResult:
    page: int                    # global page number
    lines: list = field(default_factory=list)   # list[OCRLine]
    mean_confidence: Optional[float] = None
    engine: str = ''
    engine_version: str = ''
    elapsed_seconds: float = 0.0
    error: str = ''

    def to_dict(self) -> dict:
        return {
            'page': self.page,
            'engine': self.engine,
            'engine_version': self.engine_version,
            'mean_confidence': self.mean_confidence,
            'elapsed_seconds': round(self.elapsed_seconds, 3),
            'error': self.error,
            'lines': [{'text': l.text, 'bbox': l.bbox,
                       'confidence': round(l.confidence, 4)}
                      for l in self.lines],
        }


@runtime_checkable
class DocumentAdapter(Protocol):
    """VVL-owned adapter contract (processing spec §6)."""

    name: str
    version: str
    supported_mime: frozenset
    covered_stages: frozenset

    def extract(self, ctx: AdapterContext) -> ExtractionResult: ...

    def ocr_pages(self, ctx: AdapterContext,
                  page_numbers: list,
                  render_dpi: int) -> list: ...
