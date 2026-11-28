# VPERF-E — API Bottleneck Analysis

Ranked by measured impact on the hosted development environment. Query
counts are for the `president` dev account on the dev dataset; absolute SQL
times are small because tables are small — the *shape* (N+1) is what scales
badly, and serializer CPU cost is data-independent.

## B1 — Feed serializer N+1 (WP-E2) — highest priority

`posts/api_home.py::serialize_post` + `Post` model helpers issue, per
serialized post (~10 feed + up to 8 reels per page 1):

| Per-post query pattern | Source | Count/page |
|---|---|---|
| `users_follow WHERE follower_id=?` | `Post.get_repost_header_info` re-queries followed ids **per post** | ~16 |
| `posts_repost ... select_related reposter` | repost-header entries | ~15 |
| `posts_post ... select_related author,link_preview` | `_source()` repost resolution + repost_children authors | ~15 |
| `COUNT posts_post WHERE repost_of_id=?` | `repost_count` → `repost_children.count()` (not prefetched) | ~15 |
| `posts_postimage WHERE post_id=?` | `source.images.all()[:15]` — images not prefetched | ~15 |
| `EXISTS posts_like (post,user)` | `is_liked_by` incl. repost_of branch | ~15 |
| `EXISTS posts_repost (original,reposter)` + `EXISTS posts_post (repost_of,author)` | `is_reposted_by` | ~30 |
| `EXISTS posts_postimage LIMIT 1` | media-presence check | ~9 |
| `COUNT like/comment/repost` per post | repost-banner `repost_count`/`like_count` fallbacks on reel items | ~20 |

Latent amplification: each `PostImage` adds `likes.count()`,
`comments.count()`, `likes.filter(user).exists()` = **3 queries/image**
(api_home.py:110-113). Dev posts carry 0–2 images; a 15-image post adds 45
queries. This is the "N+1 proportional to attached image counts" the mission
calls out.

Root causes:
- `get_prioritized_feed_queryset` prefetches `likes`, `comments`, `reposts`,
  `reposts__reposter` but **not** `images`, `repost_children__author`,
  `repost_of`, `link_preview`.
- Viewer-state checks (`is_liked_by`, `is_reposted_by`) and repost-header
  computation are per-instance methods with no batch path.
- `visible_posts_for()` inside `_source()` rebuilds its 4–5 exclusion
  subqueries per repost.

Fix direction (implementation pending approval): batch source resolution,
prefetch images + repost_children, replace per-post exists/counts with
annotated `Exists`/aggregate subqueries or batched lookup sets computed once
per request, pass the already-computed `following_ids` into repost-header
logic, and batch image like/comment counts + viewer flags with two grouped
queries over all image ids.

## B2 — Spark conversation list N+1 (137 queries)

`pwanimate/api/views.py::PwanimateConversationListView` →
`ConversationListSerializer.get_study_session` calls
`StudySessionService.get_session_for_conversation(user, conv)` **per
conversation** — each call re-runs the same
`PwanimateConversation ⋈ StudySession ⋈ LearningRecord` join (43 identical
queries) and `serialize_session` issues per-session user/record lookups
(45 duplicate `users_user` SELECTs). Fix: batch-resolve sessions for all
conversation ids in one query and serialize once.

## B3 — Documents repository-home N+1 (196 queries)

`documents/api.py::RepositoryHomeView` serializes documents with per-document
lookups: `documentacademicunit` ×49, `documentversion`/`documentfile` ×21
each, `documentrating` ×18, plus per-unit `academiclevel`/`semester` ×7 and
`programmeunit` ×3. Fix: `select_related`/`prefetch_related` on the document
queryset + batched aggregates for rating/view/download/bookmark counts.

## B4 — Messaging conversation list: serializer CPU (480 ms wall, 35 q)

