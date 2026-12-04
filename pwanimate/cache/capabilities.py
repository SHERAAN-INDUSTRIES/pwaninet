"""RAG-I03 application-data capability caching (L3, principal-scoped).

Reusable read-model caches for future real Vasto integration: timetable,
enrolled units, semester metadata, academic overview, planner reads,
document catalogue and progress snapshots. Vasto stays authoritative —
these wrappers only memoize *authorized read results* for a short,
configurable freshness window and never cache writes or authz grants.

Every capability key carries:
- principal scope (cross-principal isolation by construction),
- a data revision in ``source_version`` when the loader can supply one,
- epoch capture so enrollment/consent/account signals orphan entries
  immediately (TTL is only a backstop).
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, Iterable, Optional, Tuple

from pwanimate.cache.keys import source_version
from pwanimate.cache.service import InvalidationSignal, RagCacheService, get_cache_service

logger = logging.getLogger(__name__)

# Short freshness windows (seconds) — configurable per deployment.
DEFAULT_FRESHNESS = {
    "timetable": {"ttl_seconds": 60, "requires_reauthorization": False},
    "enrolled_units": {"ttl_seconds": 120, "requires_reauthorization": False},
    "semester": {"ttl_seconds": 300, "requires_reauthorization": False},
    "academic_overview": {"ttl_seconds": 120, "requires_reauthorization": False},
    "planner": {"ttl_seconds": 60, "requires_reauthorization": False},
    "document_catalogue": {"ttl_seconds": 300, "requires_reauthorization": False},
    "progress_snapshot": {"ttl_seconds": 120, "requires_reauthorization": False},
    "query_embedding": {"ttl_seconds": 600, "requires_reauthorization": False},
}

_APP_ID = "app:vasto"
_PROVIDER_ID = "provider:vasto"


def _principal_id(user: Any) -> Optional[str]:
    pk = getattr(user, "pk", None)
    if pk is None:
        return None
    return f"principal:user:{pk}"


def _is_authenticated(user: Any) -> bool:
    return bool(user is not None and getattr(user, "is_authenticated", False))


def _scope(user: Any) -> Optional[Dict[str, Any]]:
    if not _is_authenticated(user):
        return None
    pid = _principal_id(user)
    if pid is None:
        return None
    return {"kind": "principal", "application_id": _APP_ID, "principal_id": pid}


def _catalogue_scope() -> Dict[str, Any]:
    return {"kind": "catalogue", "provider_id": _PROVIDER_ID}


def cached_capability_read(
    capability: str,
    user: Any,
    loader: Callable[[], Any],
    *,
    params: Any = None,
    revisions: Optional[Dict[str, Any]] = None,
    freshness: Optional[Dict[str, Any]] = None,
    service: Optional[RagCacheService] = None,
    extra_epoch_scopes: Iterable[Tuple[str, str]] = (),
) -> Any:
    """L3 principal-scoped read-through for an application-data capability.

    ``loader`` must return an already-authorized read model. Unauthenticated
    users bypass the cache entirely (no shared scope exists for them).
    """
    svc = service or get_cache_service()
    scope = _scope(user)
    if scope is None:
        return loader()

    window = freshness or DEFAULT_FRESHNESS.get(capability.split(".")[-1], {})
    sv = source_version(**(revisions or {}))
    return svc.cached_read(
        layer="L3",
        scope=scope,
        capability=f"app.{capability}",
        params=params,
        source_version=sv,
        loader=loader,
        freshness=window,
        tags=[f"principal:{scope['principal_id']}", f"cap:{capability}"],
        extra_epoch_scopes=extra_epoch_scopes,
        private=capability in {
            "timetable", "enrolled_units", "semester", "academic_overview",
            "planner", "progress_snapshot",
        },
    )


def cached_query_embedding(
    user: Any,
    query: str,
    embed_fn: Callable[[str], Any],
    *,
    embedding_model_revision: Optional[str] = None,
    service: Optional[RagCacheService] = None,
) -> Any:
    """L3 principal-scoped memoization of a query embedding vector.

    Private query text never enters a shared/global cache: the key is
    bound to the principal scope and purged on account_switch /
    embedding_model_changed via epochs. Unauthenticated callers bypass.
    """
    svc = service or get_cache_service()
    scope = _scope(user)
    if scope is None:
        return embed_fn(query)

    return svc.cached_read(
        layer="L3",
        scope=scope,
        capability="embed.query",
        params={"q": query},
        source_version=source_version(embedding_model_revision=embedding_model_revision or "unknown"),
        loader=lambda: embed_fn(query),
        freshness=DEFAULT_FRESHNESS["query_embedding"],
        tags=[f"principal:{scope['principal_id']}", "cap:query_embedding"],
        extra_epoch_scopes=(("global", "embedding_model"),),
        private=True,
    )


def cached_document_catalogue(
    user: Any,
    loader: Callable[[], Any],
    *,
    params: Any = None,
    index_version: Optional[str] = None,
    service: Optional[RagCacheService] = None,
) -> Any:
    """L4 catalogue read — non-private metadata only, provider-scoped."""
    svc = service or get_cache_service()
    return svc.cached_read(
        layer="L4",
        scope=_catalogue_scope(),
        capability="catalogue.documents",
        params=params,
        source_version=source_version(index_version=index_version),
        loader=loader,
        freshness=DEFAULT_FRESHNESS["document_catalogue"],
        extra_epoch_scopes=(("global", "embedding_model"),),
    )


def invalidate_for_user(service: RagCacheService, user: Any, kind: str) -> int:
    """Convenience: emit a principal-scoped invalidation signal."""
    pid = _principal_id(user)
    if pid is None:
        return 0
    return service.invalidate(InvalidationSignal(kind=kind, principal_id=pid))


# Explicit capability names for documentation/handoff.
CAPABILITIES = (
    "app.timetable",
    "app.enrolled_units",
    "app.semester",
    "app.academic_overview",
    "app.planner",
    "app.document_catalogue",
    "app.progress_snapshot",
)
