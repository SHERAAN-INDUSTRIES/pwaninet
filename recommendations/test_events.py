"""VREA-01 WP-A tests — event model, ingest contract, playback validation,
server-authoritative emission and fault isolation."""

import json
import uuid
from datetime import timedelta
from unittest.mock import patch

from django.test import Client, TestCase
from django.utils import timezone

from recommendations.models import PostEngagementEvent, RecommendationConsent
from recommendations.services import consent as consent_service
from recommendations.services import events as events_service
from recommendations.tasks import purge_user_telemetry_records
from posts.models import Comment, Post, Repost
from posts.services.hide_service import hide_post
from posts.services.share_service import share_post
from users.models import Follow, User

EVENTS_URL = '/api/v1/social/feed/events/'
POLICY = consent_service.CURRENT_POLICY_VERSION


class FakeRedis:
    """Minimal in-memory Redis subset used by ingest and consent cache."""

    def __init__(self):
        self.store = {}
        self.hashes = {}

    def get(self, key):
        return self.store.get(key)

    def set(self, key, value, ex=None):
        self.store[key] = str(value)
        return True

    def delete(self, key):
        self.store.pop(key, None)
        self.hashes.pop(key, None)
        return True

    def incr(self, key):
        value = int(self.store.get(key, '0')) + 1
        self.store[key] = str(value)
        return value

    def incrby(self, key, amount):
        value = int(self.store.get(key, '0')) + int(amount)
        self.store[key] = str(value)
        return value

    def expire(self, key, seconds):
        return True

    def hincrby(self, key, field, amount):
        self.hashes.setdefault(key, {})
        self.hashes[key][field] = self.hashes[key].get(field, 0) + amount
        return self.hashes[key][field]

    def scan_iter(self, match=None):
        return iter([])


class EventTestBase(TestCase):
    def setUp(self):
        self.redis = FakeRedis()
        self.redis_patch = patch(
            'pwaninet.redis_client.get_redis_client', return_value=self.redis,
        )
        self.redis_patch.start()
        self.addCleanup(self.redis_patch.stop)
        self.client = Client()
        self.user = User.objects.create_user(
            username='event_viewer', email='viewer@example.com', password='pw',
        )
        self.author = User.objects.create_user(
            username='event_author', email='author@example.com', password='pw',
        )
        self.post = Post.objects.create(
            author=self.author,
            content='Video post',
            visibility='AUTHENTICATED',
            video_duration=30,
            video_height=640,
            video_width=360,
        )
        self.other_post = Post.objects.create(
            author=self.author,
            content='Other post',
            visibility='AUTHENTICATED',
            video_duration=30,
        )

    def enable_consent(self, user=None):
        user = user or self.user
        now = timezone.now()
        RecommendationConsent.objects.update_or_create(
            user=user,
            defaults={
                'telemetry': True,
                'consented_at': now,
                'withdrawn_at': None,
                'policy_version': POLICY,
            },
        )

    def make_event(self, **overrides):
        now = timezone.now()
        event = {
            'event_id': str(uuid.uuid4()),
            'type': 'impression',
            'post': str(self.post.share_id),
            'occurred_at': now.isoformat().replace('+00:00', 'Z'),
            'surface': 'feed',
        }
        event.update(overrides)
        return event

    def post_batch(self, events, session_id=None, version=1):
        payload = {
            'version': version,
            'session_id': session_id or str(uuid.uuid4()),
            'events': events,
        }
        return self.client.post(
            EVENTS_URL,
            data=json.dumps(payload),
            content_type='application/json',
        )


