"""RAG-I03 metrics — structured counters and latency, no content logging.

In-process registry (per worker). Labels carry layer/scope-kind/
capability/result only — never queries, document text or user data.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Dict, Optional


class MetricsRegistry:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: Dict[str, int] = {}
        self._latency: Dict[str, Dict[str, float]] = {}

    @staticmethod
    def _key(name: str, labels: Optional[Dict[str, Any]] = None) -> str:
        if not labels:
            return name
        parts = sorted(f"{k}={v}" for k, v in labels.items() if v is not None)
        return f"{name}{{{','.join(parts)}}}" if parts else name

    def increment(self, name: str, labels: Optional[Dict[str, Any]] = None, by: int = 1) -> None:
        key = self._key(name, labels)
        with self._lock:
            self._counters[key] = self._counters.get(key, 0) + by

    def observe_ms(self, name: str, value_ms: float, labels: Optional[Dict[str, Any]] = None) -> None:
        key = self._key(name, labels)
        with self._lock:
            slot = self._latency.setdefault(key, {"count": 0, "total_ms": 0.0, "max_ms": 0.0})
            slot["count"] += 1
            slot["total_ms"] += value_ms
            slot["max_ms"] = max(slot["max_ms"], value_ms)

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "counters": dict(sorted(self._counters.items())),
                "latency": {k: dict(v) for k, v in sorted(self._latency.items())},
            }

    def reset(self) -> None:
        with self._lock:
            self._counters.clear()
            self._latency.clear()


# Process-wide registry — import and use directly.
metrics = MetricsRegistry()


def timed(name: str, labels: Optional[Dict[str, Any]] = None):
    """Context manager recording elapsed ms into the registry."""
    class _Timer:
        def __enter__(self):
            self._start = time.perf_counter()
            return self

        def __exit__(self, *exc):
            metrics.observe_ms(name, (time.perf_counter() - self._start) * 1000.0, labels)
            return False

    return _Timer()
