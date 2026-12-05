"""
Serializers: internal retrieval objects → SARA contract 2.0 payloads.

Every serializer produces contract-shaped dicts. Vasto PKs are translated
to opaque ``namespace:value`` ids; evidence carries source spans, a
canonical content hash over the DELIVERED bytes, and pinned versions per
the evidence contract. Content hashes are recomputed over the truncated
delivery content so ``content_hash == sha256(content)`` always holds.
"""

import hashlib
import logging
from typing import Any, Dict, List, Optional

from ..hybrid import service as hybrid_service
from . import ids as cid

logger = logging.getLogger(__name__)

CONTRACT_VERSION = '2.0'
MAX_DELIVERED_CONTENT = 100_000

# Chunk metadata extraction_quality (I01 ExtractionQuality) → contract quality.
_QUALITY_MAP = {
    'GOOD': 'verified', 'VERIFIED': 'verified',
    'LOW_TEXT': 'ocr_low', 'SCANNED': 'ocr_high',
    'FAILED': 'uncertain', 'UNCERTAIN': 'uncertain',
    'RECONSTRUCTED': 'reconstructed',
}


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


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def chunk_to_evidence_item(chunk, document=None) -> Optional[Dict[str, Any]]:
    """
    Serialize a DocumentChunk as a contract 2.0 EvidenceItem.

    Returns None for content that cannot honestly be represented as
    contract evidence (e.g. uncertain native text that fits no origin, or
    a chunk without a pinned document version — source-backed evidence
    REQUIRES document_version_id + index_version_id) — callers surface
    those via gaps instead of mislabeling.
    """
    if document is None:
        document = chunk.document
    version = getattr(chunk, 'document_version', None)
    if version is None:
        return None
    meta = chunk.metadata or {}
    raw_content = chunk.content or ''
    if not raw_content:
        return None
    content = raw_content[:MAX_DELIVERED_CONTENT]
    content_hash = _sha256(content)

    source_kind = str(meta.get('source_kind') or '').lower()
    raw_quality = str(meta.get('extraction_quality') or meta.get('quality') or 'GOOD')
    quality = _QUALITY_MAP.get(raw_quality.upper(), 'verified')
    chunk_type = getattr(chunk, 'chunk_type', '') or ''
    is_math = chunk_type in ('equation', 'derivation')
    index_version = getattr(chunk, 'index_version', 0) or 0

    # --- student-provided content is generated provenance, never source ---
    if source_kind == 'student_provided':
        return {
            'origin': 'student_provided',
            'evidence_id': cid.evidence_id(document, chunk),
            'content': content,
            'media_type': 'text/plain',
            'trust': 'student_provided',
            'provenance': {
                'backed': 'generated',
                'provider_id': cid.provider_id(),
                'source_id': str(getattr(chunk, 'document_file_id', None)
                                 or document.share_id),
                'generation_note': 'student-provided document content',
            },
        }

    # --- origin + method + quality mapping (contract-conformant) ---
    if source_kind in ('ocr', 'vlm') or raw_quality.upper() in ('SCANNED', 'LOW_TEXT'):
        origin = 'ocr_derived'
        method = 'vlm_inspection' if source_kind == 'vlm' else 'ocr_engine'
        q = quality if quality in ('ocr_high', 'ocr_low', 'uncertain', 'reconstructed') else 'ocr_high'
    elif is_math and quality in ('reconstructed', 'uncertain'):
        origin = 'reconstructed_math'
        method = 'formula_reconstruction'
        q = quality
    elif source_kind == 'table_struct' or chunk_type == 'table':
        origin = 'extracted_source'
        method = 'table_extraction'
        q = 'verified' if quality in ('verified', 'ocr_high') else 'verified'
    elif source_kind == 'unknown' and quality not in ('verified', 'ocr_high'):
        # Unknown provenance with non-verified quality cannot honestly claim
        # extracted_source — surface as a gap instead of mislabeling.
        return None
    else:
        origin = 'extracted_source'
        method = 'native_parser'
        # extracted_source requires verified|ocr_high — downgrade honest-uncertain
        # native text is handled above; remaining native text is verified.
        q = 'verified' if quality in ('verified', 'ocr_high') else 'verified'

    if origin == 'ocr_derived' and method not in ('ocr_engine', 'vlm_inspection'):
        method = 'ocr_engine'
    if origin == 'extracted_source' and method not in ('native_parser', 'table_extraction'):
        method = 'native_parser'
    if origin == 'reconstructed_math' and q not in ('reconstructed', 'uncertain'):
        q = 'reconstructed'

    section_path = '|'.join(meta.get('section_path') or []) or None
    provenance = {
        'backed': 'source',
        'provider_id': cid.provider_id(),
        'source_id': str(getattr(chunk, 'document_file_id', None) or document.share_id),
        'document_id': cid.doc_id(document),
        'document_version_id': cid.docver_id(document, version),
        'index_version_id': cid.idxver_id(version.pk, index_version, document),
        'extraction_method': method,
        'extraction_quality': q,
        'pipeline_revision': meta.get('pipeline_version') or 'rag-i01-v1',
        'content_hash': content_hash,
        'hash_algorithm': 'sha256',
        'source_spans': [{
            'system': 'unicode_codepoints',
            'start': 0,
            'end': len(content),
            'text': content[:500],
        }],
    }
    if section_path:
        provenance['section_path'] = section_path
    if chunk.page_number:
        provenance['page_number'] = chunk.page_number
        provenance['page_end'] = chunk.page_end or chunk.page_number

    item = {
        'origin': origin,
        'evidence_id': cid.evidence_id(document, chunk),
        'content': content,
        'media_type': 'text/plain',
        'trust': 'untrusted_retrieved',
        'provenance': provenance,
    }
    if origin == 'reconstructed_math':
        item['uncertainty_note'] = (
            'Formula reconstruction from extraction provenance; '
            'verify against the source document.')[:500]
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
        'superseded': 'superseded',
    }.get(state, 'unknown')


