"""Durable, idempotent LiveKit revocation & room cleanup recovery service."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from django.conf import settings
from django.db import IntegrityError, connection, transaction
from django.utils import timezone

from apps.calls.livekit_gateway import (
    LiveKitError,
    LiveKitGateway,
    LiveKitUnavailableError,
    get_livekit_gateway,
)
from apps.calls.models import AudioCall, AudioCallEvent, AudioCallParticipant, LiveKitPendingCleanup
from apps.common.db_context import rls_elevated_scope

logger = logging.getLogger(__name__)


def compute_backoff_seconds(attempt_count: int) -> int:
    """Bounded exponential backoff between LiveKit cleanup attempts."""
    base = max(1, int(getattr(settings, "LIVEKIT_CLEANUP_RETRY_BASE_SECONDS", 15)))
    cap = max(base, int(getattr(settings, "LIVEKIT_CLEANUP_RETRY_MAX_SECONDS", 300)))
    exponent = max(0, min(int(attempt_count) - 1, 10))
    return min(cap, base * (2**exponent))


def _configured_max_attempts() -> int:
    return max(2, min(int(getattr(settings, "LIVEKIT_CLEANUP_MAX_ATTEMPTS", 6)), 20))


def _lock_qs(qs: Any) -> Any:
    if getattr(connection.features, "has_select_for_update_skip_locked", False):
        return qs.select_for_update(skip_locked=True)
    return qs.select_for_update()


def enqueue_pending_livekit_cleanup(
    *,
    call: AudioCall,
    operation_type: str,
    target_livekit_identity: uuid.UUID | None = None,
    reason: str = "",
    error: BaseException | None = None,
    actor_auth_user_id: uuid.UUID | None = None,
    emit_pending_event: bool = True,
    now: datetime | None = None,
) -> LiveKitPendingCleanup:
    """
    Persist a restart-safe pending LiveKit revocation/deletion job without mutating
    or restoring any participant authorization or call state.
    """
    if operation_type not in {
        LiveKitPendingCleanup.OperationType.REMOVE_PARTICIPANT,
        LiveKitPendingCleanup.OperationType.DELETE_ROOM,
    }:
        raise ValueError(f"Unsupported LiveKit cleanup operation_type={operation_type!r}")
    if (
        operation_type == LiveKitPendingCleanup.OperationType.REMOVE_PARTICIPANT
        and target_livekit_identity is None
    ):
        raise ValueError("target_livekit_identity is required for remove_participant cleanup.")
    if operation_type == LiveKitPendingCleanup.OperationType.DELETE_ROOM:
        target_livekit_identity = None

    ts = now or timezone.now()
    err_code = type(error).__name__[:64] if error is not None else "LiveKitUnavailableError"
    next_retry = ts + timedelta(seconds=compute_backoff_seconds(1))

    with transaction.atomic(), rls_elevated_scope("app.allow_call_cleanup"):
        existing_filter: dict[str, Any] = {
            "operation_type": operation_type,
            "target_room_name": call.livekit_room_name,
            "status__in": [
                LiveKitPendingCleanup.Status.PENDING,
                LiveKitPendingCleanup.Status.EXHAUSTED,
            ],
        }
        if operation_type == LiveKitPendingCleanup.OperationType.REMOVE_PARTICIPANT:
            existing_filter["target_livekit_identity"] = target_livekit_identity
        else:
            existing_filter["target_livekit_identity__isnull"] = True

        item = LiveKitPendingCleanup.objects.filter(**existing_filter).first()
        if item is None:
            try:
                with transaction.atomic():
                    item = LiveKitPendingCleanup.objects.create(
                        call=call,
                        operation_type=operation_type,
                        target_room_name=call.livekit_room_name,
                        target_livekit_identity=target_livekit_identity,
                        status=LiveKitPendingCleanup.Status.PENDING,
                        reason=(reason or "")[:48],
                        attempt_count=1,
                        max_attempts=_configured_max_attempts(),
                        next_retry_at=next_retry,
                        last_attempt_at=ts,
                        last_error_code=err_code,
                    )
            except IntegrityError:
                item = LiveKitPendingCleanup.objects.filter(**existing_filter).get()

        if emit_pending_event:
            event_type = (
                "livekit_revocation_pending"
                if operation_type == LiveKitPendingCleanup.OperationType.REMOVE_PARTICIPANT
                else "livekit_room_cleanup_pending"
            )
            AudioCallEvent.objects.create(
                call=call,
                actor_auth_user_id=actor_auth_user_id,
                event_type=event_type,
                metadata={
                    "reason": (reason or "")[:48],
                    "err": err_code,
                },
            )
    return item


def execute_livekit_participant_eviction(
    *,
    call: AudioCall,
    target_livekit_identity: uuid.UUID,
    reason: str,
    actor_auth_user_id: uuid.UUID | None = None,
    emit_pending_event: bool = True,
    now: datetime | None = None,
    gateway_getter: Callable[[], LiveKitGateway] | None = None,
) -> bool:
    """Attempt immediate LiveKit eviction; enqueue durable retry cleanly on failure."""
    getter = gateway_getter or get_livekit_gateway
    try:
        gateway = getter()
        gateway.remove_participant(
            room_name=call.livekit_room_name,
            identity=str(target_livekit_identity),
        )
        return True
    except (LiveKitError, LiveKitUnavailableError) as exc:
        logger.warning(
            "LiveKit participant revocation deferred call_ref=%s err=%s",
            str(call.id)[:8],
            type(exc).__name__,
        )
        enqueue_pending_livekit_cleanup(
            call=call,
            operation_type=LiveKitPendingCleanup.OperationType.REMOVE_PARTICIPANT,
            target_livekit_identity=target_livekit_identity,
            reason=reason,
            error=exc,
            actor_auth_user_id=actor_auth_user_id,
            emit_pending_event=emit_pending_event,
            now=now,
        )
        return False


def execute_livekit_room_cleanup(
    *,
    call: AudioCall,
    participant_identities: list[uuid.UUID] | None = None,
    reason: str,
    actor_auth_user_id: uuid.UUID | None = None,
    emit_pending_event: bool = True,
    now: datetime | None = None,
    gateway_getter: Callable[[], LiveKitGateway] | None = None,
) -> bool:
    """
    Evict any remaining room participants and delete the LiveKit room.
    On failure, persist durable pending cleanup records without deleting live rooms
    or altering DB revocation state.
    """
    failed_identities: list[tuple[uuid.UUID, BaseException]] = []
    getter = gateway_getter or get_livekit_gateway
    gateway = None
    try:
        gateway = getter()
    except (LiveKitError, LiveKitUnavailableError) as exc:
        logger.warning(
            "LiveKit gateway unavailable during teardown call_ref=%s err=%s",
            str(call.id)[:8],
            type(exc).__name__,
        )
        enqueue_pending_livekit_cleanup(
            call=call,
            operation_type=LiveKitPendingCleanup.OperationType.DELETE_ROOM,
            reason=reason,
            error=exc,
            actor_auth_user_id=actor_auth_user_id,
            emit_pending_event=emit_pending_event,
            now=now,
        )
        return False

    for ident in participant_identities or []:
        try:
            gateway.remove_participant(
                room_name=call.livekit_room_name,
                identity=str(ident),
            )
        except (LiveKitError, LiveKitUnavailableError) as exc:
            failed_identities.append((ident, exc))

    try:
        gateway.delete_room(room_name=call.livekit_room_name)
    except (LiveKitError, LiveKitUnavailableError) as exc:
        logger.warning(
            "LiveKit room deletion deferred call_ref=%s err=%s",
            str(call.id)[:8],
            type(exc).__name__,
        )
        for ident, ident_exc in failed_identities:
            enqueue_pending_livekit_cleanup(
                call=call,
                operation_type=LiveKitPendingCleanup.OperationType.REMOVE_PARTICIPANT,
                target_livekit_identity=ident,
                reason=reason,
                error=ident_exc,
                actor_auth_user_id=actor_auth_user_id,
                emit_pending_event=False,
                now=now,
            )
        enqueue_pending_livekit_cleanup(
            call=call,
            operation_type=LiveKitPendingCleanup.OperationType.DELETE_ROOM,
            reason=reason,
            error=exc,
            actor_auth_user_id=actor_auth_user_id,
            emit_pending_event=emit_pending_event,
            now=now,
        )
        return False

    # delete_room succeeded on LiveKit Cloud: any individual failed participant kick
    # resolves with room teardown, and earlier pending operations resolve cleanly.
    with transaction.atomic(), rls_elevated_scope("app.allow_call_cleanup"):
        ts = now or timezone.now()
        LiveKitPendingCleanup.objects.filter(
            call=call,
            target_room_name=call.livekit_room_name,
            status=LiveKitPendingCleanup.Status.PENDING,
        ).update(
            status=LiveKitPendingCleanup.Status.RESOLVED,
            resolved_at=ts,
            last_error_code="",
            updated_at=ts,
        )
    return True


def _resolve_stale_or_safe_skip(
    item: LiveKitPendingCleanup,
    *,
    now: datetime,
    reason_code: str,
) -> None:
    item.status = LiveKitPendingCleanup.Status.RESOLVED
    item.resolved_at = now
    item.last_attempt_at = now
    item.last_error_code = reason_code[:64]
    item.save(
        update_fields=[
            "status",
            "resolved_at",
            "last_attempt_at",
            "last_error_code",
            "updated_at",
        ]
    )


def process_pending_livekit_cleanups(
    *,
    batch_size: int = 50,
    now: datetime | None = None,
    force_due: bool = False,
    gateway: LiveKitGateway | None = None,
) -> dict[str, int]:
    """
    Execute due pending LiveKit eviction & room deletion retries idempotently.
    Strictly preserves DB revocation state and guards against deleting another call's room.
    """
    ts = now or timezone.now()
    bounded_batch = max(1, min(int(batch_size), 200))

    with transaction.atomic(), rls_elevated_scope("app.allow_call_cleanup"):
        due_qs = LiveKitPendingCleanup.objects.filter(
            status=LiveKitPendingCleanup.Status.PENDING
        ).order_by("next_retry_at", "created_at", "id")
        if not force_due:
            due_qs = due_qs.filter(next_retry_at__lte=ts)
        candidate_ids = list(due_qs.values_list("id", flat=True)[:bounded_batch])

    summary = {
        "attempted": 0,
        "resolved": 0,
        "rescheduled": 0,
        "exhausted": 0,
        "skipped": 0,
    }

    for item_id in candidate_ids:
        with transaction.atomic(), rls_elevated_scope("app.allow_call_cleanup"):
            item = (
                _lock_qs(LiveKitPendingCleanup.objects)
                .filter(id=item_id, status=LiveKitPendingCleanup.Status.PENDING)
                .first()
            )
            if item is None:
                continue
            if not force_due and item.next_retry_at > ts:
                continue

            call = AudioCall.objects.select_for_update().filter(id=item.call_id).first()
            if call is None or call.livekit_room_name != item.target_room_name:
                _resolve_stale_or_safe_skip(
                    item,
                    now=ts,
                    reason_code="room_mismatch_or_missing",
                )
                summary["skipped"] += 1
                continue

            if item.operation_type == LiveKitPendingCleanup.OperationType.DELETE_ROOM:
                other_active_same_room = (
                    AudioCall.objects.filter(livekit_room_name=item.target_room_name)
                    .exclude(id=call.id)
                    .exists()
                )
                if call.status not in AudioCall.TERMINAL_STATUSES or other_active_same_room:
                    _resolve_stale_or_safe_skip(
                        item,
                        now=ts,
                        reason_code="skipped_non_terminal_room",
                    )
                    summary["skipped"] += 1
                    continue
            else:
                # Never evict an authorized active participant row under REMOVE_PARTICIPANT
                still_authorized = AudioCallParticipant.objects.filter(
                    call=call,
                    livekit_identity=item.target_livekit_identity,
                    is_active=True,
                ).exists()
                if still_authorized and call.status not in AudioCall.TERMINAL_STATUSES:
                    _resolve_stale_or_safe_skip(
                        item,
                        now=ts,
                        reason_code="skipped_active_participant",
                    )
                    summary["skipped"] += 1
                    continue

            summary["attempted"] += 1
            try:
                active_gateway = gateway or get_livekit_gateway()
                if item.operation_type == LiveKitPendingCleanup.OperationType.REMOVE_PARTICIPANT:
                    active_gateway.remove_participant(
                        room_name=item.target_room_name,
                        identity=str(item.target_livekit_identity),
                    )
                else:
                    active_gateway.delete_room(room_name=item.target_room_name)
            except (LiveKitError, LiveKitUnavailableError) as exc:
                err_code = type(exc).__name__[:64]
                item.attempt_count += 1
                item.last_attempt_at = ts
                item.last_error_code = err_code
                if item.attempt_count >= item.max_attempts:
                    item.status = LiveKitPendingCleanup.Status.EXHAUSTED
                    item.save(
                        update_fields=[
                            "attempt_count",
                            "last_attempt_at",
                            "last_error_code",
                            "status",
                            "updated_at",
                        ]
                    )
                    AudioCallEvent.objects.create(
                        call=call,
                        event_type="livekit_cleanup_exhausted",
                        metadata={
                            "op": item.operation_type,
                            "attempts": item.attempt_count,
                            "err": err_code,
                        },
                    )
                    logger.error(
                        "ALERT: LiveKit cleanup exhausted op=%s call_ref=%s attempts=%d err=%s",
                        item.operation_type,
                        str(call.id)[:8],
                        item.attempt_count,
                        err_code,
                    )
                    summary["exhausted"] += 1
                else:
                    delay_secs = compute_backoff_seconds(item.attempt_count)
                    item.next_retry_at = ts + timedelta(seconds=delay_secs)
                    item.save(
                        update_fields=[
                            "attempt_count",
                            "last_attempt_at",
                            "last_error_code",
                            "next_retry_at",
                            "updated_at",
                        ]
                    )
                    logger.warning(
                        "LiveKit cleanup retry deferred op=%s call_ref=%s "
                        "attempt=%d/%d next_in=%ds err=%s",
                        item.operation_type,
                        str(call.id)[:8],
                        item.attempt_count,
                        item.max_attempts,
                        delay_secs,
                        err_code,
                    )
                    summary["rescheduled"] += 1
                continue

            item.attempt_count += 1
            item.last_attempt_at = ts
            item.resolved_at = ts
            item.last_error_code = ""
            item.status = LiveKitPendingCleanup.Status.RESOLVED
            item.save(
                update_fields=[
                    "attempt_count",
                    "last_attempt_at",
                    "resolved_at",
                    "last_error_code",
                    "status",
                    "updated_at",
                ]
            )
            AudioCallEvent.objects.create(
                call=call,
                event_type="livekit_cleanup_resolved",
                metadata={
                    "op": item.operation_type,
                    "attempts": item.attempt_count,
                },
            )
            summary["resolved"] += 1

    return summary
