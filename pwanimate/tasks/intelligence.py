"""
RAG-I01 document intelligence Celery tasks.

Orchestrates the staged, versioned index lifecycle per document version:

    stage_index (extract → tokenizer-aware chunk → persist inactive)
        → embed_document_version(index_version=N)   [document lane, bounded]
        → coverage reconciliation
        → activate_index (atomic flip)

Every stage is idempotent and resumable: re-running the task for a version
whose index_version is already staged/embedded/published skips completed
work. Interruptions leave the previous live index untouched.
"""

import logging
from typing import Any, Dict, Optional

from celery import shared_task

from documents.models import DocumentVersion
from documents.intelligence.models import DocumentCoverageManifest

logger = logging.getLogger(__name__)


@shared_task(
    bind=True,
    max_retries=3,
    default_retry_delay=120,
    name='pwanimate.tasks.intelligence.reindex_document_version'
)
def reindex_document_version(self, version_id: int, force: bool = False,
                             index_version: Optional[int] = None,
                             auto_activate: bool = True) -> Dict[str, Any]:
    """
    Full staged re-index of one DocumentVersion.

    Returns a lifecycle summary; on interruption the task is safe to retry —
    staged chunks and manifest state make each step idempotent.
    """
    from ..services.index_lifecycle import stage_index, activate_index, IndexLifecycleError
    from ..services.coverage import live_index_version, reconcile
    from .embeddings import embed_document_version

    try:
        version = DocumentVersion.objects.get(id=version_id)
    except DocumentVersion.DoesNotExist:
        return {'status': 'failed', 'reason': 'version_not_found', 'version_id': version_id}

    # Concurrency protection: one in-flight reindex per version. The stage
    # transaction also locks the version row; this check gives a fast,
    # friendly signal for duplicate Celery deliveries.
    in_flight = DocumentCoverageManifest.objects.filter(
        document_version=version,
        state__in=('extracting', 'chunking', 'embedding', 'reconciling', 'validating'),
    ).exclude(index_version=live_index_version(version)).exists()
    if in_flight and not force:
        return {'status': 'already_in_progress', 'version_id': version_id}

    # 1. Stage: extraction + tokenizer-aware chunking (inactive chunks).
    staged = stage_index(version_id, index_version=index_version, force=force)
    if staged['status'] in ('failed',):
        return staged
    iv = staged['index_version']

    # 2. Embed the staged generation (document lane — bounded batches).
    embed_result = embed_document_version(version_id=version_id, index_version=iv)
    if embed_result.get('status') in ('failed', 'provider_unconfigured'):
        # Provider down: leave staged chunks pending; manifest shows the gap.
        return {'status': 'embedding_deferred', 'version_id': version_id,
                'index_version': iv, 'embed': embed_result}

    # 3. Reconcile coverage.
    manifest = DocumentCoverageManifest.objects.get(
        document_version=version, index_version=iv)
    recon = reconcile(manifest)

    if not auto_activate:
        return {'status': 'reconciled', 'version_id': version_id,
                'index_version': iv, 'reconciliation': recon}

    # 4. Atomic activation (re-runs reconcile inside the locked txn).
    try:
        activated = activate_index(version_id, index_version=iv)
    except IndexLifecycleError as exc:
        return {'status': 'activation_failed', 'version_id': version_id,
                'index_version': iv, 'error': str(exc)}

    return {
        'status': activated['status'],
        'version_id': version_id,
        'index_version': iv,
        'staged_chunks': staged.get('chunk_count'),
        'reconciliation_passed': recon['passed'],
        'reconciliation_gaps': recon['gaps'],
        'activated_chunks': activated.get('activated_chunks'),
    }


@shared_task(
    name='pwanimate.tasks.intelligence.backfill_coverage_manifests'
)
def backfill_coverage_manifests(limit: int = 200, dry_run: bool = False) -> Dict[str, Any]:
    """
    M1 backfill: write honest coverage manifests for existing versions
    describing their CURRENT (legacy index_version=0) state — no
    re-chunking. Idempotent via get_or_create.
    """
    from django.db.models import Count, Q
    from ..models import DocumentChunk
    from ..services.coverage import get_or_create_manifest

    versions = (DocumentVersion.objects
                .filter(chunks__isnull=False)
                .distinct()
                .order_by('id')[:limit])

    created = 0
    skipped = 0
    for version in versions:
        exists = DocumentCoverageManifest.objects.filter(
            document_version=version, index_version=0).exists()
        if exists:
            skipped += 1
            continue
        if dry_run:
            created += 1
            continue
        manifest = get_or_create_manifest(
            version, 0, pipeline_version='legacy-backfill')
        counts = version.chunks.filter(index_version=0).aggregate(
            total=Count('id'),
            active=Count('id', filter=Q(is_active=True)),
            embedded=Count('id', filter=Q(embedding_status='completed',
                                       embedding__isnull=False)),
        )
        manifest.expected_chunks = counts['total']
        manifest.persisted_chunks = counts['total']
        manifest.embedded_chunks = counts['embedded']
        manifest.indexing_complete = counts['embedded'] == counts['total'] and counts['total'] > 0
        # Legacy state is best-known: complete_with_gaps unless fully embedded.
        manifest.state = 'published' if manifest.indexing_complete else 'complete_with_gaps'
        if manifest.state == 'published':
            manifest.published_at = manifest.updated_at
        manifest.chunking_complete = True
        manifest.save()
        created += 1

    return {'status': 'success', 'created': created, 'skipped': skipped,
            'dry_run': dry_run}


@shared_task(
    name='pwanimate.tasks.intelligence.drain_reindex_queue'
)
def drain_reindex_queue(batch_size: int = 5) -> Dict[str, Any]:
    """
    Bounded background drain (M3): re-index up to ``batch_size`` versions
    per tick, least-recently-indexed first. Resource-bounded for the
    ~8 GB dev host; spark_vector admission control protects interactive
    queries.
    """
    from ..models import DocumentChunk

    # Versions with live legacy (index_version=0) chunks but no published
    # v1+ manifest yet.
    published_v2 = DocumentCoverageManifest.objects.filter(
        state='published', index_version__gte=1)
    candidates = (DocumentVersion.objects
                  .filter(chunks__is_active=True, chunks__index_version=0)
                  .exclude(coverage_manifests__in=published_v2)
                  .distinct()
                  .order_by('id')[:batch_size])

    dispatched = []
    for version in candidates:
        try:
            reindex_document_version.delay(version.id)
            dispatched.append(version.id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[RAG-I01] drain dispatch failed for version %s: %s",
                           version.id, exc)
    return {'status': 'success', 'dispatched': dispatched, 'count': len(dispatched)}
