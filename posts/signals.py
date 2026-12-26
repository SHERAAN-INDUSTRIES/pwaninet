"""
Signal handlers for Posts app to emit PlatformEvents for the notification engine.
"""
import logging
from django.db.models.signals import post_save, post_delete
from django.dispatch import receiver
from posts.models import Like, Comment, Repost, Post, SharedPost
from notifications.events import publish_event, EventTypes, EventSources, EventActions

logger = logging.getLogger(__name__)


@receiver(post_delete, sender=Like)
def like_deleted(sender, instance, **kwargs):
    """Emit event when a post like is removed (optional, for tracking)."""
    # Unlike events are typically not needed for notifications
    pass


@receiver(post_save, sender=Comment)
def comment_created(sender, instance, created, **kwargs):
    """Emit event when a comment is created."""
    if created:
        try:
            from recommendations.services.events import record_server_event
            record_server_event(instance.author, instance.post, 'comment')
        except Exception:
            pass
        if instance.parent_comment:
            # This is a reply
            # Get thumbnail URL for notification preview
            thumbnail_url = None
            post = instance.post
            if post.thumbnail:
                thumbnail_url = post.thumbnail.url
            elif post.images.exists():
                thumbnail_url = post.images.first().get_thumbnail_url('400')
            elif post.video_poster:
                thumbnail_url = post.video_poster.url
            elif post.shared_document:
                try:
                    from documents.models import DocumentFile
                    if post.shared_document.latest_version:
                        first_file = post.shared_document.latest_version.files.first()
                        if first_file and first_file.preview_path:
                            thumbnail_url = f"/media/{first_file.preview_path}"
                except:
                    pass
            
            publish_event(
                event_type=EventTypes.POSTS_COMMENT_REPLIED.value,
                source=EventSources.POSTS.value,
                action=EventActions.REPLIED.value,
                actor=instance.author,
                target_type='Comment',
                target_id=instance.parent_comment.id,
                context_type='POST',
                context_id=str(post.id),
                metadata={
                    'post_author_id': post.author.id,
                    'post_author_username': post.author.username,
                    'parent_comment_id': instance.parent_comment.id,
                    'parent_comment_author_id': instance.parent_comment.author.id,
                    'parent_comment_author_username': instance.parent_comment.author.username,
                    'thumbnail_url': thumbnail_url,
                    'resource_type': 'POST',
                    'post_content': post.content[:100] if post.content else '',
                    'comment_content': (instance.parent_comment.content[:50] + '...') if instance.parent_comment.content and len(instance.parent_comment.content) > 50 else (instance.parent_comment.content or ''),
                }
            )
        else:
            # This is a top-level comment
            # Get thumbnail URL for notification preview
            thumbnail_url = None
            post = instance.post
            if post.thumbnail:
                thumbnail_url = post.thumbnail.url
            elif post.images.exists():
                thumbnail_url = post.images.first().get_thumbnail_url('400')
            elif post.video_poster:
                thumbnail_url = post.video_poster.url
            elif post.shared_document:
                try:
                    from documents.models import DocumentFile
                    if post.shared_document.latest_version:
                        first_file = post.shared_document.latest_version.files.first()
                        if first_file and first_file.preview_path:
                            thumbnail_url = f"/media/{first_file.preview_path}"
                except:
                    pass
            
            publish_event(
                event_type=EventTypes.POSTS_COMMENT_CREATED.value,
                source=EventSources.POSTS.value,
                action=EventActions.COMMENTED.value,
                actor=instance.author,
                target_type='Comment',
                target_id=instance.id,
                context_type='POST',
                context_id=str(post.id),
                metadata={
                    'post_author_id': post.author.id,
                    'post_author_username': post.author.username,
                    'thumbnail_url': thumbnail_url,
                    'resource_type': 'POST',
                    'post_content': post.content[:100] if post.content else '',
                    'comment_content': (instance.content[:50] + '...') if instance.content and len(instance.content) > 50 else (instance.content or ''),
                    'target_id': str(instance.id),
                }
            )


@receiver(post_save, sender=Repost)
def repost_created(sender, instance, created, **kwargs):
    """Emit event when a post is reposted via Repost model."""
    logger.info(f'[repost_created] Signal triggered, created={created}, reposter={instance.reposter.username}')
    
    if created:
        try:
            from recommendations.services.events import record_server_event
            record_server_event(instance.reposter, instance.original_post, 'repost')
        except Exception:
            pass
        # Get thumbnail URL for notification preview
        thumbnail_url = None
        if instance.original_post.thumbnail:
            thumbnail_url = instance.original_post.thumbnail.url
        elif instance.original_post.images.exists():
            thumbnail_url = instance.original_post.images.first().get_thumbnail_url('400')
        elif instance.original_post.video_poster:
            thumbnail_url = instance.original_post.video_poster.url
        elif instance.original_post.shared_document:
            try:
                from documents.models import DocumentFile
                if instance.original_post.shared_document.latest_version:
                    first_file = instance.original_post.shared_document.latest_version.files.first()
                    if first_file and first_file.preview_path:
                        thumbnail_url = f"/media/{first_file.preview_path}"
            except:
                pass
        
        logger.info(f'[repost_created] Publishing event for repost by {instance.reposter.username} of post {instance.original_post.id}')
        
        publish_event(
            event_type=EventTypes.POSTS_POST_REPOSTED.value,
            source=EventSources.POSTS.value,
            action=EventActions.SHARED.value,
            actor=instance.reposter,
            target_type='Post',
            target_id=str(instance.original_post.id),
            context_type='POST',
            context_id=str(instance.original_post.id),
            metadata={
                'actor_username': instance.reposter.username,
                'original_post_author_id': instance.original_post.author.id,
                'original_post_author_username': instance.original_post.author.username,
                'repost_content': instance.content[:100] if instance.content else None,
                'thumbnail_url': thumbnail_url,
                'resource_type': 'POST',
                'post_content': instance.original_post.content[:100] if instance.original_post.content else '',
                'group_id': str(instance.original_post.group.id) if instance.original_post.group else None,
            }
        )
        
        logger.info(f'[repost_created] Event published successfully')


