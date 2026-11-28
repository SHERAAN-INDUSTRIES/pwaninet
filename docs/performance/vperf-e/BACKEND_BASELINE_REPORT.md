# VPERF-E1 — Reproducible Backend Baseline

Date: 2026-11-28 · Branch: `perf/backend-api` · Environment: hosted development
(`pwaninet.settings.hosted_dev`, uvicorn :8010 single worker, PostgreSQL
`pwaninet_db` loopback, LocMemCache, Cloudflare Tunnel → nginx :8088).

Measurement identity: dev user `president` (pk=43). All probes were bounded,
read-only GET requests; no stress testing, no mutations.

## 1. Methodology

Two complementary harnesses (scripts kept outside the repo at
`/tmp/vperf_e_profile.py`, `/tmp/vperf_e_qdetail.py`, `/tmp/vperf_e_cprofile.py`):

- **In-process (Django test Client, full middleware stack):** per endpoint,
  warmup + N=5 iterations inside `CaptureQueriesContext` → wall ms, query
  count, summed SQL ms, response bytes, duplicate-SQL histogram.
- **HTTP:** `curl -w %{time_starttransfer}` against (a) uvicorn directly
  (`127.0.0.1:8010`, `Host: app-dev.pwaninet.app`,
  `X-Forwarded-Proto: https`), (b) nginx (`127.0.0.1:8088`, same headers —
  plain HTTP gets a 308 to HTTPS), (c) the public edge
  `https://app-dev.pwaninet.app` with a DB-issued session cookie.

Auth for HTTP probes: session row created via `SessionStore` for `president`
(read-only equivalent of a completed login; avoids CSRF/login side effects).

## 2. In-process results (median of 5, warm LocMemCache)

| Endpoint | Status | Wall ms | Queries | SQL ms | Bytes |
|---|---|---|---|---|---|
| `/api/v1/auth/session/` | 200 | 12.2 | 4 | 5.0 | 609 |
| `/api/v1/bootstrap/` | 200 | 21.2 | 5 | 8.0 | 3,241 |
| `/api/v1/bootstrap/unread/` | 200 | 16.0 | 4 | 6.0 | 165 |
| `/api/v1/social/feed/` (page 1) | 200 | 634.8 | **150** | 234.0 | 18,910 |
| `/api/v1/social/feed/` (page 2, cursor) | 200 | ~500 | **117** | — | — |
| `/api/v1/social/users/president/profile/` | 200 | 62.9 | 13 | 29.0 | 1,719 |
| `/groups/api/v1/dashboard/` | 200 | 112.1 | 17 | 63.0 | 27,001 |
| `/messaging/v1/react/conversations/` | 200 | 480.0 | 35 | 57.0 | 42,398 |
| `/messaging/v1/react/unread-count/` | 200 | 30.8 | 4 | 11.0 | 13 |
| `/documents/api/library/overview/` | 200 | 70.8 | 19 | 26.0 | 2,639 |
| `/documents/api/repository-home/` | 200 | 648.2 | **196** | 273.0 | 27,692 |
| `/api/pwanimate/memory/` | 200 | 20.8 | 5 | 9.0 | 109 |
| `/api/pwanimate/memory/welcome/` | 200 | 13.0 | 3 | 3.0 | 110 |
| `/api/pwanimate/conversations/` | 200 | 656.3 | **137** | 225.0 | 9,496 |
| `/api/pwanimate/billing/quota/` | 200 | 76.8 | 15 | 25.0 | 295 |
| `/api/pwanimate/study-sessions/` | 200 | 100.0 | 17 | 35.0 | 2,756 |

Raw data: `/tmp/vperf_e_baseline.json` (session artifact; reproduce with the
harness above).

## 3. HTTP timings (warm, median of 3–5)

| Endpoint | uvicorn :8010 | nginx :8088 | edge (Cloudflare) |
|---|---|---|---|
| session | 44–78 ms | ~90 ms | ~490–830 ms |
| bootstrap | 52–74 ms (first cold call 2,892 ms) | ~135 ms | ~480–600 ms |
| bootstrap/unread | 49–66 ms | ~100 ms | ~500–540 ms |
| feed | 822–972 ms | ~1,300–2,200 ms | ~1,090–1,560 ms |
| groups dashboard | — | ~340–450 ms | — |
| messaging conversations | — | ~1,060–1,780 ms | — |
| documents repository-home | — | ~1,400–2,540 ms | — |
| spark conversations | — | ~1,410–1,610 ms | — |

