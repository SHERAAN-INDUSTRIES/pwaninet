"""Pipeline runner — stage execution, checkpoints, artifacts, transitions.

One Celery task per stage (``vvl.tasks.run_stage``) calls
``execute_stage(run_id, stage)``. The runner:

- is idempotent: SUCCEEDED/SKIPPED stage runs return immediately
- records RUNNING/SUCCEEDED/FAILED + attempt_count on ``VvlProcessingStageRun``
- stores stage outputs as ``VvlDerivedArtifact`` rows + private-storage
  objects (never large JSON in DB columns)
- writes ``VvlProcessingCheckpoint`` payloads for resume
- on terminal failure marks the run/version failed and emits
  ``document.version.failed`` via the Phase-1 service

Stage functions are pure-ish: they read ORM + storage, return a summary
dict; all persistence goes through the helpers below.
"""

import io
import json
import logging
import os
import tempfile
import time
from dataclasses import dataclass

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .. import hashing, ids, services, storage
from ..models import (VvlDerivedArtifact, VvlDocumentVersion,
                      VvlOriginalFile, VvlProcessingCheckpoint,
                      VvlProcessingRun, VvlProcessingStageRun)
from . import canonicalize, classify, detect, ir as ir_mod, metadata, \
    structure as structure_mod
from .stages import (NON_RETRYABLE_CODES, PIPELINE_VERSION, STAGES,
                     next_stage, stage_index)

logger = logging.getLogger('vvl.pipeline')

ARTIFACT_KIND = {
    'extraction': VvlDerivedArtifact.Kind.EXTRACTED_TEXT,
    'ir': VvlDerivedArtifact.Kind.EXTRACTED_TEXT,
    'structure': VvlDerivedArtifact.Kind.EXTRACTED_TEXT,
    'metadata': VvlDerivedArtifact.Kind.EXTRACTED_TEXT,
    'ocr': VvlDerivedArtifact.Kind.EXTRACTED_TEXT,
    'canonical': VvlDerivedArtifact.Kind.CANONICAL_JSON,
    'work': VvlDerivedArtifact.Kind.OTHER,
}


class StageError(Exception):
    """Stage failure with machine-readable code + retry policy."""

    def __init__(self, code: str, message: str, *, retryable: bool = False):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable


class RetryableStageError(StageError):
    def __init__(self, code: str, message: str):
        super().__init__(code, message, retryable=True)


@dataclass
class RunContext:
    run: VvlProcessingRun
    version: VvlDocumentVersion
    stage_run: VvlProcessingStageRun
    workdir: str


# ---------------------------------------------------------------------------
# Persistence helpers
# ---------------------------------------------------------------------------

def _save_artifact(version, name: str, data: bytes, *,
                   artifact_kind: str, produced_by_stage: str,
                   mime='application/json', meta=None) -> VvlDerivedArtifact:
    """Write bytes to private storage + create the artifact row.

    Content-addressed naming keeps re-runs idempotent (same key → same
    object; the row is get-or-create on (version, kind, storage_key))."""
    kind = ARTIFACT_KIND.get(artifact_kind, artifact_kind)
    backend = storage.get_storage()
    checksum, size = storage.checksum_fileobj(io.BytesIO(data))
    doc = version.document
    key = storage.storage_key(doc.pk, version.pk, 'artifact', name)
    backend.save(key, io.BytesIO(data))
    art, _ = VvlDerivedArtifact.objects.get_or_create(
        version=version, kind=kind, storage_key=key,
        defaults={
            'mime_type': mime, 'size_bytes': size, 'checksum': checksum,
            'produced_by_stage': produced_by_stage,
            'metadata': meta or {},
        })
    return art


def _save_json_artifact(version, name: str, payload, *,
                        artifact_kind: str, produced_by_stage: str,
                        meta=None) -> VvlDerivedArtifact:
    data = json.dumps(payload, ensure_ascii=False,
                      separators=(',', ':')).encode('utf-8')
    return _save_artifact(version, name, data,
                          artifact_kind=artifact_kind,
                          produced_by_stage=produced_by_stage, meta=meta)


def _load_artifact(version, name: str):
    """Load a JSON artifact previously written under 'artifact/<name>'."""
    doc = version.document
    key = storage.storage_key(doc.pk, version.pk, 'artifact', name)
    backend = storage.get_storage()
    if not backend.exists(key):
        return None
    with backend.open(key) as fh:
        return json.loads(fh.read().decode('utf-8'))


def _checkpoint(stage_run, payload: dict, *, cursor=''):
    VvlProcessingCheckpoint.objects.create(
        stage_run=stage_run, cursor=cursor[:255],
        payload=payload,
        payload_hash=hashing.content_hash_bytes(
            json.dumps(payload, sort_keys=True,
                       separators=(',', ':')).encode('utf-8')))


