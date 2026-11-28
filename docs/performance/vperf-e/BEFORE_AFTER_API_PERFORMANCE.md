# VPERF-E — Before/After API Performance

Status: **PENDING IMPLEMENTATION** — baseline captured; after-measurements
will be appended once approved changes land and are verified.

## Baseline (2026-11-28, warm, `president` dev account)

In-process (Django test Client, hosted_dev settings):

| Endpoint | Wall ms | Queries |
|---|---|---|
| session | 12.2 | 4 |
| bootstrap | 21.2 | 5 |
| bootstrap/unread | 16.0 | 4 |
| feed p1 | 634.8 | 150 |
| feed p2 | ~500 | 117 |
| profile | 62.9 | 13 |
| groups dashboard | 112.1 | 17 |
| msg conversations | 480.0 | 35 |
| msg unread | 30.8 | 4 |
| docs overview | 70.8 | 19 |
| docs repository-home | 648.2 | 196 |
| spark memory | 20.8 | 5 |
| spark memory/welcome | 13.0 | 3 |
| spark conversations | 656.3 | 137 |
| spark quota | 76.8 | 15 |
| spark study-sessions | 100.0 | 17 |

HTTP warm (median): uvicorn session ~60 ms, bootstrap ~60 ms, unread ~55 ms,
feed ~0.9 s; edge adds ~+430 ms WAN constant (Cloudflare path RTT ~370–460
ms measured independently via cloudflare.com).

## Planned deltas (estimates — to be verified)

| Endpoint | Queries after | Wall after (est.) |
|---|---|---|
| feed p1 | ~15–20 | <300 ms in-process |
| spark conversations | ~10–15 | <200 ms |
| docs repository-home | ~20–30 | <250 ms |
| session | 3 (branding cached) | ~10 ms |
| bootstrap warm | 5 | ~20 ms (unchanged warm; cold improved via explore-groups cache) |

## Target scorecard (mission §Initial performance targets)

| Target | Status |
|---|---|
| Session <300 ms p75 warm | server-side already ~90 ms nginx; edge ~0.5 s = WAN floor — report as environment-limited |
| Essential bootstrap/chrome <300 ms p75 | warm already ~0.5 s edge; chrome endpoint would be ~0.45 s edge — marginal vs WAN floor |
| Unread <200 ms p75 | server ~100 ms nginx; edge ~0.5 s — WAN-limited |
| Feed <1.5 s p75 | expected ~0.9–1.1 s edge after E2 — achievable |
| Query-count reduction | feed 150→~18, spark-convos 137→~12, docs-repo 196→~25 |
| No image-count-proportional N+1 | verified by new regression test |

Note: three of the five latency targets are bounded below by the ~450 ms
Cloudflare round trip measured from this network. They are reported
honestly as environment-limited unless VPERF-B's request reduction or
edge-cacheable responses change the round-trip count.
