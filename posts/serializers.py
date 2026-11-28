from rest_framework import serializers
from django.db import transaction
from .models import Post, PostImage, Like, Comment, CommentLike, Report, Repost, HiddenPost, AuthorPreference, SharedPost
from django.contrib.auth import get_user_model
from .tasks import generate_post_thumbnail, generate_video_poster, process_large_video
import logging
import os

logger = logging.getLogger(__name__)

from messaging.serializers import LinkPreviewSerializer
from groups.serializers import GroupSerializer, UserMinimalSerializer
from courses.models import Course, Unit
from notifications.models import NotificationObject
from notifications.notifications.registry import NotificationTypes, NotificationCategories


class CourseSerializer(serializers.ModelSerializer):
    class Meta:
        model = Course
        fields = ['id', 'name']


class UnitSerializer(serializers.ModelSerializer):
    class Meta:
        model = Unit
        fields = ['id', 'name']


class PostSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="share_id", read_only=True)
    author = UserMinimalSerializer(read_only=True)
    group = GroupSerializer(read_only=True)
    course = CourseSerializer(read_only=True)
    unit = UnitSerializer(read_only=True)
    like_count = serializers.ReadOnlyField()
    is_liked = serializers.SerializerMethodField()
    repost_count = serializers.ReadOnlyField()
    is_reposted = serializers.SerializerMethodField()
    repost_of = serializers.PrimaryKeyRelatedField(read_only=True)
    post_id = serializers.IntegerField(source="id", read_only=True)
    share_id = serializers.UUIDField(read_only=True)
    video_status = serializers.CharField(read_only=True)
    video_duration = serializers.IntegerField(read_only=True)
    video_width = serializers.IntegerField(read_only=True)
    video_height = serializers.IntegerField(read_only=True)
    is_reel = serializers.BooleanField(read_only=True)
    hls_playlist = serializers.CharField(read_only=True)
    link_preview = LinkPreviewSerializer(read_only=True)

    class Meta:
        model = Post
        fields = [
            'id', 'post_id', 'share_id', 'author', 'group', 'course', 'unit', 'content',
            'visibility',
            'video', 'docs', 'audio', 'audio_title', 'gradient_class', 'has_signature', 'allow_downloads',
            'video_status', 'video_duration', 'video_width', 'video_height', 'is_reel', 'hls_playlist',
            'link_preview',
            'created_at', 'updated_at', 'like_count', 'is_liked',
            'repost_count', 'is_reposted', 'repost_of'
        ]
        read_only_fields = [
            'author', 'created_at', 'updated_at', 'post_id', 'share_id',
            'video_status', 'video_duration', 'video_width', 'video_height', 'is_reel', 'hls_playlist'
        ]

    def get_is_liked(self, obj):
        request = self.context.get('request')
        if request and request.user.is_authenticated:
            return obj.is_liked_by(request.user)
        return False

    def get_is_reposted(self, obj):
        request = self.context.get('request')
        if request and request.user.is_authenticated:
            return obj.is_reposted_by(request.user)
        return False

    def create(self, validated_data):
        request = self.context['request']
        group = validated_data.get('group')
        
        # Check if user is approved member of the group
        if group:
            from groups.models import Membership, MembershipStatus
            try:
                membership = Membership.objects.get(
                    user=request.user,
                    group=group,
                    status=MembershipStatus.APPROVED
                )
            except Membership.DoesNotExist:
                raise serializers.ValidationError(
                    "You must be an approved member to post in this group."
                )
        
        validated_data['visibility'] = request.user.post_privacy
        validated_data['visibility'] = request.user.post_privacy
        post = Post.objects.create(author=request.user, **validated_data)
        return post


class PostCreateSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="share_id", read_only=True)
    post_id = serializers.IntegerField(source="id", read_only=True)
    share_id = serializers.UUIDField(read_only=True)
    video_status = serializers.CharField(read_only=True)
    """Serializer for creating posts"""
    images = serializers.ListField(
        child=serializers.ImageField(),
        required=False,
        write_only=True
    )
    custom_gradient_text = serializers.CharField(required=False, allow_blank=True, allow_null=True, max_length=100)
    custom_gradient_color1 = serializers.CharField(required=False, allow_blank=True, allow_null=True, max_length=7)
    custom_gradient_color2 = serializers.CharField(required=False, allow_blank=True, allow_null=True, max_length=7)
    # Video metadata is server-derived; browser/container metadata is advisory only.
    video_width = serializers.IntegerField(read_only=True)
    video_height = serializers.IntegerField(read_only=True)
    video_duration = serializers.IntegerField(read_only=True)
    video_poster = serializers.ImageField(required=False, allow_null=True)

    class Meta:
        model = Post
        fields = [
            'id', 'post_id', 'share_id', 'author', 'group', 'course', 'unit', 'content',
            'visibility',
            'images', 'video', 'docs', 'audio', 'audio_start', 'audio_end', 'audio_title',
            'gradient_class', 'has_signature', 'allow_downloads',
            'video_status', 'video_width', 'video_height', 'video_duration', 'video_poster',
            'custom_gradient_text', 'custom_gradient_color1', 'custom_gradient_color2', 'custom_gradient_text_color'
        ]
        read_only_fields = ['id', 'post_id', 'share_id', 'video_status', 'author', 'visibility']

    def validate_content(self, value):
        if value and len(value) > 2500:
            raise serializers.ValidationError(
                "Post content cannot exceed 2500 characters."
            )
        return value

    def validate_group(self, value):
        request = self.context['request']
        if value:
            from groups.models import Membership, MembershipStatus
            try:
                Membership.objects.get(
                    user=request.user,
                    group=value,
                    status=MembershipStatus.APPROVED
                )
            except Membership.DoesNotExist:
                raise serializers.ValidationError(
                    "You must be an approved member to post in this group."
                )
        return value

    def validate(self, attrs):
        # Ensure post has at least some content
        has_content = bool(attrs.get('content'))
        has_images = bool(attrs.get('images'))
        has_video = bool(attrs.get('video'))
        has_docs = bool(attrs.get('docs'))
        has_audio = bool(attrs.get('audio'))
        
        if not (has_content or has_images or has_video or has_docs or has_audio):
            raise serializers.ValidationError(
                "Post must have at least text content, images, video, documents, or audio."
            )
        return attrs

    def to_internal_value(self, data):
        for key in ('video', 'docs', 'audio'):
            file_obj = data.get(key)
            if hasattr(file_obj, 'name') and file_obj.name and len(file_obj.name) > 200:
                name, ext = os.path.splitext(file_obj.name)
                file_obj.name = f"{name[:180]}{ext}"
        if hasattr(data, 'getlist'):
            for img in data.getlist('images'):
                if hasattr(img, 'name') and img.name and len(img.name) > 200:
                    name, ext = os.path.splitext(img.name)
                    img.name = f"{name[:180]}{ext}"
        return super().to_internal_value(data)

    def create(self, validated_data):
        import logging
        logger = logging.getLogger(__name__)
        logger.info('[PostCreateSerializer] Starting post creation with validated_data: %s', validated_data)

        images_data = validated_data.pop('images', [])

        # Every upload starts unclassified. Only ffprobe against the stored
        # upload can populate these values and determine whether it is a reel.
        has_video_upload = bool(validated_data.get('video'))
        validated_data.pop('video_width', None)
        validated_data.pop('video_height', None)
        validated_data.pop('video_duration', None)
        validated_data['video_width'] = None
        validated_data['video_height'] = None
        validated_data['video_duration'] = None

        has_media = bool(images_data or validated_data.get('video') or validated_data.get('docs') or validated_data.get('audio'))
        if has_media:
            validated_data['gradient_class'] = 'none'
            logger.info('[PostCreateSerializer] Has media, setting gradient_class to none')

        # Validate gradient_class is a valid choice
        from posts.models import GRADIENT_CHOICES
        gradient_choices = [choice[0] for choice in GRADIENT_CHOICES]
        if validated_data.get('gradient_class') not in gradient_choices:
            validated_data['gradient_class'] = 'grad-ocean'  # Default fallback
            logger.warning('[PostCreateSerializer] Invalid gradient_class, defaulting to grad-ocean')

        # Handle custom gradient fields - keep empty strings as empty strings, only convert to None if not provided
        if 'custom_gradient_text' in validated_data:
            validated_data['custom_gradient_text'] = validated_data['custom_gradient_text'] if validated_data['custom_gradient_text'] else None
        if 'custom_gradient_color1' in validated_data:
            validated_data['custom_gradient_color1'] = validated_data['custom_gradient_color1'] if validated_data['custom_gradient_color1'] else None
        if 'custom_gradient_color2' in validated_data:
            validated_data['custom_gradient_color2'] = validated_data['custom_gradient_color2'] if validated_data['custom_gradient_color2'] else None
        if 'custom_gradient_text_color' in validated_data:
            validated_data['custom_gradient_text_color'] = validated_data['custom_gradient_text_color'] if validated_data['custom_gradient_text_color'] else None

        logger.info('[PostCreateSerializer] Custom gradient fields - text: %s, color1: %s, color2: %s, text_color: %s',
                    validated_data.get('custom_gradient_text'),
                    validated_data.get('custom_gradient_color1'),
                    validated_data.get('custom_gradient_color2'),
                    validated_data.get('custom_gradient_text_color'))
        logger.info('[PostCreateSerializer] All validated_data keys: %s', list(validated_data.keys()))

        request = self.context.get('request')
        author = validated_data.get('author') or (request.user if request else None)

        if author:
            validated_data['visibility'] = author.post_privacy
            validated_data['course'] = getattr(author, 'course', None)
            validated_data['author'] = author
        else:
            logger.error('[PostCreateSerializer] No author found in request or validated_data')
            raise serializers.ValidationError("Author is required to create a post")

        logger.info('[PostCreateSerializer] Creating post with final validated_data')
        post = Post.objects.create(**validated_data)
        logger.info('[PostCreateSerializer] Post created successfully with ID: %s', post.id)
        if has_video_upload:
            logging.getLogger('posts.video_processing').info(
                'VIDEO_UPLOAD_STORED post_id=%s dimensions_reset=true', post.id,
            )

        if post.unit:
            post.course = post.unit.course
            post.save(update_fields=['course'])

        from posts.models import PostImage
        for idx, image_data in enumerate(images_data[:15]):
            PostImage.objects.create(post=post, image=image_data, order=idx)

        logger.info('[PostCreateSerializer] Created %s PostImage objects', len(images_data[:15]))

        # Handle docs upload - integrate with document repo (aligned with document repo pipeline)
        docs_file = validated_data.get('docs')
        if docs_file and author:
            # VPS-02/B2: shared document-repository integration — identical
            # behavior on /api/posts/ and the resumable uploads path.
            from posts.services.post_documents import integrate_post_document
            integrate_post_document(post, author, docs_file)

        if author:
            try:
                from users.services.feed_service import invalidate_home_feed_context
                invalidate_home_feed_context(author.id)
            except Exception:
                pass
        if has_video_upload:
            from posts.services.feed_service import invalidate_reels_carousel_cache
            invalidate_reels_carousel_cache()
                

        # Trigger thumbnail generation for gradient/text posts
        if not post.images.exists() and not post.video and not post.shared_document:
            logger.info('[PostCreateSerializer] Triggering thumbnail generation for post %s', post.id)
            generate_post_thumbnail.delay(post.id)
        
        # Trigger HLS transcoding + poster generation for video posts.
        # process_large_video handles: ffprobe → 360p/480p/720p renditions →
        # master.m3u8 → video_status/hls_playlist/video_duration update →
        # real-time progress events over Channels (feed_{user_id} group).
        if post.video:
            # Synchronously ensure video_width and video_height are populated before responding
            # so the initial feed load immediately resolves post.is_reel correctly.
            try:
                from posts.utils.video_probe import probe_video_metadata
                from posts.services.feed_service import invalidate_reels_carousel_cache
                video_logger = logging.getLogger('posts.video_processing')
                duration, src_width, src_height = probe_video_metadata(post.video)
                update_dims = {}
                if src_width and src_height:
                    post.video_width = src_width
                    post.video_height = src_height
                    update_dims['video_width'] = src_width
                    update_dims['video_height'] = src_height
                if duration:
                    post.video_duration = int(duration)
                    update_dims['video_duration'] = int(duration)
                if update_dims:
                    post.save(update_fields=list(update_dims.keys()))
                    invalidate_reels_carousel_cache()
                    video_logger.info(
                        'VIDEO_DIMENSIONS_SAVED post_id=%s width=%s height=%s duration=%s is_reel=%s source=upload_probe',
                        post.id, post.video_width, post.video_height,
                        post.video_duration, post.is_reel,
                    )
                else:
                    video_logger.warning(
                        'VIDEO_DIMENSIONS_MISSING post_id=%s probe returned no usable dimensions; worker will retry',
                        post.id,
                    )
            except Exception:
                logging.getLogger('posts.video_processing').exception(
                    'VIDEO_PROBE_FAILED post_id=%s source=upload_probe', post.id,
                )

            # Synchronously generate poster if missing so ambient blur in reelcard renders immediately
            if not post.video_poster:
                try:
                    from posts.utils.video_probe import generate_fast_video_poster
                    poster_name, poster_file = generate_fast_video_poster(post.video)
                    if poster_name and poster_file:
                        post.video_poster.save(poster_name, poster_file, save=True)
                        logger.info('[PostCreateSerializer] Synchronously generated poster for post %s', post.id)
                except Exception as poster_err:
                    logger.warning('[PostCreateSerializer] Synchronous poster generation failed: %s', poster_err)

            video_logger = logging.getLogger('posts.video_processing')
            video_logger.info('VIDEO_TASK_ENQUEUE_ATTEMPT post_id=%s task=process_large_video', post.id)
            try:
                # VPS-02/B5: dispatch only after the post row is committed so
                # a worker can never observe (or lose) an uncommitted post.
                transaction.on_commit(lambda pid=post.id: process_large_video.delay(pid))
                video_logger.info('VIDEO_TASK_ENQUEUED post_id=%s (on_commit)', post.id)
            except Exception:
                video_logger.exception('VIDEO_TASK_ENQUEUE_FAILED post_id=%s', post.id)
                raise
            if not post.video_poster:
                transaction.on_commit(lambda pid=post.id: generate_video_poster.delay(pid))

        # VPS-02/B4: server-side audio segment trim when a window was sent.
        if post.audio and (post.audio_start is not None or post.audio_end is not None):
            try:
                from posts.tasks import process_audio
                transaction.on_commit(lambda pid=post.id: process_audio.delay(pid))
            except Exception:
                logger.warning('[PostCreateSerializer] audio task dispatch failed for post %s', post.id)

        # Generate link preview if content contains URLs
        if post.content:
            try:
                from posts.tasks import generate_post_link_preview_task
                generate_post_link_preview_task.delay(post.id)
            except Exception:
                try:
                    from messaging.services.link_preview_service import LinkPreviewService
                    LinkPreviewService.generate_preview_for_post(post)
                except Exception as lp_err:
                    logger.warning('[PostCreateSerializer] Link preview generation failed: %s', lp_err)

        return post