def _latest_checkpoint(stage_run):
    return (VvlProcessingCheckpoint.objects
            .filter(stage_run=stage_run)
            .order_by('-id').first())


def _stage_payload(stage_run, key):
    """Return ``payload[key]`` from the newest checkpoint that contains it.

    Stages append a trailing ``{'summary': ...}`` checkpoint on success, so
    the *latest* checkpoint is not necessarily the one holding stage data —
    scan newest→oldest for the requested key instead.
    """
    for cp in (VvlProcessingCheckpoint.objects
               .filter(stage_run=stage_run).order_by('-id')):
        if isinstance(cp.payload, dict) and key in cp.payload:
            return cp.payload.get(key)
    return None


def _materialize(version, workdir: str):
    """Copy originals from private storage into ``workdir``.

    Returns list of (VvlOriginalFile, local_path) ordered by ordinal."""
    backend = storage.get_storage()
    out = []
    for of in version.original_files.order_by('ordinal'):
        safe = ''.join(c for c in of.original_filename
                       if c.isalnum() or c in '._-') or 'file.bin'
        path = os.path.join(workdir, f'{of.ordinal}-{safe}')
        with backend.open(of.storage_key) as src, \
                open(path, 'wb') as dst:
            while True:
                chunk = src.read(1024 * 1024)
                if not chunk:
                    break
                dst.write(chunk)
        out.append((of, path))
    return out


def _inspect_all(version, workdir):
    """S0: content-sniff every original → list of FileInspection dicts."""
    backend = storage.get_storage()
    verdicts = []
    for of in version.original_files.order_by('ordinal'):
        with backend.open(of.storage_key) as fh:
            header = fh.read(8192)
        insp = detect.inspect_head(of.original_filename,
                                   int(of.size_bytes or 0), header)
        verdicts.append({
            'ordinal': of.ordinal,
            'filename': of.original_filename,
            'size_bytes': insp.size_bytes,
            'detected_mime': insp.detected_mime,
            'family': insp.family,
            'supported': insp.supported,
            'error_code': insp.error_code,
            'error_message': insp.error_message,
            'warnings': insp.warnings,
        })
    return verdicts


# ---------------------------------------------------------------------------
# Stage implementations
# ---------------------------------------------------------------------------

def _stage_identify(ctx: RunContext):
    verdicts = _inspect_all(ctx.version, ctx.workdir)
    bad = [v for v in verdicts if not v['supported']]
    _checkpoint(ctx.stage_run, {'files': verdicts})
    if bad:
        first = bad[0]
        raise StageError(first['error_code'] or 'unsupported_format',
                         first['error_message'] or 'unsupported file type')
    return {'files': verdicts}


def _stage_validate(ctx: RunContext):
    from django.conf import settings
    verdicts = _inspect_all(ctx.version, ctx.workdir)
    max_files = int(getattr(settings, 'VVL_MAX_FILES_PER_VERSION', 20))
    if len(verdicts) > max_files:
        raise StageError('validation_failed',
                         f'{len(verdicts)} files exceeds limit {max_files}')
    problems = []
    for v in verdicts:
        if not v['supported']:
            problems.append(f"file {v['ordinal']}: {v['error_message']}")
        for w in v.get('warnings') or []:
            logger.info('vvl intake warning run=%s file=%s: %s',
                        ctx.run.pk, v['ordinal'], w)
    if problems:
        raise StageError('validation_failed', '; '.join(problems[:5]))
    _checkpoint(ctx.stage_run, {'files': verdicts, 'verdict': 'ok'})
    return {'verdict': 'ok', 'files': len(verdicts)}


def _stage_ingest(ctx: RunContext):
    """Confirm originals persisted + record detected MIME on file rows."""
    backend = storage.get_storage()
    ident = _stage_payload(
        VvlProcessingStageRun.objects.get(run=ctx.run, stage='identify'),
        'files') or []
    mime_by_ordinal = {v['ordinal']: v['detected_mime'] for v in ident}
    checked = 0
    for of in ctx.version.original_files.order_by('ordinal'):
        if not backend.exists(of.storage_key):
            raise RetryableStageError(
                'storage_missing',
                f'original missing in storage: {of.storage_key}')
        size = backend.size(of.storage_key)
        if size != int(of.size_bytes or 0):
            raise RetryableStageError(
                'storage_size_mismatch',
                f'stored size {size} != recorded {of.size_bytes} '
                f'for {of.storage_key}')
        mime = mime_by_ordinal.get(of.ordinal)
        if mime and of.mime_type != mime:
            of.mime_type = mime
            of.save(update_fields=['mime_type'])
        checked += 1
    _checkpoint(ctx.stage_run, {'verified_files': checked})
    return {'verified_files': checked}


