#!/usr/bin/env python3
"""
RAG-I03 cache performance benchmark.

Measures the provisional targets from the brief:
  - in-process (L1/LocMem) lookup p95 <= 5 ms
  - cached application-data path p95 <= 30 ms (Django cache → Redis)
  - document discovery / retrieval paths are covered by the retrieval
    benchmarks in docs (pgvector timings reported separately)

Runs against the live dev Redis (db1, same instance Django uses) with an
``i03:bench:`` key prefix, cleaned up afterwards. Stdlib + redis only.

Usage:
  DJANGO_SETTINGS_MODULE=pwaninet.settings.local \
    /path/to/venv/bin/python scripts/bench_cache_i03.py \
    --json docs/implementation/rag-i03/bench_cache.json
"""

import argparse
import json
import statistics
import sys
import time

sys.path.insert(0, ".")


def percentile(values, fraction):
    if not values:
        return float("nan")
    ordered = sorted(values)
    return ordered[int(round(fraction * (len(ordered) - 1)))]


def bench(fn, n):
    samples = []
    for _ in range(n):
        t0 = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - t0) * 1000.0)
    return {
        "n": n,
        "p50_ms": percentile(samples, 0.50),
        "p95_ms": percentile(samples, 0.95),
        "p99_ms": percentile(samples, 0.99),
        "mean_ms": statistics.fmean(samples),
        "max_ms": max(samples),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--iterations", type=int, default=500)
    parser.add_argument("--redis-url", default="redis://127.0.0.1:6379/1")
    parser.add_argument("--json", default=None)
    args = parser.parse_args()

    from pwanimate.cache.store import LocMemStore, DjangoCacheStore

    results = {"iterations": args.iterations, "stores": {}}

    # --- L1 / in-process store -------------------------------------
    locmem = LocMemStore(max_entries=4096)
    payload = {"units": [f"UNIT{i}" for i in range(20)], "nested": {"a": list(range(50))}}
    locmem.set("i03:bench:l1", payload, ttl_seconds=300)
    results["stores"]["locmem_get"] = bench(lambda: locmem.get("i03:bench:l1"), args.iterations)
    results["stores"]["locmem_set"] = bench(
        lambda: locmem.set("i03:bench:l1", payload, ttl_seconds=300), args.iterations
    )

    # --- Django cache → Redis (db1) --------------------------------
    django_store = DjangoCacheStore(alias="default")
    # Force a real backend: local.py uses DummyCache, so exercise the Redis
    # path through a direct Django RedisCache instance instead.
    import django
    from django.conf import settings
    if not settings.configured:
        settings.configure(
            CACHES={
                "bench": {
                    "BACKEND": "django.core.cache.backends.redis.RedisCache",
                    "LOCATION": args.redis_url,
                    "KEY_PREFIX": "i03bench",
                }
            }
        )
        django.setup()
    from django.core.cache import caches
    bench_cache = caches["bench"]

    entry = {"payload": payload, "freshness": {}, "stored_at": "2025-01-01T00:00:00+00:00", "hits": 0, "epochs": {}}
    bench_cache.set("i03:bench:entry", entry, timeout=300)

    def redis_get():
        return bench_cache.get("i03:bench:entry")

    def redis_set():
        bench_cache.set("i03:bench:entry", entry, timeout=300)

    results["stores"]["redis_get"] = bench(redis_get, args.iterations)
    results["stores"]["redis_set"] = bench(redis_set, args.iterations)
    bench_cache.delete("i03:bench:entry")

    # --- end-to-end cached_read (miss→load→hit) --------------------
    from pwanimate.cache.service import RagCacheService
    from pwanimate.cache.keys import build_key

    svc = RagCacheService(store=LocMemStore(max_entries=4096), l1_store_instance=LocMemStore())
    scope = {"kind": "principal", "application_id": "app:vasto", "principal_id": "principal:user:bench"}
    key = build_key("L3", scope, "app.timetable", {"week": 1})
    loads = {"n": 0}

    def loader():
        loads["n"] += 1
        time.sleep(0.001)  # simulate cheap upstream
        return {"periods": [1, 2, 3]}

    svc.cached_read(layer="L3", scope=scope, capability="app.timetable",
                    params={"week": 1}, loader=loader, coalesce=False)
    hit_samples = []
    for _ in range(args.iterations):
        t0 = time.perf_counter()
        svc.cached_read(layer="L3", scope=scope, capability="app.timetable",
                        params={"week": 1}, loader=loader, coalesce=False)
        hit_samples.append((time.perf_counter() - t0) * 1000.0)
    results["stores"]["cached_read_hit_locmem"] = {
        "n": len(hit_samples),
        "p50_ms": percentile(hit_samples, 0.50),
        "p95_ms": percentile(hit_samples, 0.95),
        "p99_ms": percentile(hit_samples, 0.99),
        "mean_ms": statistics.fmean(hit_samples),
        "max_ms": max(hit_samples),
        "loader_calls": loads["n"],
    }

    print(json.dumps(results, indent=2))
    if args.json:
        with open(args.json, "w") as fh:
            json.dump(results, fh, indent=2)
        print(f"wrote {args.json}", file=sys.stderr)

    l1_p95 = results["stores"]["locmem_get"]["p95_ms"]
    app_p95 = results["stores"]["redis_get"]["p95_ms"]
    print(f"\nL1/locmem get p95 = {l1_p95:.3f} ms (target <= 5)")
    print(f"Redis get p95     = {app_p95:.3f} ms (cached app-data target <= 30 incl. overhead)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
