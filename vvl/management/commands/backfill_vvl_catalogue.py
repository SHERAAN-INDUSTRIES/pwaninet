from django.core.management.base import BaseCommand

from vvl import catalogue
from vvl.models import VvlDocument


class Command(BaseCommand):
    help = 'Idempotently backfill authoritative VVL catalogue metadata.'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true')
        parser.add_argument('--batch-size', type=int, default=200)
        parser.add_argument('--limit', type=int, default=0)

    def handle(self, *args, **opts):
        qs = VvlDocument.objects.order_by('pk')
        if opts['limit']:
            qs = qs[:opts['limit']]
        dry = opts['dry_run']
        processed = 0
        counts = {}
        for document in qs.iterator(chunk_size=opts['batch_size']):
            result = catalogue.upsert_catalogue_metadata(document, dry_run=dry)
            if dry:
                material_type = result['material_type']
                source = result['metadata_source']
            else:
                material_type = result.material_type
                source = result.metadata_source
            counts[material_type] = counts.get(material_type, 0) + 1
            processed += 1
        action = 'would backfill' if dry else 'backfilled'
        self.stdout.write(f'{action} {processed} documents: {counts} (source breakdown available per row)')
