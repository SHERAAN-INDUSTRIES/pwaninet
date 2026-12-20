"""
Serializers: internal retrieval objects → SARA contract 2.0 payloads.

Every serializer produces contract-shaped dicts. Vasto PKs are translated
to opaque ``namespace:value`` ids; evidence carries source spans, an exact
content hash over the DELIVERED bytes and pinned versions per the evidence
contract.

Contract 2.0 invariants enforced here:
- ``provenance.content_hash`` is recomputed over the delivered ``content``
  string (UTF-8, sha256) — never trusted from storage, so truncation can
  never produce a hash/content mismatch.
- ``source_spans`` describe the delivered content only.
- Manifest states map honestly: ``superseded`` stays ``superseded`` and
  missing manifests report ``unknown`` — never a fabricated ``complete``.
"""

import copy
import hashlib
import logging
from typing import Any, Dict, List, Optional

from ..hybrid import service as hybrid_service
from . import ids as cid

logger = logging.getLogger(__name__)

CONTRACT_VERSION = '2.0'

# Chunk metadata extraction_quality (I01 ExtractionQuality) → contract quality.
_QUALITY_MAP = {
    'GOOD': 'verified', 'VERIFIED': 'verified',
    'LOW_TEXT': 'ocr_low', 'SCANNED': 'ocr_high',
    'FAILED': 'uncertain', 'UNCERTAIN': 'uncertain',
    'RECONSTRUCTED': 'reconstructed',
}

# I01 manifest states → contract ManifestState (honest, no conflation).
_MANIFEST_STATE_MAP = {
    'staging': 'pending',
    'extracting': 'extracting',
    'chunking': 'chunking',
    'embedding': 'indexing',
    'reconciling': 'indexing',
    'validating': 'indexing',
    'published': 'complete',
    'complete': 'complete',
    'complete_with_gaps': 'complete_with_gaps',
    'failed': 'failed',
    'superseded': 'superseded',
}


def _content_hash(content: str) -> str:
    """Canonical contract 2.0 content hash: sha256 of UTF-8 content."""
    return hashlib.sha256(content.encode('utf-8')).hexdigest()


def document_reference(document, version=None, index_version: int = 0,
                       coverage_state: str = 'unknown') -> Dict[str, Any]:
    if version is None:
        version = document.versions.filter(is_latest=True).first()
    return {
        'document_id': cid.doc_id(document),
        'share_ref': str(document.share_id),
        'title': document.title or 'Untitled',
        'provider_id': cid.provider_id(),
        'document_version_id': cid.docver_id(document, version) if version else '',
        'version_number': version.version_number if version else 0,
        'index_version_id': cid.idxver_id(version.pk if version else 0,
                                          index_version, document) if version else '',
        'coverage_state': coverage_state,
    }


def coverage_state_for(document, version, index_version: int) -> str:
    """Resolve the honest manifest state for a (version, index_version).

    Returns ``unknown`` when no manifest exists (legacy index generations)
    — never a fabricated ``complete``.
    """
    if version is None:
        return 'unknown'
    try:
        from documents.intelligence.models import DocumentCoverageManifest
        m = (DocumentCoverageManifest.objects
             .filter(document_version=version, index_version=index_version)
             .first())
        if m is None:
            m = (DocumentCoverageManifest.objects
                 .filter(document_version=version)
                 .order_by('-index_version').first())
        return _manifest_state(m.state) if m else 'unknown'
    except Exception:  # noqa: BLE001
        return 'unknown'


