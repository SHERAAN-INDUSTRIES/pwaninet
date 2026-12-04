"""
Versioned index lifecycle service (RAG-I01, RAG-R03 docs 04/05/18).

Implements the staged replacement-index lifecycle:

    staging → extraction → chunking → embedding → coverage reconciliation
    → validation → atomic activation

Invariants:
- The live index (``is_active=True`` chunks) is never partially replaced:
  the activation flip is a single transaction per document version.
- Staged chunks (``index_version > live``) are always ``is_active=False``
  and invisible to retrieval until activation.
- Interrupted runs resume idempotently keyed on
  ``(document_version, index_version)``.
- Rollback reactivates ``previous_index_version`` in one transaction.
- Deletion/authz revocation overrides retention: chunks cascade with the
  DocumentVersion; nothing here creates an alternate access path.
"""

import logging
from typing import Any, Dict, List, Optional

from django.db import transaction
from django.utils import timezone

from documents.intelligence.models import DocumentCoverageManifest
from documents.models import DocumentVersion
from ..models import DocumentChunk
from .coverage import (
    get_or_create_manifest,
    live_index_version,
    next_index_version,
    record_chunking,
    record_extraction,
    reconcile,
)

logger = logging.getLogger(__name__)

# Manifest states considered "in flight" (safe to resume).
_RESUMABLE_STATES = {'staging', 'extracting', 'chunking', 'embedding',
                     'reconciling', 'validating', 'complete_with_gaps', 'failed'}


class IndexLifecycleError(Exception):
    pass


def _lock_version(version_id: int) -> DocumentVersion:
    return DocumentVersion.objects.select_for_update().select_related('document').get(id=version_id)


