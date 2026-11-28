# WP2.4 — Pagination & Identifier Contract

Audited key endpoints React will consume. No identifier schemes or route
names were changed.

## Pagination styles in production

| Style | Mechanism | Used by |
|---|---|---|
| DRF PageNumber | `?page=N`, envelope `{count,next,previous,results}` | Default for all DRF viewsets (`PAGE_SIZE=20`): documents api, users api, courses api, notifications api, groups viewsets, releases |
| Custom cursor | `?limit=N&before_id=<id>` (max 100) | `/messaging/v1/` message lists (`messaging/views.py:361`); group message lists (retired → 410) |
| Feed cursor | `?cursor=` opaque | `posts:home` feed (`build_home_feed_context`) — HTML/HTMX today |
| Notification cursor | `?cursor=` → `next_cursor`/`has_more` | notifications time-grouped views |
| Custom slice | `page`/`page_size` query params | conversation media items (`page_size=24`, `has_next` flag) |
| Django Paginator | HTML only | comments likers, group members — template paths, not JSON |

## Per-domain findings

- **Social feed/comments**: `/api/posts/` list = PageNumber(20);
  comments `/api/comments/` = PageNumber(20); post detail embeds comment
  context server-side (HTML parity gap — React needs the JSON comments
  endpoint, already present).
- **Groups**: `/groups/api/groups/<pk>/members/` etc. use ViewSet actions;
  members list uses Django Paginator(20) in HTML path — JSON parity via
  `GroupViewSet.members` action returns its own shape (verify per-action).
- **Documents/library**: `/documents/api/documents/` PageNumber(20),
  `ordering=-created_at`, filters `category/visibility/status/language`,
  search `title/description`. Lookup is `share_id` **UUID** (not pk).
  `my-documents` same contract, owner-scoped.
- **Academic**: `/courses/api/` + `/documents/api/academic-*` viewsets —
  PageNumber(20), read-only for catalog resources.
- **Messaging**: `/messaging/v1/` conversations PageNumber(20);
  **messages use `limit`+`before_id` cursor** (id-desc then reversed to
  chronological) — NOT offset. `pagination_class=None` on MessageViewSet.
- **Notifications**: `/notifications/api/` PageNumber(20) + bulk actions;
  HTML notifications page uses `next_cursor` grouping — the JSON API is
  the canonical React path.
- **Spark**: conversations/study-sessions/collections PageNumber(20);
  agent-run events use **journal sequence `seq`/`after_seq`** cursor
  (`AgentRunEventsView`, journal-tail SSE `after_seq` param) — durable,
  reconnect-safe.
- **Search**: `/search/` is HTML; `/search/suggest/` returns bounded JSON
  suggestions (`page_size=3`/`15` internally) — no pagination contract;
  a unified `GET /api/v1/search/` remains a documented gap (WP0).
- **Uploads**: `/api/uploads/` collection PageNumber; `events` sub-resource
  is a `ListAPIView` (PageNumber 20) — clients poll, not SSE.

## Identifier rules

- **UUID `share_id`** for posts and documents — opaque, non-enumerable;
  detail routes 404 on unknown/unauthorized (policy-filtered queryset).
- **int `pk`** for comments, group actions, reports — enumerable within
  authorization scope; object-level checks apply.
- **UUID** for uploads, Spark resources, native offline reels.
- **Regex `(?P<pk>[^/.]+)`** on DefaultRouter mounts — string ids,
  format-suffix variants exist (`.json` etc.).
- Ordering stability: DRF `ordering` fields declared per viewset
  (`-created_at` dominant); messaging cursor is `id`-ordered.
- Empty results: PageNumber returns `count:0, results:[]`;
  cursor endpoints return `[]`/`has_next:false` equivalents.
- Deleted/revoked: documents soft-delete (`status=archived`) filtered by
  policy; uploads `deleted_at` → 410 on complete; messages `is_deleted`
  excluded from unread counts.

## Client rules (for WP1/WP2.5+)

- Treat `next`/`previous` URLs as opaque; they already encode versioning.
- Never synthesize offsets for cursor endpoints.
- UUID vs int is per-resource — do not coerce; WP1 types must keep
  `string` (uuid) distinct from `number` (pk).
