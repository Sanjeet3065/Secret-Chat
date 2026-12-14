from django.core.management.base import BaseCommand

from apps.calls.services import expire_overdue_calls
from apps.messaging.realtime import dispatch_group_event_sync, user_group_name


class Command(BaseCommand):
    help = "Mark overdue ringing calls missed, close stale rooms, and retry LiveKit cleanups."

    def handle(self, *args, **options) -> None:  # type: ignore[override]
        summary = expire_overdue_calls(include_stale_active=True)

        for ev in summary.get("ws_events") or []:
            target_uid = ev.get("target_auth_user_id")
            payload = ev.get("payload")
            if target_uid and isinstance(payload, dict):
                dispatch_group_event_sync(user_group_name(target_uid), payload)

        lk = summary.get("livekit_cleanup") or {}
        self.stdout.write(
            self.style.SUCCESS(
                f"Marked {summary['missed_count']} ringing calls missed; "
                f"closed {summary['connect_timeout_count']} connect-timeout, "
                f"{summary['reconnect_timeout_count']} reconnect-timeout, "
                f"{summary['stale_ended_count']} stale active calls; "
                f"LiveKit cleanup resolved={lk.get('resolved', 0)} "
                f"rescheduled={lk.get('rescheduled', 0)} exhausted={lk.get('exhausted', 0)}."
            )
        )
