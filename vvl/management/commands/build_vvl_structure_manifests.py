from django.core.management.base import BaseCommand

from vvl import structure_quality
from vvl.models import VvlDocumentVersion


class Command(BaseCommand):
    help = ('Build conservative structure manifests from existing canonical '
            'artifacts without modifying canonical content or indexes.')

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true')
        parser.add_argument('--batch-size', type=int, default=200)
        parser.add_argument('--limit', type=int, default=0)

    def handle(self, *args, **opts):
        qs = (VvlDocumentVersion.objects.exclude(
            status=VvlDocumentVersion.Status.DELETED)
            .order_by('pk'))
        if opts['limit']:
            qs = qs[:opts['limit']]
        processed = 0
        counts = {}
        for version in qs.iterator(chunk_size=opts['batch_size']):
            result = structure_quality.build_structure_manifest(
                version, dry_run=opts['dry_run'])
            status = result['status']
            counts[status] = counts.get(status, 0) + 1
            processed += 1
            self.stdout.write(
                f'version={version.pk} document={version.document_id} status={status}'
                + (f" reason={result['diagnostics'].get('reason')}"
                   if result.get('diagnostics', {}).get('reason') else '')
            )
        action = 'would build' if opts['dry_run'] else 'built'
        self.stdout.write(f'{action} {processed} manifests: {counts}')