class PostUpdateSerializer(serializers.ModelSerializer):
    """Serializer for updating posts"""
    class Meta:
        model = Post
        fields = ['content', 'video', 'docs', 'audio', 'gradient_class', 'has_signature', 'allow_downloads']

    def to_internal_value(self, data):
        for key in ('video', 'docs', 'audio'):
            file_obj = data.get(key)
            if hasattr(file_obj, 'name') and file_obj.name and len(file_obj.name) > 200:
                name, ext = os.path.splitext(file_obj.name)
                file_obj.name = f"{name[:180]}{ext}"
        return super().to_internal_value(data)

    def update(self, instance, validated_data):
        post = super().update(instance, validated_data)
        if 'content' in validated_data and post.content:
            try:
                from posts.tasks import generate_post_link_preview_task
                generate_post_link_preview_task.delay(post.id)
            except Exception:
                try:
                    from messaging.services.link_preview_service import LinkPreviewService
                    LinkPreviewService.generate_preview_for_post(post)
                except Exception as lp_err:
                    logger.warning('[PostUpdateSerializer] Link preview generation failed: %s', lp_err)
        return post


class CommentSerializer(serializers.ModelSerializer):
    author = UserMinimalSerializer(read_only=True)
    like_count = serializers.SerializerMethodField()
    is_liked = serializers.SerializerMethodField()
    reply_count = serializers.ReadOnlyField()
    parent_comment_id = serializers.ReadOnlyField(source='parent_comment.id')
    attachment_url = serializers.SerializerMethodField()

    class Meta:
        model = Comment
        fields = [
            'id', 'author', 'content', 'created_at', 'like_count', 'is_liked',
            'reply_count', 'parent_comment_id', 'attachment_type', 'attachment_url', 'attachment_meta'
        ]
        read_only_fields = ['author', 'created_at']

    def get_like_count(self, obj):
        return obj.likes.count()

    def get_is_liked(self, obj):
        request = self.context.get('request')
        if request and request.user.is_authenticated:
            return obj.is_liked_by(request.user)
        return False

    def get_attachment_url(self, obj):
        return obj.media_url or ''


