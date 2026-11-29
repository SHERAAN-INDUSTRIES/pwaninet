"""
WebSocket consumers for real-time features.

ARCHITECTURAL RULE:
Each WebSocket consumer must have a single source of truth file.
Duplicate class names across modules are forbidden.
"""

import json
import logging
from channels.generic.websocket import AsyncWebsocketConsumer
from channels.db import database_sync_to_async
from asgiref.sync import sync_to_async
from django.contrib.auth import get_user_model
from messaging.presence import PresenceService
from messaging.presence_events import emit_online_transition, emit_offline_transition

logger = logging.getLogger(__name__)
User = get_user_model()


class NotificationConsumer(AsyncWebsocketConsumer):
    """Consumer for real-time notifications."""

    async def connect(self):
        """Handle WebSocket connection."""
        logger.debug('[NOTIFICATIONS] WebSocket connection attempt (anonymous=%s)',
                     getattr(self.scope["user"], 'is_anonymous', True))

        if self.scope["user"].is_anonymous:
            logger.debug('[NOTIFICATIONS] Closing connection - user is anonymous')
            await self.close()
            return

        self.user = self.scope["user"]
        self.user_group_name = f"notifications_{self.user.id}"
        self.connection_id = self.channel_name

        logger.debug('[NOTIFICATIONS] User %s connecting to group %s', self.user.id, self.user_group_name)

        # Accept connection first before joining groups
        try:
            await self.accept()
            logger.debug('[NOTIFICATIONS] User %s accepted connection', self.user.id)
        except Exception as e:
            logger.warning('[NOTIFICATIONS] Error accepting connection: %s', e)
            await self.close()
            return

        # Join user's notification group
        await self.channel_layer.group_add(
            self.user_group_name,
            self.channel_name
        )

        # Send current unread count on connect
        unread_count = await self.get_unread_count()
        unread_messages_count = await self.get_unread_messages_count()
        await self.send(text_data=json.dumps({
            'type': 'unread_count',
            'count': unread_count,
            'unread_messages_count': unread_messages_count,
        }))
        logger.debug('[NOTIFICATIONS] Sent initial unread count: %s (messages: %s)', unread_count, unread_messages_count)

        # VCHAT-05B: global authenticated presence (previously FROZEN FOR
        # MVP). Heartbeat-freshness model — Redis only, no DB writes here.
        was_online = await sync_to_async(PresenceService.is_user_online)(self.user.id)
        await sync_to_async(PresenceService.record_heartbeat)(
            self.user.id, self.connection_id
        )
        if not was_online:
            await emit_online_transition(self.user.id, self.user.username)

    async def disconnect(self, close_code):
        """Handle WebSocket disconnection."""
        # Leave user's notification group
        try:
            if getattr(self, 'channel_layer', None) is not None and hasattr(self, 'user_group_name'):
                await self.channel_layer.group_discard(
                    self.user_group_name,
                    self.channel_name
                )
        except Exception:
            pass

        # VCHAT-05B: drop this connection from presence tracking. Offline is
        # only emitted when no fresh-heartbeat connections remain; otherwise
        # the heartbeat TTL / reconciler owns the transition.
        user = getattr(self, 'user', None)
        try:
            if user and hasattr(user, 'id'):
                await sync_to_async(PresenceService.remove_connection)(user.id, self.channel_name)
                remaining = await sync_to_async(PresenceService.get_active_connection_count)(user.id)
                if remaining == 0:
                    await sync_to_async(PresenceService.clear_heartbeat)(user.id)
                    last_seen = await PresenceService.aget_last_seen(user.id)
                    already_notified = await sync_to_async(PresenceService.is_offline_notified)(user.id)
                    if not already_notified:
                        await sync_to_async(PresenceService.mark_offline_notified)(user.id)
                        # persist_last_seen_to_db is already async
                        # (database_sync_to_async) — awaiting it through
                        # sync_to_async raises TypeError.
                        await PresenceService.persist_last_seen_to_db(user.id)
                        await emit_offline_transition(user.id, user.username, last_seen)
        except Exception:
            logger.exception('[NOTIFICATIONS] presence disconnect handling failed')

    async def receive(self, text_data):
        """Handle incoming WebSocket messages."""
        try:
            data = json.loads(text_data)
            # Heartbeat: keep Cloudflare/proxy idle timeouts from killing idle
            # sockets AND feed presence freshness (VCHAT-05B).
            if data.get('type') in ('heartbeat', 'ping'):
                user = getattr(self, 'user', None)
                if user and hasattr(user, 'id'):
                    was_online = await sync_to_async(PresenceService.is_user_online)(user.id)
                    await sync_to_async(PresenceService.record_heartbeat)(user.id, self.channel_name)
                    if not was_online:
                        await emit_online_transition(user.id, user.username)
                await self.send(text_data=json.dumps({'type': 'pong'}))
                return
            # Echo back for now - can be extended for specific commands
            await self.send(text_data=json.dumps({
                'type': 'echo',
                'data': data
            }))
        except json.JSONDecodeError:
            logger.error(f"Invalid JSON received: {text_data}")

    async def notification(self, event):
        """Send notification to client."""
        await self.send(text_data=json.dumps({
            'type': 'notification',
            'notification': event['notification']
        }))

    async def call_update(self, event):
        """Private signaling hint; HTTP call state remains authoritative."""
        await self.send(text_data=json.dumps({'type': 'call_update', 'call': event['call']}))

    async def conversation_update(self, event):
        """Send conversation update to client for real-time list, badge, and banner updates."""
        try:
            payload = {
                'type': 'conversation_update',
                'event_kind': event.get('event_kind', 'message'),
                'conversation_id': event.get('conversation_id'),
                'conversation_type': event.get('conversation_type'),
                'conversation_name': event.get('conversation_name'),
                'conversation_avatar': event.get('conversation_avatar'),
                'peer_id': event.get('peer_id'),
                'peer_username': event.get('peer_username'),
                'message_id': event.get('message_id'),
                'message_preview': event.get('message_preview'),
                'clean_preview': event.get('clean_preview'),
                'banner_title': event.get('banner_title'),
                'banner_body': event.get('banner_body'),
                'preview_type': event.get('preview_type', 'text'),
                'preview_icon': event.get('preview_icon'),
                'thumbnail_url': event.get('thumbnail_url'),
                'sender_name': event.get('sender_name'),
                'sender_display_name': event.get('sender_display_name'),
                'sender_avatar': event.get('sender_avatar'),
                'sender_id': event.get('sender_id'),
                'is_sender': event.get('is_sender', False),
                'is_muted': event.get('is_muted', False),
                'is_pinned': event.get('is_pinned', False),
                'is_mention_or_reply': event.get('is_mention_or_reply', False),
                'should_alert': event.get('should_alert', False),
                'retract_tag': event.get('retract_tag'),
                'timestamp': event.get('timestamp'),
                'unread_count': event.get('unread_count', 0),
                'total_unread_count': event.get('total_unread_count'),
                'last_message_status': event.get('last_message_status'),
                'target_url': event.get('target_url'),
            }
            await self.send(text_data=json.dumps(payload))
        except Exception as e:
            logger.error(f"Error sending conversation_update to user {getattr(self, 'user', None)}: {e}")

    async def typing_indicator(self, event):
        """Conversation-list typing indicator (VCHAT-04C-E).

        Forwarded from ChatNotificationService for members who do not have
        the per-conversation socket open. Lightweight presence hint only —
        message content never travels on this channel.
        """
        await self.send(text_data=json.dumps({
            'type': 'typing_indicator',
            'conversation_id': event.get('conversation_id'),
            'conversation_type': event.get('conversation_type'),
            'user_id': event.get('user_id'),
            'username': event.get('username'),
            'display_name': event.get('display_name'),
            'is_typing': bool(event.get('is_typing')),
        }))

    async def recording_indicator(self, event):
        """Conversation-list voice-recording indicator (VCHAT-04C-E)."""
        await self.send(text_data=json.dumps({
            'type': 'recording_indicator',
            'conversation_id': event.get('conversation_id'),
            'conversation_type': event.get('conversation_type'),
            'user_id': event.get('user_id'),
            'username': event.get('username'),
            'display_name': event.get('display_name'),
            'is_recording': bool(event.get('is_recording')),
        }))

    async def user_status(self, event):
        """Send user online status to client for real-time online indicators."""
        logger.debug('[NOTIFICATIONS] Sending user status to user %s (user_id=%s)',
                     getattr(self, 'user', None) and self.user.id, event.get('user_id'))
        await self.send(text_data=json.dumps({
            'type': 'user_status',
            'user_id': event['user_id'],
            'username': event['username'],
            'is_online': event['is_online'],
            'last_seen': event.get('last_seen')
        }))

    async def unread_count_update(self, event):
        """Send unread notification count update to client."""
        logger.debug('[NOTIFICATIONS] Sending unread count update to user %s',
                     getattr(self, 'user', None) and self.user.id)
        await self.send(text_data=json.dumps({
            'type': 'unread_count',
            'count': event['count']
        }))

    async def force_logout(self, event):
        """
        Instant-logout broadcast (device security, Phase 1): tell every open
        tab which session keys are dead so session_guard.js can drop the
        matching device straight to the login screen.
        """
        logger.info('[NOTIFICATIONS] Sending force_logout to user %s (%d session keys)',
                    getattr(self, 'user', None) and self.user.id,
                    len(event.get('session_keys') or []))
        await self.send(text_data=json.dumps({
            'type': 'force_logout',
            'session_keys': event.get('session_keys') or [],
        }))

    @database_sync_to_async
    def get_unread_count(self):
        """Get unread count for current user."""
        from notifications.services.notification_service import get_cached_unread_count
        return get_cached_unread_count(self.user)

    @database_sync_to_async
    def get_unread_messages_count(self):
        """Get unread direct/group message count for current user."""
        from messaging.context_processors import get_cached_unread_message_count
        return get_cached_unread_message_count(self.user)



