"""RAG-I03 cache service — layers, freshness, invalidation, coalescing.

Port of ``@spark/retrieval`` CacheService semantics to Django:

- Layer/scope binding enforced (L1 run / L2 session / L3 principal /
  L4 catalogue).
- Cached data is NEVER a cached authorization grant: entries flagged
  ``requires_reauthorization`` must pass a live reauthorizer on every
  read; denial fails closed (payload withheld).
- Invalidation is signal-driven via *epochs* (works on key/value stores
  without enumeration) plus tag indexes for document-scoped purges.
  TTL is only a backstop.
- Stale-fill prevention: ``cached_read`` captures epochs before the
  upstream call and refuses to write if they changed mid-flight.
- Single-flight coalescing collapses concurrent identical misses.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from pwanimate.cache.keys import (
    PRIVATE_CAPABILITIES,
    CacheKey,
    CacheKeyError,
    build_key,
    default_epoch_scopes,
    epoch_key,
)
from pwanimate.cache.metrics import metrics, timed
from pwanimate.cache.store import (
    CacheStore,
    append_tag_index,
    delete_tag_index,
    store_for_layer,
)

logger = logging.getLogger(__name__)

DEFAULT_TTL_SECONDS = {
    "L1": 300,
    "L2": 900,
    "L3": 60,
    "L4": 3600,
}


@dataclass
class CachedResult:
    status: str  # "hit" | "miss" | "stale_rejected"
    payload: Any = None
    entry: Optional[Dict[str, Any]] = None


@dataclass(frozen=True)
class InvalidationSignal:
    kind: str
    document_id: Optional[str] = None
    document_version_id: Optional[str] = None
    index_version_id: Optional[str] = None
    principal_id: Optional[str] = None
    session_id: Optional[str] = None
    run_id: Optional[str] = None
    new_source_version: Optional[str] = None


SIGNAL_KINDS = frozenset({
    "document_reindexed",
    "document_deleted",
    "document_unpublished",
    "authorization_changed",
    "consent_revoked",
    "enrollment_changed",
    "embedding_model_changed",
    "account_switch",
    "planner_mutated",
    "timetable_mutated",
    "manual_purge",
})


class Coalescer:
    """Single-flight: concurrent identical calls share one upstream run."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._inflight: Dict[str, Any] = {}

    def call(self, key: str, fn: Callable[[], Any]) -> Any:
        """Single-flight call: concurrent identical keys share one run."""
        waiter = None
        with self._lock:
            existing = self._inflight.get(key)
            if existing is not None:
                metrics.increment("cache_coalesced")
                waiter = existing
            else:

                class _Cell:
                    __slots__ = ("done", "value", "error")

                    def __init__(self) -> None:
                        self.done = threading.Event()
                        self.value = None
                        self.error: Optional[BaseException] = None

                cell = _Cell()
                self._inflight[key] = cell

                def _work() -> None:
                    try:
                        cell.value = fn()
                    except BaseException as exc:  # propagate to all waiters
                        cell.error = exc
                    finally:
                        cell.done.set()
                        with self._lock:
                            self._inflight.pop(key, None)

                threading.Thread(target=_work, daemon=True).start()
                waiter = cell

        waiter.done.wait()
        if waiter.error is not None:
            raise waiter.error
        return waiter.value

    def inflight_count(self) -> int:
        with self._lock:
            return len(self._inflight)