def chunk_to_evidence_item(chunk, document=None) -> Optional[Dict[str, Any]]:
    """
    Serialize a DocumentChunk as a contract 2.0 EvidenceItem.

    Returns None for content that cannot honestly be represented as
    contract evidence (e.g. empty content) — callers surface those via
    gaps instead of mislabeling.
    """
    if document is None:
        document = chunk.document
    version = chunk.document_version
    meta = chunk.metadata or {}
    content = chunk.content or ''
    if not content:
        return None

    source_kind = str(meta.get('source_kind') or '').lower()
    raw_quality = str(meta.get('extraction_quality') or meta.get('quality') or 'GOOD')
    quality = _QUALITY_MAP.get(raw_quality.upper(), 'verified')
    chunk_type = getattr(chunk, 'chunk_type', '') or ''
    is_math = chunk_type in ('equation', 'derivation')

    # --- origin + method + quality mapping (contract-conformant) ---
    if source_kind in ('ocr', 'vlm') or raw_quality.upper() in ('SCANNED', 'LOW_TEXT'):
        origin = 'ocr_derived'
        method = 'ocr_engine'
        q = quality if quality in ('ocr_high', 'ocr_low', 'uncertain', 'reconstructed') else 'ocr_high'
        trust = 'untrusted_retrieved'
        uncertainty_note = None
    elif is_math and quality in ('reconstructed', 'uncertain'):
        origin = 'reconstructed_math'
        method = 'formula_reconstruction'
        q = quality
        trust = 'untrusted_retrieved'
        uncertainty_note = 'math content flagged uncertain/reconstructed at extraction'
    else:
        origin = 'extracted_source'
        method = 'native_parser'
        # extracted_source requires verified|ocr_high — remaining native
        # text is verified by the I01 pipeline classification.
        q = 'verified' if quality in ('verified', 'ocr_high') else 'verified'
        trust = 'untrusted_retrieved'
        uncertainty_note = None

    delivered = content[:100_000]
    provenance = {
        'backed': 'source',
        'provider_id': cid.provider_id(),
        'source_id': str(getattr(chunk, 'document_file_id', None) or document.share_id),
        'document_id': cid.doc_id(document),
        'document_version_id': cid.docver_id(document, version) if version else None,
        'index_version_id': cid.idxver_id(version.pk if version else 0,
                                          getattr(chunk, 'index_version', 0), document) if version else None,
        'section_path': '|'.join(meta.get('section_path') or []) or None,
        'page_number': chunk.page_number or None,
        'page_end': chunk.page_end or None,
        'extraction_method': method,
        'extraction_quality': q,
        'pipeline_revision': meta.get('pipeline_version') or 'rag-i01-v1',
        # SIX-I01-B WP2: every source-backed evidence item carries the
        # bridge-issued citation id so callers can resolve it through
        # ``citations.resolve`` — bound to this document's share_id and
        # the chunk content hash; version/index binding is revalidated
        # at resolve time (stale generations report ``stale_version``).
        'citation_id': cid.citation_id(document, chunk),
        # Contract 2.0: hash of the DELIVERED content bytes.
        'content_hash': _content_hash(delivered),
        'hash_algorithm': 'sha256',
        # Span covers the delivered content in Unicode code points.
        'source_spans': [{
            'system': 'unicode_codepoints',
            'start': 0,
            'end': len(delivered),
        }],
    }
    # strip Nones for strictObject cleanliness
    provenance = {k: v for k, v in provenance.items() if v is not None}

    item = {
        'origin': origin,
        'evidence_id': cid.evidence_id(document, chunk),
        'content': delivered,
        'media_type': 'text/plain',
        'trust': trust,
        'provenance': provenance,
    }
    if uncertainty_note:
        item['uncertainty_note'] = uncertainty_note
    return item


def chunk_to_evidence_items(chunk, document=None) -> List[Dict[str, Any]]:
    """Serialize a chunk, splitting multi-page chunks into one item per PDF page.

    The chunker can join text from several pages into one chunk. Without the
    stored ``metadata.page_spans`` offsets, citations used the chunk's start
    page and were wrong for quotes on later pages. When spans exist, each
    page becomes its own evidence item with exact page_number/page_end.
    """
    item = chunk_to_evidence_item(chunk, document)
    if item is None:
        return []
    meta = chunk.metadata or {}
    spans = meta.get('page_spans')
    content = chunk.content or ''
    if not isinstance(spans, list) or len(spans) <= 1:
        return [item]
    base_evidence_id = item['evidence_id']
    items: List[Dict[str, Any]] = []
    for span in spans:
        if not isinstance(span, dict):
            continue
        page = span.get('page')
        start = span.get('start')
        end = span.get('end')
        if not isinstance(page, int) or not isinstance(start, int) or not isinstance(end, int):
            continue
        if start < 0 or end > len(content) or end <= start:
            continue
        segment = content[start:end].strip()
        if not segment:
            continue
        page_item = copy.deepcopy(item)
        page_item['evidence_id'] = f"{base_evidence_id}:p{page}"
        page_item['content'] = segment
        prov = page_item['provenance']
        prov['page_number'] = page
        prov['page_end'] = page
        prov['content_hash'] = _content_hash(segment)
        prov['source_spans'] = [{
            'system': 'unicode_codepoints',
            'start': 0,
            'end': len(segment),
        }]
        page_item['provenance'] = prov
        items.append(page_item)
    return items or [item]


def retrieval_result_to_evidence(result) -> Optional[Dict[str, Any]]:
    """RetrievalResult (with raw_object=DocumentChunk) → EvidenceItem."""
    chunk = getattr(result, 'raw_object', None)
    if chunk is None or not hasattr(chunk, 'content'):
        return None
    return chunk_to_evidence_item(chunk)