`messaging/react_api.py::_conversation_payload` builds ~100 DRF serializer
instances per request; `ModelSerializer.get_fields()` re-introspects models
per instance (~1.5 s cumulative in cProfile for 3 requests). Queries are
already batched by `build_user_conversation_data` ("constant 4 SQL" design).
Fix direction: replace per-item `ChatUserSerializer`/`MessageSerializer`
instantiation with cached field definitions or lightweight dict builders for
the list payload (detail endpoint can keep full serializers). Also
`conv.members.all()` is evaluated 4× per conversation (prefetch cache makes
these cheap but still O(members) Python each time).

## B5 — Groups dashboard: repeated academic-context lookups (17 q)

`groups/api_v1.groups_dashboard_api` re-fetches `courses_course`/`courses_year`
per group (×6 each) for the same user context. Fix: resolve the user's
course/year once and reuse.

## B6 — Session endpoint composition (4 queries, ~12 ms in-process)

Per request: `django_session` read (DB engine), `users_user` (auth),
`users_deviceaccount` (`BlockedDeviceMiddleware` — every authenticated
request), `users_heroshowcaseset ... ORDER BY '?'` (`_branding_payload` —
**uncached random row per call**). All individually ~1 ms; the random-order
query is the only non-essential one and is trivially cacheable.

## B7 — Bootstrap cold path

Warm bootstrap = 5 queries/~21 ms because LocMemCache holds unread counters
(30 s), group-activity (15 s), release scalars (60 s), invites (300 s).
Cold path pays: `release_metadata()` (ReleaseService),
`UnifiedRecommendationEngine.get_recommended_groups` (uncached), unread
cache misses, `calling_configuration`, account payload, avatar resolution.
First observed call: 2.89 s TTFB.

## B8 — Per-request middleware costs (all endpoints)

18 middleware layers. Per authenticated request: session read + user fetch
(unavoidable), `BlockedDeviceMiddleware` device lookup (+1 query),
`UserActivityMiddleware` cache check (+throttled write), video watchdog
lock-file check, maintenance cache read. Individually small; together they
are the ~30–50 ms gap between raw view time and uvicorn TTFB.

## WP-E7 — Concurrency & reliability (single worker)

Topology: one uvicorn worker (`--workers 1`) serving ASGI (Django Channels
in-memory layer) + all REST. Every synchronous ORM/serializer/storage
call occupies the worker; there is no parallelism for concurrent requests.

Measured/observed implications:

- `protected_file` streams via `asyncio.to_thread(reader.read, …)` —
  file I/O does not block the event loop, but each streamed media response
  still occupies a worker slot for the stream duration; concurrent feed +
  media bursts serialize (consistent with VPERF-00's observed poster 504s
  under load — gateway timeout while the worker was busy).
- The heaviest endpoints (feed ~0.9 s, messaging ~1.5 s through nginx,
  spark-convos ~1.5 s, docs-repo ~1.5–2.5 s) block the single worker for
  their full duration; an overlapping session/bootstrap call queues behind
  them. This is the mechanism behind "session endpoint slow" reports during
  real browsing — not the endpoint itself.
- Celery exists for background work (media processing); it is **not** a
  fit for request-path ORM work without a broker round-trip per request.

Recommendation: **no new workers/brokers/services.** Justification:
(laptop CPU/RAM constrained; dev environment; adding workers multiplies
LocMemCache incoherence — caches are per-process — and DB connections).
The effective lever is reducing per-request server time (E2/E3/B4/B5 fixes
above) and reducing request count/rate (VPERF-B frontend work). Revisit
only if post-fix p75 remains >target under realistic concurrency.

## Non-findings (checked, no action)

- Query plans: dev tables are small; EXPLAIN shows seq scans everywhere but
  cost estimates are trivial. No evidence-supported index changes on this
  dataset (see DATABASE_QUERY_AND_INDEX_REPORT.md).
- `posts_like`, `posts_repost`, `messaging_*`, `groups_membership`,
  `users_follow`, `users_block`, `django_session`, notification tables all
  have appropriate indexes including the composite `(user_id, post_id)`
  unique on likes and `(conversation_id, user_id)` on members.
- DRF view-level pagination is already bounded (feed limit 10, convos list
  full but small).
