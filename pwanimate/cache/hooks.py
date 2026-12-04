"""RAG-I03 invalidation hooks — emit cache signals from authoritative mutations.

Registered from ``pwanimate.apps.PwanimateConfig.ready()``. Every handler is
defensive: a cache/signal failure must never break a document or enrollment
save. Senders are referenced by string so this module is safe to import
during app loading.

Covered mutations:
- Document archived/unpublished  → document_unpublished (+ document_deleted
  semantics for retrieval: archived docs leave authorized candidate sets)
- Document hard-deleted          → document_deleted
- DocumentVersion saved          → document_reindexed (new index material)
- StudentUnitEnrollment saved/   → enrollment_changed for that principal
  deleted

Not wired here (documented in docs/implementation/rag-i03):
- account_switch (auth layer concern), consent revocation (consent store),
  planner/timetable mutations (planner services) — callers should emit
  ``InvalidationSignal`` via ``get_cache_service().invalidate(...)`` or the
  ``invalidate_for_user`` helper at those mutation points.
"""

from __future__ import annotations

import logging

from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from pwanimate.cache.service import InvalidationSignal, get_cache_service

logger = logging.getLogger(__name__)


def _emit(signal: InvalidationSignal) -> None:
    try:
        get_cache_service().invalidate(signal)
    except Exception as exc:  # never break the mutation path
        logger.debug("cache invalidation signal %s failed: %s", signal.kind, exc)


def _document_id(instance) -> str:
    return f"doc:{getattr(instance, 'share_id', None) or instance.pk}"


@receiver(post_save, sender="documents.Document")
def document_saved_invalidate_cache(sender, instance, update_fields=None, **kwargs):
    """Archived/unpublished documents must leave every retrieval cache."""
    # Skip saves that cannot have changed visibility/status.
    if update_fields is not None and not ({"status", "is_available"} & set(update_fields)):
        return
    status = getattr(instance, "status", None)
    if status == "archived":
        _emit(InvalidationSignal(kind="document_unpublished", document_id=_document_id(instance)))
    elif not getattr(instance, "is_available", True):
        _emit(InvalidationSignal(kind="document_unpublished", document_id=_document_id(instance)))


@receiver(post_delete, sender="documents.Document")
def document_deleted_invalidate_cache(sender, instance, **kwargs):
    _emit(InvalidationSignal(kind="document_deleted", document_id=_document_id(instance)))


@receiver(post_save, sender="documents.DocumentVersion")
def document_version_saved_invalidate_cache(sender, instance, **kwargs):
    """A new/changed version means prior index material is stale."""
    doc = getattr(instance, "document", None)
    if doc is None:
        return
    _emit(InvalidationSignal(kind="document_reindexed", document_id=_document_id(doc)))


@receiver(post_save, sender="documents.StudentUnitEnrollment")
def enrollment_saved_invalidate_cache(sender, instance, **kwargs):
    user = getattr(instance, "user", None)
    pk = getattr(user, "pk", None)
    if pk is not None:
        _emit(InvalidationSignal(
            kind="enrollment_changed", principal_id=f"principal:user:{pk}"
        ))


@receiver(post_delete, sender="documents.StudentUnitEnrollment")
def enrollment_deleted_invalidate_cache(sender, instance, **kwargs):
    user = getattr(instance, "user", None)
    pk = getattr(user, "pk", None)
    if pk is not None:
        _emit(InvalidationSignal(
            kind="enrollment_changed", principal_id=f"principal:user:{pk}"
        ))