class FeedConsumer(AsyncWebsocketConsumer):
    """Consumer for real-time feed updates."""

    async def connect(self):
        """Handle WebSocket connection."""
        if self.scope["user"].is_anonymous:
            await self.close()
            return

        self.user = self.scope["user"]
        self.user_group_name = f"feed_{self.user.id}"

        # Join user's feed group
        await self.channel_layer.group_add(
            self.user_group_name,
            self.channel_name
        )
        
        # Join global feed updates group for post metrics
        await self.channel_layer.group_add(
            "feed_updates",
            self.channel_name
        )

        await self.accept()

    async def disconnect(self, close_code):
        """Handle WebSocket disconnection."""
        # Leave user's feed group
        if hasattr(self, 'user_group_name'):
            await self.channel_layer.group_discard(
                self.user_group_name,
                self.channel_name
            )
        
        # Leave global feed updates group
        if hasattr(self, 'user'):
            await self.channel_layer.group_discard(
                "feed_updates",
                self.channel_name
            )

    async def receive(self, text_data):
        """Handle incoming WebSocket messages."""
        try:
            data = json.loads(text_data)
            # Heartbeat: keep Cloudflare/proxy idle timeouts from killing idle sockets
            if data.get('type') in ('heartbeat', 'ping'):
                await self.send(text_data=json.dumps({'type': 'pong'}))
                return
            # Echo back for now - can be extended for specific commands
            await self.send(text_data=json.dumps({
                'type': 'echo',
                'data': data
            }))
        except json.JSONDecodeError:
            logger.error(f"Invalid JSON received: {text_data}")

    async def feed_update(self, event):
        """Send feed update to client."""
        await self.send(text_data=json.dumps({
            'type': 'feed_update',
            'post': event['post']
        }))

    async def post_like_update(self, event):
        """Send post like count update to client."""
        await self.send(text_data=json.dumps({
            'type': 'post_like_update',
            'post_id': event['post_id'],
            'share_id': event.get('share_id'),
            'like_count': event['like_count'],
            'is_liked': event['is_liked'],
            'user_id': event['user_id']
        }))

    async def post_repost_update(self, event):
        """Send post repost count update to client."""
        await self.send(text_data=json.dumps({
            'type': 'post_repost_update',
            'post_id': event['post_id'],
            'repost_count': event['repost_count'],
            'is_reposted': event['is_reposted'],
            'user_id': event['user_id']
        }))

    async def post_comment_update(self, event):
        """Send post comment count update to client."""
        await self.send(text_data=json.dumps({
            'type': 'post_comment_update',
            'post_id': event['post_id'],
            'comment_count': event['comment_count']
        }))

    async def video_progress(self, event):
        """
        Relay HLS transcoding progress from the Celery task to the browser.

        The ``process_large_video`` Celery task sends events to the
        ``feed_{user_id}`` channel group with this type.  The frontend
        upload banner subscribes to the feed WebSocket and listens for
        ``type === 'video_progress'`` messages to update its progress bar.

        Payload forwarded to the client::

            {
                "type": "video_progress",
                "post_id": 123,
                "status": "transcoding" | "ready" | "failed",
                "progress": 0-100,
                "message": "Encoding 480p…",
                "hls_url": "/media/posts/videos/123/hls/master.m3u8"  // only when ready
            }
        """
        await self.send(text_data=json.dumps({
            'type':     'video_progress',
            'post_id':  event.get('post_id'),
            'share_id': event.get('share_id'),
            'status':   event.get('status'),
            'progress': event.get('progress', 0),
            'message':  event.get('message', ''),
            'hls_url':  event.get('hls_url', ''),
        }))




