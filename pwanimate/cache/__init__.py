"""RAG-I03 — intelligent caching for retrieval and application data.

Four layers (L1 run memoization, L2 session evidence, L3 authorized
application data, L4 catalogue metadata), structured revision-aware keys,
signal-driven invalidation via epochs + tag indexes, request coalescing,
and structured metrics. No new caching service — rides the existing
Django cache (Redis) plus a bounded in-process L1 store.
"""

from pwanimate.cache.capabilities import (
    CAPABILITIES,
    cached_capability_read,
    cached_document_catalogue,
    cached_query_embedding,
    invalidate_for_user,
)
from pwanimate.cache.keys import (
    CacheKey,
    CacheKeyError,
    build_key,
    canonical_json,
    default_epoch_scopes,
    epoch_key,
    hash_params,
    sha256_hex,
    source_version,
)
from pwanimate.cache.metrics import MetricsRegistry, metrics, timed
from pwanimate.cache.service import (
    CachedResult,
    Coalescer,
    InvalidationSignal,
    RagCacheService,
    get_cache_service,
)
from pwanimate.cache.store import (
    DjangoCacheStore,
    LocMemStore,
    l1_store,
    store_for_layer,
)

__all__ = [
    "CAPABILITIES",
    "CacheKey",
    "CacheKeyError",
    "CachedResult",
    "Coalescer",
    "DjangoCacheStore",
    "InvalidationSignal",
    "LocMemStore",
    "MetricsRegistry",
    "RagCacheService",
    "build_key",
    "cached_capability_read",
    "cached_document_catalogue",
    "cached_query_embedding",
    "canonical_json",
    "default_epoch_scopes",
    "epoch_key",
    "get_cache_service",
    "hash_params",
    "invalidate_for_user",
    "l1_store",
    "metrics",
    "sha256_hex",
    "source_version",
    "store_for_layer",
    "timed",
]
