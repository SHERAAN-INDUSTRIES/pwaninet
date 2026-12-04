#!/usr/bin/env python3
"""
RAG-I03 embedding-contention benchmark.

Reproduces and measures the RAG-R04 scenario: interactive query latency
while background document ingestion saturates the single inference slot.

  - ``--workers`` background threads each loop document batches
    (simulating Celery ingestion workers, batch_size inputs per call);
  - ``--queries`` interactive query calls issued sequentially while
    workers run, recording per-call latency;
  - optional ``--deadline-ms`` propagated to document requests to
    exercise server-side deadline abandonment;
  - ``--json`` writes machine-readable results to a file.

Stdlib only — runs anywhere with network access to the service.

Example (against the e2e container on host port 18100):

  python3 spark_vector/bench_contention.py \
      --url http://127.0.0.1:18100/v1/embeddings \
      --workers 2 --batch-size 16 --queries 30 --duration 60 \
      --json docs/implementation/rag-i03/bench_before.json
"""

import argparse
import json
import math
import statistics
import sys
import threading
import time
import urllib.error
import urllib.request

CHUNK = (
    "Photosynthesis is the process by which green plants, algae and some bacteria convert light "
    "energy into chemical energy stored as glucose. The process takes place in the chloroplast, "
    "specifically in the thylakoid membranes where the light-dependent reactions occur, and in the "
    "stroma where the Calvin cycle fixes carbon dioxide into three-carbon sugars. Chlorophyll "
    "absorbs light most efficiently in the blue and red regions of the spectrum, which is why most "
    "plants appear green. Water is split during the light reactions, releasing oxygen, while "
    "NADP+ is reduced to NADPH, and the energy carriers ATP and NADPH then drive the Calvin cycle, "
    "in which carbon dioxide is fixed by RuBisCO onto ribulose-1,5-bisphosphate, producing "
    "glyceraldehyde-3-phosphate, the precursor of glucose and starch. "
)

QUERIES = [
    "Explain the menstrual cycle phases",
    "Mchakato wa mzunguko wa mwezi unafanya nini?",
    "Compute the derivative of f(x) = 3x^2 - 2x + 7",
    "Difference between mitosis and meiosis",
    "Summarise the causes of the French Revolution",
    "How do I set up a Django REST API endpoint?",
    "Maelezo ya photosynthesis na importance yake",
    "Solve for x: 2x + 5 = 17",
]


def percentile(values, fraction):
    if not values:
        return float("nan")
    ordered = sorted(values)
    index = int(round(fraction * (len(ordered) - 1)))
    return ordered[index]


def embed(url, texts, task_type, timeout=180.0, deadline_ms=None):
    payload = {"input": texts, "task_type": task_type}
    if deadline_ms is not None:
        payload["deadline_ms"] = deadline_ms
    body = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url, data=body, headers={"Content-Type": "application/json"}, method="POST"
    )
    started = time.perf_counter()
    with urllib.request.urlopen(request, timeout=timeout) as response:
        data = json.loads(response.read().decode("utf-8"))
    return data, (time.perf_counter() - started) * 1000.0