class CommentConsumer(AsyncWebsocketConsumer):
    """Consumer for real-time comment updates on posts."""

    async def connect(self):
        """Handle WebSocket connection."""
        self.user = self.scope.get("user")
        # Get post_id from URL
        self.post_id = self.scope['url_route']['kwargs'].get('post_id')

        if not self.post_id:
            await self.close()
            return

        raw_post_id = str(self.post_id)
        numeric_post_id, post_pk = await self._resolve_post(raw_post_id)

        # Authorization parity with post_detail_view: comment events may only
        # reach viewers who can see the post itself (public posts stay visible
        # to anonymous guests; private/followers/group posts are gated).
        if post_pk is None or not await self._viewer_can_see_post(post_pk):
            await self.close(code=4003)
            return

        self.post_groups = [f"post_comments_{numeric_post_id}"]
        if raw_post_id != numeric_post_id:
            self.post_groups.append(f"post_comments_{raw_post_id}")

        user_info = getattr(self.user, 'id', 'anonymous')
        logger.info('[COMMENTS] User %s connecting to post %s groups %s', user_info, self.post_id, self.post_groups)

        # Join post's comment groups
        for grp in self.post_groups:
            await self.channel_layer.group_add(
                grp,
                self.channel_name
            )

        await self.accept()

    @database_sync_to_async
    def _resolve_post(self, raw_post_id):
        """Return (numeric_id, pk) for a post referenced by id or share_id."""
        from posts.models import Post
        if raw_post_id.isdigit():
            post = Post.objects.filter(pk=raw_post_id).only('id').first()
            if post:
                return raw_post_id, post.pk
            return raw_post_id, None
        try:
            post = Post.objects.filter(share_id=raw_post_id).only('id').first()
        except Exception as e:
            logger.warning("[COMMENTS] Error resolving post share_id %s: %s", raw_post_id, e)
            post = None
        return (str(post.id), post.pk) if post else (raw_post_id, None)

    @database_sync_to_async
    def _viewer_can_see_post(self, post_pk):
        from posts.models import Post
        from users.services.privacy import visible_posts_for
        user = self.scope.get('user')
        return visible_posts_for(user).filter(pk=post_pk).exists()

    async def disconnect(self, close_code):
        """Handle WebSocket disconnection."""
        # Leave post's comment groups
        if hasattr(self, 'post_groups'):
            for grp in self.post_groups:
                await self.channel_layer.group_discard(
                    grp,
                    self.channel_name
                )
        elif hasattr(self, 'post_group_name'):
            await self.channel_layer.group_discard(
                self.post_group_name,
                self.channel_name
            )
        user = getattr(self, 'user', None)
        post_id = getattr(self, 'post_id', None)
        if user and hasattr(user, 'id') and post_id:
            logger.debug('[COMMENTS] User %s disconnected from post %s', user.id, post_id)

    async def receive(self, text_data):
        """Handle incoming WebSocket messages."""
        try:
            data = json.loads(text_data)
            # Heartbeat: keep Cloudflare/proxy idle timeouts from killing idle sockets
            if data.get('type') in ('heartbeat', 'ping'):
                await self.send(text_data=json.dumps({'type': 'pong'}))
                return
            # Echo back for now - can be extended for specific commands
            await self.send(text_data=json.dumps({
                'type': 'echo',
                'data': data
            }))
        except json.JSONDecodeError:
            logger.error(f"Invalid JSON received: {text_data}")

    async def new_comment(self, event):
        """Send new comment to all users viewing the post."""
        logger.debug('[COMMENTS] Sending new comment for post %s', self.post_id)
        await self.send(text_data=json.dumps({
            'type': 'new_comment',
            'comment': event['comment']
        }))

    async def comment_like_update(self, event):
        """Send comment like update to all users viewing the post."""
        await self.send(text_data=json.dumps({
            'type': 'comment_like_update',
            'comment_id': event['comment_id'],
            'likes_count': event['likes_count']
        }))