class AuthAndConsentTests(EventTestBase):
    def test_unauthenticated_returns_401(self):
        response = self.post_batch([self.make_event()])
        self.assertEqual(response.status_code, 401)
        self.assertEqual(PostEngagementEvent.objects.count(), 0)

    def test_unconsented_returns_403_and_zero_rows(self):
        self.client.force_login(self.user)
        response = self.post_batch([self.make_event()])
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()['error']['code'], 'telemetry_not_consented')
        self.assertEqual(PostEngagementEvent.objects.count(), 0)

    def test_withdrawn_user_returns_403_and_zero_rows(self):
        self.enable_consent()
        self.client.force_login(self.user)
        with patch('recommendations.tasks.purge_user_telemetry'):
            response = self.client.put(
                '/api/v1/social/privacy/recommendations/',
                data=json.dumps({'telemetry': False}),
                content_type='application/json',
            )
        self.assertEqual(response.status_code, 200)
        ingest = self.post_batch([self.make_event()])
        self.assertEqual(ingest.status_code, 403)
        self.assertEqual(PostEngagementEvent.objects.count(), 0)

    def test_explicit_consent_allows_valid_ingestion(self):
        self.enable_consent()
        self.client.force_login(self.user)
        event = self.make_event(type='impression', value=1200)
        response = self.post_batch([event])
        self.assertEqual(response.status_code, 202)
        data = response.json()
        self.assertEqual(data['version'], 1)
        self.assertEqual(data['accepted'], 1)
        self.assertEqual(data['deduped'], 0)
        self.assertEqual(data['dropped'], 0)
        self.assertEqual(data['suspicious'], 0)
        self.assertIs(data['redis_degraded'], False)
        row = PostEngagementEvent.objects.get(event_id=event['event_id'])
        self.assertEqual(row.user_id, self.user.pk)
        self.assertEqual(row.post_id, self.post.pk)
        self.assertEqual(row.source, 'client')
        self.assertEqual(row.metadata['surface'], 'feed')

    def test_consent_withdrawal_purge_deletes_event_rows(self):
        self.enable_consent()
        self.client.force_login(self.user)
        self.post_batch([self.make_event()])
        self.assertEqual(PostEngagementEvent.objects.count(), 1)
        result = purge_user_telemetry_records(self.user.pk)
        self.assertGreaterEqual(
            result['deleted']['recommendations.PostEngagementEvent'], 1,
        )
        self.assertEqual(PostEngagementEvent.objects.count(), 0)


class IngestValidationTests(EventTestBase):
    def setUp(self):
        super().setUp()
        self.enable_consent()
        self.client.force_login(self.user)

    def test_duplicate_event_ids_are_deduped_accurately(self):
        events = [self.make_event() for _ in range(3)]
        first = self.post_batch(events)
        self.assertEqual(first.status_code, 202)
        self.assertEqual(first.json()['accepted'], 3)
        self.assertEqual(first.json()['deduped'], 0)
        second = self.post_batch(events)
        self.assertEqual(second.status_code, 202)
        self.assertEqual(second.json()['accepted'], 0)
        self.assertEqual(second.json()['deduped'], 3)
        self.assertEqual(PostEngagementEvent.objects.count(), 3)

    def test_invisible_and_unknown_posts_are_dropped(self):
        private = Post.objects.create(
            author=self.author, content='private', visibility='PRIVATE',
        )
        private_by_author = Post.objects.create(
            author=self.author, content='followers', visibility='FOLLOWERS',
        )
        events = [
            self.make_event(post=str(private.share_id)),
            self.make_event(post=str(private_by_author.share_id)),
            self.make_event(post=str(uuid.uuid4())),
            self.make_event(),
        ]
        response = self.post_batch(events)
        self.assertEqual(response.status_code, 202)
        data = response.json()
        self.assertEqual(data['accepted'], 1)
        self.assertEqual(data['dropped'], 3)
        self.assertEqual(PostEngagementEvent.objects.count(), 1)

    def test_invalid_payloads_rejected(self):
        bad_version = self.post_batch([self.make_event()], version=2)
        self.assertEqual(bad_version.status_code, 400)
        self.assertEqual(bad_version.json()['error']['code'], 'unsupported_version')

        too_large = self.post_batch([self.make_event() for _ in range(51)])
        self.assertEqual(too_large.status_code, 400)
        self.assertEqual(too_large.json()['error']['code'], 'batch_too_large')

        empty = self.post_batch([])
        self.assertEqual(empty.status_code, 400)

        bad_json = self.client.post(
            EVENTS_URL, data='{not json', content_type='application/json',
        )
        self.assertEqual(bad_json.status_code, 400)
        self.assertEqual(PostEngagementEvent.objects.count(), 0)

    def test_per_event_validation_drops_and_clamps(self):
        old = (timezone.now() - timedelta(hours=25)).isoformat().replace('+00:00', 'Z')
        future = (timezone.now() + timedelta(minutes=30)).isoformat().replace('+00:00', 'Z')
        events = [
            self.make_event(type='unknown_type'),
            self.make_event(type='watch_95', playback_id='pb1'),  # missing value ok
            self.make_event(type='watch_95'),  # missing playback_id
            self.make_event(occurred_at=old),
            self.make_event(type='watch_95', playback_id='pb2', value=1.7),
            self.make_event(type='dwell', value=4_000_000),  # out of range
            self.make_event(occurred_at=future, value=100),
        ]
        response = self.post_batch(events)
        self.assertEqual(response.status_code, 202)
        data = response.json()
        self.assertEqual(data['accepted'], 3)
        self.assertEqual(data['dropped'], 4)
        clamped_future = PostEngagementEvent.objects.get(
            occurred_at__gt=timezone.now() + timedelta(minutes=4),
        )
        self.assertLessEqual(
            clamped_future.occurred_at, timezone.now() + timedelta(minutes=5, seconds=1),
        )
        ratio_row = PostEngagementEvent.objects.get(playback_id='pb2')
        self.assertEqual(ratio_row.value, 1.0)

    def test_client_server_authoritative_copy_is_derived_candidate(self):
        event = self.make_event(type='like')
        response = self.post_batch([event])
        self.assertEqual(response.status_code, 202)
        row = PostEngagementEvent.objects.get(event_id=event['event_id'])
        self.assertEqual(row.source, 'client')
        self.assertTrue(row.metadata['derived_candidate'])

    def test_self_event_is_flagged_but_accepted(self):
        own_post = Post.objects.create(
            author=self.user, content='mine', visibility='AUTHENTICATED',
        )
        event = self.make_event(post=str(own_post.share_id))
        response = self.post_batch([event])
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json()['accepted'], 1)
        row = PostEngagementEvent.objects.get(event_id=event['event_id'])
        self.assertTrue(row.metadata['self'])


