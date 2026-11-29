from django.urls import path, include, re_path
from rest_framework.routers import DefaultRouter
from . import react_api
from .views import (
    ConversationViewSet,
    MessageViewSet,
    MessageReactionViewSet,
    ConversationThemeViewSet,
    conversation_list,
    conversation_detail,
    search_followed_users,
    create_conversation,
    attachment_upload,
    batch_attachment_upload,
    fetch_link_metadata,
    share_post_to_conversation,
    unread_message_count,
    proxy_chat_media,
    chat_attachment_media,
    chat_attachment_thumbnail,
    chat_message_media,
    conversation_media
)

router = DefaultRouter()
router.register(r'conversations', ConversationViewSet, basename='conversation')
router.register(r'messages', MessageViewSet, basename='message')
router.register(r'reactions', MessageReactionViewSet, basename='reaction')
router.register(r'themes', ConversationThemeViewSet, basename='theme')

app_name = 'messaging'

urlpatterns = [
    path('v1/', include(router.urls)),
    # VCH-01 additive JSON contracts for the React messaging client.
    path('v1/react/conversations/', react_api.react_conversations, name='react_conversations'),
    path('v1/react/contacts/', react_api.react_contacts, name='react_contacts'),
    path('v1/react/contacts/discover/', react_api.react_contact_discovery, name='react_contact_discovery'),
    path('v1/react/presence/', react_api.react_presence_snapshot, name='react_presence_snapshot'),
    path('v1/react/conversations/<int:conversation_id>/', react_api.react_conversation_detail, name='react_conversation_detail'),
    path('v1/react/conversations/<int:conversation_id>/media/', react_api.react_conversation_media, name='react_conversation_media'),
    path('v1/react/unread-count/', react_api.react_unread_count, name='react_unread_count'),
    path('v1/react/messages/search/', react_api.react_message_search, name='react_message_search'),
    path('', conversation_list, name='conversation_list'),
    path('conversation/<int:conversation_id>/', conversation_detail, name='conversation_detail'),
    path('conversation/<int:conversation_id>/media/', conversation_media, name='conversation_media'),
    path('search-followed-users/', search_followed_users, name='search_followed_users'),
    path('create/', create_conversation, name='create_conversation'),
    path('api/attachments/upload/', attachment_upload, name='attachment_upload'),
    path('api/attachments/batch-upload/', batch_attachment_upload, name='batch_attachment_upload'),
    path('api/links/fetch-metadata/', fetch_link_metadata, name='fetch_link_metadata'),
    path('api/share-post/', share_post_to_conversation, name='share_post_to_conversation'),
    path('api/media-proxy/', proxy_chat_media, name='proxy_chat_media'),
    path('api/media/attachments/<int:attachment_id>/', chat_attachment_media, name='chat_attachment_media'),
    path('api/media/attachments/<int:attachment_id>/thumbnail/', chat_attachment_thumbnail, name='chat_attachment_thumbnail'),
    path('api/media/messages/<int:message_id>/', chat_message_media, name='chat_message_media'),
    path('unread-count/', unread_message_count, name='unread_message_count'),
]
