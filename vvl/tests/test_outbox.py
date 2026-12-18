import json
from unittest.mock import patch, MagicMock

from django.test import TestCase, override_settings

from vvl import outbox
from vvl.models import VvlOutboxEvent
from vvl.events import STREAM_CONTENT, STREAM_CONTROL


@override_settings(VVL_OUTBOX_BATCH_SIZE=200, VVL_OUTBOX_CONTROL_SHARE=0.75)
class OutboxHeavyBacklogTest(TestCase):
    def setUp(self):
        # 400 pending content rows
        for i in range(400):
            VvlOutboxEvent.objects.create(
                event_id=f'evt:vvl.content{i}',
                event_type='document.version.ready',
                schema_version='vvl-events/1.0',
                aggregate_document_id='doc:vvl.1',
                aggregate_version_id='docver:vvl.1',
                payload={'n': i},
                lane=VvlOutboxEvent.Lane.CONTENT,
                occurred_at=__import__('django.utils.timezone', fromlist=['now']).now(),
            )
        # one control row behind the backlog
        VvlOutboxEvent.objects.create(
            event_id='evt:vvl.control0',
            event_type='document.version.access_changed',
            schema_version='vvl-events/1.0',
            aggregate_document_id='doc:vvl.1',
            aggregate_version_id='docver:vvl.1',
            payload={'v': 1},
            lane=VvlOutboxEvent.Lane.CONTROL,
            occurred_at=__import__('django.utils.timezone', fromlist=['now']).now(),
        )

    def test_control_not_starved_under_heavy_content_backlog(self):
        fake = MagicMock()
        published_streams = []

        def xadd(stream, fields, **kw):
            published_streams.append(stream)
            return '1-0'

        fake.xadd.side_effect = xadd
        with patch('vvl.outbox._redis', return_value=fake):
            result = outbox.drain_outbox(limit=200)

        self.assertGreater(result['published'], 0)
        # control row must be published in the first batch despite 400 content
        self.assertIn(STREAM_CONTROL, published_streams)
        # and at least some content
        self.assertIn(STREAM_CONTENT, published_streams)
        # control published before content in call order
        self.assertLess(
            published_streams.index(STREAM_CONTROL),
            published_streams.index(STREAM_CONTENT))

    def test_second_drain_continues_content(self):
        fake = MagicMock()
        fake.xadd.return_value = '1-0'
        with patch('vvl.outbox._redis', return_value=fake):
            outbox.drain_outbox(limit=200)
            remaining_before = VvlOutboxEvent.objects.filter(
                status=VvlOutboxEvent.Status.PENDING).count()
            outbox.drain_outbox(limit=200)
            remaining_after = VvlOutboxEvent.objects.filter(
                status=VvlOutboxEvent.Status.PENDING).count()
        self.assertLess(remaining_after, remaining_before)


class RedisIntegrationOutboxTest(TestCase):
    def setUp(self):
        # skip if redis unavailable
        try:
            import redis
            r = redis.Redis(host='127.0.0.1', port=6379)
            r.ping()
            self.redis_available = True
        except Exception:
            self.redis_available = False
        if not self.redis_available:
            self.skipTest('redis not available')
        # clean streams
        from vvl import outbox
        client = outbox._redis()
        for s in (outbox.STREAM_CONTENT, outbox.STREAM_CONTROL, outbox.DLQ_STREAM):
            try:
                client.delete(s)
            except Exception:
                pass
        VvlOutboxEvent.objects.create(
            event_id='evt:vvl.redis1',
            event_type='document.version.ready',
            schema_version='vvl-events/1.0',
            aggregate_document_id='doc:vvl.1',
            aggregate_version_id='docver:vvl.1',
            payload={'n': 1},
            lane=VvlOutboxEvent.Lane.CONTENT,
            occurred_at=__import__('django.utils.timezone', fromlist=['now']).now(),
        )

    def test_drain_publishes_to_real_redis_stream(self):
        from vvl import outbox
        result = outbox.drain_outbox(limit=10)
        self.assertEqual(1, result['published'])
        client = outbox._redis()
        entries = client.xrange(outbox.STREAM_CONTENT)
        self.assertEqual(1, len(entries))
        # cleanup
        client.delete(outbox.STREAM_CONTENT)


class VvlQueueWorkerExecutionTest(TestCase):
    def test_drain_task_registered_on_vvl_queue(self):
        from celery import current_app
        task = current_app.tasks.get('vvl.tasks.drain_outbox')
        self.assertIsNotNone(task)
        # route resolves to vvl_queue
        from vvl import tasks
        r = current_app.conf.task_routes
        self.assertIn('vvl.tasks.*', r)
        self.assertEqual('vvl_queue', r['vvl.tasks.*']['queue'])

    def test_drain_task_executes_eagerly(self):
        from django.test import override_settings
        with override_settings(CELERY_TASK_ALWAYS_EAGER=True,
                               CELERY_TASK_EAGER_PROPAGATES=True):
            from vvl.tasks import drain_outbox as task
            # no pending rows -> empty result
            res = task.apply()
            self.assertTrue(res.successful())
            self.assertEqual({'published': 0, 'failed': 0, 'dlq': 0},
                             res.result)