def get_metrics(base_url, timeout=5.0):
    """GET {base}/metrics (new) or /healthz (old) — best effort."""
    for path in ("/metrics", "/healthz"):
        try:
            with urllib.request.urlopen(base_url + path, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8")), path
        except Exception:
            continue
    return None, None


def main():
    parser = argparse.ArgumentParser(description="RAG-I03 embedding contention benchmark")
    parser.add_argument("--url", default="http://127.0.0.1:18100/v1/embeddings")
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--batch-size", type=int, default=16)
    parser.add_argument("--queries", type=int, default=30)
    parser.add_argument("--duration", type=float, default=60.0,
                        help="seconds workers keep ingesting (0 = until queries done)")
    parser.add_argument("--deadline-ms", type=int, default=None,
                        help="per-request server deadline for document batches")
    parser.add_argument("--json", default=None, help="write machine-readable results here")
    parser.add_argument("--warmup", type=int, default=3)
    args = parser.parse_args()

    base_url = args.url.rsplit("/v1/embeddings", 1)[0]
    print(f"target: {args.url}  workers={args.workers} batch={args.batch_size} "
          f"queries={args.queries} duration={args.duration}s")

    # Warmup + contract check
    body, _ = embed(args.url, QUERIES[:1], "query")
    dims = len(body["data"][0]["embedding"])
    assert dims == 768, f"dimension invariant broken: {dims}"
    for _ in range(args.warmup):
        embed(args.url, QUERIES[:1], "query")

    stop = threading.Event()
    worker_stats = {"calls": 0, "errors": 0, "inputs": 0, "latency_ms": []}
    stats_lock = threading.Lock()

    def worker(wid):
        texts = [CHUNK] * args.batch_size
        while not stop.is_set():
            deadline_ms = None
            if args.deadline_ms is not None:
                deadline_ms = int((time.time() + args.deadline_ms / 1000.0) * 1000)
            try:
                _, elapsed = embed(args.url, texts, "document",
                                   deadline_ms=deadline_ms)
                with stats_lock:
                    worker_stats["calls"] += 1
                    worker_stats["inputs"] += len(texts)
                    worker_stats["latency_ms"].append(elapsed)
            except Exception as exc:  # noqa: BLE001 — record and continue
                with stats_lock:
                    worker_stats["errors"] += 1
                    worker_stats["latency_ms"].append(-1)
                # brief backoff on hard failure
                time.sleep(0.5)

    threads = [threading.Thread(target=worker, args=(i,), daemon=True)
               for i in range(args.workers)]
    for t in threads:
        t.start()

    # Let ingestion saturate the slot before measuring queries.
    time.sleep(1.0)

    query_latencies = []
    query_errors = 0
    t0 = time.perf_counter()
    for i in range(args.queries):
        try:
            _, elapsed = embed(args.url, QUERIES[i % len(QUERIES)], "query")
            query_latencies.append(elapsed)
        except Exception:  # noqa: BLE001
            query_errors += 1
        if args.duration and (time.perf_counter() - t0) > args.duration:
            break
    elapsed_total = time.perf_counter() - t0

    stop.set()
    for t in threads:
        t.join(timeout=10)

    metrics_payload, metrics_path = get_metrics(base_url)

    result = {
        "target": args.url,
        "config": {
            "workers": args.workers,
            "batch_size": args.batch_size,
            "queries": args.queries,
            "duration_s": args.duration,
            "deadline_ms": args.deadline_ms,
        },
        "interactive_query": {
            "n": len(query_latencies),
            "errors": query_errors,
            "p50_ms": percentile(query_latencies, 0.50),
            "p95_ms": percentile(query_latencies, 0.95),
            "p99_ms": percentile(query_latencies, 0.99),
            "mean_ms": statistics.fmean(query_latencies) if query_latencies else None,
            "max_ms": max(query_latencies) if query_latencies else None,
        },
        "background_ingestion": {
            "calls": worker_stats["calls"],
            "errors": worker_stats["errors"],
            "inputs": worker_stats["inputs"],
            "inputs_per_s": worker_stats["inputs"] / elapsed_total if elapsed_total else 0,
            "calls_per_s": worker_stats["calls"] / elapsed_total if elapsed_total else 0,
            "p50_ms": percentile([x for x in worker_stats["latency_ms"] if x >= 0], 0.50),
        },
        "server_metrics_endpoint": metrics_path,
        "server_metrics": metrics_payload,
        "wall_s": elapsed_total,
    }

    q = result["interactive_query"]
    b = result["background_ingestion"]
    print(f"\ninteractive queries : n={q['n']} errors={q['errors']} "
          f"p50={q['p50_ms']:.1f}ms p95={q['p95_ms']:.1f}ms p99={q['p99_ms']:.1f}ms")
    print(f"background ingest  : calls={b['calls']} inputs={b['inputs']} "
          f"({b['inputs_per_s']:.1f} inputs/s) batch_p50={b['p50_ms']:.1f}ms")

    if args.json:
        with open(args.json, "w") as fh:
            json.dump(result, fh, indent=2)
        print(f"wrote {args.json}")

    # Exit nonzero if interactive path is unusable.
    if q["errors"] or (q["p95_ms"] == q["p95_ms"] and q["p95_ms"] > 10000):
        print("RESULT: FAIL — interactive queries degraded or failed")
        return 1
    print("RESULT: recorded")
    return 0


if __name__ == "__main__":
    sys.exit(main())
