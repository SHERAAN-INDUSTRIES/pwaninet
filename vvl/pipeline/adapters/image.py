"""Raster-image adapter — images have no text layer.

Produces a single-page ``PageExtraction`` containing one ``figure`` block
per image (the image itself) so the document still has structure; the
``ocr`` stage replaces/augments content when an OCR provider is available.
"""

from .base import AdapterContext, AdapterError, Block, ExtractionResult, \
    PageExtraction


class ImageAdapter:
    name = 'pillow'
    version = '13.0.0'
    supported_mime = frozenset({
        'image/png', 'image/jpeg', 'image/tiff', 'image/bmp',
        'image/webp', 'image/gif'})
    covered_stages = frozenset({'extract', 'structure'})

    def extract(self, ctx: AdapterContext) -> ExtractionResult:
        from PIL import Image
        from django.conf import settings

        Image.MAX_IMAGE_PIXELS = int(
            getattr(settings, 'VVL_MAX_IMAGE_PIXELS', 40_000_000))
        try:
            with Image.open(ctx.path) as im:
                im.verify()
            with Image.open(ctx.path) as im:
                width, height = im.size
                n_frames = getattr(im, 'n_frames', 1)
        except Exception as exc:  # noqa: BLE001
            raise AdapterError('corrupt_document',
                               f'image decode failed: {exc}') from exc

        result = ExtractionResult(adapter=self.name,
                                  adapter_version=self.version,
                                  doc_metadata={'width': width,
                                                'height': height,
                                                'frames': n_frames})
        # Multi-frame TIFF/GIF → one page per frame (bounded).
        max_pages = int(getattr(settings, 'VVL_MAX_PAGES', 1000))
        frames = min(n_frames, max_pages)
        for idx in range(frames):
            page = PageExtraction(number=ctx.page_offset + idx + 1)
            page.width, page.height = float(width), float(height)
            page.unit = 'px'
            page.blocks.append(Block(
                kind='figure', text='', page=page.number, image=True,
                source='native'))
            page.needs_ocr = True   # images always need OCR for text
            result.pages.append(page)
        if n_frames > frames:
            result.warnings.append(
                f'image truncated to {frames} of {n_frames} frames')
        return result
