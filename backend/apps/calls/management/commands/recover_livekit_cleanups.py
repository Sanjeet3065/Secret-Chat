from django.core.management.base import BaseCommand

from apps.calls.recovery import process_pending_livekit_cleanups


class Command(BaseCommand):
    help = "Retry durable pending LiveKit participant revocations and room deletions."

    def add_arguments(self, parser) -> None:  # type: ignore[override]
        parser.add_argument(
            "--batch-size",
            type=int,
            default=50,
            help="Maximum number of pending LiveKit cleanup operations to process in this run.",
        )
        parser.add_argument(
            "--force",
            action="store_true",
            help="Process pending jobs immediately regardless of scheduled next_retry_at backoff.",
        )

    def handle(self, *args, **options) -> None:  # type: ignore[override]
        summary = process_pending_livekit_cleanups(
            batch_size=options["batch_size"],
            force_due=bool(options["force"]),
        )
        self.stdout.write(
            self.style.SUCCESS(
                f"LiveKit cleanup recovery attempted={summary['attempted']} "
                f"resolved={summary['resolved']} rescheduled={summary['rescheduled']} "
                f"exhausted={summary['exhausted']} skipped={summary['skipped']}."
            )
        )