def stage_index(version_id: int, index_version: Optional[int] = None,
                force: bool = False) -> Dict[str, Any]:
    """
    Stage a replacement index: extract → tokenizer-aware chunk → persist
    as ``is_active=False`` under ``index_version``.

    Idempotent: if chunks already exist for (version, index_version) and
    ``force=False``, returns the existing stage summary.
    """
    from ..ingestion.extractors.factory import extract_document
    from ..ingestion.chunker_v2 import PIPELINE_VERSION, CHUNKING_CONFIG_VERSION, chunk_document_v2
    from ..ingestion.chunker import create_document_chunks_from_data
    from ..ai.embeddings.token_budget import get_token_counter
    from documents.academic.services import document_academic_context

    version = DocumentVersion.objects.select_related('document').get(id=version_id)
    if index_version is None:
        # Idempotent re-stage: reuse an in-flight (resumable) manifest's
        # generation instead of allocating a fresh one, so a retried task
        # short-circuits on existing chunks rather than duplicating work.
        in_flight = (DocumentCoverageManifest.objects
                     .filter(document_version=version,
                             state__in=_RESUMABLE_STATES)
                     .order_by('-index_version')
                     .values_list('index_version', flat=True)
                     .first())
        iv = in_flight if in_flight is not None else next_index_version(version)
    else:
        iv = index_version

    manifest = get_or_create_manifest(
        version, iv, pipeline_version=PIPELINE_VERSION,
        chunking_config_version=CHUNKING_CONFIG_VERSION,
    )

    existing = DocumentChunk.objects.filter(document_version=version, index_version=iv)
    if existing.exists() and not force:
        logger.info("[RAG-I01] index_version %s already staged for version %s", iv, version_id)
        return {'status': 'already_staged', 'version_id': version_id,
                'index_version': iv, 'chunk_count': existing.count()}

    # Fresh stage: clear any partial prior attempt at this index_version.
    if existing.exists():
        existing.delete()

    manifest.state = 'extracting'
    manifest.error = ''
    manifest.save(update_fields=['state', 'error', 'updated_at'])

    source_files = list(version.files.order_by('id'))
    if not source_files:
        manifest.state = 'failed'
        manifest.error = 'no_files_found'
        manifest.save(update_fields=['state', 'error', 'updated_at'])
        return {'status': 'failed', 'reason': 'no_files_found', 'version_id': version_id}

    # --- extraction ---
    extracted_docs = []
    for f in source_files:
        extracted_docs.append(extract_document(f))

    record_extraction(manifest, extracted_docs)

    # --- chunking (tokenizer-aware, academic-prefix-aware) ---
    counter = get_token_counter()
    try:
        academic_prefix = document_academic_context(version.document) or ''
    except Exception:
        academic_prefix = ''
    reserved = counter.content_tokens(f"{academic_prefix} ") if academic_prefix else 0

    all_chunks = []
    all_gaps = []
    for doc in extracted_docs:
        result = chunk_document_v2(
            doc, counter=counter, reserved_tokens=reserved,
            index_version=iv, overlap_tokens=70,
        )
        for c in result.chunks:
            c.chunk_index = len(all_chunks)
            c.metadata = {**(c.metadata or {}),
                          'document_file_id': None,
                          'index_version': iv}
        all_chunks.extend(result.chunks)
        all_gaps.extend(g.to_dict() for g in result.gaps)

    if not all_chunks:
        manifest.state = 'failed'
        manifest.error = 'empty_chunks'
        manifest.save(update_fields=['state', 'error', 'updated_at'])
        return {'status': 'failed', 'reason': 'empty_chunks', 'version_id': version_id,
                'index_version': iv}

    with transaction.atomic():
        locked = _lock_version(version_id)
        # Re-check under lock: a concurrent stage may have won.
        if DocumentChunk.objects.filter(document_version=locked, index_version=iv).exists() and not force:
            return {'status': 'already_staged', 'version_id': version_id,
                    'index_version': iv}
        DocumentChunk.objects.filter(document_version=locked, index_version=iv).delete()
        created = create_document_chunks_from_data(
            document_version=locked, chunks=all_chunks,
            document=locked.document, index_version=iv,
        )

    oversize = sum(1 for c in all_chunks
                   if (c.metadata or {}).get('embedding_eligible') is False)
    record_chunking(
        manifest,
        expected_chunks=len(all_chunks),
        persisted_chunks=len(created),
        gaps=all_gaps,
        complete=(len(created) == len(all_chunks)),
    )
    if oversize:
        manifest.oversize_unsupported = oversize
        manifest.save(update_fields=['oversize_unsupported', 'updated_at'])

    # Record embedding-ineligible chunks explicitly so they are never
    # submitted to the embedding service.
    ineligible_ids = [c.id for c in created
                      if (c.metadata or {}).get('embedding_eligible') is False]
    if ineligible_ids:
        DocumentChunk.objects.filter(id__in=ineligible_ids).update(
            embedding_status='failed', is_active=False)

    manifest.embedding_model = ''
    manifest.tokenizer_revision = counter.revision
    manifest.save(update_fields=['embedding_model', 'tokenizer_revision', 'updated_at'])

    logger.info(
        "[RAG-I01] staged index_version=%s for version=%s: %d chunks, %d gaps",
        iv, version_id, len(created), len(all_gaps))
    return {
        'status': 'staged', 'version_id': version_id, 'index_version': iv,
        'chunk_count': len(created), 'gaps': len(all_gaps),
        'oversize_unsupported': oversize,
        'expected_pages': manifest.expected_pages,
        'extracted_pages': manifest.extracted_pages,
    }


