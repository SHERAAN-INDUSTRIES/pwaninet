import json
import time

from django.core.management.base import BaseCommand

from posts.services import video_processing_recovery as recovery


class Command(BaseCommand):
    help = 'Scan for unfinished post video processing and recover Celery worker/requeue state.'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='Report actions without starting services or requeueing.')
        parser.add_argument('--no-start-services', action='store_true', help='Do not attempt to start Celery services.')
        parser.add_argument('--no-requeue', action='store_true', help='Do not requeue stale pending/transcoding posts.')
        parser.add_argument('--interval-seconds', type=int, default=0, help='Run continuously every N seconds instead of once.')

    def handle(self, *args, **options):
        interval = options['interval_seconds']
        if interval <= 0:
            self._run_once(options)
            return
        self.stdout.write(f'Watching video processing every {interval}s (Ctrl+C to stop).')
        while True:
            self._run_once(options)
            time.sleep(interval)

    def _run_once(self, options):
        report = recovery.recover_video_processing(
            dry_run=options['dry_run'],
            start_services=not options['no_start_services'],
            requeue=not options['no_requeue'],
        )
        self.stdout.write(json.dumps(report, indent=2, default=str))
