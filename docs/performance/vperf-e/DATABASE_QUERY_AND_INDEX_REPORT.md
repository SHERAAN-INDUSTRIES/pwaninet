# VPERF-E6 — Database Query Plans & Index Report

Method: `pg_indexes` introspection on `pwaninet_db` + `EXPLAIN` on the real
feed queryset (`get_prioritized_feed_queryset`) + per-endpoint query
audit.

## Dataset caveat

The dev database is small (posts_like ≈ 5 rows, posts_post page ≈ 5 rows,
posts_repost ≈ 118 rows). EXPLAIN shows sequential scans throughout because
seq scan is genuinely optimal at this size. **No index recommendation
below is evidence-supported by a slow plan on this dataset** — they are
structural observations for scale, flagged as such.

## Feed queryset plan (EXPLAIN, president user)

One large query: `Post` ⋈ `reposts` (reposter filter) ⋈ `group` ⋈ `unit`
with `Count` aggregates over `likes`/`comments`/`reposts` (three JOINs +
`distinct=True`), `Case/When` priority tiers built from `IN` subqueries on
`users_follow`/`groups_membership`, `NOT IN` hashed subplans for
hidden/block exclusions, then `ORDER BY priority_tier, engagement_score,
created_at, id DESC LIMIT 11`.

Observed plan shape: hash joins over small tables, subplan scans on
`users_follow`/`groups_membership`/`users_hiddenauthor`/`users_block`.
At production scale the risky parts are:

- The `OR`-heavy visibility filter (`author IN follows OR reposted-by
  follows`, group membership, everyone-groups, own posts, course/year
  boosts) — Postgres will likely bitmap-OR or seq-scan; a composite index
  on `(author_id, created_at)` or `(visibility, created_at)` may help but
  **cannot be validated on this dataset** — defer until production-like
  data or `pg_stat_statements` evidence exists.
- `Count` aggregates across three reverse relations force a wide join;
  alternative is lateral/aggregate subqueries — only worth it if the feed
  query itself becomes the bottleneck after N+1 removal (measure first).

## Index inventory (verified present)

Already adequate — **no speculative additions proposed**:

- `posts_like`: `(user_id, post_id)` unique, `post_id`, `user_id`,
  `created_at` — covers viewer checks and counts.
- `posts_repost`: `(original_post_id, reposter_id, group_id)` unique,
  `original_post_id`, `reposter_id` — covers `is_reposted_by` and header.
- `posts_post`: `author_id`, `group_id`, `repost_of_id`, `visibility`,
  `created_at`, `share_id` unique, GIN `search_vector`.
- `posts_postimage`: `post_id`; `PostImageLike`: `(user_id,
  post_image_id)` unique + `post_image_id`; `PostImageComment`:
  `post_image_id`.
- `messaging_message`: `(conversation_id, created_at)` composite — good for
  thread reads; `messaging_conversationmember`: `(conversation_id,
  user_id)` unique + `(user_id, conversation_id)` + `(user_id, is_pinned)`.
- `groups_membership`: `(user_id, group_id)` unique, `group_id`, `status`.
- `users_follow`: `(follower_id, followed_id)` unique + both single cols.
- `users_block`, `users_hiddenauthor`, `posts_hiddenpost`: both directions
  indexed.
- `notifications_notificationobject`: 25+ indexes incl. `recipient_id`,
  `status`, `created_at`, `aggregation_key`.
- `django_session`: PK `session_key` + `expire_date`.
- `users_deviceaccount`: `user_id`, `device_id`, `(user_id, device_id)`
  unique. The middleware lookup `(user_id, session_key)` resolves via
  `user_id` index (few rows/user) — adequate.
- `pwanimate_pwanimateconversation`: `(user_id, updated_at DESC)` — good
  for the conversation list ordering.

## Watch items (no action now)

1. `notifications_notificationobject` has **both** auto `..._idx` and
   explicit duplicates (e.g. `replied_count`-style pairs on
   `aggregation_key`, `category`, `priority`, `status`) — write overhead
   only; candidate for a future cleanup migration, not performance.
2. Feed `ORDER BY` on computed `engagement_score` cannot use an index —
   acceptable while candidate sets are filtered small; if feed latency
   persists after N+1 removal, consider a persisted score column refreshed
   by signals (bigger change, needs approval).
3. `EXPLAIN ANALYZE` was not run against production-scale data; all index
   conclusions are structural. Any future index migration requires
   `python manage.py migrate` on the shared dev DB — owner approval needed.

## Migration policy

No migrations proposed in this phase. If implementation evidence later
supports an index, it ships as a separate reviewed migration with
before/after `EXPLAIN` on representative data.