def _stage_preprocess(ctx: RunContext):
    """PDF repair when the primary probe fails; otherwise SKIP."""
    from .adapters.pdf import PdfAdapter
    files = _materialize(ctx.version, ctx.workdir)
    repaired = []
    for of, path in files:
        verdict = next(
            (v for v in (_stage_payload(
                VvlProcessingStageRun.objects.get(run=ctx.run,
                                                 stage='identify'),
                'files') or []) if v['ordinal'] == of.ordinal), {})
        if verdict.get('family') != 'pdf':
            continue
        try:
            doc, _ = PdfAdapter.probe(path)
            doc.close()
            continue  # healthy — nothing to repair
        except Exception:  # noqa: BLE001 — probe failed; try repair
            pass
        import pymupdf
        try:
            # Repair = re-save through pymupdf's tolerant parser with
            # garbage collection + deflate (open() takes no repair flags).
            doc = pymupdf.open(path)
            out = os.path.join(ctx.workdir, f'repaired-{of.ordinal}.pdf')
            doc.save(out, garbage=4, deflate=True)
            doc.close()
            data = open(out, 'rb').read()
            art = _save_artifact(
                ctx.version, f'preprocess-{of.ordinal}.pdf', data,
                artifact_kind='work', produced_by_stage='preprocess',
                mime='application/pdf',
                meta={'repaired_from': of.storage_key})
            repaired.append({'ordinal': of.ordinal,
                             'artifact': art.storage_key})
        except Exception as exc:  # noqa: BLE001
            raise StageError('corrupt_document',
                             f'PDF repair failed: {exc}') from exc
    if not repaired:
        ctx.stage_run.status = VvlProcessingStageRun.Status.SKIPPED
        ctx.stage_run.finished_at = timezone.now()
        ctx.stage_run.save(update_fields=['status', 'finished_at'])
        return {'skipped': True}
    _checkpoint(ctx.stage_run, {'repaired': repaired})
    return {'repaired': repaired}


def _run_extract_for_file(ctx, of, path, family, mime):
    """Try the family's adapter chain; return ExtractionResult dict."""
    from .adapters import extract_adapters
    from .adapters.base import AdapterContext, AdapterError
    last_err = None
    for adapter in extract_adapters(family):
        if mime and mime not in adapter.supported_mime \
                and adapter.supported_mime:
            continue
        a_ctx = AdapterContext(path=path, mime=mime, family=family,
                               ordinal=of.ordinal, workdir=ctx.workdir,
                               limits={})
        try:
            result = adapter.extract(a_ctx)
            return result.to_dict(), adapter
        except AdapterError as exc:
            last_err = exc
            if not exc.retryable:
                raise
            continue
        except Exception as exc:  # noqa: BLE001 — adapter crash → next
            last_err = AdapterError('adapter_error', str(exc)[:500])
            continue
    if last_err is not None:
        raise StageError(last_err.code or 'extraction_failed',
                         last_err.message, retryable=last_err.retryable)
    raise StageError('unsupported_format',
                     f'no adapter for family {family!r}')