class OnlineStatusConsumer(AsyncWebsocketConsumer):
    """Consumer for tracking online status."""

    async def connect(self):
        """Handle WebSocket connection."""
        if self.scope["user"].is_anonymous:
            await self.close()
            return

        self.user = self.scope["user"]

        # Update user's online status
        await self.update_online_status(True)

        # Join online users group
        await self.channel_layer.group_add(
            "online_users",
            self.channel_name
        )

        await self.accept()

        # Broadcast that user is now online
        await self.channel_layer.group_send(
            "online_users",
            {
                'type': 'user_joined',
                'user_id': self.user.id,
                'username': self.user.username
            }
        )

    async def disconnect(self, close_code):
        """Handle WebSocket disconnection."""
        user = getattr(self, 'user', None)
        if not user or getattr(user, 'is_anonymous', True):
            return

        # Update user's offline status
        await self.update_online_status(False)

        # Leave online users group
        await self.channel_layer.group_discard(
            "online_users",
            self.channel_name
        )

        # Broadcast that user is now offline
        await self.channel_layer.group_send(
            "online_users",
            {
                'type': 'user_left',
                'user_id': self.user.id,
                'username': self.user.username
            }
        )

    async def receive(self, text_data):
        """Handle incoming WebSocket messages."""
        try:
            data = json.loads(text_data)
            # Heartbeat: keep Cloudflare/proxy idle timeouts from killing idle sockets
            if data.get('type') in ('heartbeat', 'ping'):
                await self.send(text_data=json.dumps({'type': 'pong'}))
                return
            # Echo back for now - can be extended for specific commands
            await self.send(text_data=json.dumps({
                'type': 'echo',
                'data': data
            }))
        except json.JSONDecodeError:
            logger.error(f"Invalid JSON received: {text_data}")

    async def user_joined(self, event):
        """Broadcast that a user joined."""
        await self.send(text_data=json.dumps({
            'type': 'user_joined',
            'user_id': event['user_id'],
            'username': event['username']
        }))

    async def user_left(self, event):
        """Broadcast that a user left."""
        await self.send(text_data=json.dumps({
            'type': 'user_left',
            'user_id': event['user_id'],
            'username': event['username']
        }))

    @database_sync_to_async
    def update_online_status(self, is_online):
        """Update user's online status in database."""
        from users.models import User
        try:
            user = User.objects.get(id=self.user.id)
            user.is_online = is_online
            user.save(update_fields=['is_online'])
        except User.DoesNotExist:
            pass
