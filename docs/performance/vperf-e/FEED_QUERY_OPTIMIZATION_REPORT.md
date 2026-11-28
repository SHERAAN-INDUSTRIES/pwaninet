# VPERF-E2 — Feed Query Optimization Report (analysis + proposed design)

Status: **analysis complete, implementation pending owner approval.**

Target endpoint: `GET /api/v1/social/feed/` (`posts/api_home.py::home_feed`
→ `posts/services/feed_service.py::get_ranked_feed` →
`posts/queries/feed_queries.py::get_prioritized_feed_queryset` →
`serialize_post` per post + `get_reels_carousel` on page 1).

## Measured baseline

- Page 1: **150 queries**, 635 ms in-process wall / 234 ms SQL; ~0.9–1.3 s
  uvicorn TTFB; ~1.1–1.6 s edge.
- Page 2 (cursor): **117 queries**, no reels carousel.
- Query growth is ~linear in serialized posts and, worst case, linear in
  attached images (3 queries/image latent).

## Query inventory per serialized post (evidence: full capture in
BACKEND_BASELINE_REPORT.md §4 / `/tmp` harness output)

1. Feed page query itself (1, large annotated queryset — see §Query plan).
2. Prefetch batch: `likes`, `comments`, `reposts`, `reposts__reposter`
   (4 queries total — already batched).
3. Per post:
   - `users_follow` follower-id list — inside `get_repost_header_info`
     (recomputed per post; `following_ids` already computed once by
     `get_ranked_feed` but not threaded through).
   - `posts_repost` + `posts_post` (select_related) — repost header entries
     and `repost_children`/`repost_of` traversal.
   - `COUNT posts_post WHERE repost_of_id=?` — `repost_children` not
     prefetched so `repost_count` hits DB.
   - `posts_postimage WHERE post_id=?` — `images` not prefetched.
   - `EXISTS posts_like(post,user)`, `EXISTS posts_repost(original,reposter)`,
     `EXISTS posts_post(repost_of,author)` — `is_liked_by`/`is_reposted_by`.
   - `EXISTS posts_postimage LIMIT 1` — media-presence probe.
   - Per image: `COUNT PostImageLike`, `COUNT PostImageComment`,
     `EXISTS PostImageLike(user)` — up to 45 queries for a 15-image post.
   - `visible_posts_for()` per repost source — rebuilds Follow/Membership/
     Block×2/HiddenAuthor subqueries each call.

## Proposed change set (minimal, contract-preserving)

All changes confined to `posts/api_home.py`,
`posts/services/feed_service.py`, `posts/queries/feed_queries.py`, and
optionally small additive helpers on `posts/models.py`/`Post`. No response
shape, ordering, visibility or repost-semantics changes.

1. **Batch repost-source resolution.** Collect `repost_of_id`s from the page,
   run one `visible_posts_for(user).filter(pk__in=...).select_related(
   'author','link_preview','group')` query, build `{pk: post}` map. `_source`
   becomes a dict lookup. Preserves the per-item visibility check exactly
   (same `visible_posts_for` filter, applied once to the batch).

2. **Prefetch the missing relations** on the feed queryset:
   `Prefetch('images', queryset=PostImage.objects.order_by('order'))`,
   `prefetch_related('repost_children__author', 'repost_of__author',
   'link_preview')`. Image slicing `[:15]` moves to Python after prefetch
   (per-post image counts are small; ordering preserved by `order`).
   Reels path (`get_reels_carousel`) gets the same prefetch treatment —
   note it currently caches **model instances** in LocMemCache (see
   DJANGO_CACHE_ARCHITECTURE.md; instances are pickled — verify or move to
   ids).

3. **Batch viewer-state flags.** One query each over the page's post ids:
   `Like.objects.filter(user=user, post_id__in=ids)` and repost equivalents
   (`Repost.original_post_id__in` + `Post.repost_of_id__in & author=user`),
   producing `liked_ids`/`reposted_ids` sets passed into `serialize_post`.
   `is_liked_by`'s repost_of branch is preserved by including source-post
   ids in the batch (legacy repost rows share likes with their original).

4. **Batch image engagement.** Two grouped queries over all image ids of
   the page: `PostImageLike.objects.filter(post_image_id__in=...).values(
   'post_image_id').annotate(c=Count('id'))`, same for comments, plus
   `PostImageLike.objects.filter(user=user, post_image_id__in=...)` for
   viewer flags. Replaces up to 3×15×posts queries with 3 total.

5. **Repost header without per-post Follow queries.** Thread the
   already-computed `following_ids` (and viewer id) through
   `serialize_post` → `get_repost_header_info` via an optional parameter
   (default preserves current behavior for template callers). Prefetch
   `reposts__reposter` (exists) + `repost_children__author` (added) makes
   the remaining work pure Python.

6. **Counts.** `like_count_annotated`/`comment_count_annotated`/
   `repost_count_annotated` already exist on feed posts. Extend the same
   annotation approach (or reuse prefetched managers) for `repost_children`
   count and reel items; remove the per-post `COUNT` fallbacks on the API
   path. Care: annotations use `Count(..., distinct=True)` across three
   joins — already in place; do not add more multi-join annotations that
   inflate counts (use `distinct=True` consistently or filtered aggregates).

## Expected result

- Queries/page: ~150 → **~15–20** (feed qs + 4 prefetches + ~6 batch
  lookups + session/auth middleware ~4).
- Wall time: serializer SQL time ~234 ms → ~30–50 ms; total in-process
  ~635 ms → target <300 ms; uvicorn ~0.9–1.3 s → ~0.4–0.6 s.
- Edge TTFB ~1.1–1.6 s → ~0.9–1.1 s (WAN floor ~450 ms + server ~400 ms).
  The <1.5 s p75 edge target is achievable warm; the <1.5 s *server* target
  has large margin.

## Regression risks & guards

- Repost semantics: `_source` visibility filtering must stay per-item —
  batching must not widen visibility. Mitigation: same `visible_posts_for`
  queryset, `pk__in` batch; add a test asserting a repost whose source is
  invisible to the viewer still serializes `unavailable`.
- `is_liked_by` repost_of branch: legacy repost rows check the *original's*
  likes — batch sets must include both wrapper and source ids.
- `get_repost_header_info` ordering (`-created_at`, dedupe by user id) must
  be reproduced exactly from prefetched relations.
- Image cap `[:15]` and `order` must be preserved.
- Cursor pagination untouched (`encode_cursor`/`decode_cursor` unchanged).
- Reels carousel cache stores model instances — if instances are shared
  across requests, prefetched relations must not leak viewer-specific state;
  viewer flags are computed per request outside cached objects.

## Test plan (WP-E8)

- New `posts/tests_api_feed.py` (or extend existing API tests):
  `assertNumQueries` bounds for feed page (e.g. ≤25 for 10 posts incl.
  middleware-excluded view call), a 15-image post case proving no
  image-count-proportional growth, repost visibility cases (public,
  followers-only, blocked author, hidden author, group-restricted),
  viewer like/repost flags for both normal and repost_of rows, cursor page
  2 parity, reels carousel presence/absence.
- Existing template feed (`posts/views.py` home) must remain untouched —
  the React serializer is a separate path; shared model helpers keep
  defaults backward-compatible.