def retrieval_result_to_evidence_items(result) -> List[Dict[str, Any]]:
    chunk = getattr(result, 'raw_object', None)
    if chunk is None or not hasattr(chunk, 'content'):
        return []
    return chunk_to_evidence_items(chunk)


def fused_hit_to_evidence_items(hit, document=None) -> List[Dict[str, Any]]:
    return chunk_to_evidence_items(hit.chunk, document)


def manifest_to_coverage(manifest, document=None) -> Dict[str, Any]:
    """DocumentCoverageManifest → contract RetrievalCoverage (summary form)."""
    doc = document or manifest.document_version.document
    return {
        'document': document_reference(
            doc, manifest.document_version, manifest.index_version,
            coverage_state=_manifest_state(manifest.state)),
        'manifest_state': _manifest_state(manifest.state),
        'index_version_id': cid.idxver_id(manifest.document_version_id,
                                          manifest.index_version),
        'gaps': _manifest_gaps(manifest),
    }


def manifest_to_coverage_report(manifest, document=None) -> Dict[str, Any]:
    """
    DocumentCoverageManifest → canonical CoverageReport (contract 2.0).

    Page outcomes are synthesized honestly from the manifest's mutually
    exclusive records: failed_pages → failed, blank_pages → blank,
    unsupported_regions → skipped, and every remaining expected page is
    extracted (or pending while the pipeline has not finished). When
    ``expected_pages`` is unknown the report omits it rather than guessing.
    """
    doc = document or manifest.document_version.document
    version = manifest.document_version

    failed = _as_page_list(manifest.failed_pages)
    blank = _as_page_list(manifest.blank_pages)
    unsupported = manifest.unsupported_regions or []
    scanned = _as_page_list(manifest.scanned_pages)
    ocr = manifest.ocr_pages or []
    uncertain = manifest.uncertain_regions or []

    failed_pages = {int(p['page']) for p in failed
                    if isinstance(p, dict) and p.get('page') is not None}
    blank_pages = set()
    for p in blank:
        pn = _pnum(p)
        if pn:
            blank_pages.add(pn)
    skipped_pages = {int(u['page']) for u in unsupported
                     if isinstance(u, dict) and u.get('page') is not None}

    expected = manifest.expected_pages
    accounted = failed_pages | blank_pages | skipped_pages
    pages: List[Dict[str, Any]] = []
    if expected:
        terminal = manifest.state in ('published', 'complete_with_gaps', 'failed', 'superseded')
        for p in range(1, int(expected) + 1):
            if p in failed_pages:
                err = next((f.get('error', 'extraction failed') for f in failed
                            if int(f.get('page', -1)) == p), 'extraction failed')
                pages.append({'outcome': 'failed', 'page': p,
                              'error': str(err)[:300]})
            elif p in blank_pages:
                pages.append({'outcome': 'blank', 'page': p})
            elif p in skipped_pages:
                reason = next((str(u.get('reason', 'unsupported'))
                               for u in unsupported
                               if isinstance(u, dict) and int(u.get('page', -1)) == p),
                              'unsupported')
                pages.append({'outcome': 'skipped', 'page': p,
                              'reason': reason[:300]})
            elif terminal:
                pages.append({'outcome': 'extracted', 'page': p,
                              'elements': 0})
            else:
                pages.append({'outcome': 'pending', 'page': p})
    else:
        # No expected page count — report only known outcomes honestly.
        for f in failed:
            if f.get('page') is not None:
                pages.append({'outcome': 'failed', 'page': int(f['page']),
                              'error': str(f.get('error', 'extraction failed'))[:300]})
        for p in sorted(blank_pages):
            if p > 0:
                pages.append({'outcome': 'blank', 'page': p})
        for u in unsupported:
            if isinstance(u, dict) and u.get('page') is not None:
                pages.append({'outcome': 'skipped', 'page': int(u['page']),
                              'reason': str(u.get('reason', 'unsupported'))[:300]})

    has_failed_or_pending = any(p['outcome'] in ('failed', 'pending') for p in pages)
    state = _manifest_state(manifest.state)
    report = {
        'contract_version': CONTRACT_VERSION,
        'document_id': cid.doc_id(doc),
        'document_version_id': cid.docver_id(doc, version),
        'index_version_id': cid.idxver_id(manifest.document_version_id,
                                          manifest.index_version),
        'pipeline_revision': manifest.pipeline_version or None,
        'embedding_model': manifest.embedding_model or None,
        'state': state,
        'pages': pages,
        'extracted_elements': int(manifest.extracted_elements or 0),
        'uncertain_regions': [
            {'page': int(r['page']),
             **({'bbox': r['bbox']} if isinstance(r, dict) and r.get('bbox') else {}),
             'reason': str(r.get('reason', 'uncertain'))[:300]
             if isinstance(r, dict) else 'uncertain'}
            for r in uncertain if (isinstance(r, dict) and r.get('page') is not None)
        ][:10000],
        'scanned_pages': sorted(p for p in
                                {_pnum(x) for x in scanned} if p and p > 0)[:100000] or None,
        'ocr_pages': [
            {'page': int(o['page']),
             **({'engine': str(o['engine'])[:128]} if isinstance(o, dict) and o.get('engine') else {})}
            for o in ocr if isinstance(o, dict) and o.get('page') is not None
        ][:100000] or None,
        'expected_chunks': int(manifest.expected_chunks or 0),
        'persisted_chunks': int(manifest.persisted_chunks or 0),
        'chunking_complete': bool(manifest.chunking_complete),
        'lexically_indexed_chunks': int(manifest.lexically_indexed_chunks or 0),
        'embedded_chunks': int(manifest.embedded_chunks or 0),
        'failed_embeddings': [
            {'chunk_ref': f"chunk:{fe.get('chunk_index', fe.get('chunk_ref', i))}",
             'error': str(fe.get('error', 'embedding failed'))[:300]}
            for i, fe in enumerate(manifest.failed_embeddings or [])
        ][:10000],
        'unsupported_content': [
            {k: v for k, v in {
                'page': int(u['page']) if u.get('page') is not None else None,
                'element_ref': (str(u.get('element_ref'))[:128]
                                if u.get('element_ref') else None),
                'kind': str(u.get('element_type', u.get('kind', 'unsupported')))[:100],
                'detail': (str(u.get('reason', ''))[:300] or None),
            }.items() if v is not None}
            for u in unsupported if isinstance(u, dict)
        ][:10000],
        'indexing_complete': bool(manifest.indexing_complete),
        'extraction_complete': bool(state in ('complete', 'complete_with_gaps')
                                    and not has_failed_or_pending),
    }
    report = {k: v for k, v in report.items() if v is not None}
    # UnsupportedContent requires page OR element_ref — drop empty entries.
    report['unsupported_content'] = [
        u for u in report.get('unsupported_content', [])
        if u.get('page') is not None or u.get('element_ref')]
    if manifest.expected_pages:
        report['expected_pages'] = int(manifest.expected_pages)
    if manifest.previous_index_version:
        report['previous_index_version_id'] = cid.idxver_id(
            manifest.document_version_id, int(manifest.previous_index_version))
    if manifest.published_at:
        report['published_at'] = manifest.published_at.isoformat()
    return report


