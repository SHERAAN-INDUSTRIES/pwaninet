from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone
from calling.models import Call
from calling.services import expire


class Command(BaseCommand):
    help = ('Expire unanswered voice invitations and reconcile abandoned '
            'active calls. The calling.tasks.reconcile_calls Celery beat task '
            'runs the same checks periodically; this command is the manual/cron '
            'equivalent.')

    def handle(self, *args, **options):
        count = 0
        for pk in Call.objects.filter(status='inviting', expires_at__lte=timezone.now()).values_list('pk', flat=True):
            with transaction.atomic():
                expire(Call.objects.select_for_update().get(pk=pk))
                count += 1
        self.stdout.write(f'Processed {count} expired invitations.')

        from calling.tasks import reconcile_calls
        result = reconcile_calls()
        self.stdout.write(
            f"Reconciliation: {result.get('reaped', 0)} abandoned calls reaped, "
            f"{result.get('cleaned', 0)} media cleanups retried.")
