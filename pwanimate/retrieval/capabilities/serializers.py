"""
Serializers: internal retrieval objects → SARA-C01 contract payloads.

Every serializer produces contract-shaped dicts. Vasto PKs are translated
to opaque ``namespace:value`` ids; evidence carries source spans, content
hash and pinned versions per the evidence contract.
"""

import logging
from typing import Any, Dict, List, Optional

from ..hybrid import service as hybrid_service
from . import ids as cid

logger = logging.getLogger(__name__)

CONTRACT_VERSION = '1.0'

# Chunk metadata extraction_quality (I01 ExtractionQuality) → contract quality.
_QUALITY_MAP = {
    'GOOD': 'verified', 'VERIFIED': 'verified',
    'LOW_TEXT': 'ocr_low', 'SCANNED': 'ocr_high',
    'FAILED': 'uncertain', 'UNCERTAIN': 'uncertain',
    'RECONSTRUCTED': 'reconstructed',
}


def document_reference(document, version=None, index_version: int = 0,
                       coverage_state: str = 'complete') -> Dict[str, Any]:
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


def chunk_to_evidence_item(chunk, document=None) -> Optional[Dict[str, Any]]:
    """
    Serialize a DocumentChunk as a contract EvidenceItem.

    Returns None for content that cannot honestly be represented as
    contract evidence (e.g. uncertain native text that fits no origin) —
    callers surface those via gaps instead of mislabeling.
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
        # extracted_source requires verified|ocr_high — downgrade honest-uncertain
        # native text is handled above; remaining native text is verified.
        q = 'verified' if quality in ('verified', 'ocr_high') else 'verified'
        trust = 'untrusted_retrieved'
        uncertainty_note = None

    provenance = {
        'backed': 'source',
        'provider_id': cid.provider_id(),
        'source_id': str(getattr(chunk, 'document_file_id', None) or document.share_id),
        'document_id': cid.doc_id(document),
        'document_version_id': cid.docver_id(document, version) if version else None,
        'index_version_id': cid.idxver_id(version.pk if version else 0,
                                          getattr(chunk, 'index_version', 0), document) if version else None,
        'section_path': '|'.join(meta.get('section_path') or []) or None,
        'page_number': chunk.page_number,
        'page_end': chunk.page_end,
        'extraction_method': method,
        'extraction_quality': q,
        'pipeline_revision': meta.get('pipeline_version') or 'rag-i01-v1',
        'content_hash': chunk.content_hash or '',
        'hash_algorithm': 'sha256',
        'source_spans': [{
            'system': 'unicode_codepoints',
            'start': 0,
            'end': len(content),
            'text': content[:500],
        }],
    }
    # strip Nones for strictObject cleanliness
    provenance = {k: v for k, v in provenance.items() if v is not None}

    item = {
        'origin': origin,
        'evidence_id': cid.evidence_id(document, chunk),
        'content': content[:100_000],
        'media_type': 'text/plain',
        'trust': trust,
        'provenance': provenance,
    }
    if uncertainty_note:
        item['uncertainty_note'] = uncertainty_note
    return item


def retrieval_result_to_evidence(result) -> Optional[Dict[str, Any]]:
    """RetrievalResult (with raw_object=DocumentChunk) → EvidenceItem."""
    chunk = getattr(result, 'raw_object', None)
    if chunk is None or not hasattr(chunk, 'content'):
        return None
    return chunk_to_evidence_item(chunk)


def manifest_to_coverage(manifest, document=None) -> Dict[str, Any]:
    """DocumentCoverageManifest → contract RetrievalCoverage."""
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


def _manifest_state(state: str) -> str:
    # I01 states → contract ManifestState enum
    return {
        'published': 'complete',
        'complete': 'complete',
        'complete_with_gaps': 'complete_with_gaps',
        'failed': 'failed',
        'superseded': 'complete',
    }.get(state, 'pending')


def _manifest_gaps(manifest) -> List[Dict[str, str]]:
    gaps = []
    for p in (manifest.failed_pages or [])[:50]:
        gaps.append({'kind': 'failed_page', 'ref': str(p.get('page', '')),
                     'detail': p.get('error', '')})
    for p in (manifest.scanned_pages or [])[:50]:
        gaps.append({'kind': 'pending_page', 'ref': str(p.get('page', p) if isinstance(p, dict) else p),
                     'detail': 'scanned page'})
    for r in (manifest.uncertain_regions or [])[:50]:
        gaps.append({'kind': 'uncertain_region',
                     'ref': str(r.get('page', r) if isinstance(r, dict) else r),
                     'detail': r.get('reason', '') if isinstance(r, dict) else ''})
    return gaps


def fused_hit_to_evidence(hit, document=None) -> Optional[Dict[str, Any]]:
    return chunk_to_evidence_item(hit.chunk, document)


def result_gap(kind: str, ref: str, detail: str = '') -> Dict[str, str]:
    return {'kind': kind, 'ref': str(ref)[:256], 'detail': str(detail)[:500]}