class RateLimitTests(EventTestBase):
    def setUp(self):
        super().setUp()
        self.enable_consent()
        self.client.force_login(self.user)

    def test_batch_rate_limit_60_per_minute(self):
        for _ in range(60):
            response = self.post_batch([self.make_event()])
            self.assertEqual(response.status_code, 202)
        blocked = self.post_batch([self.make_event()])
        self.assertEqual(blocked.status_code, 429)
        self.assertEqual(blocked.json()['error']['code'], 'rate_limited')
        self.assertEqual(blocked['Retry-After'], '60')

    def test_event_rate_limit_600_per_minute(self):
        for _ in range(12):
            events = [self.make_event() for _ in range(50)]
            response = self.post_batch(events)
            self.assertEqual(response.status_code, 202)
        blocked = self.post_batch([self.make_event()])
        self.assertEqual(blocked.status_code, 429)

    def test_redis_unavailable_at_rate_limit_returns_503(self):
        with patch(
            'pwaninet.redis_client.get_redis_client',
            side_effect=ConnectionError('redis down'),
        ):
            response = self.post_batch([self.make_event()])
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()['error']['code'], 'ingest_unavailable')
        self.assertEqual(PostEngagementEvent.objects.count(), 0)

    def test_redis_failure_after_commit_is_degraded_but_202(self):
        original = self.redis.hincrby

        def failing_hincrby(*args, **kwargs):
            raise ConnectionError('redis down')

        self.redis.hincrby = failing_hincrby
        try:
            response = self.post_batch([self.make_event()])
        finally:
            self.redis.hincrby = original
        self.assertEqual(response.status_code, 202)
        self.assertIs(response.json()['redis_degraded'], True)
        self.assertEqual(PostEngagementEvent.objects.count(), 1)


class PlaybackValidationTests(EventTestBase):
    def setUp(self):
        super().setUp()
        self.enable_consent()
        self.client.force_login(self.user)

    def test_watch_95_low_value_is_suspicious_and_persisted(self):
        events = [
            self.make_event(type='watch_start', playback_id='pb-low'),
            self.make_event(
                type='watch_95', playback_id='pb-low', value=0.5,
            ),
        ]
        response = self.post_batch(events)
        self.assertEqual(response.status_code, 202)
        data = response.json()
        self.assertEqual(data['accepted'], 2)
        self.assertEqual(data['suspicious'], 1)
        row = PostEngagementEvent.objects.get(
            playback_id='pb-low', event_type='watch_95',
        )
        self.assertEqual(row.metadata['suspicious'], 'sequence')

    def test_out_of_order_sequence_and_duration_are_flagged(self):
        now = timezone.now()
        longer = Post.objects.create(
            author=self.author, content='reel far too long',
            visibility='AUTHENTICATED', video_duration=400,
        )
        events = [
            self.make_event(
                type='watch_complete', playback_id='pb-seq',
                occurred_at=(now - timedelta(seconds=10)).isoformat().replace('+00:00', 'Z'),
                value=1.0,
            ),
            self.make_event(
                type='watch_start', playback_id='pb-seq',
                occurred_at=now.isoformat().replace('+00:00', 'Z'),
            ),
            self.make_event(
                type='watch_start', playback_id='pb-dur', post=str(longer.share_id),
                surface='reels',
            ),
        ]
        response = self.post_batch(events)
        self.assertEqual(response.status_code, 202)
        complete = PostEngagementEvent.objects.get(
            playback_id='pb-seq', event_type='watch_complete',
        )
        self.assertEqual(complete.metadata['suspicious'], 'sequence')
        duration_row = PostEngagementEvent.objects.get(
            playback_id='pb-dur', event_type='watch_start',
        )
        self.assertEqual(duration_row.metadata['suspicious'], 'duration')

    def test_replay_cap_flags_excess_replays(self):
        base = timezone.now()
        events = []
        for index in range(3):
            events.append(self.make_event(
                type='replay', playback_id='pb-replay',
                value=index + 1,
                occurred_at=(base + timedelta(seconds=index)).isoformat().replace('+00:00', 'Z'),
            ))
        response = self.post_batch(events)
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json()['accepted'], 3)
        self.assertEqual(response.json()['suspicious'], 1, response.json())
        rows = PostEngagementEvent.objects.filter(
            playback_id='pb-replay', event_type='replay',
        ).order_by('occurred_at')
        self.assertNotIn('suspicious', rows[0].metadata)
        self.assertNotIn('suspicious', rows[1].metadata)
        self.assertEqual(rows[2].metadata['suspicious'], 'replay_cap')

    def test_playback_id_reuse_across_posts_drops_all_events(self):
        events = [
            self.make_event(type='watch_start', playback_id='pb-reuse'),
            self.make_event(
                type='watch_start', playback_id='pb-reuse',
                post=str(self.other_post.share_id),
            ),
        ]
        response = self.post_batch(events)
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json()['accepted'], 0)
        self.assertEqual(response.json()['dropped'], 2)
        self.assertEqual(PostEngagementEvent.objects.count(), 0)

    def test_playback_id_reuse_against_persisted_post_drops(self):
        first = self.post_batch([
            self.make_event(type='watch_start', playback_id='pb-cross'),
        ])
        self.assertEqual(first.json()['accepted'], 1)
        second = self.post_batch([
            self.make_event(
                type='watch_start', playback_id='pb-cross',
                post=str(self.other_post.share_id),
            ),
        ])
        self.assertEqual(second.status_code, 202)
        self.assertEqual(second.json()['accepted'], 0)
        self.assertEqual(second.json()['dropped'], 1)
        self.assertEqual(PostEngagementEvent.objects.count(), 1)


