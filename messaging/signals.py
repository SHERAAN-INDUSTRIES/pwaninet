"""
Django signals for chat theme image optimization.
Note: Chat message and group membership notifications are dispatched explicitly via
`messaging.services.chat_notification_service.ChatNotificationService` after all
attachments and transaction state are ready, keeping chat notifications decoupled
from the social Activity Bell (`/notifications/`).
"""

from django.db.models.signals import pre_save, post_save
from django.dispatch import receiver
from .models import ConversationTheme, MessageAttachment
from .services.image_optimizer import ImageOptimizer


@receiver(pre_save, sender=ConversationTheme)
def optimize_theme_images(sender, instance, **kwargs):
    """Optimize theme images before saving"""
    
    # Optimize light image
    if instance.light_image:
        try:
            # Generate hash for deduplication
            image_hash = ImageOptimizer.generate_image_hash(instance.light_image)
            if image_hash:
                instance.light_image_hash = image_hash
            
            # Optimize image
            optimized_image = ImageOptimizer.optimize_theme_image(instance.light_image)
            if optimized_image != instance.light_image:
                instance.light_image = optimized_image
                instance.light_image_size = optimized_image.size
            
        except Exception as e:
            print(f"Error optimizing light image: {e}")
    
    # Optimize dark image
    if instance.dark_image:
        try:
            # Generate hash for deduplication
            image_hash = ImageOptimizer.generate_image_hash(instance.dark_image)
            if image_hash:
                instance.dark_image_hash = image_hash
            
            # Optimize image
            optimized_image = ImageOptimizer.optimize_theme_image(instance.dark_image)
            if optimized_image != instance.dark_image:
                instance.dark_image = optimized_image
                instance.dark_image_size = optimized_image.size
            
        except Exception as e:
            print(f"Error optimizing dark image: {e}")



@receiver(post_save, sender=MessageAttachment)
def enqueue_attachment_thumbnail(sender, instance, created, **kwargs):
    """VCHAT-05B: proactively queue thumbnail/poster generation for new
    image/video attachments. Bounded per-attachment Celery work — never a
    bulk operation. Historical rows are covered lazily by the authorized
    thumbnail endpoint instead."""
    if not created or instance.thumbnail:
        return
    if instance.file_type not in ('image', 'video') or not instance.file:
        return
    try:
        from messaging.tasks import generate_attachment_thumbnail_task
        generate_attachment_thumbnail_task.apply_async(
            kwargs={'attachment_id': instance.id},
            queue='media_queue',
        )
    except Exception:
        # Broker unavailable (tests/dev without worker): the lazy thumbnail
        # endpoint regenerates on demand, so this is safe to ignore.
        pass
