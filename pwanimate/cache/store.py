"""RAG-I03 cache stores — Django cache (Redis) + bounded in-process LRU.

No new caching service: L2–L4 ride the existing ``default`` Django cache
(Redis db1 via FallbackRedisCache, locmem fallback). L1 run-scoped
memoization uses a bounded per-process store — persistence is
unnecessary by definition.

All stores fail soft toward "miss": a cache outage must never fail the
request path, and never grants access by itself.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections import OrderedDict
from typing import Any, Dict, List, Optional, Protocol

from pwanimate.cache.keys import epoch_key
from pwanimate.cache.metrics import metrics

logger = logging.getLogger(__name__)

TAG_INDEX_PREFIX = "i03:tagidx:"
TAG_INDEX_LIMIT = 1000


class CacheStore(Protocol):
    def get(self, key: str) -> Optional[Dict[str, Any]]: ...
    def set(self, key: str, value: Dict[str, Any], ttl_seconds: Optional[int] = None) -> bool: ...
    def delete(self, key: str) -> bool: ...
    def incr(self, key: str) -> int: ...


class DjangoCacheStore:
    """Backed by django.core.cache (default alias → Redis/locmem fallback)."""

    def __init__(self, alias: str = "default") -> None:
        self._alias = alias

    def _cache(self):
        from django.core.cache import caches
        return caches[self._alias]

    def get(self, key: str) -> Optional[Dict[str, Any]]:
        try:
            value = self._cache().get(key)
        except Exception as exc:  # Redis down etc. → treat as miss
            metrics.increment("cache_store_error", {"store": "django"})
            logger.debug("cache get failed (treated as miss): %s", exc)
            return None
        return value if isinstance(value, dict) else None

    def set(self, key: str, value: Dict[str, Any], ttl_seconds: Optional[int] = None) -> bool:
        try:
            self._cache().set(key, value, timeout=ttl_seconds)
            return True
        except Exception as exc:
            metrics.increment("cache_store_error", {"store": "django"})
            logger.debug("cache set failed (ignored): %s", exc)
            return False

    def delete(self, key: str) -> bool:
        try:
            return bool(self._cache().delete(key))
        except Exception:
            return False

    def incr(self, key: str) -> int:
        """Best-effort atomic-ish increment; falls back to read-modify-write."""
        try:
            cache = self._cache()
            try:
                return int(cache.incr(key))
            except ValueError:
                # Key absent or non-int: seed then incr (django incr raises
                # ValueError on missing keys for some backends).
                cache.set(key, 1, timeout=None)
                return 1
        except Exception:
            current = self.get(key) or {}
            nxt = int(current.get("v", 0)) + 1
            self.set(key, {"v": nxt}, ttl_seconds=None)
            return nxt


class LocMemStore:
    """Bounded in-process LRU + TTL. For L1 run memoization and tests."""

    def __init__(self, max_entries: int = 4096, now=None) -> None:
        self._max = max_entries
        self._now = now or time.time
        self._data: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
        self._lock = threading.Lock()

    def _live(self, item: Dict[str, Any]) -> bool:
        exp = item.get("_expires_at")
        return exp is None or self._now() <= exp

    def get(self, key: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            item = self._data.get(key)
            if item is None:
                return None
            if not self._live(item):
                del self._data[key]
                return None
            self._data.move_to_end(key)
            return {k: v for k, v in item.items() if not k.startswith("_meta_") and k != "_expires_at"} or item

    def set(self, key: str, value: Dict[str, Any], ttl_seconds: Optional[int] = None) -> bool:
        with self._lock:
            if key not in self._data and len(self._data) >= self._max:
                self._data.popitem(last=False)
            stored = dict(value)
            if ttl_seconds is not None:
                stored["_expires_at"] = self._now() + ttl_seconds
            self._data[key] = stored
            self._data.move_to_end(key)
            return True

    def delete(self, key: str) -> bool:
        with self._lock:
            return self._data.pop(key, None) is not None

    def incr(self, key: str) -> int:
        with self._lock:
            item = self._data.get(key)
            if item is None or not self._live(item):
                self._data[key] = {"v": 1}
                if len(self._data) > self._max:
                    self._data.popitem(last=False)
                return 1
            item["v"] = int(item.get("v", 0)) + 1
            self._data.move_to_end(key)
            return item["v"]

    def __len__(self) -> int:
        with self._lock:
            return len(self._data)


# Layer → store routing. L1 is per-process by design (run-scoped); L2–L4
# share the Django cache so entries survive across workers.
_L1_STORE: Optional[LocMemStore] = None
_L1_LOCK = threading.Lock()


def l1_store() -> LocMemStore:
    global _L1_STORE
    with _L1_LOCK:
        if _L1_STORE is None:
            _L1_STORE = LocMemStore()
        return _L1_STORE


def store_for_layer(layer: str, django_alias: str = "default") -> CacheStore:
    if layer == "L1":
        return l1_store()
    return DjangoCacheStore(alias=django_alias)


def tag_index_key(tag: str) -> str:
    return f"{TAG_INDEX_PREFIX}{tag}"


def read_tag_index(store: CacheStore, tag: str) -> List[str]:
    raw = store.get(tag_index_key(tag))
    keys = raw.get("keys") if isinstance(raw, dict) else None
    return [str(k) for k in keys] if isinstance(keys, list) else []


def append_tag_index(store: CacheStore, tag: str, serialized_key: str) -> None:
    """Best-effort bounded index of keys carrying an invalidation tag."""
    try:
        existing = read_tag_index(store, tag)
        if serialized_key in existing:
            return
        existing.append(serialized_key)
        store.set(tag_index_key(tag), {"keys": existing[-TAG_INDEX_LIMIT:]}, ttl_seconds=None)
    except Exception:
        pass


def delete_tag_index(store: CacheStore, tag: str) -> List[str]:
    """Return and clear the keys registered under a tag."""
    keys = read_tag_index(store, tag)
    store.delete(tag_index_key(tag))
    return keys