@receiver(post_save, sender=Post)
def post_created(sender, instance, created, **kwargs):
    """Emit event when a post is created."""
    if created and not instance.repost_of:
        # This is a new post (not a repost)
        logger.info(f'[post_created] Signal triggered, created={created}, author={instance.author.username}')
        
        # Get thumbnail URL for notification preview
        thumbnail_url = None
        if instance.shared_document:
            try:
                thumbnail_url = instance.shared_document.thumbnail_url or instance.shared_document.preview_url
                if not thumbnail_url and instance.shared_document.latest_version:
                    first_file = instance.shared_document.latest_version.files.first()
                    if first_file:
                        thumbnail_url = first_file.thumbnail_url or first_file.preview_url
            except Exception:
                pass
        elif instance.thumbnail:
            try:
                thumbnail_url = instance.thumbnail.url
            except Exception:
                thumbnail_url = str(instance.thumbnail)
        elif instance.images.exists():
            thumbnail_url = instance.images.first().get_thumbnail_url('400')
        elif instance.video_poster:
            thumbnail_url = instance.video_poster.url
        
        logger.info(f'[post_created] Publishing event for new post by {instance.author.username}')
        
        metadata = {
            'actor_username': instance.author.username,
            'post_content': instance.content[:100] if instance.content else '',
            'thumbnail_url': thumbnail_url,
            'resource_type': 'POST',
            'target_type': 'Post',
            'target_id': str(instance.id),
            'group_id': str(instance.group.id) if instance.group else None,
            'group_name': instance.group.name if instance.group else None,
        }
        if instance.shared_document:
            metadata['is_document_share'] = True
            metadata['shared_document_id'] = str(instance.shared_document.id)
            metadata['document_title'] = instance.shared_document.title
        
        publish_event(
            event_type=EventTypes.POSTS_POST_CREATED.value,
            source=EventSources.POSTS.value,
            action=EventActions.CREATED.value,
            actor=instance.author,
            target_type='Post',
            target_id=str(instance.id),
            context_type='GROUP' if instance.group else 'POST',
            context_id=str(instance.group.id) if instance.group else str(instance.id),
            metadata=metadata
        )
        
        logger.info(f'[post_created] Event published successfully')
    elif created and instance.repost_of:
        # This is a repost via Post.repost_of field
        logger.info(f'[post_repost_created] Signal triggered, created={created}, reposter={instance.author.username}')
        
        original_post = instance.repost_of
        try:
            from recommendations.services.events import record_server_event
            record_server_event(instance.author, original_post, 'repost')
        except Exception:
            pass
        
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
        
        logger.info(f'[post_repost_created] Publishing event for repost by {instance.author.username} of post {original_post.id}')
        
        publish_event(
            event_type=EventTypes.POSTS_POST_REPOSTED.value,
            source=EventSources.POSTS.value,
            action=EventActions.SHARED.value,
            actor=instance.author,
            target_type='Post',
            target_id=str(original_post.id),
            context_type='POST',
            context_id=str(original_post.id),
            metadata={
                'actor_username': instance.author.username,
                'original_post_author_id': original_post.author.id,
                'original_post_author_username': original_post.author.username,
                'repost_content': instance.content[:100] if instance.content else None,
                'thumbnail_url': thumbnail_url,
                'resource_type': 'POST',
                'post_content': original_post.content[:100] if original_post.content else '',
                'group_id': str(original_post.group.id) if original_post.group else None,
            }
        )
        
        logger.info(f'[post_repost_created] Event published successfully')


@receiver(post_save, sender=SharedPost)
def shared_post_created(sender, instance, created, **kwargs):
    """VREA-01 WP-A: server-authoritative share_dm / share_external events."""
    if not created or not instance.original_post_id:
        return
    if instance.shared_to_id:
        event_type = 'share_dm'
    elif instance.shared_link:
        event_type = 'share_external'
    else:
        return
    try:
        from recommendations.services.events import record_server_event
        record_server_event(instance.sharer, instance.original_post, event_type)
    except Exception:
        pass