def _stage_extract(ctx: RunContext):
    from .adapters import extract_adapters  # noqa: F401 — registry touch
    files = _materialize(ctx.version, ctx.workdir)
    # Prefer preprocess-repaired artifacts over damaged originals.
    repaired = {}
    for r in (_stage_payload(
            VvlProcessingStageRun.objects.get(run=ctx.run,
                                             stage='preprocess'),
            'repaired') or []):
        repaired[r['ordinal']] = r['artifact']
    backend = storage.get_storage()
    paths = {}
    for of, path in files:
        art_key = repaired.get(of.ordinal)
        if art_key and backend.exists(art_key):
            rpath = os.path.join(ctx.workdir,
                                 f'repaired-{of.ordinal}.pdf')
            with backend.open(art_key) as src, open(rpath, 'wb') as dst:
                dst.write(src.read())
            paths[of.ordinal] = rpath
        else:
            paths[of.ordinal] = path
    ident = {v['ordinal']: v for v in (_stage_payload(
        VvlProcessingStageRun.objects.get(run=ctx.run, stage='identify'),
        'files') or [])}
    page_offset = 0
    written = []
    needs_ocr_pages = 0
    from django.conf import settings
    min_chars = int(getattr(settings, 'VVL_OCR_MIN_CHARS_PER_PAGE', 20))
    for of, path in files:
        path = paths.get(of.ordinal, path)
        v = ident.get(of.ordinal, {})
        family, mime = v.get('family', ''), v.get('detected_mime', '')
        if family == 'image':
            # images: no text adapter — synthesize single figure page
            result_dict = _image_result(of, path, page_offset)
            adapter_name = 'pillow'
        else:
            result_dict, adapter = _run_extract_for_file(
                ctx, of, path, family, mime)
            adapter_name = adapter.name
        # Persist the per-file page count for shelf covers/metadata —
        # VvlOriginalFile.page_count was previously never populated.
        file_pages = len(result_dict.get('pages') or [])
        if file_pages and of.page_count != file_pages:
            of.page_count = file_pages
            of.save(update_fields=['page_count'])
        # mark OCR need + fix page offsets; keep local index for renderers
        for p in result_dict.get('pages') or []:
            p['local_number'] = p['number']
            p['number'] = page_offset + p['number']
            p['source_ordinal'] = of.ordinal
            chars = p.get('text_layer_chars', 0)
            # OCR applies only to paginated visual formats — office/text
            # adapters don't produce text_layer_chars and must not be
            # routed to OCR.
            if family == 'image' or (
                    family == 'pdf' and chars < min_chars):
                p['needs_ocr'] = True
                needs_ocr_pages += 1
        page_offset += len(result_dict.get('pages') or [])
        art = _save_json_artifact(
            ctx.version, f'extract-{of.ordinal}.json', result_dict,
            artifact_kind='extraction', produced_by_stage='extract',
            meta={'adapter': adapter_name,
                  'family': family, 'mime': mime})
        written.append({'ordinal': of.ordinal, 'artifact': art.storage_key,
                        'pages': len(result_dict.get('pages') or []),
                        'adapter': adapter_name})
    if not written or page_offset == 0:
        raise StageError('no_extractable_content',
                         'extraction produced no pages')
    _checkpoint(ctx.stage_run,
                {'files': written, 'total_pages': page_offset,
                 'needs_ocr_pages': needs_ocr_pages})
    return {'files': written, 'total_pages': page_offset,
            'needs_ocr_pages': needs_ocr_pages}


def _image_result(of, path, page_offset):
    """Synthesize extraction result for raster images without PIL-heavy
    path duplication — delegates to ImageAdapter."""
    from .adapters.image import ImageAdapter
    from .adapters.base import AdapterContext
    adapter = ImageAdapter()
    ctx = AdapterContext(path=path, mime='image/*', family='image',
                         ordinal=of.ordinal, workdir=os.path.dirname(path))
    return adapter.extract(ctx).to_dict()


def _load_extraction_artifacts(ctx):
    """Return list of extraction result dicts in ordinal order."""
    files = (_stage_payload(
        VvlProcessingStageRun.objects.get(run=ctx.run, stage='extract'),
        'files') or [])
    out = []
    for f in sorted(files, key=lambda x: x['ordinal']):
        key = f['artifact']
        backend = storage.get_storage()
        if backend.exists(key):
            with backend.open(key) as fh:
                out.append(json.loads(fh.read().decode('utf-8')))
    return out


