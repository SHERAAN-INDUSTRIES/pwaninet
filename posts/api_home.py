"""Read-only React facade over the existing Django Home ranking and privacy policies."""
import logging
import math
import posixpath
import re
from types import SimpleNamespace

from django.db.models import Count
from django.urls import reverse
from django.views.decorators.http import require_GET
from django.utils.timesince import timesince

from pwaninet.api_bootstrap import _auth_gate
from pwaninet.api_media import protected_file
from users.api_auth import _error, _json
from users.services.privacy import visible_posts_for
from posts.models import (
    Comment, Post, PostImage, PostImageLike, PostImageComment, Like, Repost,
)
from posts.services.feed_service import get_ranked_feed, decode_cursor, get_reels_carousel

logger = logging.getLogger('posts.api_home')

MAX_FEED_IMAGES = 15


def _media_url(post, kind, index=0, field=None, variant=None):
    """Versioned authorized-transport URL for post media (VPERF-D).

    ``?v=`` is derived from the storage name of the exact field that
    ``home_media`` will serve, so unchanged content keeps a stable URL and
    any re-upload (new storage name) invalidates caches automatically.
    """
    url = reverse('posts:react_home_media', args=[post.share_id, kind, index])
    name = getattr(field, 'name', '') or '' if field is not None else ''
    query = ''
    if variant:
        query += f'variant={variant}&'
    if name:
        from pwaninet.default_assets import media_version
        query += f'v={media_version(name)}'
    return f'{url}?{query}' if query else url


def _served_image_field(image):
    """The field ``home_media`` serves for ``kind='image'`` — keep in sync."""
    if image is None:
        return None
    return image.thumbnail_800 or image.thumbnail_400 or image.image


def _media_field(source, kind, index=0, image=None):
    """Resolve the storage field behind a ``home_media`` kind/index pair.

    Shared by the serializer (URL versioning) and the view (byte serving) so
    the ``?v=`` token always describes the bytes actually returned.
    """
    if kind == 'image':
        if image is None:
            image = source.images.filter(pk=index).first()
        return _served_image_field(image)
    if index != 0:
        return None
    return {
        'avatar': getattr(source.author, 'profile_pic', None),
        'audio': getattr(source, 'audio', None),
        'poster': source.video_poster,
        'thumbnail': source.thumbnail,
        'link': source.link_preview.image if source.link_preview else None,
        'video': (source.get_video_for_feed
                  if source.video_status == Post.VIDEO_STATUS_READY else None),
    }.get(kind)


_IMAGE_VARIANTS = ('400', '800', 'full')


def _image_variant_field(image, variant):
    """Explicit derivative requested via ``?variant=`` (VPERF-D5)."""
    if image is None or variant not in _IMAGE_VARIANTS:
        return None
    if variant == 'full':
        return image.image
    return getattr(image, f'thumbnail_{variant}', None)


def _image_srcset(post, image):
    """Responsive candidate list for feed collages (VPERF-D5).

    Only derivatives that exist are emitted; each candidate carries the
    ``?v=`` of its own storage name. Width descriptors are nominal bucket
    widths (the pipeline caps thumbnails at 400/800px and originals at
    1080px) — exact intrinsic widths are not stored on PostImage.
    """
    base = reverse('posts:react_home_media', args=[post.share_id, 'image', image.pk])
    from pwaninet.default_assets import media_version
    candidates = []
    for variant, width in (('400', 400), ('800', 800)):
        field = _image_variant_field(image, variant)
        name = getattr(field, 'name', '') or '' if field is not None else ''
        if name:
            candidates.append(f'{base}?variant={variant}&v={media_version(name)} {width}w')
    return ', '.join(candidates) or None


def _image_full_url(post, image):
    """Original-resolution URL for the fullscreen viewer (VPERF-D5)."""
    return (_media_url(post, 'image', image.pk, image.image, variant='full')
            if image is not None else None)


def _source(user, post):
    """A wrapper must never reveal an original that its viewer cannot read."""
    if not post.repost_of_id:
        return post
    return visible_posts_for(user).filter(pk=post.repost_of_id).select_related('author', 'link_preview').first()


