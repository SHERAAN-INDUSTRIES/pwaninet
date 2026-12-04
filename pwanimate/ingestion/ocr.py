"""
Selective OCR routing for document ingestion (RAG-I01, RAG-R03 doc 03 §3.3).

Native text extraction always runs first. Only pages whose native text
layer is absent or below a density threshold are routed to OCR. Every OCR
attempt records provenance (engine, confidence where available) and every
unavailable/failed OCR records an explicit processing gap — pages are never
silently skipped.

Engine detection is deliberately conservative: the heavyweight local vision
path is only used when already configured; no new models are downloaded.
"""

import io
import logging
import shutil
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Protocol, Tuple

logger = logging.getLogger(__name__)

# A page with fewer native chars than this (and containing images or being
# essentially empty) is treated as a scan candidate. Confirmed-blank pages
# are distinguished from extraction failures by image content analysis.
DEFAULT_LOW_TEXT_THRESHOLD = 40


@dataclass
class PageTextStats:
    """Native text-layer quality signals for one page."""
    page_number: int
    char_count: int
    text_block_count: int
    image_block_count: int
    drawing_count: int = 0

    @property
    def has_substantial_text(self) -> bool:
        return self.char_count >= DEFAULT_LOW_TEXT_THRESHOLD

    @property
    def looks_blank(self) -> bool:
        """Confirmed blank: no meaningful text AND no image/drawing content."""
        return (
            self.char_count < DEFAULT_LOW_TEXT_THRESHOLD
            and self.image_block_count == 0
            and self.drawing_count == 0
        )

    @property
    def is_scan_candidate(self) -> bool:
        """Low text but visual content present → likely a scanned page."""
        return (
            not self.has_substantial_text
            and (self.image_block_count > 0 or self.drawing_count > 0)
        )


@dataclass
class OcrResult:
    """Outcome of an OCR attempt on a single page region."""
    text: str
    engine: str
    confidence: Optional[float] = None
    provenance: Dict[str, Any] = field(default_factory=dict)
    error: Optional[str] = None

    @property
    def ok(self) -> bool:
        return bool(self.text.strip()) and self.error is None


class OcrEngine(Protocol):
    """Minimal OCR engine contract."""
    name: str

    def is_available(self) -> bool: ...
    def ocr_image(self, image_bytes: bytes, page_number: int) -> OcrResult: ...


class TesseractOcrEngine:
    """Tesseract via pytesseract + the tesseract binary (optional dependency)."""

    name = "tesseract"

    def __init__(self):
        self._available: Optional[bool] = None

    def is_available(self) -> bool:
        if self._available is None:
            try:
                import pytesseract  # noqa: F401
                self._available = shutil.which("tesseract") is not None
            except ImportError:
                self._available = False
        return self._available

    def ocr_image(self, image_bytes: bytes, page_number: int) -> OcrResult:
        if not self.is_available():
            return OcrResult(text="", engine=self.name,
                             error="tesseract engine not installed")
        try:
            import pytesseract
            from PIL import Image
            img = Image.open(io.BytesIO(image_bytes))
            text = pytesseract.image_to_string(img)
            try:
                data = pytesseract.image_to_data(img, output_type=pytesseract.Output.DICT)
                confs = [c for c in data.get('conf', []) if isinstance(c, (int, float)) and c >= 0]
                confidence = (sum(confs) / len(confs) / 100.0) if confs else None
            except Exception:
                confidence = None
            return OcrResult(
                text=text or "", engine=self.name, confidence=confidence,
                provenance={'page_number': page_number, 'engine': self.name},
            )
        except Exception as exc:  # noqa: BLE001
            return OcrResult(text="", engine=self.name,
                             error=f"tesseract failed: {exc}")


class UnavailableOcrEngine:
    """Explicit-null engine: reports unavailability instead of pretending."""

    name = "unavailable"

    def is_available(self) -> bool:
        return False

    def ocr_image(self, image_bytes: bytes, page_number: int) -> OcrResult:
        return OcrResult(
            text="", engine=self.name,
            error="no OCR engine available (install tesseract or configure an OCR provider)",
        )


def get_ocr_engine() -> OcrEngine:
    """
    Resolve the best available OCR engine.

    Order: tesseract (local, lightweight) → unavailable (explicit gap).
    The heavyweight Ollama vision path is intentionally NOT auto-selected
    for page OCR: it is attachment-scoped, slow, and would violate the
    resource budget without demonstrated necessity.
    """
    engine = TesseractOcrEngine()
    if engine.is_available():
        return engine
    return UnavailableOcrEngine()


def analyze_pdf_page(page) -> PageTextStats:
    """
    Compute native text-layer stats for a PyMuPDF page (no OCR performed).
    """
    stats = PageTextStats(page_number=page.number + 1, char_count=0,
                          text_block_count=0, image_block_count=0, drawing_count=0)
    try:
        blocks = page.get_text("blocks") or []
    except Exception:  # noqa: BLE001
        blocks = []
    for block in blocks:
        if len(block) >= 6:
            btype = block[6]
            if btype == 0:
                stats.text_block_count += 1
                stats.char_count += len((block[4] or "").strip())
            elif btype == 1:
                stats.image_block_count += 1
    try:
        stats.drawing_count = len(page.get_drawings())
    except Exception:  # noqa: BLE001
        stats.drawing_count = 0
    return stats


def render_page_png(page, dpi: int = 150) -> bytes:
    """Render a PyMuPDF page to PNG bytes for OCR input."""
    zoom = dpi / 72.0
    pix = page.get_pixmap(matrix=__import__('fitz').Matrix(zoom, zoom))
    return pix.tobytes("png")


def ocr_pdf_page(page, engine: Optional[OcrEngine] = None) -> Tuple[OcrResult, PageTextStats]:
    """
    Run selective OCR on a single PDF page.

    Returns (OcrResult, PageTextStats). The caller decides routing; this
    function renders the page and invokes the resolved engine.
    """
    stats = analyze_pdf_page(page)
    engine = engine or get_ocr_engine()
    if not engine.is_available():
        return OcrResult(text="", engine=engine.name,
                         error="OCR engine unavailable"), stats
    try:
        png = render_page_png(page)
    except Exception as exc:  # noqa: BLE001
        return OcrResult(text="", engine=engine.name,
                         error=f"page render failed: {exc}"), stats
    return engine.ocr_image(png, stats.page_number), stats
