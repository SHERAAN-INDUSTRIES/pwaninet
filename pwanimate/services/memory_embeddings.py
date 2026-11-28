"""Embedding lifecycle for owner-approved Spark personal memory.

The lifecycle is deliberately small and reuses the existing embedding factory,
Celery queue and pgvector column. It does not create a second memory store.

Invariants:
- only an approved fact owned by a consenting user is ever embedded;
- the task records the fact revision that produced the vector;
- a write is conditional on that revision still being current, so a stale
  worker cannot overwrite a newer edit;
- model name and dimensions are stamped and never mixed silently;
- provider failure leaves the approved fact intact and lexical recall usable.
"""

import logging
import math

from django.conf import settings
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from pwanimate.models import SparkMemoryPreference, SparkPersonalMemory

logger = logging.getLogger(__name__)

SUPPORTED_DIMENSIONS = 768


def _enabled(pref):
    # Local import avoids a service import cycle during app loading.
    from pwanimate.services.personal_memory import enabled
    return bool(pref and enabled(pref))


def _provider(provider_name=None):
    from pwanimate.ai.embeddings.factory import get_embedding_provider
    return get_embedding_provider(provider_name=provider_name)


def _configured_provider(provider_name=None):
    provider = _provider(provider_name)
    return provider if provider.is_configured() else None


def embeddings_enabled():
    return bool(getattr(settings, "SPARK_MEMORY_EMBEDDINGS_ENABLED", True))


def _queue_task(fact_id, source_version):
    try:
        from pwanimate.tasks.memory_embeddings import embed_personal_memory
        embed_personal_memory.delay(str(fact_id), int(source_version))
    except Exception:
        # The fact remains approved and lexically retrievable. A later
        # backfill or retry can fill the vector.
        logger.warning("Could not schedule Spark memory embedding", exc_info=True)


def queue_embedding(fact, source_version=None):
    """Register an after-commit task for an approved fact.

    Safe to call inside the approval/extraction transaction. The task itself
    revalidates consent, status and revision, so a rollback or later revoke
    cannot persist an embedding.
    """
    if not embeddings_enabled() or fact is None:
        return False
    if fact.status != "approved" or not str(fact.text or "").strip():
        return False
    try:
        provider = _configured_provider()
    except Exception:
        logger.warning("Could not resolve Spark embedding provider", exc_info=True)
        return False
    if provider is None:
        return False
    version = int(source_version if source_version is not None else fact.version)
    fact_id = fact.pk
    transaction.on_commit(lambda: _queue_task(fact_id, version))
    return True


def _valid_vector(vector, dimensions):
    if not isinstance(vector, (list, tuple)) or len(vector) != dimensions:
        return False
    try:
        values = [float(value) for value in vector]
    except (TypeError, ValueError):
        return False
    return all(math.isfinite(value) for value in values) and any(value != 0 for value in values)