class ServerAuthoritativeEventTests(EventTestBase):
    def setUp(self):
        super().setUp()
        self.enable_consent()
        self.client.force_login(self.user)

    def test_like_comment_repost_share_hide_emit_server_events(self):
        # Like via the Django mutation view.
        response = self.client.post(
            f'/like/{self.post.share_id}/',
            HTTP_ACCEPT='application/json',
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(PostEngagementEvent.objects.filter(
            user=self.user, post=self.post, event_type='like', source='server',
        ).exists())

        # Comment via model save signal.
        Comment.objects.create(post=self.post, author=self.user, content='Nice')
        self.assertTrue(PostEngagementEvent.objects.filter(
            user=self.user, post=self.post, event_type='comment', source='server',
        ).exists())

        # Repost via Repost model save signal.
        Repost.objects.create(original_post=self.post, reposter=self.user)
        self.assertTrue(PostEngagementEvent.objects.filter(
            user=self.user, post=self.post, event_type='repost', source='server',
        ).exists())

        # DM share via share_post service.
        share_post(self.user, self.post, shared_to_user=self.author)
        self.assertTrue(PostEngagementEvent.objects.filter(
            user=self.user, post=self.post, event_type='share_dm', source='server',
        ).exists())

        # Hide via hide service.
        hide_post(self.user, self.post)
        self.assertTrue(PostEngagementEvent.objects.filter(
            user=self.user, post=self.post, event_type='hide', source='server',
        ).exists())

    def test_follow_from_post_is_attributable(self):
        response = self.client.post(
            f'/api/v1/social/users/{self.author.username}/follow/',
            data=json.dumps({'post': str(self.post.share_id)}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(Follow.objects.filter(
            follower=self.user, followed=self.author,
        ).exists())
        self.assertTrue(PostEngagementEvent.objects.filter(
            user=self.user, post=self.post,
            event_type='follow_from_post', source='server',
        ).exists())

    def test_analytics_failure_never_breaks_social_mutation(self):
        with patch(
            'recommendations.services.events.record_server_event',
            side_effect=RuntimeError('analytics down'),
        ):
            response = self.client.post(
                f'/like/{self.post.share_id}/',
                HTTP_ACCEPT='application/json',
            )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(self.post.likes.filter(user=self.user).exists())

    def test_unconsented_mutation_emits_no_event(self):
        RecommendationConsent.objects.filter(user=self.user).update(
            telemetry=False, withdrawn_at=timezone.now(),
        )
        response = self.client.post(
            f'/like/{self.post.share_id}/',
            HTTP_ACCEPT='application/json',
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(PostEngagementEvent.objects.filter(user=self.user).exists())
        self.assertTrue(self.post.likes.filter(user=self.user).exists())


class FeedCompatibilityTests(EventTestBase):
    def test_feed_continues_to_work_without_telemetry(self):
        self.client.force_login(self.user)
        response = self.client.get('/api/v1/social/feed/')
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['version'], 1)
        self.assertIn('results', data)
        self.assertIn('has_more', data)
