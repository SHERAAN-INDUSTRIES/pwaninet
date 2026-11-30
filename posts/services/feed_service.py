import random
import logging
from datetime import datetime
from django.core.cache import cache
from django.db.models import Q, Count, Prefetch
from posts.queries.feed_queries import (
    get_following_ids, get_liked_post_ids_for_user,
    get_reposted_post_ids_for_user,
    get_suggested_groups, get_user_group_ids,
    get_user_suggestions_from_groups
)
from posts.models import Post

FEED_PAGE_SIZE = 10
REELS_CACHE_VERSION_KEY = 'feed:reels_carousel:version'


def invalidate_reels_carousel_cache():
    """Version the carousel cache so new or newly-classified reels show at once."""
    try:
        cache.add(REELS_CACHE_VERSION_KEY, 0, timeout=None)
        try:
            cache.incr(REELS_CACHE_VERSION_KEY)
        except (NotImplementedError, ValueError):
            cache.set(REELS_CACHE_VERSION_KEY, int(cache.get(REELS_CACHE_VERSION_KEY, 0)) + 1, timeout=None)
    except Exception:
        logging.getLogger(__name__).exception('Failed to invalidate reels carousel cache')


def encode_cursor(post):
    """Encode all 4 sort keys into a cursor string so pagination is always stable.
    
    The feed orders by: -priority_tier, -engagement_score, -created_at, -id
    The cursor must reflect ALL of these to avoid repeated or skipped posts.
    """
    return (
        f"{post.priority_tier}|"
        f"{post.engagement_score}|"
        f"{post.created_at.timestamp()}|"
        f"{post.id}"
    )


def decode_cursor(cursor_string):
    """Decode cursor string into all 4 sort key values."""
    if not cursor_string:
        return None
    try:
        parts = cursor_string.split('|')
        if len(parts) != 4:
            return None
        from datetime import datetime, timezone
        return {
            'priority_tier': int(parts[0]),
            'engagement_score': float(parts[1]),
            'created_at': datetime.fromtimestamp(float(parts[2]), tz=timezone.utc),
            'id': int(parts[3]),
        }
    except (ValueError, IndexError):
        return None


def get_ranked_feed(user, cursor=None, limit=10, media=None, after_post=None):
    """
    Get ranked feed with cursor-based pagination.

    Ordering: -priority_tier, -engagement_score, -created_at, -id
    Cursor encodes all 4 sort keys so that no post is ever repeated or skipped,
    even when many posts share the same timestamp or engagement score.

    Args:
        user: The user requesting the feed
        cursor: Optional cursor string for pagination
        limit: Number of posts to return (default 10)
        media: Optional 'video' — restrict to posts whose effective video
               (own or repost source) is READY.
        after_post: Optional Post instance — resolve its sort position and
               return items strictly after it (used to continue a feed
               stream from an arbitrary selected post, e.g. /reels/:id).

    Returns:
        dict with posts, next_cursor, has_more
    """
    following_ids = get_following_ids(user)
    group_ids = get_user_group_ids(user)

    from posts.queries.feed_queries import get_prioritized_feed_queryset
    feed_qs = get_prioritized_feed_queryset(user, following_ids, group_ids)

    # `after_post` anchor keys are resolved against the UNFILTERED
    # visibility queryset: the cursor encodes a position in the ranked
    # order, which is independent of the media filter applied below.
    anchor_cursor = None
    if after_post is not None:
        anchor = (
            feed_qs.filter(pk=after_post.pk)
            .values('priority_tier', 'engagement_score', 'created_at', 'id')
            .first()
        )
        if anchor is None:
            return {'posts': [], 'next_cursor': None, 'has_more': False}
        anchor_cursor = (
            f"{anchor['priority_tier']}|{anchor['engagement_score']}|"
            f"{anchor['created_at'].timestamp()}|{anchor['id']}"
        )

    if media == 'video':
        feed_qs = feed_qs.filter(
            Q(video_status=Post.VIDEO_STATUS_READY) |
            Q(repost_of__video_status=Post.VIDEO_STATUS_READY)
        )

    # Apply cursor filtering using all 4 sort columns.
    # This is the keyset-pagination equivalent of:
    #   WHERE (pt, es, ca, id) < (cursor_pt, cursor_es, cursor_ca, cursor_id)
    # ordered DESC on all keys.
    cursor_data = decode_cursor(cursor) or decode_cursor(anchor_cursor)
    if cursor_data:
        pt  = cursor_data['priority_tier']
        es  = cursor_data['engagement_score']
        ca  = cursor_data['created_at']
        cid = cursor_data['id']
        feed_qs = feed_qs.filter(
            # Lower priority_tier entirely
            Q(priority_tier__lt=pt) |
            # Same priority_tier, lower engagement_score
            Q(priority_tier=pt, engagement_score__lt=es) |
            # Same priority_tier + engagement_score, older created_at
            Q(priority_tier=pt, engagement_score=es, created_at__lt=ca) |
            # Same priority_tier + engagement_score + created_at, lower id (tie-break)
            Q(priority_tier=pt, engagement_score=es, created_at=ca, id__lt=cid)
        )

    # Fetch limit+1 to cheaply determine has_more
    posts = list(feed_qs[:limit + 1])
    has_more = len(posts) > limit

    if has_more:
        posts = posts[:limit]
        next_cursor = encode_cursor(posts[-1])
    else:
        next_cursor = None

    return {
        'posts': posts,
        'next_cursor': next_cursor,
        'has_more': has_more,
    }