class CommentCreateSerializer(serializers.ModelSerializer):
    """Serializer for creating comments"""
    class Meta:
        model = Comment
        fields = ['post', 'content', 'parent_comment', 'attachment_type', 'attachment_image', 'attachment_url', 'attachment_meta']
        extra_kwargs = {
            'content': {'required': False, 'allow_blank': True},
            'parent_comment': {'required': False, 'allow_null': True},
            'attachment_type': {'required': False},
            'attachment_image': {'required': False, 'allow_null': True},
            'attachment_url': {'required': False, 'allow_blank': True},
            'attachment_meta': {'required': False},
        }

    def validate(self, attrs):
        content = (attrs.get('content') or '').strip()
        att_type = attrs.get('attachment_type', Comment.ATTACHMENT_NONE)
        att_img = attrs.get('attachment_image')
        att_url = attrs.get('attachment_url')
        if not content and att_type == Comment.ATTACHMENT_NONE and not att_img and not att_url:
            raise serializers.ValidationError("Comment must contain either text or an attachment.")
        return attrs

    def validate_post(self, value):
        request = self.context['request']
        if value.group:
            from groups.models import Membership, MembershipStatus
            try:
                membership = Membership.objects.get(
                    user=request.user,
                    group=value.group,
                    status=MembershipStatus.APPROVED
                )
            except Membership.DoesNotExist:
                raise serializers.ValidationError(
                    "You must be an approved member to comment on posts in this group."
                )
        return value

    def create(self, validated_data):
        from posts.services.comment_service import add_comment_to_post
        request = self.context['request']
        post = validated_data.pop('post')
        parent = validated_data.pop('parent_comment', None)
        content = validated_data.pop('content', '')
        attachment_type = validated_data.pop('attachment_type', Comment.ATTACHMENT_NONE)
        attachment_image = validated_data.pop('attachment_image', None)
        attachment_url = validated_data.pop('attachment_url', '')
        attachment_meta = validated_data.pop('attachment_meta', {})

        comment = add_comment_to_post(
            post=post,
            author=request.user,
            content=content,
            parent_comment=parent,
            attachment_type=attachment_type,
            attachment_image=attachment_image,
            attachment_url=attachment_url,
            attachment_meta=attachment_meta
        )
        return comment