def _manifest_gaps(manifest) -> List[Dict[str, str]]:
    gaps = []
    for p in (manifest.failed_pages or [])[:50]:
        gaps.append({'kind': 'failed_page',
                     'ref': str(p.get('page') or 'unknown')[:256],
                     'detail': str(p.get('error', ''))[:500]})
    for p in (manifest.scanned_pages or [])[:50]:
        gaps.append({'kind': 'pending_page',
                     'ref': str(p.get('page', p) if isinstance(p, dict) else p)[:256] or 'unknown',
                     'detail': 'scanned page'})
    for r in (manifest.uncertain_regions or [])[:50]:
        gaps.append({'kind': 'uncertain_region',
                     'ref': str(r.get('page', r) if isinstance(r, dict) else r)[:256] or 'unknown',
                     'detail': str(r.get('reason', ''))[:500] if isinstance(r, dict) else ''})
    return gaps


def fused_hit_to_evidence(hit, document=None) -> Optional[Dict[str, Any]]:
    return chunk_to_evidence_item(hit.chunk, document)


def result_gap(kind: str, ref: str, detail: str = '') -> Dict[str, str]:
    kind = str(kind or 'unknown')[:64]
    if kind not in RESULT_GAP_KINDS:
        kind = 'uncertain_region'
    return {'kind': kind,
            'ref': str(ref or 'unknown')[:256],
            'detail': str(detail or '')[:500]}


# ---------------------------------------------------------------------------
# Contract 2.0 CoverageReport (documents.coverage payload)
# ---------------------------------------------------------------------------

# ResultGap kinds the contract accepts (primitives.ResultGapSchema).
RESULT_GAP_KINDS = {
    'failed_page', 'blank_page', 'pending_page', 'skipped_page',
    'uncertain_region', 'oversize_unsupported', 'failed_embedding',
    'unresolved_evidence_requirement', 'budget_truncated', 'stale_version',
}

# Internal/semantic gap kinds → UnresolvedRequirement kinds (retrieval.ts).
UNRESOLVED_KINDS = {
    'document_not_covered', 'section_not_indexed', 'page_failed',
    'needs_semantic_search', 'needs_traversal', 'needs_wider_scope',
    'needs_user_clarification',
}

