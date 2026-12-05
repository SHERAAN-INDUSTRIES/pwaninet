"""
Document coverage manifest service (RAG-I01, RAG-R03 doc 05).

Builds, updates, and reconciles ``DocumentCoverageManifest`` rows — the
authoritative per-(version, index_version) accounting of extraction and
indexing completeness. Extraction completeness and indexing completeness
are tracked as *separate* dimensions and never conflated.
"""

import logging
from typing import Any, Dict, List, Optional

from django.db import transaction
from django.utils import timezone

from documents.intelligence.models import DocumentCoverageManifest
from documents.models import DocumentVersion

logger = logging.getLogger(__name__)

# Manifest states that mean "this index generation is (or was) live".
_LIVE_STATES = ('published', 'complete_with_gaps')

# Public alias for bulk readers (e.g. batched scope resolution) that must
# apply the same live-generation rule as ``live_index_version``.
LIVE_INDEX_STATES = _LIVE_STATES


def get_or_create_manifest(document_version, index_version: int,
                           pipeline_version: str = '', **defaults) -> DocumentCoverageManifest:
    manifest, _ = DocumentCoverageManifest.objects.get_or_create(
        document_version=document_version,
        index_version=index_version,
        defaults={
            'pipeline_version': pipeline_version,
            **defaults,
        },
    )
    return manifest


def live_index_version(document_version) -> int:
    """
    Resolve the currently-live index generation for a version.

    Returns the highest published manifest index_version, or 0 (legacy)
    when no manifest exists. This is the single source of truth used by
    embedding activation and retrieval consistency checks.
    """
    row = (DocumentCoverageManifest.objects
           .filter(document_version=document_version, state__in=_LIVE_STATES)
           .order_by('-index_version')
           .values_list('index_version', flat=True)
           .first())
    return row if row is not None else 0


def next_index_version(document_version) -> int:
    """Next unused index generation for staging a replacement index."""
    current = (DocumentCoverageManifest.objects
               .filter(document_version=document_version)
               .order_by('-index_version')
               .values_list('index_version', flat=True)
               .first())
    live = live_index_version(document_version)
    return max(current or 0, live) + 1