class UserStickerSerializer(serializers.ModelSerializer):
    class Meta:
        from posts.models import UserSticker
        model = UserSticker
        fields = ['id', 'image', 'name', 'created_at']
        read_only_fields = ['id', 'created_at']


class ReportSerializer(serializers.ModelSerializer):
    reporter = UserMinimalSerializer(read_only=True)
    post = serializers.PrimaryKeyRelatedField(read_only=True)

    class Meta:
        model = Report
        fields = ['id', 'reporter', 'post', 'reason', 'created_at']
        read_only_fields = ['reporter', 'created_at']

    def create(self, validated_data):
        request = self.context['request']
        reporter = validated_data.pop('reporter', request.user)
        report = Report.objects.create(reporter=reporter, **validated_data)
        return report


class ReportCreateSerializer(serializers.ModelSerializer):
    """Serializer for creating reports"""
    class Meta:
        model = Report
        fields = ['post', 'reason', 'description']

    post = serializers.SlugRelatedField(slug_field='share_id', queryset=Post.objects.all())

    def validate(self, attrs):
        from users.services.privacy import visible_posts_for
        request = self.context['request']
        post = attrs['post']
        if not visible_posts_for(request.user, Post.objects.filter(pk=post.pk)).exists():
            raise serializers.ValidationError({'post': 'You cannot report a post you cannot view.'})
        return attrs

    def validate_post(self, value):
        request = self.context['request']
        # Check if user already reported this post
        if Report.objects.filter(reporter=request.user, post=value).exists():
            raise serializers.ValidationError("You have already reported this post.")
        return value

    def create(self, validated_data):
        request = self.context['request']
        report = Report.objects.create(reporter=request.user, **validated_data)
        return report


