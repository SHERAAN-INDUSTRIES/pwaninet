"""Shared message-forwarding logic.

Used by both the chat WebSocket consumer (`forward_message` frames) and the
REST `MessageViewSet.forward` action so attachment/link metadata is copied
identically regardless of transport (VCHAT-04C-E).
"""
import logging

from ..models import Message, MessageAttachment
from ..serializers import MessageSerializer

logger = logging.getLogger(__name__)


def forward_message_to_conversation(orig_msg, user, target_conv):
    """Clone ``orig_msg`` into ``target_conv`` for ``user``.

    Returns ``(new_message, serialized_data)`` or ``(None, None)`` when the
    target conversation is not accessible. Never copies reactions, replies or
    read state — a forward is a new message authored by ``user``.
    """
    from groups.services.chat_service import accessible_conversations

    conv = accessible_conversations(user).filter(id=target_conv.id).first()
    if not conv:
        return None, None
    new_msg = Message.objects.create(
        conversation=conv,
        sender=user,
        content=orig_msg.content,
        message_type=orig_msg.message_type,
        attachment=orig_msg.attachment,
        attachment_type=orig_msg.attachment_type,
        global_caption=orig_msg.global_caption,
        link_url=orig_msg.link_url,
        link_title=orig_msg.link_title,
        link_description=orig_msg.link_description,
        link_image=orig_msg.link_image,
        link_type=orig_msg.link_type,
        link_preview=orig_msg.link_preview,
        is_forwarded=True,
        status='sent',
    )
    for att in orig_msg.attachments.all():
        MessageAttachment.objects.create(
            message=new_msg,
            file=att.file,
            file_type=att.file_type,
            caption=att.caption,
            order=att.order,
            size=att.size,
            width=att.width,
            height=att.height,
            duration=att.duration,
        )
    conv.save(update_fields=['updated_at'])
    serialized = MessageSerializer(new_msg).data
    serialized['is_forwarded'] = True
    return new_msg, serialized


def broadcast_forwarded_message(new_msg, serialized):
    """Push the forwarded message to the target room + notification pipeline."""
    from channels.layers import get_channel_layer
    from asgiref.sync import async_to_sync
    from ..services.chat_notification_service import ChatNotificationService

    channel_layer = get_channel_layer()
    if channel_layer:
        async_to_sync(channel_layer.group_send)(
            f"chat_{new_msg.conversation_id}",
            {
                'type': 'chat_message',
                'message': serialized,
                'temp_id': None,
            },
        )
    ChatNotificationService.notify_new_message(new_msg)
