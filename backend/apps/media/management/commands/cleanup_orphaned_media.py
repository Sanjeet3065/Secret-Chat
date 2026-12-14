from django.core.management.base import BaseCommand

from apps.media.services import purge_expired_and_orphaned_media


class Command(BaseCommand):
    help = "Expire overdue media upload sessions and purge orphaned unattached objects."

    def add_arguments(self, parser) -> None:  # type: ignore[override]
        parser.add_argument(
            "--older-than-minutes",
            type=int,
            default=None,
            help="Override retention window (in minutes) before unattached blobs are cleaned up.",
        )

    def handle(self, *args, **options) -> None:  # type: ignore[override]
        summary = purge_expired_and_orphaned_media(
            older_than_minutes=options.get("older_than_minutes")
        )
        self.stdout.write(
            self.style.SUCCESS(
                f"Expired {summary['expired_pending']} pending sessions; "
                f"deleted {summary['deleted_orphans']} orphaned media objects."
            )
        )