### Latency decomposition

- **Cloudflare/WAN constant:** `curl https://www.cloudflare.com/` from this
  network measures ~370–460 ms TTFB. Edge minus uvicorn-direct is ≈ +430 ms
  on every endpoint — this is the dominant term for the cheap endpoints and
  is **network path latency, not Django execution**. It cannot be removed by
  backend changes; it can only be amortized by fewer round trips
  (frontend waterfall, VPERF-B) or edge caching of safe responses.
- **nginx hop:** adds roughly +30–90 ms over direct uvicorn on API paths
  (proxy buffering/headers; `Cache-Control: no-cache, no-store,
  must-revalidate` is applied at nginx for API responses).
- **uvicorn warm:** matches in-process wall time plus ~30–50 ms of
  middleware/session overhead.

### Cold vs warm

- `bootstrap` first call after process start: **2.89 s** (release metadata +
  unread-cache misses + recommendation engine cold path); subsequent calls
  ~52–74 ms. LocMemCache warm state is what makes bootstrap look cheap.
- `feed` shows no cold/warm split — the N+1 cost is per-request.

## 4. Query-count findings (detail in API_BOTTLENECK_ANALYSIS.md)

- **Feed: 150 queries / page 1, 117 / page 2** for 10 posts (+5 reels on p1).
  ~10 queries per serialized post; per-image cost is latent (dev posts carry
  few images; each image adds up to 3 queries).
- **Documents repository-home: 196 queries** — per-document academic-unit,
  version, file, rating, view, download, bookmark lookups.
- **Spark conversations: 137 queries** — per-conversation
  `get_session_for_conversation` triple join + per-session user/record
  serialization (45 duplicate `users_user` SELECTs).
- **Messaging conversations: 35 queries** but ~420 ms of the ~480 ms wall is
  **DRF serializer construction**, not SQL (see §5).
- Session/bootstrap/unread endpoints are already lean warm: 3–5 queries.

## 5. Non-SQL bottlenecks

`cProfile` on `/messaging/v1/react/conversations/` (3 requests, 2.1 s total):
~1.5 s cumulative inside DRF `ModelSerializer.get_fields()` /
`build_standard_field` / model introspection (`get_accessor_name` ×31k).
`_conversation_payload` instantiates `MessageSerializer` + `ChatUserSerializer`
per member per conversation (~100 serializer instances/request); each
`get_fields()` re-introspects the model. Query count is fine; CPU-bound
serializer construction dominates.

## 6. Reproduction commands

```bash
# In-process query/timing profile (hosted_dev settings, dev DB)
cd /home/zayne/projects/pwaninet
./venv/bin/python /tmp/vperf_e_profile.py            # all endpoints
VPERF_ONLY=feed ./venv/bin/python /tmp/vperf_e_profile.py

# HTTP timings (session cookie issued via SessionStore; see §1)
curl -w 'ttfb=%{time_starttransfer}\n' -o /dev/null \
  'http://127.0.0.1:8010/api/v1/social/feed/' \
  -H 'Host: app-dev.pwaninet.app' -H 'X-Forwarded-Proto: https' \
  -H "Cookie: __Host-vasto_app_dev_sessionid=<key>"
```

## 7. Baseline vs VPERF-00 reported values

| Endpoint | VPERF-00 (edge, cold-ish) | E1 warm edge | E1 warm server |
|---|---|---|---|
| session | ~1.3 s | ~0.5 s | ~0.09 s |
| bootstrap | ~3.8 s | ~0.5 s | ~0.14 s |
| feed | ~4.8 s | ~1.1–1.6 s | ~0.9–1.3 s |

The VPERF-00 numbers conflated cold caches, WAN latency and (during parts of
the audit) backend restarts. Warm server-side execution is far lower than
reported; the residual user-visible cost is dominated by (a) WAN RTT
(~450 ms/round trip), (b) the startup waterfall multiplying round trips, and
(c) genuine per-request N+1 on feed/documents/spark-conversations.
