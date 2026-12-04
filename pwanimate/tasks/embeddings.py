"""
Asynchronous Embedding Celery Tasks for Pwanimate (Phase 2F).

Processes eligible DocumentChunks, generates vector embeddings via
the configured EmbeddingProvider, and stores them in PostgreSQL/pgvector.
"""

import logging
import time
from typing import Dict, Any, Optional, List
from celery import shared_task
from django.conf import settings
from django.db import transaction

from documents.models import Document, DocumentVersion
from ..models import DocumentChunk
from ..ai.embeddings.factory import get_embedding_provider
from ..ai.embeddings.selfhosted import SelfHostedEmbeddingProvider
from ..ai.embeddings.base import (
    BaseEmbeddingProvider,
    EmbeddingProviderError,
    EmbeddingConfigurationError,
    EmbeddingQuotaExhaustedError,
)

logger = logging.getLogger(__name__)


def _chunk_batch_generator(items: List[Any], batch_size: int):
    """Yield successive batches from items."""
    for i in range(0, len(items), batch_size):
        yield items[i:i + batch_size]


@shared_task(
    bind=True,
    max_retries=3,
    default_retry_delay=60,
    name='pwanimate.tasks.embeddings.embed_document_version'
)
def embed_document_version(
    self,
    version_id: int,
    force: bool = False,
    provider_name: Optional[str] = None,
    index_version: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Generates and stores vector embeddings for all eligible chunks in a DocumentVersion.

    Args:
        version_id: Primary key of DocumentVersion to embed.
        force: If True, forces re-embedding even if chunks are already completed.
        provider_name: Optional override for provider type ('gemini' or 'mock').
        index_version: RAG-I01 — restrict to a specific index generation.
            ``None`` resolves the live index version so staged replacement
            indexes are never embedded/activated prematurely.

    Returns:
        Summary dictionary with embedding metrics.
    """
    logger.info(f"[PWANIMATE-EMBEDDINGS] Starting embedding task for DocumentVersion {version_id} (force={force})")

    try:
        version = DocumentVersion.objects.select_related('document').get(id=version_id)
    except DocumentVersion.DoesNotExist:
        logger.error(f"[PWANIMATE-EMBEDDINGS] DocumentVersion {version_id} not found")
        return {
            'status': 'failed',
            'reason': 'version_not_found',
            'version_id': version_id,
        }

    # Resolve provider
    try:
        provider: BaseEmbeddingProvider = get_embedding_provider(provider_name=provider_name)
    except Exception as e:
        logger.error(f"[PWANIMATE-EMBEDDINGS] Could not initialize embedding provider: {e}", exc_info=True)
        return {
            'status': 'failed',
            'reason': 'provider_initialization_error',
            'error': str(e),
        }

    # Check configuration
    if not provider.is_configured():
        logger.warning(
            f"[PWANIMATE-EMBEDDINGS] Provider '{provider.get_model_name()}' is not configured (missing credentials). "
            f"Chunks for version {version_id} remain in pending status."
        )
        return {
            'status': 'provider_unconfigured',
            'version_id': version_id,
            'model': provider.get_model_name(),
        }

    active_model = provider.get_model_name()
    expected_dim = provider.get_dimensions()

    # RAG-I01: resolve the index generation this task operates on. Staged
    # replacement indexes (index_version > live) are embedded explicitly via
    # the lifecycle task; the default path only touches the live generation
    # so partially-built indexes can never leak into retrieval.
    from ..services.coverage import live_index_version
    target_index_version = index_version if index_version is not None else live_index_version(version)

    # Query eligible chunks — scoped to the target index generation so a
    # staged replacement never mixes with the live index.
    chunk_qs = version.chunks.filter(index_version=target_index_version).exclude(content='').order_by('chunk_index')
    if not force:
        # Skip chunks already embedded with the active model. is_active is
        # deliberately NOT required: staged (not-yet-published) chunks are
        # always is_active=False but must not be re-embedded on retry.
        chunk_qs = chunk_qs.exclude(
            embedding_status='completed', embedding_model=active_model,
            embedding__isnull=False,
        )

    # Chunks explicitly flagged embedding-ineligible (oversize-unsupported)
    # are never submitted — they stay visibly failed for lexical retrieval.
    chunk_qs = chunk_qs.exclude(metadata__embedding_eligible=False)

    chunks_to_embed = list(chunk_qs)

    if not chunks_to_embed:
        logger.info(f"[PWANIMATE-EMBEDDINGS] Version {version_id} has 0 chunks requiring embedding. Everything up to date.")
        return {
            'status': 'up_to_date',
            'version_id': version_id,
            'embedded_count': 0,
            'model': active_model,
        }

    batch_size = getattr(settings, 'PWANIMATE_EMBEDDING_BATCH_SIZE', 32)
    logger.info(
        f"[PWANIMATE-EMBEDDINGS] Embedding {len(chunks_to_embed)} chunks for version {version_id} "
        f"using model '{active_model}' (batch size: {batch_size}, dim: {expected_dim})"
    )

    # Prepend academic provenance (unit codes/names, level) to the embedded
    # text so generically-titled chunks ("Week 3 notes") still match queries
    # like "linear algebra". Stored chunk.content is left untouched.
    try:
        from documents.academic.services import document_academic_context
        academic_prefix = document_academic_context(version.document)
    except Exception:
        academic_prefix = ''

    # RAG-I01: measure the *complete* embedding input (academic prefix +
    # passage prefix + specials + content) before submission. The served
    # spark-vector model silently truncated at 512 tokens — oversized inputs
    # are now rejected explicitly and recorded as recoverable failures.
    from ..ai.embeddings.token_budget import (
        EMBEDDING_CONTENT_BUDGET, OversizedEmbeddingInput, get_token_counter,
    )
    counter = get_token_counter()
    is_selfhosted = provider_name == 'selfhosted' or 'selfhosted' in type(provider).__name__.lower()
    live_iv = live_index_version(version)

    def _embedding_input(text: str) -> str:
        return f"{academic_prefix} {text}" if academic_prefix else text

    # Pre-validate the whole batch: mark oversized chunks failed instead of
    # submitting truncated content. Only enforced for the self-hosted e5
    # worker where the 512-token window is authoritative.
    if is_selfhosted:
        oversized = []
        for c in chunks_to_embed:
            try:
                counter.validate(_embedding_input(c.content))
            except OversizedEmbeddingInput as exc:
                oversized.append((c, exc))
        if oversized:
            with transaction.atomic():
                for c, exc in oversized:
                    c.embedding_status = 'failed'
                    c.is_active = False
                    c.metadata = {**(c.metadata or {}),
                                  'last_embedding_error': f'oversize_embedding_input: {exc.token_count} tokens'}
                DocumentChunk.objects.bulk_update(
                    [c for c, _ in oversized],
                    fields=['embedding_status', 'is_active', 'metadata'])
            chunks_to_embed = [c for c in chunks_to_embed
                               if all(c is not oc for oc, _ in oversized)]
            logger.warning(
                "[PWANIMATE-EMBEDDINGS] Rejected %d oversized chunk(s) for version %s",
                len(oversized), version_id)

    total_embedded = 0
    total_failed = 0

    # RAG-I03: give the self-hosted client a monotonic deadline derived from
    # the Celery hard time limit so spark-vector can abandon queued slices
    # for work that can no longer finish. Other providers keep their
    # existing signatures (no deadline kwarg).
    embed_deadline = None
    if isinstance(provider, SelfHostedEmbeddingProvider):
        budget = max(60, int(getattr(settings, 'CELERY_TASK_TIME_LIMIT', 1800)) - 300)
        embed_deadline = time.monotonic() + budget

    for batch in _chunk_batch_generator(chunks_to_embed, batch_size):
        texts = [_embedding_input(c.content) for c in batch]

        try:
            if embed_deadline is not None:
                vectors = provider.embed_texts(
                    texts, task_type="RETRIEVAL_DOCUMENT", deadline=embed_deadline
                )
            else:
                vectors = provider.embed_texts(texts, task_type="RETRIEVAL_DOCUMENT")

        except EmbeddingConfigurationError as e:
            logger.error(f"[PWANIMATE-EMBEDDINGS] Configuration error during embedding: {e}")
            return {
                'status': 'provider_unconfigured',
                'version_id': version_id,
                'error': str(e),
            }

        except EmbeddingQuotaExhaustedError as e:
            # Quota is transient — leave chunks as 'pending' so they can be picked
            # up on the next attempt. Use exponential back-off:
            #   retry 0 → 5 min, retry 1 → 30 min, retry 2 → 2 hr,
            #   retry 3 → 8 hr,  retry 4 → 24 hr
            attempt = self.request.retries
            backoff = min(300 * (6 ** attempt), 86400)  # cap at 24 hr
            logger.warning(
                f"[PWANIMATE-EMBEDDINGS] Quota exhausted for version {version_id} "
                f"(attempt {attempt + 1}/6). Retrying in {backoff}s. Error: {e}"
            )
            raise self.retry(exc=e, countdown=backoff, max_retries=5)

        except Exception as e:
            logger.error(
                f"[PWANIMATE-EMBEDDINGS] Provider error generating embeddings for version {version_id}: {e}",
                exc_info=True
            )
            # Hard failure — mark this batch as failed so it's not silently stuck
            err_text = str(e)[:250]
            with transaction.atomic():
                for c in batch:
                    c.embedding_status = 'failed'
                    c.is_active = False
                    if c.metadata is None:
                        c.metadata = {}
                    c.metadata['last_embedding_error'] = err_text
                DocumentChunk.objects.bulk_update(batch, fields=['embedding_status', 'is_active', 'metadata'])
            raise self.retry(exc=e)

        if len(vectors) != len(batch):
            err_msg = f"Provider returned {len(vectors)} vectors for {len(batch)} chunks"
            logger.error(f"[PWANIMATE-EMBEDDINGS] {err_msg}")
            with transaction.atomic():
                for c in batch:
                    c.embedding_status = 'failed'
                    c.is_active = False
                    if c.metadata is None:
                        c.metadata = {}
                    c.metadata['last_embedding_error'] = err_msg
                DocumentChunk.objects.bulk_update(batch, fields=['embedding_status', 'is_active', 'metadata'])
            return {'status': 'failed', 'reason': err_msg}

        # Persist vectors and transition lifecycle to completed.
        # is_active is only set when this chunk's index generation is the
        # live one — staged replacement indexes stay invisible until the
        # lifecycle publishes them atomically.
        with transaction.atomic():
            for chunk, vec in zip(batch, vectors):
                input_tokens = counter.content_tokens(_embedding_input(chunk.content))
                if vec is not None and len(vec) == expected_dim:
                    chunk.embedding = vec
                    chunk.embedding_status = 'completed'
                    chunk.embedding_model = active_model
                    chunk.is_active = (chunk.index_version == live_iv)
                    if chunk.metadata and 'last_embedding_error' in chunk.metadata:
                        chunk.metadata.pop('last_embedding_error', None)
                else:
                    chunk.embedding = None
                    chunk.embedding_status = 'failed'
                    chunk.is_active = False
                    total_failed += 1
                    if chunk.metadata is None:
                        chunk.metadata = {}
                    dim_found = len(vec) if vec else 0
                    chunk.metadata['last_embedding_error'] = f"Vector dimension mismatch: expected {expected_dim}, got {dim_found}"
                chunk.metadata = {
                    **(chunk.metadata or {}),
                    'embedding_input_tokens': input_tokens,
                    'embedding_tokenizer_revision': counter.revision,
                    'index_version': chunk.index_version,
                }

            if academic_prefix:
                for c in batch:
                    c.metadata = {**(c.metadata or {}), 'academic_context': academic_prefix}

            DocumentChunk.objects.bulk_update(
                batch,
                fields=['embedding', 'embedding_status', 'embedding_model', 'is_active', 'metadata']
            )

        successful_in_batch = sum(1 for c in batch if c.embedding_status == 'completed')
        total_embedded += successful_in_batch

    # RAG-I01: refresh the coverage manifest for this index generation so
    # indexing completeness is visible and reconcilable.
    try:
        from ..services.coverage import record_embedding_progress
        from documents.intelligence.models import DocumentCoverageManifest
        manifest = DocumentCoverageManifest.objects.filter(
            document_version=version, index_version=target_index_version).first()
        if manifest is not None:
            failed_list = [
                {'chunk_index': c.chunk_index,
                 'error': (c.metadata or {}).get('last_embedding_error', 'unknown')}
                for c in chunks_to_embed if c.embedding_status == 'failed'
            ]
            record_embedding_progress(
                manifest, embedded=total_embedded, failed=failed_list,
                oversize_unsupported=manifest.oversize_unsupported)
    except Exception:
        logger.warning("[PWANIMATE-EMBEDDINGS] manifest update failed for version %s", version_id, exc_info=True)

    logger.info(
        f"[PWANIMATE-EMBEDDINGS] SUCCESS: Embedded and activated {total_embedded} chunks for "
        f"version {version_id} with model '{active_model}'."
    )

    return {
        'status': 'success',
        'version_id': version_id,
        'document_id': version.document_id,
        'embedded_count': total_embedded,
        'model': active_model,
        'dimensions': expected_dim,
    }


@shared_task(
    bind=True,
    max_retries=3,
    default_retry_delay=60,
    name='pwanimate.tasks.embeddings.embed_document'
)
def embed_document(
    self,
    document_id: int,
    force: bool = False,
    provider_name: Optional[str] = None
) -> Dict[str, Any]:
    """
    Convenience task to embed the latest version of a Document.
    """
    try:
        doc = Document.objects.get(id=document_id)
    except Document.DoesNotExist:
        logger.error(f"[PWANIMATE-EMBEDDINGS] Document {document_id} not found")
        return {'status': 'failed', 'reason': 'document_not_found', 'document_id': document_id}

    latest_version = doc.latest_version
    if not latest_version:
        logger.warning(f"[PWANIMATE-EMBEDDINGS] Document {document_id} has no latest_version, skipping.")
        return {'status': 'skipped', 'reason': 'no_latest_version', 'document_id': document_id}

    return embed_document_version(
        version_id=latest_version.id,
        force=force,
        provider_name=provider_name
    )