def _stage_ocr(ctx: RunContext):
    """OCR pages lacking a usable text layer — checkpointed per page."""
    from django.conf import settings
    results = _load_extraction_artifacts(ctx)
    if not results:
        raise RetryableStageError('missing_artifact',
                                  'extraction artifacts not found')
    needs = []
    for res in results:
        for p in res.get('pages') or []:
            if p.get('needs_ocr'):
                needs.append((res, p))
    if not needs:
        ctx.stage_run.status = VvlProcessingStageRun.Status.SKIPPED
        ctx.stage_run.finished_at = timezone.now()
        ctx.stage_run.save(update_fields=['status', 'finished_at'])
        _checkpoint(ctx.stage_run, {'skipped': 'no_pages_need_ocr'})
        return {'skipped': True}

    from .adapters import select_ocr_provider
    provider, provider_name = select_ocr_provider()
    if provider is None:
        # Honest degradation: pages stay un-OCR'd; recorded as warnings,
        # NOT a failure — searchable-text docs never reach here anyway.
        _checkpoint(ctx.stage_run,
                    {'skipped': f'no_provider:{provider_name}',
                     'pages': [p['number'] for _, p in needs]})
        ctx.stage_run.status = VvlProcessingStageRun.Status.SKIPPED
        ctx.stage_run.finished_at = timezone.now()
        ctx.stage_run.save(update_fields=['status', 'finished_at'])
        return {'skipped': True, 'reason': provider_name}

    max_ocr = int(getattr(settings, 'VVL_OCR_MAX_PAGES', 300))
    if len(needs) > max_ocr:
        needs = needs[:max_ocr]
    dpi = int(getattr(settings, 'VVL_OCR_DPI', 200))

    # Resume: checkpoint 'done' page numbers + provider identity.
    cp = _latest_checkpoint(ctx.stage_run)
    done = set((cp.payload or {}).get('done', [])) if cp else set()
    provider_key = f'{provider.name}/{provider.version()}'

    files = _materialize(ctx.version, ctx.workdir)
    by_ordinal = {of.ordinal: path for of, path in files}
    # Render repaired artifacts when preprocess produced them.
    for r in (_stage_payload(
            VvlProcessingStageRun.objects.get(run=ctx.run,
                                             stage='preprocess'),
            'repaired') or []):
        backend = storage.get_storage()
        if backend.exists(r['artifact']):
            rpath = os.path.join(ctx.workdir,
                                 f'repaired-{r["ordinal"]}.pdf')
            with backend.open(r['artifact']) as src, \
                    open(rpath, 'wb') as dst:
                dst.write(src.read())
            by_ordinal[r['ordinal']] = rpath

    # Open renderers lazily per file.
    renderers = {}
    for res, page in needs:
        pno = page['number']
        if pno in done:
            continue
        ordinal = page.get('source_ordinal', 0)
        path = by_ordinal.get(ordinal)
        if path is None:
            raise RetryableStageError('missing_original',
                                      f'no file for ordinal {ordinal}')
        if ordinal not in renderers:
            renderers[ordinal] = _open_renderer(path, res)
        renderer = renderers[ordinal]
        local_idx = int(page.get('local_number') or pno) - 1
        try:
            image = renderer.render(local_idx)
        except Exception as exc:  # noqa: BLE001
            _save_ocr_page(ctx, pno, provider, provider_key, dpi,
                           error=str(exc)[:300])
            done.add(pno)
            continue
        try:
            lines, conf = provider.ocr_image(image)
        except Exception as exc:  # noqa: BLE001 — per-page OCR failure
            _save_ocr_page(ctx, pno, provider, provider_key, dpi,
                           error=f'ocr_engine: {exc}'[:300])
            done.add(pno)
            continue
        _save_ocr_page(ctx, pno, provider, provider_key, dpi,
                       lines=[l.to_dict() if hasattr(l, 'to_dict')
                              else {'text': l.text, 'bbox': l.bbox,
                                    'confidence': l.confidence}
                              for l in lines],
                       mean_confidence=conf)
        done.add(pno)
        _checkpoint(ctx.stage_run, {'done': sorted(done),
                                    'provider': provider_key},
                    cursor=f'page:{pno}')

    _checkpoint(ctx.stage_run,
                {'done': sorted(done), 'provider': provider_key,
                 'total_ocr_pages': len(needs)})
    return {'ocr_pages': len(done), 'provider': provider_key}


def _open_renderer(path, extraction_result):
    """Return object with .render(local_page_index) -> PIL Image."""
    family_pages = extraction_result.get('pages') or []
    # family inferred from adapter name
    adapter = extraction_result.get('adapter', '')
    if adapter == 'pymupdf':
        import pymupdf
        doc = pymupdf.open(path)

        class _PdfRenderer:
            def render(self, idx):
                from django.conf import settings
                dpi = int(getattr(settings, 'VVL_OCR_DPI', 200))
                pix = doc[idx].get_pixmap(dpi=dpi)
                import PIL.Image
                return PIL.Image.frombytes(
                    'RGB', (pix.width, pix.height), pix.samples)
        return _PdfRenderer()
    # image family — PIL
    from PIL import Image
    img = Image.open(path)
    n = getattr(img, 'n_frames', 1)

    class _ImageRenderer:
        def render(self, idx):
            if idx >= n:
                idx = 0
            img.seek(idx)
            return img.convert('RGB')
    return _ImageRenderer()


def _save_ocr_page(ctx, pno, provider, provider_key, dpi, *,
                   lines=None, mean_confidence=None, error=''):
    payload = {
        'page': pno,
        'engine': provider.name,
        'engine_version': provider.version(),
        'provider': provider_key,
        'dpi': dpi,
        'mean_confidence': mean_confidence,
        'error': error,
        'lines': lines or [],
    }
    _save_json_artifact(
        ctx.version, f'ocr-page-{pno}.json', payload,
        artifact_kind='ocr', produced_by_stage='ocr',
        meta={'page': pno, 'engine': provider_key})


