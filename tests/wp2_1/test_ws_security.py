"""WP2.1 WebSocket transport security tests.

Covers the ASGI origin policy, query-token gating and consumer-level
authorization (CommentConsumer post visibility, ChatConsumer membership).
Run only via the disposable WP2.1 runner:
    .venv/bin/python -m tests.wp2_1.run tests.wp2_1.test_ws_security
"""
import json
from unittest import mock

from asgiref.sync import async_to_sync
from channels.routing import URLRouter
from channels.testing import WebsocketCommunicator
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.test import TestCase
from django.test.utils import override_settings
from django.urls import re_path

from posts.models import Post
from realtime.consumers import CommentConsumer
from messaging.consumers import ChatConsumer
from pwaninet.ws_security import WebSocketOriginPolicy, TokenAuthMiddleware

User = get_user_model()


def websocket_scope(path='/ws/feed/', headers=(), query=b''):
    return {
        'type': 'websocket',
        'path': path,
        'query_string': query,
        'headers': list(headers),
        'client': ('127.0.0.1', 12345),
        'server': ('testserver', 80),
    }


async def drive(app, scope):
    """Run the ASGI app until it calls send() or finishes; return sent messages."""
    sent = []
    closed = []

    first = {'done': False}

    async def receive():
        import asyncio
        if not first['done']:
            first['done'] = True
            return {'type': 'websocket.connect'}
        await asyncio.sleep(60)
        return {'type': 'websocket.disconnect'}

    async def send(message):
        sent.append(message)
        if message['type'] == 'websocket.close':
            closed.append(message)

    import asyncio
    try:
        await asyncio.wait_for(app(scope, receive, send), timeout=5)
    except asyncio.TimeoutError:
        pass
    return sent


def origin_policy_messages(scope):
    """Return the messages an allowed/denied origin policy emits."""
    app = WebSocketOriginPolicy(lambda s, r, se: se({'type': 'websocket.accept'}))
    return async_to_sync(drive)(app, scope)


class WebSocketOriginPolicyTests(TestCase):
    """Browser origins must be explicitly allowlisted; denial fails closed."""

    @override_settings(WS_ALLOWED_ORIGINS=['http://testserver', 'https://.example.com'])
    def test_allowed_origins_accepted(self):
        for origin in ('http://testserver', 'https://app.example.com', 'https://example.com'):
            scope = websocket_scope(headers=[(b'origin', origin.encode())])
            messages = origin_policy_messages(scope)
            self.assertIn({'type': 'websocket.accept'}, messages, f'{origin} should be allowed')

    @override_settings(WS_ALLOWED_ORIGINS=['http://testserver'])
    def test_denied_origins_rejected(self):
        for origin in ('https://evil.example', 'http://192.168.1.50:8000', 'null', 'https://testserver.evil.com'):
            scope = websocket_scope(headers=[(b'origin', origin.encode())])
            messages = origin_policy_messages(scope)
            self.assertIn({'type': 'websocket.close'}, messages, f'{origin} should be denied')
            self.assertNotIn({'type': 'websocket.accept'}, messages)

    @override_settings(WS_ALLOWED_ORIGINS=['http://testserver'])
    def test_missing_origin_passes_through(self):
        # Non-browser clients (no Origin header) reach the inner app.
        scope = websocket_scope()
        messages = origin_policy_messages(scope)
        self.assertIn({'type': 'websocket.accept'}, messages)

    @override_settings(WS_ALLOWED_ORIGINS=['http://testserver'])
    def test_malformed_origin_denied(self):
        scope = websocket_scope(headers=[(b'origin', b'not a url :::')])
        messages = origin_policy_messages(scope)
        self.assertIn({'type': 'websocket.close'}, messages)


class TokenAuthGatingTests(TestCase):
    """?token= compatibility is restricted to non-browser/loopback origins."""

    def _scope(self, origin=None):
        headers = [(b'origin', origin.encode())] if origin else []
        return websocket_scope(query=b'token=deadbeef', headers=headers)

    async def _run(self, scope):
        seen = {}

        async def inner(s, r, se):
            seen['user'] = s.get('user')
            await se({'type': 'websocket.accept'})

        app = TokenAuthMiddleware(inner)
        await drive(app, scope)
        return seen.get('user')

    def test_browser_origin_ignores_query_token(self):
        user = async_to_sync(self._run)(self._scope(origin='https://pwaninet.app'))
        self.assertIsNone(user)  # session auth decides; token never consulted for browsers

    def test_no_origin_allows_compat_token_path(self):
        # The compat path may resolve a user (or AnonymousUser on bad token);
        # what matters is the middleware consulted it at all.
        user = async_to_sync(self._run)(self._scope())
        self.assertIsNotNone(user)

    def test_loopback_origin_allows_compat_token_path(self):
        user = async_to_sync(self._run)(self._scope(origin='capacitor://localhost'))
        self.assertIsNotNone(user)


def consumer_app(user, consumer, pattern):
    """ASGI app that injects scope['user'] then routes to the consumer."""
    inner = URLRouter([re_path(pattern, consumer.as_asgi())])

    async def app(scope, receive, send):
        scope['user'] = user
        await inner(scope, receive, send)

    return app


