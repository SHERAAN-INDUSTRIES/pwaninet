# Performance Baseline

Audit date: 21 November 2026 (Africa/Nairobi). Snapshot: current working tree, including pre-existing uncommitted changes. Audit only; recommendations describe future work.

## What was measured

Only static source/asset measurements and narrow side-effect-free checks were run. `evidence/measure_static.py` reads source bytes and produces reproducible Python gzip lengths and hashes in `static-measurements.json`. Gzip size is a local compression result, not observed transfer size. No server latency, database query count, browser startup, memory, LCP, INP or live network waterfall was measured. Even apparently read-only GETs can have side effects: `pwanimate/api/agent_runs.py:43` lazily recovers stale runs; default-runtime requests were therefore not used as harmless probes.

- `templates/base.html`: **357,387 raw bytes**, **65,125 gzip bytes**, 7,020 lines.
- `static/js/pwanimate/pwanimate-chat.js`: **482,738 raw bytes**, **90,549 gzip bytes**, 9,229 lines.
- `static/js/video-manager.js`: **318,733 raw bytes**, **59,882 gzip bytes**, 6,713 lines.
- `static/js/chat/ui/renderer.js`: **220,976 raw bytes**, **38,670 gzip bytes**, 4,556 lines.
- `static/css/custom.css`: **70,114 raw bytes**, **12,856 gzip bytes**, 2,256 lines.
- `static/css/pwanimate/pwanimate.css`: **194,872 raw bytes**, **31,013 gzip bytes**, 6,483 lines.
- `static/vendor/livekit/livekit-client.esm.mjs`: **1,437,498 raw bytes**, **318,532 gzip bytes**, 38,481 lines.
- `documents/static/vendor/pdfjs/pdf.worker.min.js`: **1,087,212 raw bytes**, **290,005 gzip bytes**, 22 lines.

All 265 scanned JavaScript files total 9,624,414 bytes; all scanned CSS totals 1,244,335 bytes. This includes vendor, native/support copies and files not necessarily loaded together. It is not an initial route bundle estimate.

## Verified checks

- `python3 docs/react-migration/wp0/evidence/build_inventory.py`: parsed all scanned Python sources with zero syntax errors and emitted exact source inventories. Inventory scan elapsed is recorded in JSON; it is filesystem analysis time, not app performance.
- `.venv/bin/python docs/react-migration/wp0/evidence/expand_routers.py`: reconstructed 196 DRF patterns using inert viewsets and installed DRF, without application imports.
- `python3 docs/react-migration/wp0/evidence/measure_static.py`: raw/gzip source measurements above.
- `node --test tests/calling/session.test.mjs`: exit 0; Node reported one passing file-level test and no failures. This covers session logic in the existing test file with injected fakes, not real calling/media connectivity.
- `node tests/spark/markdown-math-unit.cjs`: exit 0, two success messages covering Marked/KaTeX rendering and authored examples. DOMPurify is mocked in this unit boundary; no browser/XSS/layout certification.
- `.venv/bin/python -c 'from importlib.metadata import version; ...'`: read installed dependency metadata only, versions reported in the architecture audit.

No database test runner, Django server, migration, production endpoint or dependency installation was run. Existing browser/database test files and prior screenshots were inspected as contract evidence but not represented as passing WP0 runs.

## Source-supported bottleneck hypotheses

`templates/base.html:1336` loads many shared styles and `:1355` loads early synchronous scripts, including HTMX. The 357,387-byte base template is source size, not rendered response size; conditional branches and compression change actual output. Extensive inline styles/scripts reduce route-level caching/splitting opportunities. Measure the rendered document before asserting template CPU dominates.

`templates/base.html:5011` forces full loads across Spark/messaging boundaries, reinitializing shared navigation/media/native integrations. Large chat, renderer and video modules perform DOM work and can contend on the main thread. Global inclusion of feature CSS (`templates/base.html:1347`) widens initial stylesheet work even on non-Spark routes. Duplicate module copies and rehydration listeners are risks; no duplicate network request count was measured.

Template rendering calls context processors (`pwaninet/settings/base.py:113`), including group activity and cached message counts. `messaging/context_processors.py:7` already caches unread counts for 30 seconds. Do not claim every page runs that count query; measure warm/cold cache separately. Spark boot loads conversation messages and export projections (`pwanimate/views.py:175`); pagination/windowing and chat initialization deserve profiling with realistic history sizes. File preview uses large PDF worker assets; lazy loading helps only if worker/renderer dependencies do not enter unrelated route bundles. LiveKit is large but should be call-triggered, not necessarily a startup cost.

Media decode/network/range loading and feed pagination must be measured separately from Django HTML. React does not automatically eliminate database-dependent page data, authorization queries, image/video bytes or server AI latency.

## Reproducible future runtime baseline

Provision synthetic accounts/content and a throwaway database/object store with outbound email, push, billing, AI and background workers safely stubbed. Pin revision/settings/browser/OS/fonts; use identical content and viewports for both frontends. Benchmark anonymous login/public pages and authenticated feed/documents/messages/academic/Spark with cold and warm assets/cache. Record at least 20 repeat navigations per route and report median/p95, not a single best run. Keep cache/account isolation tests separate from speed runs.

Use the existing PerformanceTimingMiddleware (`pwaninet/middleware/performance_timing.py:1`, gated in `pwaninet/settings/base.py:103`) only in that controlled environment. Capture Server-Timing, query counts/time, total requests/transferred bytes, LCP/CLS/INP, long tasks, render count, history navigation time and memory after repeated route changes. For Spark distinguish server first event/token time from client event-to-paint and reconnect replay latency. For offline measure bundle cold launch and first readable cached content with network disabled.

## Proposed measurable acceptance gates

These are proposed budgets requiring engineering approval and baseline calibration, not achieved metrics:

- Matched representative mobile fixture: p75 LCP ≤2.5s, INP ≤200ms, CLS ≤0.1; no regression versus current frontend on comparable routes.
- Warm client navigation: p95 visible route content ≤500ms when data is already cached; no full document request for React-owned internal navigation.
- Initial app-owned JavaScript target ≤250 KiB gzip excluding deferred PDF/KaTeX/LiveKit route capabilities; record actual vendor contribution and fail unexplained regressions over 10%.
- Spark stream event-to-paint p95 ≤100ms under a recorded synthetic stream, zero duplicated final messages/interactions on replay, and no unintended new run on reconnect.
- Cached offline launch target ≤2s on representative Android and Linux hardware with complete required local assets and no network dependency.
- Repeated route cycles: no accumulating sockets/listeners/media tracks, no sustained upward heap trend after garbage collection; report raw traces and hardware rather than invent a universal memory ceiling.
- API query/latency budgets: no regression versus fixture baseline; establish per-route bounded pagination and query counts before setting production SLOs.

Screenshot parity and authorization are release gates even when speed budgets pass.