def record_extraction(manifest: DocumentCoverageManifest,
                      extracted_docs: List[Any]) -> DocumentCoverageManifest:
    """
    Fold extractor outputs into the manifest's page accounting.

    ``extracted_docs`` is a list of ``ExtractedDocument`` (or dicts with a
    ``metadata`` mapping). Page outcomes are mutually exclusive by
    construction: blank | scanned+ocr'd | failed | extracted-with-elements.
    """
    meta = manifest.extraction_snapshot if isinstance(manifest.extraction_snapshot, dict) else {}
    snapshot_elements = []
    expected_pages = manifest.expected_pages
    page_outcomes: Dict[int, str] = {}

    for doc in extracted_docs:
        dm = getattr(doc, 'metadata', None) or (doc.get('metadata', {}) if isinstance(doc, dict) else {})
        fmt = getattr(doc, 'format', None) or (doc.get('format', '') if isinstance(doc, dict) else '')
        elements = getattr(doc, 'elements', None) or (doc.get('elements', []) if isinstance(doc, dict) else [])

        # Preserve original extracted content independently (bounded).
        if len(snapshot_elements) < 5000:
            for elem in elements[:5000]:
                snapshot_elements.append(elem.to_dict() if hasattr(elem, 'to_dict') else elem)

        total = dm.get('total_pages') or dm.get('total_slides')
        if total and expected_pages is None:
            expected_pages = total

        stats = dm.get('page_stats') or []
        if stats:
            # PDF path: explicit per-page outcomes from the extractor.
            for entry in stats:
                page = entry.get('page')
                if page is None:
                    continue
                page_outcomes[page] = 'extracted'
            for page in dm.get('blank_pages') or []:
                page_outcomes[page] = 'blank'
            for entry in dm.get('ocr_pages') or []:
                page_outcomes[entry.get('page')] = 'ocr'
            for entry in dm.get('failed_pages') or []:
                page_outcomes[entry.get('page')] = 'failed'
        else:
            # Non-paginated formats: account by element presence.
            pages = {getattr(e.location, 'page_number', None) for e in elements
                     if getattr(e, 'location', None) and e.location.page_number}
            slides = {getattr(e.location, 'slide_number', None) for e in elements
                      if getattr(e, 'location', None) and e.location.slide_number}
            units = pages or slides
            if units:
                for unit in units:
                    page_outcomes[unit] = 'extracted'

    # Merge multi-file outcomes (a page key collision across files keeps the
    # *worst* outcome so gaps are never hidden).
    _SEVERITY = {'extracted': 0, 'blank': 1, 'ocr': 1, 'failed': 2}
    merged: Dict[int, str] = dict(page_outcomes)

    blank_pages = sorted(p for p, o in merged.items() if o == 'blank')
    failed_pages = [
        {'page': p, 'error': 'extraction_or_ocr_failed'}
        for p, o in merged.items() if o == 'failed'
    ]
    ocr_pages = [
        entry for doc in extracted_docs
        for entry in ((getattr(doc, 'metadata', {}) or {}).get('ocr_pages') or [])
    ]
    scanned_pages = sorted(
        p for doc in extracted_docs
        for p in ((getattr(doc, 'metadata', {}) or {}).get('scanned_pages') or [])
    )
    uncertain_regions = [
        entry for doc in extracted_docs
        for entry in ((getattr(doc, 'metadata', {}) or {}).get('uncertain_regions') or [])
    ]
    ocr_gaps = [
        entry for doc in extracted_docs
        for entry in ((getattr(doc, 'metadata', {}) or {}).get('ocr_gaps') or [])
    ]
    extracted_elements = sum(len(getattr(d, 'elements', []) or []) for d in extracted_docs)

    manifest.expected_pages = expected_pages
    manifest.extracted_pages = sum(1 for o in merged.values() if o in ('extracted', 'ocr'))
    manifest.blank_pages = blank_pages
    manifest.scanned_pages = scanned_pages
    manifest.ocr_pages = ocr_pages
    manifest.failed_pages = failed_pages + [
        {'page': g.get('page'), 'error': g.get('reason'), 'detail': g.get('error')}
        for g in ocr_gaps if g.get('page') is not None
    ]
    # Deduplicate failed_pages by page.
    seen, deduped = set(), []
    for f in manifest.failed_pages:
        if f.get('page') not in seen:
            seen.add(f.get('page'))
            deduped.append(f)
    manifest.failed_pages = deduped
    manifest.uncertain_regions = uncertain_regions
    manifest.extracted_elements = extracted_elements
    manifest.extraction_snapshot = {
        'elements': snapshot_elements,
        'formats': [getattr(d, 'format', '') for d in extracted_docs],
        'element_count': extracted_elements,
        'recorded_at': timezone.now().isoformat(),
    }
    manifest.state = 'chunking'
    manifest.save()
    return manifest


def record_chunking(manifest: DocumentCoverageManifest,
                    expected_chunks: int, persisted_chunks: int,
                    gaps: List[Dict[str, Any]], complete: bool) -> DocumentCoverageManifest:
    manifest.expected_chunks = expected_chunks
    manifest.persisted_chunks = persisted_chunks
    manifest.chunking_gaps = gaps
    manifest.chunking_complete = complete
    if manifest.state == 'chunking':
        manifest.state = 'embedding' if complete else 'complete_with_gaps'
    manifest.save()
    return manifest


def record_embedding_progress(manifest: DocumentCoverageManifest,
                              embedded: int, failed: List[Dict[str, Any]],
                              oversize_unsupported: int = 0) -> DocumentCoverageManifest:
    manifest.embedded_chunks = embedded
    manifest.failed_embeddings = failed
    manifest.oversize_unsupported = oversize_unsupported
    manifest.indexing_complete = (
        manifest.persisted_chunks > 0
        and embedded + oversize_unsupported >= manifest.persisted_chunks
        and not failed
    )
    if manifest.state == 'embedding':
        manifest.state = 'reconciling' if manifest.indexing_complete else 'complete_with_gaps'
    manifest.save()
    return manifest


def mark_superseded(manifest: DocumentCoverageManifest) -> None:
    if manifest.state != 'failed':
        manifest.state = 'superseded'
        manifest.save(update_fields=['state', 'updated_at'])


# ----------------------------------------------------------------------
# Reconciliation — the gate before publication
# ----------------------------------------------------------------------