class LikeSerializer(serializers.ModelSerializer):
    class Meta:
        model = Like
        fields = ['id', 'user', 'post', 'created_at']
        read_only_fields = ['user', 'created_at']


class RepostSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="share_id", read_only=True)
    original_post = PostSerializer(read_only=True)
    reposter = UserMinimalSerializer(read_only=True)
    group = GroupSerializer(read_only=True)
    post_count = serializers.ReadOnlyField(source='original_post.like_count')

    class Meta:
        model = Repost
        fields = ['id', 'original_post', 'reposter', 'group', 'content', 'created_at', 'post_count']
        read_only_fields = ['reposter', 'created_at']


class RepostCreateSerializer(serializers.ModelSerializer):
    """Serializer for creating reposts"""
    class Meta:
        model = Repost
        fields = ['original_post', 'group', 'content']

    def validate_original_post(self, value):
        request = self.context['request']
        if value.author == request.user:
            raise serializers.ValidationError("You cannot repost your own post.")
        return value

    def validate_group(self, value):
        request = self.context['request']
        if value:
            from groups.models import Membership, MembershipStatus
            try:
                membership = Membership.objects.get(
                    user=request.user,
                    group=value,
                    status=MembershipStatus.APPROVED
                )
            except Membership.DoesNotExist:
                raise serializers.ValidationError(
                    "You must be an approved member to repost to this group."
                )
        return value

    def create(self, validated_data):
        request = self.context['request']
        original_post = validated_data['original_post']
        group = validated_data.get('group')
        
        # Check if already reposted
        if Repost.objects.filter(
            original_post=original_post,
            reposter=request.user,
            group=group
        ).exists():
            raise serializers.ValidationError("You have already reposted this post.")
        
        import logging
        logger = logging.getLogger(__name__)
        logger.info(f'[RepostCreateSerializer] Creating repost by {request.user.username} for post {original_post.id}')
        
        repost = Repost.objects.create(reposter=request.user, **validated_data)
        
        logger.info(f'[RepostCreateSerializer] Repost created with ID {repost.id}')
        
        # Emit event directly for notification
        from notifications.events import publish_event, EventTypes, EventSources, EventActions
        
        # Get thumbnail URL for notification preview
        thumbnail_url = None
        if original_post.thumbnail:
            thumbnail_url = original_post.thumbnail.url
        elif original_post.images.exists():
            thumbnail_url = original_post.images.first().get_thumbnail_url('400')
        elif original_post.video_poster:
            thumbnail_url = original_post.video_poster.url
        elif original_post.shared_document:
            try:
                from documents.models import DocumentFile
                if original_post.shared_document.latest_version:
                    first_file = original_post.shared_document.latest_version.files.first()
                    if first_file and first_file.preview_path:
                        thumbnail_url = f"/media/{first_file.preview_path}"
            except:
                pass
        
        logger.info(f'[RepostCreateSerializer] Publishing repost notification event')
        
        publish_event(
            event_type=EventTypes.POSTS_POST_REPOSTED.value,
            source=EventSources.POSTS.value,
            action=EventActions.SHARED.value,
            actor=request.user,
            target_type='Post',
            target_id=str(original_post.id),
            context_type='GROUP' if group else None,
            context_id=str(group.id) if group else None,
            metadata={
                'actor_username': request.user.username,
                'original_post_author_id': original_post.author.id,
                'original_post_author_username': original_post.author.username,
                'repost_content': validated_data.get('content', '')[:100] if validated_data.get('content') else None,
                'thumbnail_url': thumbnail_url,
                'resource_type': 'POST',
                'post_content': original_post.content[:100] if original_post.content else '',
            }
        )
        
        logger.info(f'[RepostCreateSerializer] Repost notification event published')
        
        return repost


class HiddenPostSerializer(serializers.ModelSerializer):
    user = UserMinimalSerializer(read_only=True)
    post = PostSerializer(read_only=True)

    class Meta:
        model = HiddenPost
        fields = ['id', 'user', 'post', 'created_at']
        read_only_fields = ['user', 'created_at']