def get_reels_carousel(user, limit=8, offset=0):
    """Fetch recent vertical reels for the in-feed carousel shelf."""
    cache.add(REELS_CACHE_VERSION_KEY, 0, timeout=None)
    cache_version = cache.get(REELS_CACHE_VERSION_KEY, 0)
    cache_key = f'feed:reels_carousel:v{cache_version}:{user.id if user and user.is_authenticated else "anon"}:{offset}'
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    try:
        from posts.models import HiddenPost
        filters = (
            Q(video__isnull=False) & ~Q(video='') |
            Q(video_preview__isnull=False) & ~Q(video_preview='')
        )
        if user and user.is_authenticated:
            hidden_ids = HiddenPost.objects.filter(user=user).values_list('post_id', flat=True)
            if hidden_ids:
                filters &= ~Q(id__in=hidden_ids)

        from users.services.privacy import visible_posts_for
        candidate_qs = (
            visible_posts_for(user, Post.objects.filter(filters))
            .select_related('author', 'unit', 'group', 'link_preview')
            .prefetch_related(
                'reposts__reposter',
                Prefetch('repost_children', queryset=Post.objects.only(
                    'id', 'author_id', 'repost_of_id', 'created_at'
                ).select_related('author')),
            )
            .annotate(
                like_count_annotated=Count('likes', distinct=True),
                comment_count_annotated=Count('comments', distinct=True),
                repost_count_annotated=Count('reposts', distinct=True),
            )
            .order_by('-created_at')[offset:offset + 40]
        )

        reels = [p for p in candidate_qs if p.is_reel][:limit]
        cache.set(cache_key, reels, timeout=120)
        return reels
    except Exception:
        return []


def build_home_feed_context(user, cursor=None, limit=10):
    """Build context for home feed with cursor-based pagination."""
    feed_data = get_ranked_feed(user, cursor=cursor, limit=limit)
    posts = feed_data['posts']

    # Cache following_ids for 60 seconds to reduce database queries
    following_ids_cache_key = f'feed:following_ids:{user.id if user and user.is_authenticated else "anon"}'
    following_ids = cache.get(following_ids_cache_key)
    if following_ids is None:
        following_ids = get_following_ids(user) if (user and user.is_authenticated) else []
        cache.set(following_ids_cache_key, following_ids, timeout=60)

    # Attach repost_context to posts if they appeared via a repost from someone followed
    following_set = set(following_ids)
    for p in posts:
        if hasattr(p, 'reposts'):
            repost_candidates = [r for r in p.reposts.all() if r.reposter_id in following_set]
            if repost_candidates and (p.author_id not in following_set or repost_candidates[0].created_at > p.created_at):
                repost_candidates.sort(key=lambda r: r.created_at, reverse=True)
                r = repost_candidates[0]
                p.repost_context = {
                    'reposter': r.reposter,
                    'created_at': r.created_at,
                    'content': r.content
                }

    is_initial_load = cursor is None
    reels_carousel = None
    if is_initial_load:
        reels_carousel = get_reels_carousel(user, limit=8, offset=0)
    else:
        cursor_data = decode_cursor(cursor)
        offset = ((cursor_data.get('id', 0) % 4) * 3) if cursor_data else 3
        cand = get_reels_carousel(user, limit=8, offset=offset)
        if cand and len(cand) >= 2:
            reels_carousel = cand

    # Collect ALL post and carousel IDs for complete and accurate like/repost state
    all_post_ids = [p.id for p in posts]
    if reels_carousel:
        all_post_ids.extend([r.id for r in reels_carousel])

    liked_post_ids = get_liked_post_ids_for_user(user, all_post_ids)
    reposted_post_ids = get_reposted_post_ids_for_user(user, all_post_ids)

    context = {
        'posts': posts,
        'liked_post_ids': liked_post_ids,
        'reposted_post_ids': reposted_post_ids,
        'following_ids': following_ids,
        'next_cursor': feed_data['next_cursor'],
        'has_more': feed_data['has_more'],
    }

    if is_initial_load:
        from recommendations.services.engine import UnifiedRecommendationEngine
        suggested_groups = UnifiedRecommendationEngine.get_recommended_groups(
            user, limit=5, context='feed'
        )
        context['suggested_groups'] = suggested_groups
        if reels_carousel:
            context['reels_carousel'] = reels_carousel
            context['reels_carousel_index'] = 3
    else:
        if reels_carousel:
            context['reels_carousel'] = reels_carousel
            context['reels_carousel_index'] = 5

    # Friend suggestions appear in feed on all loads (initial and paginated)
    from recommendations.services.engine import UnifiedRecommendationEngine
    user_suggestions = UnifiedRecommendationEngine.get_recommended_users(
        user, limit=5, context='feed'
    )
    context['suggested_users'] = user_suggestions
    context['suggestion_index'] = random.randint(2, 6) if user_suggestions else None

    return context
