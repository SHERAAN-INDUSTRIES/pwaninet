from unittest import mock

from django.test import SimpleTestCase

from posts.services import video_processing_recovery as recovery


class CeleryStateTests(SimpleTestCase):
    def test_media_queue_worker_is_available(self):
        inspector = mock.Mock()
        inspector.ping.return_value = {'worker1': {'ok': 'pong'}}
        inspector.active_queues.return_value = {'worker1': [{'name': 'media_queue'}]}
        inspector.active.return_value = {}
        inspector.reserved.return_value = {}

        with mock.patch.object(recovery, '_celery_inspect', return_value=inspector):
            state = recovery.celery_state(timeout=0.1)

        self.assertTrue(state['available'])
        self.assertEqual(state['media_workers'], ['worker1'])
        self.assertIsNone(state['reason'])

    def test_worker_without_media_queue_is_unavailable(self):
        inspector = mock.Mock()
        inspector.ping.return_value = {'worker1': {'ok': 'pong'}}
        inspector.active_queues.return_value = {'worker1': [{'name': 'default'}]}
        inspector.active.return_value = {}
        inspector.reserved.return_value = {}

        with mock.patch.object(recovery, '_celery_inspect', return_value=inspector):
            state = recovery.celery_state(timeout=0.1)

        self.assertFalse(state['available'])
        self.assertEqual(state['reason'], 'no_media_queue_worker')


class RecoverVideoProcessingTests(SimpleTestCase):
    def test_starts_services_when_media_worker_is_down(self):
        with mock.patch.object(
            recovery, '_unfinished_report',
            return_value={'count': 1, 'by_status': {'pending': 1, 'transcoding': 0}, 'sample_ids': [1]},
        ), mock.patch.object(
            recovery, 'celery_state',
            return_value={'available': False, 'workers': [], 'media_workers': [], 'active_video_post_ids': [], 'reason': 'no_workers_responded'},
        ), mock.patch.object(
            recovery, 'maybe_start_celery_services',
            return_value={'attempted': True, 'command': ['start']},
        ) as start_services, mock.patch.object(
            recovery, 'requeue_stale_video_posts',
        ) as requeue:
            report = recovery.recover_video_processing()

        self.assertEqual(report['action'], 'services_start_attempted')
        start_services.assert_called_once_with(dry_run=False)
        requeue.assert_not_called()

    def test_requeues_stale_posts_when_media_worker_is_up(self):
        with mock.patch.object(
            recovery, '_unfinished_report',
            return_value={'count': 1, 'by_status': {'pending': 0, 'transcoding': 1}, 'sample_ids': [253]},
        ), mock.patch.object(
            recovery, 'celery_state',
            return_value={'available': True, 'workers': ['w1'], 'media_workers': ['w1'], 'active_video_post_ids': [], 'reason': None},
        ), mock.patch.object(
            recovery, 'requeue_stale_video_posts',
            return_value={'attempted': 1, 'ids': [253], 'errors': 0, 'reason': None, 'state': {}},
        ) as requeue:
            report = recovery.recover_video_processing()

        self.assertEqual(report['action'], 'requeued')
        requeue.assert_called_once_with(dry_run=False, state=report['media_queue'])