class HiddenPostCreateSerializer(serializers.ModelSerializer):
    """Serializer for hiding posts"""
    class Meta:
        model = HiddenPost
        fields = ['post']

    def create(self, validated_data):
        request = self.context['request']
        post = validated_data['post']
        
        # Check if already hidden
        if HiddenPost.objects.filter(user=request.user, post=post).exists():
            raise serializers.ValidationError("You have already hidden this post.")
        
        hidden_post = HiddenPost.objects.create(user=request.user, **validated_data)
        return hidden_post


class AuthorPreferenceSerializer(serializers.ModelSerializer):
    user = UserMinimalSerializer(read_only=True)
    author = UserMinimalSerializer(read_only=True)

    class Meta:
        model = AuthorPreference
        fields = ['id', 'user', 'author', 'preference', 'created_at', 'updated_at']
        read_only_fields = ['user', 'created_at', 'updated_at']


class AuthorPreferenceCreateSerializer(serializers.ModelSerializer):
    """Serializer for setting author preferences"""
    class Meta:
        model = AuthorPreference
        fields = ['author', 'preference']

    def validate_author(self, value):
        request = self.context['request']
        if value == request.user:
            raise serializers.ValidationError("You cannot set preferences for yourself.")
        return value

    def create(self, validated_data):
        request = self.context['request']
        from posts.services.author_preference_service import set_author_preference
        return set_author_preference(
            request.user,
            validated_data['author'],
            validated_data['preference'],
        )


class SharedPostSerializer(serializers.ModelSerializer):
    original_post = PostSerializer(read_only=True)
    sharer = UserMinimalSerializer(read_only=True)
    shared_to = UserMinimalSerializer(read_only=True)
    shared_to_group = GroupSerializer(read_only=True)

    class Meta:
        model = SharedPost
        fields = ['id', 'original_post', 'sharer', 'shared_to', 'shared_to_group', 'message', 'created_at', 'is_viewed']
        read_only_fields = ['sharer', 'created_at', 'is_viewed']


class SharedPostCreateSerializer(serializers.ModelSerializer):
    """Serializer for sharing posts to users or groups"""
    class Meta:
        model = SharedPost
        fields = ['original_post', 'shared_to', 'shared_to_group', 'message']

    def validate(self, attrs):
        request = self.context['request']
        shared_to = attrs.get('shared_to')
        shared_to_group = attrs.get('shared_to_group')
        
        # Ensure either user or group is provided, but not both
        if not shared_to and not shared_to_group:
            raise serializers.ValidationError("You must share to either a user or a group.")
        if shared_to and shared_to_group:
            raise serializers.ValidationError("You can only share to either a user or a group, not both.")
        
        return attrs

    def validate_original_post(self, value):
        request = self.context['request']
        # Check if user can view the post
        if value.group:
            from groups.models import Membership, MembershipStatus
            try:
                Membership.objects.get(
                    user=request.user,
                    group=value.group,
                    status=MembershipStatus.APPROVED
                )
            except Membership.DoesNotExist:
                raise serializers.ValidationError("You cannot share posts from groups you're not a member of.")
        return value

    def validate_shared_to(self, value):
        request = self.context['request']
        if value == request.user:
            raise serializers.ValidationError("You cannot share posts to yourself.")
        return value

    def validate_shared_to_group(self, value):
        request = self.context['request']
        from groups.models import Membership, MembershipStatus
        try:
            Membership.objects.get(
                user=request.user,
                group=value,
                status=MembershipStatus.APPROVED
            )
        except Membership.DoesNotExist:
            raise serializers.ValidationError("You can only share to groups you're a member of.")
        return value

    def create(self, validated_data):
        request = self.context['request']
        original_post = validated_data['original_post']
        shared_to = validated_data.get('shared_to')
        shared_to_group = validated_data.get('shared_to_group')
        
        # Check if already shared to user
        if shared_to:
            if SharedPost.objects.filter(
                original_post=original_post,
                sharer=request.user,
                shared_to=shared_to
            ).exists():
                raise serializers.ValidationError("You have already shared this post to this user.")
        
        # Check if already shared to group
        if shared_to_group:
            if SharedPost.objects.filter(
                original_post=original_post,
                sharer=request.user,
                shared_to_group=shared_to_group
            ).exists():
                raise serializers.ValidationError("You have already shared this post to this group.")
        
        shared_post = SharedPost.objects.create(sharer=request.user, **validated_data)
        return shared_post