def activate_index(version_id: int, index_version: int) -> Dict[str, Any]:
    """
    Validate + atomically activate a staged index.

    Single transaction: deactivate the previous live set, activate the new
    set's embedding-completed chunks, mark manifests. Old chunks are
    retained (``is_active=False``) for bounded rollback.
    """
    version = DocumentVersion.objects.select_related('document').get(id=version_id)
    live = live_index_version(version)
    manifest = get_or_create_manifest(version, index_version)

    if manifest.state in ('failed',):
        raise IndexLifecycleError(f"manifest {manifest.pk} is in failed state")

    with transaction.atomic():
        locked_version = _lock_version(version_id)
        locked_manifest = DocumentCoverageManifest.objects.select_for_update().get(pk=manifest.pk)

        # Reconcile against the locked state.
        result = reconcile(locked_manifest)
        if not result['passed']:
            locked_manifest.state = 'complete_with_gaps' if result['gaps'] else 'failed'
            locked_manifest.error = ';'.join(result['gaps'])
            locked_manifest.save(update_fields=['state', 'error', 'reconciliation', 'updated_at'])
            return {'status': 'reconciliation_failed', 'gaps': result['gaps'],
                    'index_version': index_version}

        # --- atomic flip ---
        DocumentChunk.objects.filter(
            document_version=locked_version, is_active=True,
        ).exclude(index_version=index_version).update(is_active=False)

        activated = DocumentChunk.objects.filter(
            document_version=locked_version, index_version=index_version,
            embedding_status='completed', embedding__isnull=False,
        ).update(is_active=True)

        # Mark embedding-ineligible chunks active for lexical retrieval but
        # they carry embedding_status='failed' + metadata flag (visible gap).
        DocumentChunk.objects.filter(
            document_version=locked_version, index_version=index_version,
            metadata__embedding_eligible=False,
        ).update(is_active=True)

        # Supersede previous live manifests; publish this one.
        DocumentCoverageManifest.objects.filter(
            document_version=locked_version, state__in=('published', 'complete_with_gaps'),
        ).exclude(pk=locked_manifest.pk).update(state='superseded')

        locked_manifest.state = 'published'
        locked_manifest.published_at = timezone.now()
        locked_manifest.previous_index_version = live if live != index_version else None
        locked_manifest.indexing_complete = True
        locked_manifest.save(update_fields=[
            'state', 'published_at', 'previous_index_version',
            'indexing_complete', 'reconciliation', 'updated_at',
        ])

    logger.info(
        "[RAG-I01] activated index_version=%s for version=%s (%d chunks)",
        index_version, version_id, activated)
    return {'status': 'published', 'version_id': version_id,
            'index_version': index_version, 'activated_chunks': activated,
            'previous_index_version': live}


def rollback_index(version_id: int) -> Dict[str, Any]:
    """
    Roll back to ``previous_index_version``: reactivate the prior chunk set
    and supersede the current manifest — one transaction, same invariants.
    """
    version = DocumentVersion.objects.select_related('document').get(id=version_id)
    live = live_index_version(version)
    if live == 0:
        return {'status': 'nothing_to_roll_back', 'version_id': version_id}

    current_manifest = (DocumentCoverageManifest.objects
                        .filter(document_version=version, index_version=live)
                        .first())
    target = current_manifest.previous_index_version if current_manifest else None
    if target is None:
        # No recorded predecessor: fall back to legacy index_version 0.
        target = 0

    with transaction.atomic():
        locked_version = _lock_version(version_id)
        # Deactivate current live set.
        DocumentChunk.objects.filter(
            document_version=locked_version, is_active=True,
        ).update(is_active=False)
        # Reactivate target set: embedding-completed chunks plus flagged
        # embedding-ineligible ones (lexical), mirroring activate_index.
        DocumentChunk.objects.filter(
            document_version=locked_version, index_version=target,
            embedding_status='completed', embedding__isnull=False,
        ).update(is_active=True)
        DocumentChunk.objects.filter(
            document_version=locked_version, index_version=target,
            metadata__embedding_eligible=False,
        ).update(is_active=True)
        if current_manifest:
            current_manifest.state = 'superseded'
            current_manifest.save(update_fields=['state', 'updated_at'])
        if target > 0:
            prev = DocumentCoverageManifest.objects.filter(
                document_version=locked_version, index_version=target).first()
            if prev and prev.state == 'superseded':
                prev.state = 'published'
                prev.published_at = timezone.now()
                prev.save(update_fields=['state', 'published_at', 'updated_at'])

    return {'status': 'rolled_back', 'version_id': version_id,
            'from_index_version': live, 'to_index_version': target}