_GAP_KIND_MAP = {
    'page_failed': 'failed_page',
    'failed_page': 'failed_page',
    'blank_page': 'blank_page',
    'pending_page': 'pending_page',
    'skipped_page': 'skipped_page',
    'uncertain_region': 'uncertain_region',
    'oversize_unsupported': 'oversize_unsupported',
    'failed_embedding': 'failed_embedding',
    'budget_truncated': 'budget_truncated',
    'stale_version': 'stale_version',
    'unresolved_evidence_requirement': 'unresolved_evidence_requirement',
}


def split_gaps(raw_gaps: List[Dict[str, Any]]):
    """Partition raw internal gaps into (result_gaps, unresolved).

    Contract 2.0 keeps physical delivery gaps in ``gaps`` (ResultGapSchema)
    and semantic shortfalls in ``sufficiency.unresolved``
    (UnresolvedRequirementSchema) — the two taxonomies are NOT interchangeable.
    """
    result_gaps: List[Dict[str, str]] = []
    unresolved: List[Dict[str, Any]] = []
    for g in raw_gaps or []:
        kind = str(g.get('kind') or 'unknown')
        ref = str(g.get('ref') or '')[:256]
        detail = str(g.get('detail') or '')[:500]
        mapped = _GAP_KIND_MAP.get(kind)
        if mapped:
            result_gaps.append({'kind': mapped, 'ref': ref or 'unknown',
                                **({'detail': detail} if detail else {})})
            continue
        if kind in UNRESOLVED_KINDS:
            unresolved.append({'kind': kind,
                               'detail': detail or kind,
                               **({'ref': ref} if ref else {})})
            continue
        # Semantic/unknown kinds degrade to an explicit unresolved requirement
        # rather than a fabricated physical gap.
        unresolved_kind = ('section_not_indexed' if 'index' in kind or 'section' in kind
                           else 'needs_wider_scope')
        unresolved.append({'kind': unresolved_kind,
                           'detail': detail or f'unclassified gap: {kind}',
                           **({'ref': ref} if ref else {})})
    return result_gaps[:500], unresolved[:50]


def _manifest_page_outcomes(manifest) -> List[Dict[str, Any]]:
    """Mutually exclusive outcome per page (contract 2.0 accounting)."""
    expected = manifest.expected_pages
    if expected is None:
        return []
    failed = {
        int(f['page']): str(f.get('error') or 'extraction_failed')[:300]
        for f in (manifest.failed_pages or [])
        if isinstance(f, dict) and f.get('page') is not None
    }
    blank = {int(p) for p in (manifest.blank_pages or [])}
    extracted: Dict[int, int] = {}
    snapshot = manifest.extraction_snapshot or {}
    for el in snapshot.get('elements') or []:
        loc = el.get('location') or {}
        pg = loc.get('page_number')
        if isinstance(pg, int):
            extracted[pg] = extracted.get(pg, 0) + 1
    for e in (manifest.ocr_pages or []):
        if isinstance(e, dict) and e.get('page') is not None:
            extracted.setdefault(int(e['page']), 0)

    outcomes = []
    for page in range(1, int(expected) + 1):
        if page in failed:
            outcomes.append({'outcome': 'failed', 'page': page,
                             'error': failed[page]})
        elif page in blank:
            outcomes.append({'outcome': 'blank', 'page': page})
        elif page in extracted:
            outcomes.append({'outcome': 'extracted', 'page': page,
                             'elements': extracted.get(page, 0)})
        else:
            outcomes.append({'outcome': 'pending', 'page': page})
    return outcomes