def _feed_context(user, posts):
    """Batch-resolve everything ``serialize_post`` needs for a page of posts.

    Replaces the per-post queries previously issued inside serialization:
    repost-source resolution, viewer like/repost flags, image engagement
    counts and per-image viewer flags, and the followed-ids lookup inside
    ``get_repost_header_info``. Each lookup preserves the exact semantics
    of the per-item call it replaces.
    """
    posts = list(posts)
    source_ids = {
        p.repost_of_id for p in posts if getattr(p, 'repost_of_id', None)
    }

    # Repost sources: one visibility-filtered query for the whole page.
    sources = {}
    if source_ids:
        sources = {
            p.pk: p for p in (
                visible_posts_for(user)
                .filter(pk__in=source_ids)
                .select_related('author', 'link_preview')
            )
        }

    # Images for every serialized source (non-repost posts serialize
    # themselves; repost wrappers serialize their resolved source).
    content_pks = {
        p.pk for p in posts if not p.repost_of_id
    } | set(sources)
    images_by_post = {}
    if content_pks:
        for image in (
            PostImage.objects.filter(post_id__in=content_pks)
            .order_by('post_id', 'order')
        ):
            bucket = images_by_post.setdefault(image.post_id, [])
            if len(bucket) < MAX_FEED_IMAGES:
                bucket.append(image)

    image_ids = [img.pk for imgs in images_by_post.values() for img in imgs]
    image_stats = {}
    if image_ids:
        like_counts = dict(
            PostImageLike.objects.filter(post_image_id__in=image_ids)
            .values('post_image_id').annotate(c=Count('id'))
            .values_list('post_image_id', 'c')
        )
        comment_counts = dict(
            PostImageComment.objects.filter(post_image_id__in=image_ids)
            .values('post_image_id').annotate(c=Count('id'))
            .values_list('post_image_id', 'c')
        )
        viewer_liked = set()
        if user.is_authenticated:
            viewer_liked = set(
                PostImageLike.objects.filter(
                    user=user, post_image_id__in=image_ids)
                .values_list('post_image_id', flat=True)
            )
        for iid in image_ids:
            image_stats[iid] = (
                like_counts.get(iid, 0),
                comment_counts.get(iid, 0),
                iid in viewer_liked,
            )

    # Viewer like/repost flags. ``is_liked_by`` also consults the repost
    # original's likes, so candidate ids include resolved source ids.
    liked = set()
    reposted = set()
    following_ids = set()
    if user.is_authenticated:
        candidate_ids = {p.pk for p in posts} | source_ids
        if candidate_ids:
            liked = set(
                Like.objects.filter(user=user, post_id__in=candidate_ids)
                .values_list('post_id', flat=True)
            )
        page_pks = {p.pk for p in posts}
        if page_pks:
            reposted = set(
                Repost.objects.filter(
                    reposter=user, original_post_id__in=page_pks)
                .values_list('original_post_id', flat=True)
            )
            reposted |= set(
                Post.objects.filter(repost_of_id__in=page_pks, author=user)
                .values_list('repost_of_id', flat=True)
            )
        from users.models import Follow
        following_ids = set(
            Follow.objects.filter(follower=user)
            .values_list('followed_id', flat=True)
        )

    # Comment previews: latest top-level comments for posts on this page.
    # Comments hang off the serialized post (the repost wrapper for reposts),
    # matching the ``comments`` count. One bounded query per commented post —
    # posts without comments cost nothing.
    comment_previews = {}
    for p in posts:
        count = (
            p.comment_count_annotated
            if hasattr(p, 'comment_count_annotated')
            else p.comments.count()
        )
        if not count:
            continue
        rows = list(
            Comment.objects.filter(
                post_id=p.pk, parent_comment__isnull=True)
            .exclude(content='')
            .select_related('author')[:2]
        )
        if rows:
            comment_previews[p.pk] = [
                {
                    'id': str(c.pk),
                    'author': {
                        'username': c.author.username,
                        'name': c.author.get_full_name() or c.author.username,
                        'avatar': _avatar_url(c.author),
                    },
                    'content': (c.content or '')[:500],
                    'created_at': c.created_at.isoformat(),
                    'created_label': timesince(c.created_at) + ' ago',
                    'reply_count': c.reply_count,
                }
                for c in reversed(rows)  # chronological: older of the pair first
            ]

    return {
        'sources': sources,
        'images_by_post': images_by_post,
        'image_stats': image_stats,
        'liked': liked,
        'reposted': reposted,
        'following_ids': following_ids,
        'comment_previews': comment_previews,
    }