class CommentConsumerAuthorizationTests(TestCase):
    """Comment events must only reach viewers who can see the post page."""

    def setUp(self):
        self.author = User.objects.create_user(username='c-author', password='pw')
        self.follower = User.objects.create_user(username='c-follower', password='pw')
        self.stranger = User.objects.create_user(username='c-stranger', password='pw')
        self.public_post = Post.objects.create(author=self.author, visibility='PUBLIC', content='public')
        self.auth_post = Post.objects.create(author=self.author, visibility='AUTHENTICATED', content='auth')
        self.private_post = Post.objects.create(author=self.author, visibility='PRIVATE', content='private')
        from users.models import Follow
        Follow.objects.create(follower=self.follower, followed=self.author)
        self.followers_post = Post.objects.create(author=self.author, visibility='FOLLOWERS', content='followers')
        # database_sync_to_async closes "old" connections on exit; inside a
        # TestCase that would kill the test's transaction connection. Channels'
        # own ApplicationCommunicator applies the same no-op patch.
        patcher = mock.patch('channels.db.close_old_connections', lambda: None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _connect(self, user, post):
        app = consumer_app(user, CommentConsumer, r'ws/post/(?P<post_id>[a-zA-Z0-9_-]+)/comments/$')
        return WebsocketCommunicator(app, f'/ws/post/{post.share_id}/comments/')

    def _assert_accepted(self, communicator):
        # One event loop for the whole connection lifecycle: separate
        # async_to_sync calls would each spin a new loop and kill the app task.
        async def run():
            connected, _ = await communicator.connect(timeout=30)
            assert connected, 'expected websocket.accept'
            await communicator.disconnect(timeout=30)
        async_to_sync(run)()

    def _assert_rejected(self, communicator):
        async def run():
            connected, _ = await communicator.connect(timeout=30)
            assert not connected, 'expected websocket.close'
        async_to_sync(run)()

    def test_anonymous_sees_only_public_posts(self):
        self._assert_accepted(self._connect(AnonymousUser(), self.public_post))
        self._assert_rejected(self._connect(AnonymousUser(), self.auth_post))
        self._assert_rejected(self._connect(AnonymousUser(), self.private_post))
        self._assert_rejected(self._connect(AnonymousUser(), self.followers_post))

    def test_authenticated_visibility_matches_page(self):
        self._assert_accepted(self._connect(self.stranger, self.auth_post))
        self._assert_rejected(self._connect(self.stranger, self.private_post))
        self._assert_accepted(self._connect(self.author, self.private_post))
        self._assert_accepted(self._connect(self.follower, self.followers_post))
        self._assert_rejected(self._connect(self.stranger, self.followers_post))

    def test_numeric_post_id_and_unknown_post(self):
        app = consumer_app(self.stranger, CommentConsumer, r'ws/post/(?P<post_id>[a-zA-Z0-9_-]+)/comments/$')
        communicator = WebsocketCommunicator(app, f'/ws/post/{self.public_post.id}/comments/')
        self._assert_accepted(communicator)

        import uuid
        communicator = WebsocketCommunicator(app, f'/ws/post/{uuid.uuid4()}/comments/')
        self._assert_rejected(communicator)


class ChatConsumerAuthorizationTests(TestCase):
    """Conversation sockets must enforce membership for connect and send."""

    def setUp(self):
        from messaging.models import Conversation, ConversationMember
        self.a = User.objects.create_user(username='chat-a', password='pw')
        self.outsider = User.objects.create_user(username='chat-out', password='pw')
        self.conversation = Conversation.objects.create(type='direct')
        ConversationMember.objects.create(conversation=self.conversation, user=self.a)
        ConversationMember.objects.create(conversation=self.conversation, user=self.outsider)
        self.cid = self.conversation.id
        patcher = mock.patch('channels.db.close_old_connections', lambda: None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _connect(self, user):
        app = consumer_app(user, ChatConsumer, r'ws/chat/(?P<conversation_id>\d+)/$')
        return WebsocketCommunicator(app, f'/ws/chat/{self.cid}/')

    def test_member_connects_outsider_and_anonymous_rejected(self):
        async def member_flow():
            communicator = self._connect(self.a)
            connected, _ = await communicator.connect(timeout=30)
            assert connected, 'member should be accepted'
            await communicator.disconnect(timeout=30)
        async_to_sync(member_flow)()

        third = User.objects.create_user(username='chat-third', password='pw')
        for user in (third, AnonymousUser()):
            async def rejected_flow(u=user):
                communicator = self._connect(u)
                connected, _ = await communicator.connect(timeout=30)
                assert not connected, 'non-member/anonymous must be rejected'
            async_to_sync(rejected_flow)()

    def test_revoked_membership_rejected_on_send(self):
        from asgiref.sync import sync_to_async
        from messaging.models import ConversationMember

        async def flow():
            communicator = self._connect(self.a)
            connected, _ = await communicator.connect(timeout=30)
            assert connected, 'member should be accepted'
            await sync_to_async(
                lambda: ConversationMember.objects.filter(
                    conversation=self.conversation, user=self.a).delete()
            )()
            # receive() re-checks membership before dispatch; a revoked member's
            # next frame must close the socket instead of being processed.
            await communicator.send_to(json.dumps({'type': 'chat_message', 'content': 'x'}))
            message = await communicator.receive_output(timeout=30)
            assert message['type'] == 'websocket.close', f'expected close, got {message}'
            try:
                await communicator.disconnect(timeout=30)
            except Exception:
                pass
        async_to_sync(flow)()