class MemoryEmbeddingService:
    """Idempotent, revision-fenced embedding writer and backfill."""

    @classmethod
    def embed_fact(cls, fact_id, source_version=None, *, provider_name=None):
        fact = SparkPersonalMemory.objects.filter(pk=fact_id).first()
        if fact is None:
            return {"status": "missing", "retry": False}
        if fact.status != "approved" or not str(fact.text or "").strip():
            return {"status": "ineligible", "retry": False}
        pref = SparkMemoryPreference.objects.filter(user_id=fact.user_id).first()
        if not _enabled(pref):
            return {"status": "consent_revoked", "retry": False}

        loaded_version = int(fact.version)
        if source_version is not None and int(source_version) != loaded_version:
            return {"status": "stale", "retry": False}

        try:
            provider = _provider(provider_name)
        except Exception as exc:
            return {"status": "provider_error", "retry": False, "error": type(exc).__name__}
        if not provider.is_configured():
            return {"status": "provider_unconfigured", "retry": False}
        dimensions = int(provider.get_dimensions())
        if dimensions != SUPPORTED_DIMENSIONS:
            return {
                "status": "dimension_unsupported",
                "retry": False,
                "dimensions": dimensions,
            }
        model = provider.get_model_name()

        if (
            fact.embedding is not None
            and fact.embedding_model == model
            and int(fact.embedding_dimensions) == dimensions
            and int(fact.embedding_source_version) == loaded_version
        ):
            return {"status": "up_to_date", "retry": False, "model": model}

        loaded_text = fact.text[:1000]
        try:
            vectors = provider.embed_texts([loaded_text], task_type="RETRIEVAL_DOCUMENT")
        except Exception as exc:
            retryable = type(exc).__name__ in {
                "EmbeddingQuotaExhaustedError",
                "EmbeddingTimeoutError",
                "EmbeddingServerResponseError",
                "EmbeddingProviderError",
                "ConnectionError",
                "TimeoutError",
            }
            logger.warning(
                "Spark memory embedding provider failure fact=%s reason=%s",
                fact_id,
                type(exc).__name__,
            )
            return {"status": "provider_failure", "retry": retryable, "error": type(exc).__name__}

        if len(vectors) != 1 or not _valid_vector(vectors[0], dimensions):
            return {"status": "invalid_vector", "retry": False}
        vector = [float(value) for value in vectors[0]]

        with transaction.atomic():
            locked = (
                SparkPersonalMemory.objects.select_for_update()
                .filter(pk=fact_id)
                .first()
            )
            if locked is None:
                return {"status": "missing", "retry": False}
            pref = SparkMemoryPreference.objects.filter(user_id=locked.user_id).first()
            if not _enabled(pref):
                return {"status": "consent_revoked", "retry": False}
            if locked.status != "approved" or not str(locked.text or "").strip():
                return {"status": "ineligible", "retry": False}
            if int(locked.version) != loaded_version or locked.text[:1000] != loaded_text:
                return {"status": "stale", "retry": False}
            updated = SparkPersonalMemory.objects.filter(
                pk=fact_id,
                status="approved",
                version=loaded_version,
            ).update(
                embedding=vector,
                embedding_model=model,
                embedding_dimensions=dimensions,
                embedding_source_version=loaded_version,
                embedding_updated_at=timezone.now(),
            )
            if not updated:
                return {"status": "stale", "retry": False}
        return {
            "status": "embedded",
            "retry": False,
            "model": model,
            "dimensions": dimensions,
            "source_version": loaded_version,
        }

    @classmethod
    def backfill(
        cls,
        *,
        batch_size=32,
        limit=None,
        dry_run=False,
        start_after=None,
        provider_name=None,
        force=False,
    ):
        """Batched, resumable embedding backfill for approved facts.

        Returns a summary including ``next_start_after`` so an operator can
        resume after a bounded run. The command never enables memory and only
        considers users whose consent is currently effective.
        """
        from pwanimate.services.personal_memory import CONSENT_VERSION

        batch_size = max(1, min(int(batch_size), 256))
        if limit is not None:
            limit = max(0, int(limit))
        provider = _provider(provider_name)
        model = provider.get_model_name()
        dimensions = int(provider.get_dimensions())
        summary = {
            "status": "ok",
            "model": model,
            "dimensions": dimensions,
            "scanned": 0,
            "embedded": 0,
            "skipped": 0,
            "stale": 0,
            "invalid": 0,
            "next_start_after": None,
            "dry_run": bool(dry_run),
        }
        if dimensions != SUPPORTED_DIMENSIONS:
            summary.update(status="dimension_unsupported")
            return summary

        enabled_users = SparkMemoryPreference.objects.filter(
            enabled=True, consent_version=CONSENT_VERSION
        ).values("user_id")
        queryset = (
            SparkPersonalMemory.objects.filter(
                status="approved", user_id__in=enabled_users
            )
            .exclude(text="")
            .order_by("pk")
        )
        if not force:
            queryset = queryset.filter(
                Q(embedding__isnull=True)
                | ~Q(embedding_model=model)
                | ~Q(embedding_dimensions=dimensions)
                | ~Q(embedding_source_version=F("version"))
            )
        if start_after:
            queryset = queryset.filter(pk__gt=start_after)

        if dry_run:
            summary["scanned"] = queryset.count()
            summary["skipped"] = summary["scanned"]
            return summary
        if not provider.is_configured():
            summary.update(status="provider_unconfigured")
            return summary

        remaining = limit
        last_done = start_after
        while remaining is None or remaining > 0:
            take = batch_size if remaining is None else min(batch_size, remaining)
            batch = list(queryset[:take])
            if not batch:
                break
            summary["scanned"] += len(batch)

            # Revalidate consent immediately before sending any content.
            active = set(
                SparkMemoryPreference.objects.filter(
                    user_id__in={fact.user_id for fact in batch},
                    enabled=True,
                    consent_version=CONSENT_VERSION,
                ).values_list("user_id", flat=True)
            )
            eligible = [fact for fact in batch if fact.user_id in active]
            summary["skipped"] += len(batch) - len(eligible)
            if eligible:
                try:
                    vectors = provider.embed_texts(
                        [fact.text[:1000] for fact in eligible],
                        task_type="RETRIEVAL_DOCUMENT",
                    )
                except Exception as exc:
                    logger.warning(
                        "Spark memory embedding backfill stopped reason=%s",
                        type(exc).__name__,
                    )
                    summary.update(status="provider_failure", error=type(exc).__name__)
                    # Resume at the last fully processed fact, not after the
                    # batch that failed before any vector was written.
                    summary["next_start_after"] = last_done
                    break
                if len(vectors) != len(eligible):
                    summary.update(status="provider_mismatch")
                    summary["next_start_after"] = last_done
                    break
                for fact, vector in zip(eligible, vectors):
                    if not _valid_vector(vector, dimensions):
                        summary["invalid"] += 1
                        continue
                    updated = SparkPersonalMemory.objects.filter(
                        pk=fact.pk,
                        status="approved",
                        version=fact.version,
                    ).update(
                        embedding=[float(value) for value in vector],
                        embedding_model=model,
                        embedding_dimensions=dimensions,
                        embedding_source_version=fact.version,
                        embedding_updated_at=timezone.now(),
                    )
                    if updated:
                        summary["embedded"] += 1
                    else:
                        summary["stale"] += 1

            last_done = str(batch[-1].pk)
            summary["next_start_after"] = last_done
            queryset = queryset.filter(pk__gt=batch[-1].pk)
            if remaining is not None:
                remaining -= len(batch)
        return summary