def _repost_banner(user, post, following_ids=None):
    """JSON-safe repost header info matching repost_header_banner.html."""
    try:
        info = post.get_repost_header_info(
            user, following_ids=following_ids)
    except Exception:
        logger.exception('react feed: repost header failed for %s', getattr(post, 'share_id', post.pk))
        return None
    if not info.get('show'):
        return None

    def ref(user_obj):
        if user_obj is None:
            return None
        return {
            'name': user_obj.get_full_name() or user_obj.username,
            'username': user_obj.username,
        }

    created_at = info.get('created_at')
    return {
        'is_self': bool(info.get('is_self')),
        'primary': ref(info.get('primary_user')),
        'primary_name': info.get('primary_name') or '',
        'primary_username': info.get('primary_username') or '',
        'second': ref(info.get('second_user')),
        'second_name': info.get('second_name') or '',
        'second_username': info.get('second_username') or '',
        'others_count': int(info.get('others_count') or 0),
        'created_at': created_at.isoformat() if created_at else None,
        'created_label': (timesince(created_at) + ' ago') if created_at else 'just now',
    }


def _avatar_url(user):
    from pwaninet.default_assets import resolve_avatar
    return resolve_avatar(user)['url']


def serialize_post(user, post, ctx=None):
    if ctx is None:
        ctx = _feed_context(user, [post])
    if post.repost_of_id:
        source = ctx['sources'].get(post.repost_of_id)
    else:
        source = post
    if source is None:
        return {'id': str(post.share_id), 'unavailable': True}
    author = source.author
    images = ctx['images_by_post'].get(source.pk, [])
    image_stats = ctx['image_stats']
    liked = ctx['liked']
    reposted = ctx['reposted']
    following_ids = ctx['following_ids']
    preview = source.link_preview
    hls = reverse('posts:react_home_hls', args=[post.share_id, 'master.m3u8']) if (
        source.hls_playlist and not source.hls_playlist.startswith(('http://', 'https://'))
    ) else None
    gradient = (
        source.gradient_class != 'none'
        and not images
        and not source.video
        and not source.docs
        and not source.audio
        and not source.shared_document
        and not source.link_preview
        and not post.link_preview
    )
    # VREG-02 WP10 — additive playable audio metadata alongside the legacy
    # boolean. The URL resolves through the same authorized home_media
    # transport as images/video, so visibility rules are identical. Duration
    # is only emitted when genuinely stored — Post keeps trim bounds
    # (audio_start/audio_end), not a probed duration, so it stays null.
    audio_meta = None
    if source.audio:
        audio_meta = {
            'url': _media_url(post, 'audio', field=source.audio),
            'title': source.audio_title or '',
            'duration': None,
        }
    return {
        'id': str(post.share_id), 'post_id': post.id, 'unavailable': False,
        'author': {'id': str(author.pk), 'username': author.username,
                   'name': author.get_full_name() or author.username,
                   # Additive: lets video cards render the follow state in
                   # the in-media author overlay without a per-post fetch.
                   'is_following': author.pk in following_ids,
                   # VPERF-01: stable per-user avatar URL (bundled default
                   # asset or versioned authorized transport) so browsers can
                   # actually cache it — the old per-post media URL could not.
                   'avatar': _avatar_url(author)},
        'content': source.content or '', 'repost_content': post.content if source.pk != post.pk else '',
        'created_at': source.created_at.isoformat(), 'created_label': timesince(source.created_at) + ' ago', 'visibility': source.visibility,
        'group': {'id': str(post.group_id), 'name': post.group.name} if post.group_id else None,
        'likes': post.like_count_annotated if hasattr(post, 'like_count_annotated') else post.like_count,
        'comments': post.comment_count_annotated if hasattr(post, 'comment_count_annotated') else post.comments.count(),
        'reposts': post.repost_count_annotated if hasattr(post, 'repost_count_annotated') else post.repost_count,
        'comment_preview': (ctx.get('comment_previews') or {}).get(post.pk, []),
        'is_liked': (
            post.pk in liked
            or bool(
                post.repost_of_id
                and post.repost_of_id != post.pk
                and post.repost_of_id in liked
            )
        ),
        'is_reposted': post.pk in reposted,
        'is_own': post.author_id == user.id,
        'allow_downloads': bool(getattr(source, 'allow_downloads', True)),
        'docs': bool(source.docs), 'audio': bool(source.audio),
        'audio_metadata': audio_meta,
        'shared_document': bool(source.shared_document),
        'images': [{
                    'id': str(image.pk),
                    'url': _media_url(post, 'image', image.pk, _served_image_field(image)),
                    'srcset': _image_srcset(post, image),
                    'full_url': _image_full_url(post, image),
                    'likes': image_stats.get(image.pk, (0, 0, False))[0],
                    'comments': image_stats.get(image.pk, (0, 0, False))[1],
                    'viewer_has_liked': image_stats.get(image.pk, (0, 0, False))[2]}
                   for image in images],
        'thumbnail': _media_url(post, 'thumbnail', field=source.thumbnail) if source.thumbnail else None,
        'video': {'url': _media_url(post, 'video', field=source.get_video_for_feed) if source.video_status == Post.VIDEO_STATUS_READY and source.get_video_for_feed else None,
                  'hls': hls,
                  'poster': _media_url(post, 'poster', field=source.video_poster) if source.video_poster else None,
                  'status': source.video_status, 'duration': source.video_duration,
                  'width': source.video_width, 'height': source.video_height, 'is_reel': source.is_reel} if source.video else None,
        'link': {'url': preview.url, 'title': preview.title, 'description': preview.description,
                 'site_name': preview.site_name, 'domain': preview.domain,
                 'image': _media_url(post, 'link', field=preview.image) if preview.image else None} if preview else None,
        'gradient_class': source.gradient_class, 'has_signature': source.has_signature,
        'custom_gradient_text': source.custom_gradient_text,
        'custom_gradient_color1': source.custom_gradient_color1,
        'custom_gradient_color2': source.custom_gradient_color2,
        'custom_gradient_text_color': source.custom_gradient_text_color,
        'is_gradient': gradient,
        'repost': _repost_banner(user, post, following_ids=following_ids),
    }