class RagCacheService:
    """Layered cache with freshness, reauthorization and invalidation."""

    def __init__(
        self,
        store: Optional[CacheStore] = None,
        l1_store_instance: Optional[CacheStore] = None,
        coalescer: Optional[Coalescer] = None,
        django_alias: str = "default",
        now=None,
    ) -> None:
        self._django_alias = django_alias
        self._shared = store if store is not None else DjangoCacheStoreLazy(django_alias)
        self._l1 = l1_store_instance if l1_store_instance is not None else store_for_layer("L1")
        self._coalescer = coalescer or Coalescer()
        self._now = now or time.time

    # -- internals ----------------------------------------------------

    def _store_for(self, layer: str) -> CacheStore:
        return self._l1 if layer == "L1" else self._shared

    def _capture_epochs(self, key: CacheKey, extra: Iterable[Tuple[str, str]] = ()) -> Dict[str, int]:
        store = self._shared  # epochs live in the shared store even for L1
        epochs: Dict[str, int] = {}
        for kind, ident in list(default_epoch_scopes(key.scope)) + list(extra):
            ek = epoch_key(kind, ident)
            entry = store.get(ek)
            epochs[ek] = int(entry.get("v", 0)) if isinstance(entry, dict) else 0
        return epochs

    def _epochs_current(self, epochs: Dict[str, int]) -> bool:
        store = self._shared
        for ek, expected in epochs.items():
            entry = store.get(ek)
            current = int(entry.get("v", 0)) if isinstance(entry, dict) else 0
            if current != expected:
                return False
        return True

    def bump_epoch(self, kind: str, ident: str) -> int:
        ek = epoch_key(kind, ident)
        new_value = self._shared.incr(ek)
        metrics.increment("cache_invalidated", {"result": f"epoch:{kind}"})
        return new_value

    # -- read path -----------------------------------------------------

    def get(self, key: CacheKey, reauthorize: Optional[Callable[[Dict[str, Any]], bool]] = None) -> CachedResult:
        """Read-through lookup with freshness + epoch validation."""
        store = self._store_for(key.layer)
        serialized = key.serialize()
        entry = store.get(serialized)
        if entry is None:
            metrics.increment("cache_miss", {"layer": key.layer, "capability": key.capability})
            return CachedResult(status="miss")

        # Epoch validation — the real invalidation mechanism.
        epochs = entry.get("epochs") or {}
        if epochs and not self._epochs_current(epochs):
            store.delete(serialized)
            metrics.increment("cache_stale_rejected", {"layer": key.layer, "result": "epoch"})
            return CachedResult(status="miss")

        freshness = entry.get("freshness") or {}
        stored_at = entry.get("stored_at")
        max_age = freshness.get("max_age_ms")
        if max_age is not None and stored_at is not None:
            try:
                from datetime import datetime, timezone
                stored_dt = datetime.fromisoformat(str(stored_at).replace("Z", "+00:00"))
                age_ms = (datetime.now(timezone.utc) - stored_dt).total_seconds() * 1000.0
                if age_ms > float(max_age):
                    store.delete(serialized)
                    metrics.increment("cache_stale_rejected", {"layer": key.layer, "result": "max_age"})
                    return CachedResult(status="stale_rejected")
            except Exception:
                pass

        if freshness.get("requires_reauthorization"):
            ok = False
            if reauthorize is not None:
                try:
                    ok = bool(reauthorize(entry))
                except Exception:
                    ok = False  # fail closed
            if not ok:
                metrics.increment("cache_stale_rejected", {"layer": key.layer, "result": "reauth"})
                return CachedResult(status="stale_rejected", entry=entry)
            metrics.increment("cache_revalidated", {"layer": key.layer, "capability": key.capability})

        entry["hits"] = int(entry.get("hits", 0)) + 1
        store.set(serialized, entry, ttl_seconds=self._ttl_for(key.layer, freshness))
        metrics.increment("cache_hit", {"layer": key.layer, "capability": key.capability})
        return CachedResult(status="hit", payload=entry.get("payload"), entry=entry)

    # -- write path ----------------------------------------------------

    def set(
        self,
        key: CacheKey,
        payload: Any,
        freshness: Optional[Dict[str, Any]] = None,
        tags: Iterable[str] = (),
        epochs: Optional[Dict[str, int]] = None,
        private: bool = False,
    ) -> bool:
        """Store an already-authorized read-model payload."""
        if key.layer == "L4" and (private or key.capability in PRIVATE_CAPABILITIES):
            metrics.increment("cache_private_in_catalogue", {"capability": key.capability})
            raise CacheKeyError(
                f"capability {key.capability} may not be cached at L4 (non-private catalogue only)"
            )
        store = self._store_for(key.layer)
        serialized = key.serialize()
        from datetime import datetime, timezone
        entry = {
            "key": {
                "layer": key.layer,
                "scope": key.scope,
                "capability": key.capability,
                "params_hash": key.params_hash,
                "source_version": key.source_version,
            },
            "payload": payload,
            "freshness": freshness or {"requires_reauthorization": False},
            "stored_at": datetime.now(timezone.utc).isoformat(),
            "hits": 0,
            "epochs": epochs if epochs is not None else self._capture_epochs(key),
        }
        ok = store.set(serialized, entry, ttl_seconds=self._ttl_for(key.layer, entry["freshness"]))
        if ok:
            for tag in tags:
                append_tag_index(store, tag, serialized)
        return ok

    def _ttl_for(self, layer: str, freshness: Dict[str, Any]) -> int:
        ttl = freshness.get("ttl_seconds")
        if isinstance(ttl, int) and ttl > 0:
            return min(ttl, 86_400)
        return DEFAULT_TTL_SECONDS.get(layer, 300)

    # -- high-level read-through ----------------------------------------

    def cached_read(
        self,
        *,
        layer: str,
        scope: Dict[str, Any],
        capability: str,
        params: Any = None,
        source_version: str = "rev:0",
        loader: Callable[[], Any],
        freshness: Optional[Dict[str, Any]] = None,
        tags: Iterable[str] = (),
        extra_epoch_scopes: Iterable[Tuple[str, str]] = (),
        reauthorize: Optional[Callable[[Dict[str, Any]], bool]] = None,
        coalesce: bool = True,
        private: bool = False,
    ) -> Any:
        """Read-through with epoch-checked stale-fill prevention.

        Returns the payload (hit or freshly loaded). Raises whatever the
        loader raises — caching never masks upstream failures.
        """
        key = build_key(layer, scope, capability, params, source_version)
        serialized = key.serialize()

        result = self.get(key, reauthorize=reauthorize)
        if result.status == "hit":
            return result.payload

        def _load_and_store() -> Any:
            epochs = self._capture_epochs(key, extra=extra_epoch_scopes)
            payload = loader()
            # Stale-fill prevention: if any epoch moved during the upstream
            # call, the result reflects pre-invalidation state — drop it.
            if not self._epochs_current(epochs):
                metrics.increment("cache_stale_fill_prevented", {"layer": layer, "capability": capability})
                return payload
            self.set(key, payload, freshness=freshness, tags=tags, epochs=epochs, private=private)
            return payload

        if coalesce:
            return self._coalescer.call(serialized, _load_and_store)
        return _load_and_store()

    # -- invalidation ---------------------------------------------------

    def invalidate(self, signal: InvalidationSignal) -> int:
        """Signal-driven invalidation. Returns count of directly deleted keys.

        Epoch bumps orphan dependent entries lazily (validated on next
        read); tag-index deletes remove document-scoped entries eagerly.
        """
        if signal.kind not in SIGNAL_KINDS:
            raise CacheKeyError(f"unknown invalidation signal kind: {signal.kind!r}")

        removed = 0
        kind = signal.kind

        if kind in ("document_reindexed", "document_deleted", "document_unpublished"):
            if signal.document_id:
                self.bump_epoch("doc", signal.document_id)
                # document_id is already a namespaced DocumentId ("doc:...") —
                # callers tag entries with that exact string.
                removed += self._delete_tagged(str(signal.document_id))
            if signal.document_version_id:
                self.bump_epoch("docver", signal.document_version_id)
            if signal.index_version_id:
                self.bump_epoch("idxver", signal.index_version_id)
        elif kind in ("consent_revoked", "authorization_changed", "enrollment_changed", "account_switch"):
            if signal.principal_id:
                self.bump_epoch("principal", signal.principal_id)
            if signal.session_id:
                self.bump_epoch("session", signal.session_id)
            if signal.run_id:
                self.bump_epoch("run", signal.run_id)
        elif kind in ("planner_mutated", "timetable_mutated"):
            # App-data epochs are per-capability; bump a shared app-data epoch
            # that capability keys opt into via extra_epoch_scopes.
            self.bump_epoch("appdata", "planner" if kind == "planner_mutated" else "timetable")
        elif kind == "embedding_model_changed":
            self.bump_epoch("global", "embedding_model")
            # Also invalidate via the global epoch? No — embedding-derived
            # entries must opt in by capturing the embedding_model epoch.
        elif kind == "manual_purge":
            self.bump_epoch("global", "all")
            self.bump_epoch("global", "embedding_model")

        metrics.increment("cache_invalidated", {"result": kind}, by=max(removed, 1))
        return removed

    def _delete_tagged(self, tag: str) -> int:
        """Delete every key registered under an invalidation tag."""
        # Tag indexes live in the shared store for L2–L4; L1 entries can
        # carry tags too but are per-process — check both stores.
        total = 0
        for store in (self._shared, self._l1):
            for serialized in delete_tag_index(store, tag):
                if store.delete(serialized):
                    total += 1
        return total


class DjangoCacheStoreLazy:
    """Deferred DjangoCacheStore so import doesn't require configured settings."""

    def __init__(self, alias: str = "default") -> None:
        self._alias = alias
        self._inner = None

    def _store(self):
        if self._inner is None:
            from pwanimate.cache.store import DjangoCacheStore
            self._inner = DjangoCacheStore(alias=self._alias)
        return self._inner

    def get(self, key):
        return self._store().get(key)

    def set(self, key, value, ttl_seconds=None):
        return self._store().set(key, value, ttl_seconds=ttl_seconds)

    def delete(self, key):
        return self._store().delete(key)

    def incr(self, key):
        return self._store().incr(key)


# Module-level default service (lazy; safe to import without Django setup).
_service: Optional[RagCacheService] = None
_service_lock = threading.Lock()


def get_cache_service() -> RagCacheService:
    global _service
    with _service_lock:
        if _service is None:
            _service = RagCacheService()
        return _service
