"""Resumable, bounded backfill for approved Spark personal-memory embeddings.

This command never enables memory, never imports conversation history, and only
considers approved facts owned by users whose current consent is effective.
Run it with ``--dry-run`` first; reruns are idempotent because facts that are
already embedded with the active model/dimensions/source revision are skipped.
"""

from django.core.management.base import BaseCommand, CommandError

from pwanimate.services.memory_embeddings import MemoryEmbeddingService


class Command(BaseCommand):
    help = "Backfill embeddings for approved Spark personal-memory facts (idempotent, resumable)."

    def add_arguments(self, parser):
        parser.add_argument("--batch-size", type=int, default=None,
                            help="Facts per provider request batch (default: setting or 32).")
        parser.add_argument("--limit", type=int, default=None,
                            help="Maximum facts to scan in this run; omit for all.")
        parser.add_argument("--start-after", default=None,
                            help="Resume after this fact UUID (from a previous run).")
        parser.add_argument("--provider", default=None,
                            help="Optional embedding provider override, e.g. selfhosted or mock.")
        parser.add_argument("--dry-run", action="store_true",
                            help="Report how many facts need embedding without calling the provider.")
        parser.add_argument("--force", action="store_true",
                            help="Re-embed even when the stored vector is current.")

    def handle(self, *args, **options):
        from django.conf import settings

        batch_size = options["batch_size"]
        if batch_size is None:
            batch_size = int(getattr(settings, "SPARK_MEMORY_BACKFILL_BATCH_SIZE", 32))
        if batch_size < 1:
            raise CommandError("--batch-size must be at least 1")
        limit = options["limit"]
        if limit is not None and limit < 0:
            raise CommandError("--limit must be zero or greater")
        summary = MemoryEmbeddingService.backfill(
            batch_size=batch_size,
            limit=limit,
            dry_run=options["dry_run"],
            start_after=options["start_after"],
            provider_name=options["provider"],
            force=options["force"],
        )
        status = summary.get("status")
        if status == "dimension_unsupported":
            raise CommandError(
                f"Provider model {summary.get('model')} returns {summary.get('dimensions')} "
                "dimensions; Spark personal memory requires 768."
            )
        if status == "provider_unconfigured":
            raise CommandError("The selected embedding provider is not configured.")
        if status == "provider_failure":
            raise CommandError(
                f"Embedding provider failed ({summary.get('error', 'unknown')}); "
                f"resume with --start-after {summary.get('next_start_after')}."
            )
        if status == "provider_mismatch":
            raise CommandError("Embedding provider returned the wrong number of vectors.")

        prefix = "Would scan" if options["dry_run"] else "Scanned"
        self.stdout.write(
            f"{prefix} {summary['scanned']} approved fact(s); "
            f"embedded={summary['embedded']} skipped={summary['skipped']} "
            f"stale={summary['stale']} invalid={summary['invalid']} "
            f"model={summary['model']} dimensions={summary['dimensions']}"
        )
        if summary.get("next_start_after"):
            self.stdout.write(f"Resume after: {summary['next_start_after']}")
        if status == "ok":
            self.stdout.write(self.style.SUCCESS("Spark memory embedding backfill complete."))
        else:
            self.stdout.write(self.style.WARNING(f"Backfill status: {status}"))
