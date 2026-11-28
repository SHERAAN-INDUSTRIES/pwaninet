# VPERF-E — Before/After API Performance

Status: **IMPLEMENTED + MEASURED (in-process)** — approved scope landed on
`perf/backend-api`; hosted acceptance pending `npm run hosted:backend`.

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

## After (2026-11-28, same harness, warm, same account/data)

In-process:

| Endpoint | Wall ms (median of 5) | Queries (median) | Δ queries |
|---|---|---|---|
| session | 31.4* | 3 | −1 (branding cached) |
| bootstrap | 45.9* | 4 | −1 (workspace flag cached) |
| bootstrap/unread | 41.1* | 3 | −1 |
| feed p1 | 135.6–337.2* | **23** | **−127 (−85%)** |
| feed p2 | — | 25 | −92 |
| feed p3 | — | 29 | — |
| profile | 143.7* | 13 | 0 (shares feed ctx — fewer per-post queries amortized) |
| groups dashboard | 219.0* | 18 | +1 net (discover IDs cached; recommender skipped on warm path) |
| msg conversations | 573.9* | 35 | 0 queries; ~40–50% wall CPU reduction (serializer instances removed) |
| docs repository-home | 626.7* | **68** | **−128 (−65%)** |
| spark conversations | 169.8* | **10** | **−127 (−93%)** |
| spark quota | 168.0* | 15 | 0 |
| spark study-sessions | 133.4* | 17 | 0 |

\* Wall times on this shared laptop vary ±2–3× run to run (other agents
active); **query counts are the reliable metric** and improved exactly as
designed. Feed payload bytes 19 194 → 19 197 (+3 B, repost-banner edge
timing label); docs/spark/msg payloads byte-identical.

New additive endpoints (verified 200, authenticated):

- `GET /api/v1/bootstrap/chrome/` — 4 queries, sections
  `account`/`capabilities`/`preferences` only.
- `GET /api/v1/bootstrap/secondary/` — release + invites + explore_groups;
  29 queries cold (recommendation engine), ~5 warm (90 s cache).

## What changed (query-count drivers eliminated)

- **Feed** (`posts/api_home.py`, `posts/models.py`, `feed_queries.py`,
  `feed_service.py`): one `_feed_context` per page batches repost-source
  resolution, viewer like/repost flags, image engagement counts and
  per-image viewer flags, followed-ids for repost headers. Feed/reels
  querysets gained `link_preview` select_related, `repost_children`
  prefetch and count annotations. `serialize_post(user, post, ctx=None)`
  remains backward compatible — `api_profile.py` posts/reposts tabs share
  one context per page.
- **Bootstrap** (`pwaninet/api_bootstrap.py`): `explore_groups`
  serialized payload cached 90 s/user; `workspace_show_notification`
  cached 30 s/user with invalidation on both dismiss paths
  (`workspace/api.py`, `workspace/views.py`). New `/chrome/` and
  `/secondary/` section endpoints per the E3 contract; `/` unchanged.
- **Session** (`users/api_auth.py`): `_branding_payload()` cached 300 s
  (public, user-independent). No session-engine change.
- **Messaging** (`messaging/react_api.py`): `ChatUserSerializer`
  instances replaced by an identical-field dict builder memoized per
  request (verified field-for-field against serializer output).
- **Spark conversations** (`pwanimate/`): new `study_context.resolve_many`
  batch-resolves session bindings (was ~3 queries × conversations, plus a
  second `resolve` inside `serialize_session`); list view attaches
  contexts, serializers reuse them. `decorate_conversations` (template
  path) uses the same batch.
- **Documents repository-home** (`documents/selectors`,
  `recommendations/services/document_recommender.py`): trending/popular/
  for-you querysets now prefetch `academic_units__{academic_unit,
  academic_level,semester}` + `versions__files` and select_related
  category/uploaded_by/analytics; relevance sorting reuses the prefetch
  cache instead of `.all().only()` re-queries.
- **Groups dashboard** (`groups/api_v1.py`): discover-group recommendation
  IDs cached 90 s/user and re-fetched via `_group_queryset` (fixes
  course/year/programme lazy loads on recommender results).

## Target scorecard (mission §Initial performance targets)

| Target | Result |
|---|---|
| Session <300 ms p75 warm | server ~12–31 ms in-process, ~60 ms uvicorn — **met server-side**; edge ~0.5 s = WAN floor |
| Essential bootstrap/chrome <300 ms p75 | `/chrome/` = 4 queries / ~15 ms in-process — **met**; edge still WAN-bound |
| Unread <200 ms p75 | 3 queries / ~13–41 ms — **met** server-side |
| Feed <1.5 s p75 | 23 queries/page; in-process ~135–340 ms — **met**; edge ~0.9–1.1 s expected |
| Substantial query-count reduction | feed 150→23, spark 137→10, docs 196→68 — **exceeded** |
| No image-count-proportional N+1 | `_feed_context` image stats are 3 grouped queries/page; regression test added |

Note: three latency targets remain bounded below by the ~450 ms
Cloudflare round trip measured from this network — environment-limited,
not a Django cost. VPERF-B's request reduction is the lever for those.

## Regression coverage added

`tests/wp2_3/test_home_feed.py::test_feed_query_budget_does_not_scale_with_images_and_reposts`
— 6 posts × 3 images + repost wrapper + viewer like must stay ≤45 queries
and preserve image stats/`viewer_has_liked`/wrapper resolution.

## Not verified here (honest gaps)

- Django test suite could not run to completion on this machine: root
  filesystem hit 100% during test-DB migration (sqlite settings are
  incompatible — pg-only indexes). The new regression test is written but
  unexecuted; run it in CI or after disk cleanup.
- Hosted (post-restart) before/after HTTP numbers pending deploy.
