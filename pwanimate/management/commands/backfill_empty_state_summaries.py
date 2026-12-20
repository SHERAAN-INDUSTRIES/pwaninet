"""Backfill empty-state summaries for each active user's recent chats."""

import time

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.db.models import Count, Max

from pwanimate.models import PwanimateConversation
from pwanimate.services.conversation_summary import summarize_conversation


class Command(BaseCommand):
    help = (
        "Summarize each active user's last chats for the personalized "
        "Spark empty state. Rate-limited; safe to re-run (already-summarized "
        "conversations are skipped unless --force is passed)."
    )

    def add_arguments(self, parser):
        parser.add_argument("--per-user", type=int, default=20,
                            help="Most recent chats to summarize per user (default 20).")
        parser.add_argument("--user", type=int, default=None,
                            help="Restrict to a single user id.")
        parser.add_argument("--sleep", type=float, default=0.5,
                            help="Seconds to wait between LLM calls (default 0.5).")
        parser.add_argument("--force", action="store_true",
                            help="Re-summarize conversations that already have a summary.")
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **options):
        per_user = max(1, options["per_user"])
        sleep_seconds = max(0.0, options["sleep"])
        User = get_user_model()

        users = User.objects.annotate(
            conv_count=Count("pwanimate_conversations", distinct=True),
        ).filter(conv_count__gt=0).order_by("pk")
        if options["user"]:
            users = users.filter(pk=options["user"])

        total = summarized = skipped = failed = 0
        for user in users.iterator():
            conversations = list(
                PwanimateConversation.objects
                .filter(user=user)
                .annotate(last_message_at=Max("messages__created_at"))
                .exclude(last_message_at__isnull=True)
                .order_by("-last_message_at")[:per_user]
            )
            for conversation in conversations:
                if not options["force"] and conversation.summarized_at is not None:
                    skipped += 1
                    continue
                if options["dry_run"]:
                    total += 1
                    continue
                total += 1
                try:
                    summarize_conversation(conversation)
                    summarized += 1
                except Exception:
                    failed += 1
                    self.stderr.write(
                        self.style.WARNING(
                            f"Summary failed for conversation {conversation.pk} "
                            f"(user {user.pk})"
                        )
                    )
                time.sleep(sleep_seconds)

        if options["dry_run"]:
            self.stdout.write(f"Would summarize up to {total} conversations.")
            return
        self.stdout.write(self.style.SUCCESS(
            f"Done: {summarized} summarized, {skipped} skipped, {failed} failed "
            f"(of {total} candidates)."
        ))