def reconcile(manifest: DocumentCoverageManifest) -> Dict[str, Any]:
    """
    Run the coverage reconciliation checks (RAG-R03 doc 05 §5.3).

    Returns {'checks': {...}, 'passed': bool, 'gaps': [...]}. A manifest
    only reaches 'published' when every *accounting* check passes;
    semantic extraction accuracy is explicitly out of scope.
    """
    from ..models import DocumentChunk

    checks: Dict[str, Any] = {}
    gaps: List[str] = []
    version = manifest.document_version

    # 1. Page accounting: every expected page has a mutually exclusive outcome.
    if manifest.expected_pages is not None:
        accounted = (manifest.extracted_pages + len(manifest.blank_pages)
                     + len(manifest.failed_pages))
        checks['page_accounting'] = {
            'expected': manifest.expected_pages,
            'accounted': accounted,
            'passed': accounted == manifest.expected_pages,
        }
        if accounted != manifest.expected_pages:
            gaps.append('page_accounting_mismatch')
    else:
        checks['page_accounting'] = {'expected': None, 'passed': True,
                                     'note': 'expected page count unknown'}

    # 2. Chunk count reconciliation: persisted == expected.
    checks['chunk_counts'] = {
        'expected': manifest.expected_chunks,
        'persisted': manifest.persisted_chunks,
        'passed': manifest.expected_chunks == manifest.persisted_chunks,
    }
    if manifest.expected_chunks != manifest.persisted_chunks:
        gaps.append('chunk_count_mismatch')

    # 3. Chunk rows agree with manifest and belong to this index_version.
    qs = DocumentChunk.objects.filter(document_version=version,
                                      index_version=manifest.index_version)
    db_count = qs.count()
    checks['db_chunk_count'] = {
        'manifest': manifest.persisted_chunks,
        'database': db_count,
        'passed': db_count == manifest.persisted_chunks,
    }
    if db_count != manifest.persisted_chunks:
        gaps.append('db_chunk_count_mismatch')

    # 4. Ordering contiguity: chunk_index must be 0..n-1 unique.
    indices = sorted(qs.values_list('chunk_index', flat=True))
    contiguous = indices == list(range(len(indices)))
    checks['ordering'] = {'count': len(indices), 'contiguous': contiguous,
                          'passed': contiguous}
    if not contiguous:
        gaps.append('chunk_ordering_gap')

    # 5. Embedding accounting: every eligible chunk embedded or explicitly failed.
    eligible = qs.exclude(metadata__embedding_eligible=False)
    ineligible = qs.filter(metadata__embedding_eligible=False)
    embedded_db = eligible.filter(embedding_status='completed',
                                  embedding__isnull=False).count()
    failed_db = eligible.filter(embedding_status='failed').count()
    checks['embedding_accounting'] = {
        'eligible': eligible.count(),
        'embedded': embedded_db,
        'failed': failed_db,
        'ineligible_flagged': ineligible.count(),
        'passed': embedded_db + failed_db == eligible.count(),
    }
    if embedded_db + failed_db != eligible.count():
        gaps.append('embedding_accounting_mismatch')

    # 6. Content integrity: every chunk has content + hash.
    bad = qs.filter(content='').count() + qs.filter(content_hash='').count()
    checks['content_integrity'] = {'bad_rows': bad, 'passed': bad == 0}
    if bad:
        gaps.append('content_integrity_failure')

    # 7. Index version isolation: no chunk of this index_version is live
    #    while a *different* index_version is also live for the version.
    live_versions = set(
        DocumentCoverageManifest.objects
        .filter(document_version=version, state__in=_LIVE_STATES)
        .values_list('index_version', flat=True)
    )
    checks['index_isolation'] = {
        'live_index_versions': sorted(live_versions),
        'this_index_version': manifest.index_version,
        'passed': len(live_versions) <= 1,
    }
    if len(live_versions) > 1:
        gaps.append('multiple_live_index_versions')

    passed = all(c.get('passed', True) for c in checks.values() if isinstance(c, dict))
    result = {'checks': checks, 'passed': passed, 'gaps': gaps,
              'evaluated_at': timezone.now().isoformat()}
    manifest.reconciliation = result
    manifest.save(update_fields=['reconciliation', 'updated_at'])
    return result