def _load_ocr_pages(ctx):
    """All ocr-page-*.json artifacts → {page_number: dict}."""
    backend = storage.get_storage()
    doc = ctx.version.document
    prefix = storage.storage_key(doc.pk, ctx.version.pk, 'artifact',
                                 'ocr-page-')
    # storage_key sanitizes name; prefix match on key string
    out = {}
    # Local backend: walk dir. Django backend: no listing — track via rows.
    rows = (VvlDerivedArtifact.objects
            .filter(version=ctx.version, produced_by_stage='ocr')
            .order_by('id'))
    for art in rows:
        if not art.storage_key.startswith(prefix):
            continue
        if not backend.exists(art.storage_key):
            continue
        with backend.open(art.storage_key) as fh:
            data = json.loads(fh.read().decode('utf-8'))
        out[data['page']] = data
    return out


def _stage_structure(ctx: RunContext):
    results = _load_extraction_artifacts(ctx)
    if not results:
        raise RetryableStageError('missing_artifact',
                                  'extraction artifacts not found')
    ocr_pages = _load_ocr_pages(ctx)
    ir = ir_mod.new_ir(PIPELINE_VERSION)
    for of in ctx.version.original_files.order_by('ordinal'):
        ir['source_files'].append({
            'ordinal': of.ordinal,
            'filename': of.original_filename,
            'mime': of.mime_type,
            'size': int(of.size_bytes or 0),
            'checksum': of.checksum,
        })
    for res in results:
        # per-file ordinal comes from checkpoint 'files'
        ordinal = _ordinal_for_result(ctx, res)
        ir_mod.merge_extraction(ir, res, ordinal,
                                _filename_for(ctx, ordinal))
    if ocr_pages:
        first = next(iter(ocr_pages.values()))
        ir_mod.attach_ocr(ir, first.get('engine', ''),
                          first.get('engine_version', ''),
                          list(ocr_pages.values()))
    _save_json_artifact(ctx.version, 'ir.json', ir,
                        artifact_kind='ir', produced_by_stage='structure')

    elements, sections = structure_mod.build_elements(ir, ctx.version.pk)
    max_elements = int(getattr(settings, 'VVL_MAX_ELEMENTS', 20000))
    if len(elements) > max_elements:
        raise StageError('validation_failed',
                         f'{len(elements)} elements exceeds limit '
                         f'{max_elements}')
    payload = {'elements': elements, 'sections': sections, 'assets': []}
    _save_json_artifact(ctx.version, 'structure.json', payload,
                        artifact_kind='structure',
                        produced_by_stage='structure')
    _checkpoint(ctx.stage_run,
                {'elements': len(elements), 'sections': len(sections)})
    return {'elements': len(elements), 'sections': len(sections)}


def _ordinal_for_result(ctx, res):
    """Source ordinal for an extraction result — stamped per page at
    extract time (``source_ordinal``)."""
    for p in res.get('pages') or []:
        if p.get('source_ordinal') is not None:
            return p['source_ordinal']
    files = (_stage_payload(
        VvlProcessingStageRun.objects.get(run=ctx.run, stage='extract'),
        'files') or [])
    return files[0]['ordinal'] if files else 0


def _filename_for(ctx, ordinal):
    of = ctx.version.original_files.filter(ordinal=ordinal).first()
    return of.original_filename if of else ''


def _load_structure(ctx):
    return _load_artifact(ctx.version, 'structure.json')


def _load_ir(ctx):
    return _load_artifact(ctx.version, 'ir.json')


def _stage_canonicalize(ctx: RunContext):
    ir = _load_ir(ctx)
    structure = _load_structure(ctx)
    if ir is None or structure is None:
        raise RetryableStageError('missing_artifact',
                                  'ir/structure artifacts not found')
    canonical = canonicalize.build_canonical(
        ir, structure, ctx.version, ctx.version.document)
    try:
        services.store_canonical(ctx.version, canonical)
    except ValueError as exc:
        raise StageError('canonical_invalid', str(exc)[:500]) from exc
    # durability copy as artifact (DB row remains the hash source of truth)
    _save_json_artifact(
        ctx.version, 'canonical.json', canonical,
        artifact_kind='canonical', produced_by_stage='canonicalize')
    _checkpoint(ctx.stage_run,
                {'canonical_document_hash':
                 ctx.version.canonical_document_hash})
    return {'canonical_document_hash': ctx.version.canonical_document_hash}


def _stage_metadata(ctx: RunContext):
    ir = _load_ir(ctx)
    structure = _load_structure(ctx)
    if ir is None or structure is None:
        raise RetryableStageError('missing_artifact',
                                  'ir/structure artifacts not found')
    cands = metadata.extract_candidates(
        ir, ctx.version.document, ctx.version, structure)
    _save_json_artifact(ctx.version, 'metadata.json',
                        {'candidates': cands},
                        artifact_kind='metadata',
                        produced_by_stage='metadata')
    _checkpoint(ctx.stage_run, {'candidates': len(cands)})
    return {'candidates': len(cands)}