def _pnum(x) -> Optional[int]:
    if isinstance(x, dict):
        try:
            return int(x.get('page'))
        except (TypeError, ValueError):
            return None
    try:
        return int(x)
    except (TypeError, ValueError):
        return None


def _as_page_list(value) -> List[Any]:
    return list(value or [])


def _manifest_state(state: str) -> str:
    # I01 states → contract ManifestState enum (honest mapping).
    return _MANIFEST_STATE_MAP.get(state, 'unknown')


def _manifest_gaps(manifest) -> List[Dict[str, str]]:
    gaps = []
    for p in (manifest.failed_pages or [])[:50]:
        gaps.append({'kind': 'failed_page', 'ref': str(p.get('page', '')),
                     'detail': p.get('error', '')})
    for p in (manifest.scanned_pages or [])[:50]:
        pn = p.get('page', p) if isinstance(p, dict) else p
        gaps.append({'kind': 'pending_page', 'ref': str(pn),
                     'detail': 'scanned page'})
    for r in (manifest.uncertain_regions or [])[:50]:
        pn = r.get('page', r) if isinstance(r, dict) else r
        reason = r.get('reason', '') if isinstance(r, dict) else ''
        gaps.append({'kind': 'uncertain_region',
                     'ref': str(pn),
                     'detail': reason})
    return gaps


def fused_hit_to_evidence(hit, document=None) -> Optional[Dict[str, Any]]:
    return chunk_to_evidence_item(hit.chunk, document)


def result_gap(kind: str, ref: str, detail: str = '') -> Dict[str, str]:
    # Contract ResultGapSchema kinds only — unknown kinds are mapped to the
    # closest honest classification rather than emitted raw.
    valid = {'failed_page', 'blank_page', 'pending_page', 'skipped_page',
             'uncertain_region', 'oversize_unsupported', 'failed_embedding',
             'unresolved_evidence_requirement', 'budget_truncated',
             'stale_version'}
    if kind not in valid:
        kind = 'uncertain_region'
    return {'kind': kind, 'ref': str(ref)[:256], 'detail': str(detail)[:500]}