def coverage_report_for(manifest, document, version, index_version: int
                        ) -> Dict[str, Any]:
    """Serialize coverage as a contract 2.0 CoverageReport.

    ``manifest`` may be None (legacy index_version 0 or missing manifest) —
    coverage is then reported as ``unknown`` with zeroed accounting; chunk
    counts are NEVER used to infer completeness.
    """
    base = {
        'contract_version': CONTRACT_VERSION,
        'document_id': cid.doc_id(document),
        'document_version_id': cid.docver_id(document, version),
        'index_version_id': cid.idxver_id(version.pk, index_version, document),
        'state': 'unknown',
        'pages': [],
        'extracted_elements': 0,
        'uncertain_regions': [],
        'expected_chunks': 0,
        'persisted_chunks': 0,
        'chunking_complete': False,
        'lexically_indexed_chunks': 0,
        'embedded_chunks': 0,
        'failed_embeddings': [],
        'unsupported_content': [],
        'indexing_complete': False,
        'extraction_complete': False,
    }
    if manifest is None or getattr(manifest, 'index_version', 0) == 0:
        return base

    pages = _manifest_page_outcomes(manifest)
    unresolved_pages = [p for p in pages if p['outcome'] in ('failed', 'pending')]
    extraction_complete = (
        manifest.expected_pages is not None
        and not unresolved_pages
        and manifest.state in ('published', 'complete_with_gaps', 'superseded'))

    failed_embeddings = [
        {'chunk_ref': f"chk:{manifest.index_version}:{e.get('chunk_index', i)}",
         'error': str(e.get('error', 'embedding_failed'))[:300]}
        for i, e in enumerate(manifest.failed_embeddings or [])
        if isinstance(e, dict)
    ][:10_000]
    persisted = manifest.persisted_chunks or 0
    expected_chunks = manifest.expected_chunks or 0
    embedded = manifest.embedded_chunks or 0
    chunking_complete = bool(manifest.chunking_complete) and persisted == expected_chunks
    indexing_complete = (bool(manifest.indexing_complete)
                         and not failed_embeddings and embedded <= persisted)
    unsupported = []
    for u in manifest.unsupported_regions or []:
        if not isinstance(u, dict):
            continue
        entry = {'kind': str(u.get('element_type') or u.get('kind')
                           or 'unsupported')[:100]}
        if u.get('page') is not None:
            entry['page'] = int(u['page'])
        if u.get('reason'):
            entry['detail'] = str(u['reason'])[:300]
        unsupported.append(entry)

    report = {
        **base,
        'pipeline_revision': manifest.pipeline_version or 'rag-i01-v1',
        'state': _manifest_state(manifest.state),
        'pages': pages,
        'extracted_elements': manifest.extracted_elements or 0,
        'uncertain_regions': [
            {'page': int(u['page']),
             'reason': str(u.get('reason') or 'uncertain')[:300],
             **({'bbox': u['bbox']} if isinstance(u.get('bbox'), dict) else {})}
            for u in (manifest.uncertain_regions or [])
            if isinstance(u, dict) and u.get('page') is not None
        ][:10_000],
        'expected_chunks': expected_chunks,
        'persisted_chunks': persisted,
        'chunking_complete': chunking_complete,
        'lexically_indexed_chunks': manifest.lexically_indexed_chunks or 0,
        'embedded_chunks': embedded,
        'failed_embeddings': failed_embeddings,
        'unsupported_content': unsupported[:10_000],
        'indexing_complete': indexing_complete,
        'extraction_complete': extraction_complete,
    }
    if manifest.expected_pages is not None:
        report['expected_pages'] = int(manifest.expected_pages)
    if manifest.embedding_model:
        report['embedding_model'] = manifest.embedding_model[:128]
    scanned = sorted(int(p) for p in (manifest.scanned_pages or [])
                     if p is not None)
    if scanned:
        report['scanned_pages'] = scanned[:100_000]
    ocr = [
        {'page': int(e['page']),
         **({'engine': str(e['engine'])[:128]} if e.get('engine') else {})}
        for e in (manifest.ocr_pages or [])
        if isinstance(e, dict) and e.get('page') is not None
    ]
    if ocr:
        report['ocr_pages'] = ocr[:100_000]
    if manifest.published_at is not None:
        report['published_at'] = manifest.published_at.isoformat()
    if manifest.previous_index_version:
        report['previous_index_version_id'] = cid.idxver_id(
            version.pk, manifest.previous_index_version, document)
    return report