@require_GET
def home_feed(request):
    denied = _auth_gate(request)
    if denied is not None:
        return denied

    # VREG-03 B2 — dedicated reel stream params (all optional, backward
    # compatible):
    #   post=<share_id>  → single-post lookup for /reels/:id direct load.
    #   media=video      → video-only filtered stream (own or repost source
    #                      video READY), same ranked ordering + cursor.
    #   after=<share_id> → continue the stream strictly after that post's
    #                      ranked position (refresh recovery for reels).
    single_share = request.GET.get('post')
    media = request.GET.get('media')
    after_share = request.GET.get('after')

    if single_share:
        post = visible_posts_for(request.user).filter(
            share_id=single_share).select_related('author', 'link_preview').first()
        if post is None:
            return _error('not_found', 'Post is unavailable.', status=404)
        ctx = _feed_context(request.user, [post])
        return _json({'version': 1, 'account_id': str(request.user.pk),
                      'results': [serialize_post(request.user, post, ctx)],
                      'next_cursor': None, 'has_more': False})

    cursor = request.GET.get('cursor')
    if cursor:
        try:
            parsed = decode_cursor(cursor) if len(cursor) <= 256 else None
            valid = parsed and math.isfinite(parsed['engagement_score'])
        except (ValueError, OverflowError, OSError):
            valid = False
        if not valid:
            return _error('invalid_cursor', 'The feed cursor is invalid. Refresh the feed.', status=400)

    after_post = None
    if after_share:
        after_post = visible_posts_for(request.user).filter(
            share_id=after_share).first()
        if after_post is None:
            return _error('not_found', 'Post is unavailable.', status=404)
        if cursor:
            return _error('invalid_cursor',
                          'after and cursor are mutually exclusive.', status=400)

    page = get_ranked_feed(
        request.user, cursor=cursor, limit=10,
        media='video' if media == 'video' else None,
        after_post=after_post,
    )
    reels = []
    if not cursor and not after_share and media != 'video':
        try:
            reels = get_reels_carousel(request.user, limit=8, offset=0)
        except Exception:
            logger.exception('react feed: reels carousel failed')
    # One batched context for the whole page: repost sources, viewer flags,
    # image engagement counts and repost-header inputs are resolved in a
    # fixed number of queries instead of per post.
    ctx = _feed_context(request.user, list(page['posts']) + list(reels))
    return _json({'version': 1, 'account_id': str(request.user.pk),
                  'results': [serialize_post(request.user, post, ctx) for post in page['posts']],
                  'reels_carousel': [serialize_post(request.user, reel, ctx) for reel in reels],
                  'next_cursor': page['next_cursor'], 'has_more': page['has_more']})


HLS_ASSET = re.compile(r'^(?:master\.m3u8|\d{3,4}p/(?:index\.m3u8|seg\d{5}\.ts))$')