def _stage_classify(ctx: RunContext):
    data = _load_artifact(ctx.version, 'metadata.json')
    cands = (data or {}).get('candidates') or []
    stats = classify.persist_assertions(ctx.version, cands)
    _checkpoint(ctx.stage_run, stats)
    return stats


def _stage_finalize(ctx: RunContext):
    version = ctx.version
    # processing provenance on the version row
    version.processing_version = PIPELINE_VERSION
    version.save(update_fields=['processing_version'])
    # duration stats into run.error? no — checkpoint summary + run stays clean
    cp_stats = {}
    for sr in ctx.run.stage_runs.order_by('stage'):
        cp = _latest_checkpoint(sr)
        cp_stats[sr.stage] = {
            'status': sr.status,
            'duration': (
                (sr.finished_at - sr.started_at).total_seconds()
                if sr.started_at and sr.finished_at else None),
            'adapter': sr.adapter,
        }
    _checkpoint(ctx.stage_run, {'stage_stats': cp_stats})
    services.mark_ready(version)
    ctx.run.status = VvlProcessingRun.Status.SUCCEEDED
    ctx.run.finished_at = timezone.now()
    ctx.run.save(update_fields=['status', 'finished_at'])
    return {'status': 'ready'}


_STAGE_FUNCS = {
    'identify': _stage_identify,
    'validate': _stage_validate,
    'ingest': _stage_ingest,
    'preprocess': _stage_preprocess,
    'extract': _stage_extract,
    'ocr': _stage_ocr,
    'structure': _stage_structure,
    'canonicalize': _stage_canonicalize,
    'metadata': _stage_metadata,
    'classify': _stage_classify,
    'finalize': _stage_finalize,
}


# ---------------------------------------------------------------------------
# Runner entry points
# ---------------------------------------------------------------------------

def _max_attempts() -> int:
    return int(getattr(settings, 'VVL_STAGE_MAX_ATTEMPTS', 3))


def _fail_terminal(run, stage_run, code, message, *, retryable=False):
    """Terminal failure: run FAILED, version FAILED, doc → DRAFT,
    document.version.failed outbox event."""
    version = run.version
    now = timezone.now()
    with transaction.atomic():
        stage_run.status = VvlProcessingStageRun.Status.FAILED
        stage_run.error = f'{code}: {message}'[:4000]
        stage_run.finished_at = now
        stage_run.save(update_fields=['status', 'error', 'finished_at'])
        run.status = VvlProcessingRun.Status.FAILED
        run.error = stage_run.error
        run.finished_at = now
        run.save(update_fields=['status', 'error', 'finished_at'])
        if version.status != VvlDocumentVersion.Status.DELETED:
            version.status = VvlDocumentVersion.Status.FAILED
            version.save(update_fields=['status'])
            doc = version.document
            if doc.status == doc.LifecycleStatus.PROCESSING:
                doc.status = doc.LifecycleStatus.DRAFT
                doc.save(update_fields=['status', 'updated_at'])
        services.emit_failed(version, stage=stage_run.stage,
                             error_code=code, retryable=retryable)


