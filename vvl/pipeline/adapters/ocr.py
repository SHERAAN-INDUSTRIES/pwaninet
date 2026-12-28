"""OCR providers — pluggable engines behind one interface.

Providers are selected by ``settings.VVL_OCR_PROVIDER`` (``auto`` = first
available). Each provider exposes:

- ``name`` / ``version()`` — recorded into provenance (``extractor``).
- ``available()`` — cheap capability probe (no model load).
- ``ocr_image(image)`` — PIL image → ``(lines, mean_confidence)`` where
  lines are ``(text, [x0,y0,x1,y1], confidence)`` in *pixel* coordinates of
  the rendered input.

``rapidocr`` is the default in this environment (pure-pip ONNX, ~15 MB
models, CPU). ``tesseract`` activates only when the CLI + traineddata are
present — matching the research recommendation without requiring it.
"""

import shutil
import subprocess
import tempfile
from statistics import mean

from .base import OCRLine


class OCRUnavailable(RuntimeError):
    pass


class RapidOCRProvider:
    name = 'rapidocr'

    _engine = None

    def available(self) -> bool:
        try:
            import rapidocr_onnxruntime  # noqa: F401
            return True
        except Exception:  # noqa: BLE001
            return False

    def version(self) -> str:
        try:
            import rapidocr_onnxruntime
            return getattr(rapidocr_onnxruntime, '__version__', 'unknown')
        except Exception:  # noqa: BLE001
            return 'unknown'

    def _get_engine(self):
        if self._engine is None:
            import numpy as np
            from rapidocr_onnxruntime import RapidOCR
            self._engine = RapidOCR()
        return self._engine

    def ocr_image(self, image):
        """PIL Image → (lines, mean_confidence)."""
        import numpy as np
        arr = np.array(image.convert('RGB'))
        engine = self._get_engine()
        result, _elapse = engine(arr)
        lines = []
        scores = []
        for item in result or []:
            box, text, score = item[0], item[1], item[2]
            if not text or not str(text).strip():
                continue
            xs = [p[0] for p in box]
            ys = [p[1] for p in box]
            lines.append(OCRLine(
                text=str(text).strip(),
                bbox=[round(min(xs), 1), round(min(ys), 1),
                      round(max(xs), 1), round(max(ys), 1)],
                confidence=float(score)))
            scores.append(float(score))
        return lines, (mean(scores) if scores else None)


class TesseractProvider:
    name = 'tesseract'

    def _binary(self):
        return shutil.which('tesseract')

    def available(self) -> bool:
        if not self._binary():
            return False
        # traineddata presence is verified lazily; the CLI listing is cheap.
        try:
            out = subprocess.run(
                [self._binary(), '--list-langs'], capture_output=True,
                text=True, timeout=15)
            return 'eng' in (out.stdout or '') or bool(
                (out.stdout or '').strip())
        except Exception:  # noqa: BLE001
            return False

    def version(self) -> str:
        try:
            out = subprocess.run([self._binary(), '--version'],
                                 capture_output=True, text=True, timeout=15)
            first = (out.stdout or out.stderr or '').splitlines()
            return first[0].strip() if first else 'unknown'
        except Exception:  # noqa: BLE001
            return 'unknown'

    def ocr_image(self, image):
        """PIL Image → TSV parse → (lines, mean_confidence)."""
        binary = self._binary()
        if not binary:
            raise OCRUnavailable('tesseract binary not found')
        with tempfile.TemporaryDirectory(prefix='vvl-ocr-') as td:
            img_path = f'{td}/in.png'
            image.convert('RGB').save(img_path)
            try:
                proc = subprocess.run(
                    [binary, img_path, 'stdout', '-l', 'eng', 'tsv'],
                    capture_output=True, text=True, timeout=300)
            except subprocess.TimeoutExpired as exc:
                raise OCRUnavailable('tesseract timed out') from exc
            if proc.returncode != 0:
                raise OCRUnavailable(
                    f'tesseract failed: {(proc.stderr or "")[:300]}')
            lines = self._parse_tsv(proc.stdout)
        scores = [l.confidence for l in lines]
        return lines, (mean(scores) if scores else None)

    @staticmethod
    def _parse_tsv(tsv: str):
        """Group TSV word rows (level 5) into lines by (block, par, line)."""
        import csv as _csv
        import io as _io
        groups = {}
        reader = _csv.DictReader(_io.StringIO(tsv), delimiter='\t')
        for row in reader:
            if row.get('level') != '5':
                continue
            text = (row.get('text') or '').strip()
            try:
                conf = float(row.get('conf') or -1)
            except ValueError:
                conf = -1.0
            if not text or conf < 0:
                continue
            key = (row.get('block_num'), row.get('par_num'),
                   row.get('line_num'))
            groups.setdefault(key, []).append({
                'text': text, 'conf': conf / 100.0,
                'left': int(row.get('left') or 0),
                'top': int(row.get('top') or 0),
                'w': int(row.get('width') or 0),
                'h': int(row.get('height') or 0)})
        lines = []
        for words in groups.values():
            words.sort(key=lambda w: w['left'])
            text = ' '.join(w['text'] for w in words)
            conf = mean(w['conf'] for w in words)
            x0 = min(w['left'] for w in words)
            y0 = min(w['top'] for w in words)
            x1 = max(w['left'] + w['w'] for w in words)
            y1 = max(w['top'] + w['h'] for w in words)
            lines.append(OCRLine(text=text,
                                 bbox=[x0, y0, x1, y1],
                                 confidence=round(conf, 4)))
        return lines