@require_GET
def home_hls(request, share_id, asset_path):
    """Serve only the authorized HLS playlist and segments for a visible post."""
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    post = visible_posts_for(request.user).filter(share_id=share_id).first()
    if post is None:
        return _error('not_found', 'Media is unavailable.', status=404)
    source = _source(request.user, post)
    playlist = (source.hls_playlist or '').replace('\\', '/') if source else ''
    if not playlist or playlist.startswith(('http://', 'https://')):
        return _error('not_found', 'Media is unavailable.', status=404)
    if not HLS_ASSET.fullmatch(asset_path):
        return _error('not_found', 'Media is unavailable.', status=404)
    base = posixpath.dirname(playlist)
    name = posixpath.normpath(posixpath.join(base, asset_path))
    if not base or not name.startswith(base + '/'):
        return _error('not_found', 'Media is unavailable.', status=404)
    mime = 'application/vnd.apple.mpegurl' if asset_path.endswith('.m3u8') else 'video/mp2t'
    # VMS-04E-FINAL: restricted posts keep their HLS tree only in the
    # private bucket — authorized reads resolve it there instead of
    # requiring a public copy.
    from posts.services.media_storage import read_storage_for
    return protected_file(
        request,
        SimpleNamespace(name=name, storage=None),
        mime=mime,
        storage=read_storage_for(source),
    )


@require_GET
def user_avatar(request, user_id):
    """Authorized profile-picture transport for comment authors and similar."""
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    from django.contrib.auth import get_user_model
    user = get_user_model().objects.filter(pk=user_id).only('profile_pic').first()
    if user is None:
        return _error('not_found', 'Media is unavailable.', status=404)
    # Avatars are content-versioned via ?v= on the URL; a private browser
    # cache is safe (per-device, Cookie-varying) and eliminates repeat hits.
    return protected_file(
        request, user.profile_pic,
        cache_control='private, max-age=86400',
    )


@require_GET
def user_cover(request, user_id):
    """Authorized profile-cover transport (VPERF-01C).

    Same contract as ``user_avatar``: custom covers resolve through this
    versioned endpoint instead of raw ``cover_photo.url``, which emits a
    CDN URL whose bucket prefix does not match the objects' real location.
    """
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    from django.contrib.auth import get_user_model
    user = get_user_model().objects.filter(pk=user_id).only('cover_photo').first()
    if user is None or not user.cover_photo:
        return _error('not_found', 'Media is unavailable.', status=404)
    return protected_file(
        request, user.cover_photo,
        cache_control='private, max-age=86400',
    )


@require_GET
def home_media(request, share_id, kind, index):
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    post = visible_posts_for(request.user).select_related('author', 'link_preview').filter(share_id=share_id).first()
    if post is None:
        return _error('not_found', 'Media is unavailable.', status=404)
    source = _source(request.user, post)
    if source is None:
        return _error('not_found', 'Media is unavailable.', status=404)
    # VPERF-D5: ?variant=400|800|full selects an explicit derivative; a
    # missing derivative falls back to the default served field.
    variant = request.GET.get('variant')
    image = source.images.filter(pk=index).first() if kind == 'image' else None
    field = _media_field(source, kind, index, image=image)
    explicit = _image_variant_field(image, variant) if variant else None
    if explicit is not None:
        field = explicit
    if not field:
        return _error('not_found', 'Media is unavailable.', status=404)
    # VMS-04E-FINAL: restricted posts' own media (images, poster,
    # thumbnail, video) lives only in the private bucket; authorized
    # viewers read it through the same endpoint. Author avatars and
    # link-preview images are not post media and keep legacy storage.
    from posts.services.media_storage import read_storage_for
    storage = (
        read_storage_for(source, field)
        if kind in ('image', 'poster', 'thumbnail', 'video', 'audio')
        else None
    )
    # VPERF-D4: post media revalidates conditionally — the browser stores
    # bytes privately but must revalidate (ETag → 304) so authorization is
    # re-checked on every use: deletions, visibility changes, blocks and
    # membership revocations take effect immediately. Avatars keep the
    # VPERF-01 profile-scoped private cache.
    cache_control = (
        'private, max-age=86400' if kind == 'avatar' else 'private, no-cache'
    )
    # VREG-02 WP10: audio playback needs the audio/* mime family — the
    # default allowlist only covers image/video/HLS.
    allowed_mimes = None
    if kind == 'audio':
        allowed_mimes = {
            'audio/mpeg', 'audio/mp3', 'audio/mp4', 'audio/x-m4a',
            'audio/m4a', 'audio/aac', 'audio/x-aac', 'audio/wav',
            'audio/x-wav', 'audio/wave', 'audio/ogg', 'audio/webm',
            'audio/flac', 'audio/x-flac',
        }
    return protected_file(
        request, field, storage=storage,
        cache_control=cache_control,
        allowed_mimes=allowed_mimes,
    )