def execute_stage(run_id: int, stage: str) -> dict:
    """Execute one stage of a processing run. Idempotent.

    Returns {'stage', 'status', 'next_stage', ...}. Raises StageError for
    the Celery task to translate into retry/terminal-failure.
    """
    run = (VvlProcessingRun.objects
           .select_related('version__document')
           .get(pk=run_id))
    stage_run = (VvlProcessingStageRun.objects
                 .select_related('run')
                 .get(run=run, stage=stage))

    # Idempotent re-delivery: already done → report and let caller advance.
    if stage_run.status in (VvlProcessingStageRun.Status.SUCCEEDED,
                            VvlProcessingStageRun.Status.SKIPPED):
        return {'run_id': run_id, 'stage': stage,
                'status': stage_run.status, 'idempotent': True,
                'next_stage': next_stage(stage)}
    if run.status == VvlProcessingRun.Status.FAILED:
        return {'run_id': run_id, 'stage': stage, 'status': 'run_failed'}

    # Attempt bound — checked before doing work so retries are bounded.
    stage_run.attempt_count += 1
    stage_run.status = VvlProcessingStageRun.Status.RUNNING
    stage_run.started_at = stage_run.started_at or timezone.now()
    stage_run.save(update_fields=['status', 'attempt_count',
                                  'started_at'])

    func = _STAGE_FUNCS.get(stage)
    if func is None:
        _fail_terminal(run, stage_run, 'unknown_stage',
                       f'no implementation for stage {stage!r}')
        raise StageError('unknown_stage', f'stage {stage!r} unknown')

    started = time.monotonic()
    workdir = tempfile.mkdtemp(prefix=f'vvl-run{run_id}-')
    try:
        ctx = RunContext(run=run, version=run.version,
                         stage_run=stage_run, workdir=workdir)
        summary = func(ctx) or {}
    except StageError as exc:
        logger.warning('vvl stage failed run=%s stage=%s code=%s: %s',
                       run_id, stage, exc.code, exc.message)
        stage_run.error = f'{exc.code}: {exc.message}'[:4000]
        terminal = (not exc.retryable
                    or stage_run.attempt_count >= _max_attempts()
                    or exc.code in NON_RETRYABLE_CODES)
        if terminal:
            _fail_terminal(run, stage_run, exc.code, exc.message,
                           retryable=exc.retryable)
            raise
        stage_run.status = VvlProcessingStageRun.Status.PENDING
        stage_run.error = stage_run.error
        stage_run.save(update_fields=['status', 'error'])
        raise RetryableStageError(exc.code, exc.message) from exc
    except Exception as exc:  # noqa: BLE001 — unexpected → retryable once
        logger.exception('vvl stage error run=%s stage=%s', run_id, stage)
        stage_run.error = f'internal_error: {exc}'[:4000]
        terminal = stage_run.attempt_count >= _max_attempts()
        if terminal:
            _fail_terminal(run, stage_run, 'internal_error', str(exc)[:400],
                           retryable=True)
            raise StageError('internal_error', str(exc)[:400]) from exc
        stage_run.status = VvlProcessingStageRun.Status.PENDING
        stage_run.save(update_fields=['status', 'error'])
        raise RetryableStageError('internal_error', str(exc)[:400]) from exc
    finally:
        import shutil
        shutil.rmtree(workdir, ignore_errors=True)

    elapsed = time.monotonic() - started
    # Stage may have marked itself SKIPPED (preprocess/ocr).
    if stage_run.status != VvlProcessingStageRun.Status.SKIPPED:
        stage_run.status = VvlProcessingStageRun.Status.SUCCEEDED
        stage_run.adapter = summary.get('adapter', '') if isinstance(
            summary, dict) else ''
        stage_run.finished_at = timezone.now()
        stage_run.save(update_fields=['status', 'adapter', 'finished_at'])
    else:
        stage_run.finished_at = stage_run.finished_at or timezone.now()
        stage_run.save(update_fields=['finished_at'])
    _checkpoint(stage_run, {'summary': _jsonable(summary),
                            'elapsed_seconds': round(elapsed, 3)})
    logger.info('vvl stage ok run=%s stage=%s elapsed=%.2fs',
                run_id, stage, elapsed)
    return {'run_id': run_id, 'stage': stage, 'status': 'succeeded',
            'next_stage': next_stage(stage), 'summary': summary}


def _jsonable(obj):
    try:
        json.dumps(obj)
        return obj
    except (TypeError, ValueError):
        return str(obj)[:2000]


def sweep_stuck_runs(stale_seconds: int = 2400, limit: int = 100) -> dict:
    """Recovery sweep, called by a beat task.

    Two orphan classes:
    - stage runs stuck ``RUNNING`` past the Celery hard limit (worker
      death) → reset to ``PENDING`` and re-enqueued;
    - runs stuck ``PENDING`` whose enqueue was lost (broker outage at
      start/retry) → first never-attempted stage re-enqueued. Runs whose
      stages already have attempts are left alone — a live Celery retry
      may own them.
    """
    from datetime import timedelta
    from ..tasks import run_stage
    cutoff = timezone.now() - timedelta(seconds=stale_seconds)
    requeued = 0

    stuck = (VvlProcessingStageRun.objects
             .filter(status=VvlProcessingStageRun.Status.RUNNING,
                     started_at__lt=cutoff)
             .select_related('run')[:limit])
    for sr in stuck:
        sr.status = VvlProcessingStageRun.Status.PENDING
        sr.save(update_fields=['status'])
        run_stage.delay(sr.run_id, sr.stage)
        requeued += 1

    pending_runs = (VvlProcessingRun.objects
                    .filter(status=VvlProcessingRun.Status.PENDING,
                            created_at__lt=cutoff)
                    .prefetch_related('stage_runs')[:limit])
    for run in pending_runs:
        stage_runs = list(run.stage_runs.all())
        if any(sr.attempt_count for sr in stage_runs):
            continue  # a retry chain owns this run
        first = next((sr for sr in stage_runs
                      if sr.status == VvlProcessingStageRun.Status.PENDING),
                     None)
        if first is None:
            continue
        run_stage.delay(run.pk, first.stage)
        requeued += 1

    return {'requeued': requeued}
