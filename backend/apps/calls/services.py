"""Authoritative domain services for Phase 08 1:1 audio calling, LiveKit tokens, & cleanup."""

from __future__ import annotations

import logging
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.models import Q, QuerySet
from django.utils import timezone

from apps.accounts.services import record_audit_event
from apps.calls.livekit_gateway import (
    LiveKitError,
    LiveKitUnavailableError,
    get_livekit_gateway,
)
from apps.calls.models import AudioCall, AudioCallEvent, AudioCallParticipant
from apps.calls.recovery import (
    execute_livekit_participant_eviction,
    execute_livekit_room_cleanup,
    process_pending_livekit_cleanups,
)
from apps.common.db_context import rls_elevated_scope
from apps.contacts.services import is_blocked_pair
from apps.messaging.models import DirectConversation
from apps.profiles.models import UserProfile

logger = logging.getLogger(__name__)


class CallConflictError(Exception):
    """Raised when an active call conflict prevents initiating or accepting another call."""


def _ring_timeout_seconds() -> int:
    return int(getattr(settings, "AUDIO_CALL_RING_TIMEOUT_SECONDS", 35))


def _connect_timeout_seconds() -> int:
    return int(getattr(settings, "AUDIO_CALL_CONNECT_TIMEOUT_SECONDS", 45))


def _reconnect_window_seconds() -> int:
    return int(getattr(settings, "AUDIO_CALL_RECONNECT_WINDOW_SECONDS", 30))


def _livekit_token_ttl_seconds() -> int:
    return int(getattr(settings, "LIVEKIT_TOKEN_TTL_SECONDS", 90))


def _room_empty_timeout_seconds() -> int:
    return int(getattr(settings, "LIVEKIT_ROOM_TIMEOUT_SECONDS", 60))


def _select_for_update_ordered(qs: QuerySet[Any]) -> QuerySet[Any]:
    """Acquire row locks in deterministic ID order without PostgreSQL worker contention."""
    ordered = qs.order_by("id")
    if getattr(connection.features, "has_select_for_update_skip_locked", False):
        return ordered.select_for_update(skip_locked=True)
    return ordered.select_for_update()


def _lock_user_pair_ordered(
    user_a: uuid.UUID, user_b: uuid.UUID
) -> dict[uuid.UUID, UserProfile]:
    """
    Lock both user profile rows in canonical sorted auth_user_id order inside a transaction
    to serialize concurrent call initiations without deadlocks.
    """
    ordered_ids = sorted([user_a, user_b])
    with rls_elevated_scope("app.allow_call_cleanup"):
        locked = list(
            UserProfile.objects.select_for_update()
            .filter(auth_user_id__in=ordered_ids)
            .order_by("auth_user_id")
        )
    return {p.auth_user_id: p for p in locked}


def _compute_connected_duration_seconds(call: AudioCall, now: datetime) -> int:
    """Calculate net connected talk time, excluding ringing and disconnected reconnect intervals."""
    if call.connected_at is None:
        return 0
    elapsed = max(0, int((now - call.connected_at).total_seconds()))
    extra_disconnected = (
        max(0, int((now - call.disconnected_at).total_seconds()))
        if call.disconnected_at is not None
        else 0
    )
    return max(0, elapsed - int(call.disconnected_seconds or 0) - extra_disconnected)


def _require_active_profile(auth_user_id: uuid.UUID) -> UserProfile:
    prof = UserProfile.objects.filter(auth_user_id=auth_user_id).first()
    if prof is None or prof.account_status != UserProfile.AccountStatus.ACTIVE:
        raise PermissionDenied("Active account is required for audio calling.")
    return prof


def _get_display_names_map(user_ids: list[uuid.UUID]) -> dict[uuid.UUID, str]:
    if not user_ids:
        return {}
    return {
        p.auth_user_id: p.display_name
        for p in UserProfile.objects.filter(auth_user_id__in=user_ids)
    }


def _safe_delete_livekit_room(
    room_name: str,
    *,
    call: AudioCall | None = None,
    reason: str = "teardown",
    actor_auth_user_id: uuid.UUID | None = None,
    now: datetime | None = None,
) -> bool:
    if call is not None:
        return execute_livekit_room_cleanup(
            call=call,
            reason=reason,
            actor_auth_user_id=actor_auth_user_id,
            emit_pending_event=True,
            now=now,
            gateway_getter=get_livekit_gateway,
        )
    try:
        gateway = get_livekit_gateway()
        gateway.delete_room(room_name=room_name)
        return True
    except (LiveKitError, LiveKitUnavailableError) as exc:
        logger.warning("LiveKit room deletion deferred (%s).", type(exc).__name__)
        return False


def serialize_call_for_viewer(
    call: AudioCall,
    *,
    viewer_auth_user_id: uuid.UUID,
    participants: list[AudioCallParticipant] | None = None,
    display_names: dict[uuid.UUID, str] | None = None,
) -> dict[str, Any]:
    """
    Serialize call record strictly scoped for one participant.
    Never exposes phone numbers, raw auth UUIDs, internal DB tokens, or livekit_room_name.
    """
    if call.call_scope == AudioCall.Scope.GROUP:
        from apps.calls.group_services import serialize_group_call_for_viewer

        return serialize_group_call_for_viewer(
            call,
            viewer_auth_user_id=viewer_auth_user_id,
            participants=participants,
            display_names=display_names,
        )

    is_caller = call.caller_auth_user_id == viewer_auth_user_id
    peer_uid = call.callee_auth_user_id if is_caller else call.caller_auth_user_id
    uid_lookup = [call.caller_auth_user_id]
    if peer_uid is not None:
        uid_lookup.append(peer_uid)
    names = display_names or _get_display_names_map(uid_lookup)
    peer_name = names.get(peer_uid, "Member") if peer_uid is not None else "Member"

    parts = (
        participants
        if participants is not None
        else list(AudioCallParticipant.objects.filter(call=call))
    )
    my_part = next((p for p in parts if p.auth_user_id == viewer_auth_user_id), None)
    peer_part = next((p for p in parts if p.auth_user_id == peer_uid), None) if peer_uid else None

    public_end_reason = call.end_reason
    if (
        call.end_reason == "blocked"
        and call.ended_by_auth_user_id != viewer_auth_user_id
    ):
        public_end_reason = "unavailable"

    active_count = sum(
        1 for p in parts if p.state == AudioCallParticipant.State.JOINED and p.is_active
    )

    return {
        "id": str(call.id),
        "conversation_id": str(call.direct_conversation_id),
        "group_id": None,
        "group_name": None,
        "call_scope": call.call_scope,
        "media_mode": call.media_mode,
        "encryption_mode": call.encryption_mode,
        "e2ee_enabled": call.encryption_mode == AudioCall.EncryptionMode.SFRAME_E2EE_V1,
        "sframe_required": bool(call.sframe_required),
        "sframe_key_epoch": int(call.sframe_key_epoch),
        "direction": "outgoing" if is_caller else "incoming",
        "my_role": "caller" if is_caller else "callee",
        "is_initiator": bool(is_caller),
        "can_end_call": True,
        "peer_display_name": peer_name,
        "initiator_display_name": names.get(call.caller_auth_user_id, "Member"),
        "status": call.status,
        "my_participant_state": my_part.state if my_part else "",
        "peer_participant_state": peer_part.state if peer_part else "",
        "max_participants": 2,
        "active_participant_count": active_count,
        "participants": [],
        "initiated_at": call.initiated_at.isoformat(),
        "ringing_at": call.ringing_at.isoformat() if call.ringing_at else None,
        "ring_expires_at": call.ring_expires_at.isoformat(),
        "accepted_at": call.accepted_at.isoformat() if call.accepted_at else None,
        "connected_at": call.connected_at.isoformat() if call.connected_at else None,
        "ended_at": call.ended_at.isoformat() if call.ended_at else None,
        "duration_seconds": call.duration_seconds,
        "ended_by_me": bool(
            call.ended_by_auth_user_id and call.ended_by_auth_user_id == viewer_auth_user_id
        ),
        "end_reason": public_end_reason,
        "created_at": call.created_at.isoformat(),
        "updated_at": call.updated_at.isoformat(),
    }


def _build_ws_pair_events(
    call: AudioCall,
    *,
    event_type: str,
    extra: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    participants = list(AudioCallParticipant.objects.filter(call=call))
    names = _get_display_names_map([call.caller_auth_user_id, call.callee_auth_user_id])
    events: list[dict[str, Any]] = []
    for target_uid in (call.caller_auth_user_id, call.callee_auth_user_id):
        payload: dict[str, Any] = {
            "type": event_type,
            "call": serialize_call_for_viewer(
                call,
                viewer_auth_user_id=target_uid,
                participants=participants,
                display_names=names,
            ),
        }
        if extra:
            payload.update(extra)
        events.append({"target_auth_user_id": str(target_uid), "payload": payload})
    return events


def _mark_call_missed_in_tx(call: AudioCall, now: datetime) -> list[dict[str, Any]]:
    if call.call_scope == AudioCall.Scope.GROUP:
        from apps.calls.group_services import _mark_group_call_missed_in_tx

        return _mark_group_call_missed_in_tx(call, now)
    call.status = AudioCall.Status.MISSED
    call.ended_at = now
    call.duration_seconds = 0
    call.end_reason = "ring_timeout"
    call.save(
        update_fields=["status", "ended_at", "duration_seconds", "end_reason", "updated_at"]
    )
    AudioCallParticipant.objects.filter(call=call, role=AudioCallParticipant.Role.CALLEE).update(
        state=AudioCallParticipant.State.MISSED,
        is_active=False,
        updated_at=now,
    )
    AudioCallParticipant.objects.filter(call=call, role=AudioCallParticipant.Role.CALLER).update(
        state=AudioCallParticipant.State.LEFT,
        is_active=False,
        left_at=now,
        updated_at=now,
    )
    AudioCallEvent.objects.create(
        call=call,
        event_type="missed",
        metadata={"reason": "ring_timeout"},
    )
    _safe_delete_livekit_room(
        call.livekit_room_name,
        call=call,
        reason="ring_timeout",
        now=now,
    )
    return _build_ws_pair_events(call, event_type="call.missed")


def _mark_call_terminated_on_block_in_tx(
    call: AudioCall,
    *,
    actor_auth_user_id: uuid.UUID | None,
    now: datetime,
) -> list[dict[str, Any]]:
    participants = list(AudioCallParticipant.objects.filter(call=call))
    dur = _compute_connected_duration_seconds(call, now)
    call.status = AudioCall.Status.ENDED
    call.ended_at = now
    call.duration_seconds = dur
    call.ended_by_auth_user_id = actor_auth_user_id
    call.end_reason = "blocked"
    call.save(
        update_fields=[
            "status",
            "ended_at",
            "duration_seconds",
            "ended_by_auth_user_id",
            "end_reason",
            "updated_at",
        ]
    )
    AudioCallParticipant.objects.filter(call=call).update(
        state=AudioCallParticipant.State.LEFT,
        is_active=False,
        left_at=now,
        updated_at=now,
    )
    AudioCallEvent.objects.create(
        call=call,
        actor_auth_user_id=actor_auth_user_id,
        event_type="blocked_terminated",
        metadata={"reason": "blocked"},
    )
    from apps.e2ee.services import purge_call_e2ee_key_envelopes

    purge_call_e2ee_key_envelopes(call_id=call.id)
    execute_livekit_room_cleanup(
        call=call,
        participant_identities=[part.livekit_identity for part in participants],
        reason="blocked",
        actor_auth_user_id=actor_auth_user_id,
        emit_pending_event=True,
        now=now,
        gateway_getter=get_livekit_gateway,
    )

    # Deliver privacy-preserving reason: never disclose explicit block state to blocked peer.
    names = _get_display_names_map([call.caller_auth_user_id, call.callee_auth_user_id])
    events: list[dict[str, Any]] = []
    for target_uid in (call.caller_auth_user_id, call.callee_auth_user_id):
        viewer_reason = "blocked" if actor_auth_user_id == target_uid else "unavailable"
        events.append(
            {
                "target_auth_user_id": str(target_uid),
                "payload": {
                    "type": "call.ended",
                    "reason": viewer_reason,
                    "call": serialize_call_for_viewer(
                        call,
                        viewer_auth_user_id=target_uid,
                        participants=participants,
                        display_names=names,
                    ),
                },
            }
        )
    return events


def _finalize_stale_call_in_tx(
    call: AudioCall,
    *,
    target_status: str,
    end_reason: str,
    now: datetime,
) -> list[dict[str, Any]]:
    if call.call_scope == AudioCall.Scope.GROUP:
        from apps.calls.group_services import _finalize_group_stale_call_in_tx

        return _finalize_group_stale_call_in_tx(
            call, target_status=target_status, end_reason=end_reason, now=now
        )
    dur = (
        0
        if target_status == AudioCall.Status.FAILED and call.connected_at is None
        else _compute_connected_duration_seconds(call, now)
    )
    call.status = target_status
    call.ended_at = now
    call.duration_seconds = dur
    call.end_reason = end_reason
    call.save(
        update_fields=["status", "ended_at", "duration_seconds", "end_reason", "updated_at"]
    )
    AudioCallParticipant.objects.filter(call=call).update(
        state=AudioCallParticipant.State.LEFT,
        is_active=False,
        left_at=now,
        updated_at=now,
    )
    AudioCallEvent.objects.create(
        call=call,
        event_type="failed" if target_status == AudioCall.Status.FAILED else "ended",
        metadata={"reason": end_reason, "duration_seconds": dur},
    )
    _safe_delete_livekit_room(
        call.livekit_room_name,
        call=call,
        reason=end_reason,
        now=now,
    )
    ev_name = "call.failed" if target_status == AudioCall.Status.FAILED else "call.ended"
    return _build_ws_pair_events(call, event_type=ev_name, extra={"reason": end_reason})


def expire_overdue_calls(
    *,
    filter_user_ids: list[uuid.UUID] | None = None,
    filter_group_ids: list[uuid.UUID] | None = None,
    include_stale_active: bool = False,
) -> dict[str, Any]:
    """
    Idempotently expire:
      1. Overdue ringing calls past ring_expires_at (-> MISSED)
      2. Hung accepted calls that never connected past connect timeout (-> FAILED)
      3. Abandoned reconnecting calls past reconnect timeout (-> FAILED)
      4. Long-lived stale active calls past max lifetime (-> ENDED)
    """
    now = timezone.now()
    connect_cutoff = now - timedelta(seconds=_connect_timeout_seconds())
    reconnect_cutoff = now - timedelta(seconds=_reconnect_window_seconds())
    stale_active_secs = int(getattr(settings, "AUDIO_CALL_STALE_ACTIVE_TIMEOUT_SECONDS", 14400))
    stale_cutoff = now - timedelta(seconds=stale_active_secs)

    ws_events: list[dict[str, Any]] = []
    missed_count = 0
    connect_timeout_count = 0
    reconnect_timeout_count = 0
    stale_ended_count = 0

    def _scope(qs: QuerySet[AudioCall]) -> QuerySet[AudioCall]:
        if filter_user_ids or filter_group_ids:
            cond = Q()
            if filter_user_ids:
                cond |= (
                    Q(caller_auth_user_id__in=filter_user_ids)
                    | Q(callee_auth_user_id__in=filter_user_ids)
                    | Q(participants__auth_user_id__in=filter_user_ids)
                )
            if filter_group_ids:
                cond |= Q(group_conversation_id__in=filter_group_ids)
            return qs.filter(cond).distinct()
        return qs

    with transaction.atomic(), rls_elevated_scope("app.allow_call_cleanup"):
        for overdue in _select_for_update_ordered(
            _scope(
                AudioCall.objects.filter(
                    status__in=[AudioCall.Status.INITIATED, AudioCall.Status.RINGING],
                    ring_expires_at__lte=now,
                )
            )
        ):
            try:
                with transaction.atomic():
                    ws_events.extend(_mark_call_missed_in_tx(overdue, now))
                    missed_count += 1
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Stale call missed cleanup failed call_ref=%s err=%s",
                    str(overdue.id)[:8],
                    type(exc).__name__,
                )

        if include_stale_active:
            # Accepted calls that never connected WebRTC media within connect grace window
            for hung in _select_for_update_ordered(
                _scope(
                    AudioCall.objects.filter(
                        status=AudioCall.Status.ACCEPTED,
                        connected_at__isnull=True,
                        accepted_at__lt=connect_cutoff,
                    )
                )
            ):
                try:
                    with transaction.atomic():
                        ws_events.extend(
                            _finalize_stale_call_in_tx(
                                hung,
                                target_status=AudioCall.Status.FAILED,
                                end_reason="connect_timeout",
                                now=now,
                            )
                        )
                        connect_timeout_count += 1
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "Connect-timeout call cleanup failed call_ref=%s err=%s",
                        str(hung.id)[:8],
                        type(exc).__name__,
                    )

            # Reconnecting calls where both/either peer abandoned recovery past reconnect window
            for reconn in _select_for_update_ordered(
                _scope(
                    AudioCall.objects.filter(status=AudioCall.Status.RECONNECTING).filter(
                        Q(disconnected_at__lt=reconnect_cutoff)
                        | Q(disconnected_at__isnull=True, updated_at__lt=reconnect_cutoff)
                    )
                )
            ):
                try:
                    with transaction.atomic():
                        ws_events.extend(
                            _finalize_stale_call_in_tx(
                                reconn,
                                target_status=AudioCall.Status.FAILED,
                                end_reason="reconnect_timeout",
                                now=now,
                            )
                        )
                        reconnect_timeout_count += 1
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "Reconnect-timeout call cleanup failed call_ref=%s err=%s",
                        str(reconn.id)[:8],
                        type(exc).__name__,
                    )

            # Abandoned active calls exceeding maximum lifetime safety ceiling
            for stale in _select_for_update_ordered(
                _scope(
                    AudioCall.objects.filter(
                        status__in=[AudioCall.Status.ACCEPTED, AudioCall.Status.ACTIVE],
                        connected_at__isnull=False,
                        initiated_at__lt=stale_cutoff,
                    )
                )
            ):
                try:
                    with transaction.atomic():
                        ws_events.extend(
                            _finalize_stale_call_in_tx(
                                stale,
                                target_status=AudioCall.Status.ENDED,
                                end_reason="stale_timeout",
                                now=now,
                            )
                        )
                        stale_ended_count += 1
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "Stale active call cleanup failed call_ref=%s err=%s",
                        str(stale.id)[:8],
                        type(exc).__name__,
                    )

    livekit_cleanup = (
        process_pending_livekit_cleanups(now=now)
        if include_stale_active and filter_user_ids is None and filter_group_ids is None
        else {"attempted": 0, "resolved": 0, "rescheduled": 0, "exhausted": 0, "skipped": 0}
    )

    if missed_count or connect_timeout_count or reconnect_timeout_count or stale_ended_count:
        logger.info(
            "Call cleanup summary missed=%d connect_timeout=%d "
            "reconnect_timeout=%d stale_ended=%d",
            missed_count,
            connect_timeout_count,
            reconnect_timeout_count,
            stale_ended_count,
        )

    return {
        "missed_count": missed_count,
        "connect_timeout_count": connect_timeout_count,
        "reconnect_timeout_count": reconnect_timeout_count,
        "stale_ended_count": stale_ended_count,
        "livekit_cleanup": livekit_cleanup,
        "ws_events": ws_events,
    }


def _mint_livekit_credentials_for_participant(
    *,
    call: AudioCall,
    participant: AudioCallParticipant,
    display_name: str,
) -> dict[str, Any]:
    gateway = get_livekit_gateway()
    ttl = _livekit_token_ttl_seconds()
    token, expires_in = gateway.mint_participant_audio_token(
        room_name=call.livekit_room_name,
        identity=str(participant.livekit_identity),
        display_name=display_name,
        ttl_seconds=ttl,
    )
    participant.last_token_issued_at = timezone.now()
    participant.save(update_fields=["last_token_issued_at", "updated_at"])
    AudioCallEvent.objects.create(
        call=call,
        actor_auth_user_id=participant.auth_user_id,
        event_type="token_issued",
        metadata={"role": participant.role, "ttl_seconds": expires_in},
    )
    return {
        "url": gateway.get_public_url(),
        "token": token,
        "expires_in": expires_in,
        "media_mode": "audio_only",
        "audio_only": True,
        "encryption_mode": call.encryption_mode,
        "e2ee_enabled": call.encryption_mode == AudioCall.EncryptionMode.SFRAME_E2EE_V1,
        "sframe_required": bool(call.sframe_required),
        "sframe_key_epoch": int(call.sframe_key_epoch),
    }


def initiate_audio_call(
    *,
    caller_auth_user_id: uuid.UUID,
    conversation_id: uuid.UUID,
    client_call_id: str = "",
    require_sframe_e2ee: bool | None = None,
) -> dict[str, Any]:
    """Validate direct conversation membership & blocks, provision room, ring callee."""
    caller_prof = _require_active_profile(caller_auth_user_id)
    cleaned_cid = (client_call_id or "").strip()[:64]

    conv = DirectConversation.objects.filter(id=conversation_id).first()
    if conv is None or caller_auth_user_id not in {
        conv.participant_low_auth_id,
        conv.participant_high_auth_id,
    }:
        raise PermissionDenied("Conversation not found or access denied.")
    if conv.status != DirectConversation.Status.ACTIVE:
        raise ValidationError("Calls can only be started in active conversations.")

    callee_auth_user_id = (
        conv.participant_high_auth_id
        if caller_auth_user_id == conv.participant_low_auth_id
        else conv.participant_low_auth_id
    )
    if caller_auth_user_id == callee_auth_user_id:
        raise PermissionDenied("You cannot call yourself.")

    gateway = get_livekit_gateway()
    now = timezone.now()
    ring_expires = now + timedelta(seconds=_ring_timeout_seconds())

    with rls_elevated_scope("app.allow_call_cleanup"):
        expire_res = expire_overdue_calls(
            filter_user_ids=[caller_auth_user_id, callee_auth_user_id],
            include_stale_active=True,
        )

    ws_events: list[dict[str, Any]] = list(expire_res["ws_events"])
    created_room_name: str | None = None

    try:
        with transaction.atomic():
            locked_profiles = _lock_user_pair_ordered(caller_auth_user_id, callee_auth_user_id)
            caller_locked = locked_profiles.get(caller_auth_user_id) or caller_prof
            callee_locked = locked_profiles.get(callee_auth_user_id)
            if caller_locked.account_status != UserProfile.AccountStatus.ACTIVE:
                raise PermissionDenied("Active account is required for audio calling.")
            if (
                callee_locked is None
                or callee_locked.account_status != UserProfile.AccountStatus.ACTIVE
            ):
                raise PermissionDenied("Recipient account is not available for audio calls.")

            conv_locked = DirectConversation.objects.select_for_update().get(id=conv.id)
            if conv_locked.status != DirectConversation.Status.ACTIVE:
                raise ValidationError("Calls can only be started in active conversations.")
            if is_blocked_pair(caller_auth_user_id, callee_auth_user_id):
                raise PermissionDenied("Calling is not permitted for this conversation.")

            names = {
                caller_auth_user_id: caller_locked.display_name,
                callee_auth_user_id: callee_locked.display_name,
            }

            if cleaned_cid:
                existing = AudioCall.objects.filter(
                    caller_auth_user_id=caller_auth_user_id,
                    client_call_id=cleaned_cid,
                ).first()
                if existing is not None:
                    parts = list(AudioCallParticipant.objects.filter(call=existing))
                    caller_part = next(
                        (p for p in parts if p.auth_user_id == caller_auth_user_id), None
                    )
                    livekit_payload = None
                    if (
                        existing.status in AudioCall.ACTIVE_STATUSES
                        and caller_part is not None
                    ):
                        livekit_payload = _mint_livekit_credentials_for_participant(
                            call=existing,
                            participant=caller_part,
                            display_name=caller_locked.display_name,
                        )
                    return {
                        "call": serialize_call_for_viewer(
                            existing,
                            viewer_auth_user_id=caller_auth_user_id,
                            participants=parts,
                            display_names=names,
                        ),
                        "livekit": livekit_payload,
                        "created": False,
                        "ws_events": ws_events,
                    }

            caller_busy = AudioCall.objects.filter(
                Q(caller_auth_user_id=caller_auth_user_id)
                | Q(callee_auth_user_id=caller_auth_user_id),
                status__in=AudioCall.ACTIVE_STATUSES,
            ).exists()
            if caller_busy:
                raise CallConflictError("You already have an active audio call in progress.")

            # Check peer busy conflict cleanly under call-cleanup scope without revealing target
            with rls_elevated_scope("app.allow_call_cleanup"):
                callee_busy = (
                    AudioCall.objects.filter(
                        Q(caller_auth_user_id=callee_auth_user_id)
                        | Q(callee_auth_user_id=callee_auth_user_id),
                        status__in=AudioCall.ACTIVE_STATUSES,
                    ).exists()
                    or AudioCallParticipant.objects.filter(
                        auth_user_id=callee_auth_user_id,
                        is_active=True,
                    ).exists()
                )
            if callee_busy:
                raise CallConflictError("Recipient is currently busy on another call.")

            room_name = f"pmp-c-{secrets.token_urlsafe(18)}"
            sframe_req = (
                bool(require_sframe_e2ee)
                if require_sframe_e2ee is not None
                else bool(conv_locked.e2ee_enabled)
            )
            call = AudioCall.objects.create(
                direct_conversation=conv_locked,
                call_scope=AudioCall.Scope.INDIVIDUAL,
                media_mode=AudioCall.MediaMode.AUDIO_ONLY,
                caller_auth_user_id=caller_auth_user_id,
                callee_auth_user_id=callee_auth_user_id,
                client_call_id=cleaned_cid,
                livekit_room_name=room_name,
                status=AudioCall.Status.RINGING,
                encryption_mode=(
                    AudioCall.EncryptionMode.SFRAME_E2EE_V1
                    if sframe_req
                    else AudioCall.EncryptionMode.DTLS_SRTP_TRANSPORT
                ),
                sframe_required=sframe_req,
                initiated_at=now,
                ringing_at=now,
                ring_expires_at=ring_expires,
            )
            caller_part = AudioCallParticipant.objects.create(
                call=call,
                auth_user_id=caller_auth_user_id,
                role=AudioCallParticipant.Role.CALLER,
                state=AudioCallParticipant.State.INITIATED,
                is_active=True,
            )
            callee_part = AudioCallParticipant.objects.create(
                call=call,
                auth_user_id=callee_auth_user_id,
                role=AudioCallParticipant.Role.CALLEE,
                state=AudioCallParticipant.State.RINGING,
                is_active=True,
            )
            AudioCallEvent.objects.create(
                call=call,
                actor_auth_user_id=caller_auth_user_id,
                event_type="initiated",
                metadata={"media_mode": "audio_only"},
            )
            AudioCallEvent.objects.create(
                call=call,
                actor_auth_user_id=caller_auth_user_id,
                event_type="ringing",
                metadata={"ring_expires_at": ring_expires.isoformat()},
            )

            created_room_name = room_name
            gateway.create_audio_room(
                room_name=room_name,
                empty_timeout_seconds=_room_empty_timeout_seconds(),
            )
            livekit_payload = _mint_livekit_credentials_for_participant(
                call=call,
                participant=caller_part,
                display_name=caller_locked.display_name,
            )
    except IntegrityError as exc:
        if created_room_name:
            _safe_delete_livekit_room(created_room_name)
        if cleaned_cid:
            existing = AudioCall.objects.filter(
                caller_auth_user_id=caller_auth_user_id,
                client_call_id=cleaned_cid,
            ).first()
            if existing is not None:
                parts = list(AudioCallParticipant.objects.filter(call=existing))
                caller_part = next(
                    (p for p in parts if p.auth_user_id == caller_auth_user_id), None
                )
                lk_retry = None
                if existing.status in AudioCall.ACTIVE_STATUSES and caller_part is not None:
                    lk_retry = _mint_livekit_credentials_for_participant(
                        call=existing,
                        participant=caller_part,
                        display_name=caller_prof.display_name,
                    )
                return {
                    "call": serialize_call_for_viewer(
                        existing,
                        viewer_auth_user_id=caller_auth_user_id,
                        participants=parts,
                    ),
                    "livekit": lk_retry,
                    "created": False,
                    "ws_events": ws_events,
                }
        raise CallConflictError("One of the call participants already has an active call.") from exc
    except Exception:
        if created_room_name:
            _safe_delete_livekit_room(created_room_name)
        raise

    parts = [caller_part, callee_part]
    caller_dto = serialize_call_for_viewer(
        call,
        viewer_auth_user_id=caller_auth_user_id,
        participants=parts,
        display_names=names,
    )
    callee_dto = serialize_call_for_viewer(
        call,
        viewer_auth_user_id=callee_auth_user_id,
        participants=parts,
        display_names=names,
    )
    ws_events.append(
        {
            "target_auth_user_id": str(callee_auth_user_id),
            "payload": {"type": "call.incoming", "call": callee_dto},
        }
    )
    ws_events.append(
        {
            "target_auth_user_id": str(caller_auth_user_id),
            "payload": {"type": "call.ringing", "call": caller_dto},
        }
    )

    record_audit_event(
        actor_auth_user_id=caller_auth_user_id,
        event_type="call.initiated",
        event_reference=str(call.id)[:16],
    )
    return {
        "call": caller_dto,
        "livekit": livekit_payload,
        "created": True,
        "ws_events": ws_events,
    }


def _load_authorized_call_for_update(
    *, call_id: uuid.UUID, actor_auth_user_id: uuid.UUID
) -> AudioCall:
    call = (
        AudioCall.objects.select_for_update()
        .filter(id=call_id)
        .filter(
            Q(caller_auth_user_id=actor_auth_user_id) | Q(callee_auth_user_id=actor_auth_user_id)
        )
        .first()
    )
    if call is None:
        raise PermissionDenied("Audio call not found or access denied.")
    return call


def accept_audio_call(
    *,
    call_id: uuid.UUID,
    actor_auth_user_id: uuid.UUID,
) -> dict[str, Any]:
    """Callee accepts ringing 1:1 call atomically and receives short-lived audio token."""
    callee_prof = _require_active_profile(actor_auth_user_id)
    now = timezone.now()

    with transaction.atomic():
        call = _load_authorized_call_for_update(
            call_id=call_id, actor_auth_user_id=actor_auth_user_id
        )
        if call.callee_auth_user_id != actor_auth_user_id:
            raise PermissionDenied("Only the recipient may accept an incoming call.")

        if call.status in AudioCall.TERMINAL_STATUSES:
            if is_blocked_pair(call.caller_auth_user_id, call.callee_auth_user_id):
                raise PermissionDenied("Calling is not permitted for this conversation.")
            raise ValidationError(f"Call cannot be accepted (current state: {call.status}).")

        if is_blocked_pair(call.caller_auth_user_id, call.callee_auth_user_id):
            ws_events = _mark_call_terminated_on_block_in_tx(
                call, actor_auth_user_id=None, now=now
            )
            return {
                "rejected": True,
                "status_code": 403,
                "error_detail": "Calling is not permitted for this conversation.",
                "ws_events": ws_events,
            }

        caller_prof = UserProfile.objects.filter(auth_user_id=call.caller_auth_user_id).first()
        if caller_prof is None or caller_prof.account_status != UserProfile.AccountStatus.ACTIVE:
            ws_events = _finalize_stale_call_in_tx(
                call,
                target_status=AudioCall.Status.ENDED,
                end_reason="unavailable",
                now=now,
            )
            return {
                "rejected": True,
                "status_code": 403,
                "error_detail": "Caller account is unavailable for audio calling.",
                "ws_events": ws_events,
            }

        if (
            call.status in {AudioCall.Status.INITIATED, AudioCall.Status.RINGING}
            and now > call.ring_expires_at
        ):
            ws_events = _mark_call_missed_in_tx(call, now)
            return {
                "rejected": True,
                "status_code": 400,
                "error_detail": "Incoming call expired before acceptance.",
                "ws_events": ws_events,
            }

        if call.status in {AudioCall.Status.ACCEPTED, AudioCall.Status.RECONNECTING}:
            # Idempotent accept across retries / double clicks
            parts = list(AudioCallParticipant.objects.filter(call=call))
            callee_part = next(
                (p for p in parts if p.auth_user_id == actor_auth_user_id), None
            )
            if callee_part is None:
                raise PermissionDenied("Call participant missing.")
            livekit_payload = _mint_livekit_credentials_for_participant(
                call=call,
                participant=callee_part,
                display_name=callee_prof.display_name,
            )
            return {
                "rejected": False,
                "call": serialize_call_for_viewer(
                    call, viewer_auth_user_id=actor_auth_user_id, participants=parts
                ),
                "livekit": livekit_payload,
                "ws_events": [],
            }

        other_active = (
            AudioCall.objects.filter(
                Q(caller_auth_user_id=actor_auth_user_id)
                | Q(callee_auth_user_id=actor_auth_user_id),
                status__in=AudioCall.ACTIVE_STATUSES,
            )
            .exclude(id=call.id)
            .exists()
        )
        if other_active:
            raise CallConflictError("End your current active call before accepting another call.")

        call.status = AudioCall.Status.ACCEPTED
        call.accepted_at = now
        call.save(update_fields=["status", "accepted_at", "updated_at"])

        callee_part = AudioCallParticipant.objects.get(
            call=call, auth_user_id=actor_auth_user_id
        )
        callee_part.state = AudioCallParticipant.State.JOINED
        callee_part.joined_at = callee_part.joined_at or now
        callee_part.save(update_fields=["state", "joined_at", "updated_at"])

        caller_part = AudioCallParticipant.objects.filter(
            call=call, role=AudioCallParticipant.Role.CALLER
        ).first()
        if caller_part and caller_part.state in {
            AudioCallParticipant.State.INITIATED,
            AudioCallParticipant.State.RINGING,
        }:
            caller_part.state = AudioCallParticipant.State.JOINED
            caller_part.joined_at = caller_part.joined_at or now
            caller_part.save(update_fields=["state", "joined_at", "updated_at"])

        AudioCallEvent.objects.create(
            call=call,
            actor_auth_user_id=actor_auth_user_id,
            event_type="accepted",
            metadata={},
        )
        livekit_payload = _mint_livekit_credentials_for_participant(
            call=call,
            participant=callee_part,
            display_name=callee_prof.display_name,
        )

    ws_events = _build_ws_pair_events(call, event_type="call.accepted")
    callee_dto = serialize_call_for_viewer(call, viewer_auth_user_id=actor_auth_user_id)
    record_audit_event(
        actor_auth_user_id=actor_auth_user_id,
        event_type="call.accepted",
        event_reference=str(call.id)[:16],
    )
    return {
        "rejected": False,
        "call": callee_dto,
        "livekit": livekit_payload,
        "ws_events": ws_events,
    }


def reject_audio_call(
    *,
    call_id: uuid.UUID,
    actor_auth_user_id: uuid.UUID,
) -> dict[str, Any]:
    """Only callee may decline an incoming ringing call."""
    _require_active_profile(actor_auth_user_id)
    now = timezone.now()

    with transaction.atomic():
        call = _load_authorized_call_for_update(
            call_id=call_id, actor_auth_user_id=actor_auth_user_id
        )
        if call.callee_auth_user_id != actor_auth_user_id:
            raise PermissionDenied("Only the recipient may reject this incoming call.")

        if call.status == AudioCall.Status.REJECTED:
            return {
                "call": serialize_call_for_viewer(call, viewer_auth_user_id=actor_auth_user_id),
                "ws_events": [],
            }
        if call.status not in {AudioCall.Status.INITIATED, AudioCall.Status.RINGING}:
            raise ValidationError(f"Call cannot be rejected in state '{call.status}'.")

        call.status = AudioCall.Status.REJECTED
        call.ended_at = now
        call.duration_seconds = 0
        call.ended_by_auth_user_id = actor_auth_user_id
        call.end_reason = "callee_rejected"
        call.save(
            update_fields=[
                "status",
                "ended_at",
                "duration_seconds",
                "ended_by_auth_user_id",
                "end_reason",
                "updated_at",
            ]
        )
        AudioCallParticipant.objects.filter(
            call=call, auth_user_id=actor_auth_user_id
        ).update(state=AudioCallParticipant.State.DECLINED, is_active=False, updated_at=now)
        AudioCallParticipant.objects.filter(
            call=call, role=AudioCallParticipant.Role.CALLER
        ).update(
            state=AudioCallParticipant.State.LEFT,
            is_active=False,
            left_at=now,
            updated_at=now,
        )
        AudioCallEvent.objects.create(
            call=call,
            actor_auth_user_id=actor_auth_user_id,
            event_type="rejected",
            metadata={},
        )
        from apps.e2ee.services import purge_call_e2ee_key_envelopes

        purge_call_e2ee_key_envelopes(call_id=call.id)
        _safe_delete_livekit_room(call.livekit_room_name)

    return {
        "call": serialize_call_for_viewer(call, viewer_auth_user_id=actor_auth_user_id),
        "ws_events": _build_ws_pair_events(call, event_type="call.rejected"),
    }


def cancel_audio_call(
    *,
    call_id: uuid.UUID,
    actor_auth_user_id: uuid.UUID,
) -> dict[str, Any]:
    """Only caller may cancel an unanswered ringing call."""
    _require_active_profile(actor_auth_user_id)
    now = timezone.now()

    with transaction.atomic():
        call = _load_authorized_call_for_update(
            call_id=call_id, actor_auth_user_id=actor_auth_user_id
        )
        if call.caller_auth_user_id != actor_auth_user_id:
            raise PermissionDenied("Only the caller may cancel an outgoing call.")

        if call.status == AudioCall.Status.CANCELLED:
            return {
                "call": serialize_call_for_viewer(call, viewer_auth_user_id=actor_auth_user_id),
                "ws_events": [],
            }
        if call.status not in {AudioCall.Status.INITIATED, AudioCall.Status.RINGING}:
            raise ValidationError(f"Call cannot be cancelled in state '{call.status}'.")

        call.status = AudioCall.Status.CANCELLED
        call.ended_at = now
        call.duration_seconds = 0
        call.ended_by_auth_user_id = actor_auth_user_id
        call.end_reason = "caller_cancelled"
        call.save(
            update_fields=[
                "status",
                "ended_at",
                "duration_seconds",
                "ended_by_auth_user_id",
                "end_reason",
                "updated_at",
            ]
        )
        AudioCallParticipant.objects.filter(call=call).update(
            state=AudioCallParticipant.State.LEFT, is_active=False, left_at=now, updated_at=now
        )
        AudioCallEvent.objects.create(
            call=call,
            actor_auth_user_id=actor_auth_user_id,
            event_type="cancelled",
            metadata={},
        )
        from apps.e2ee.services import purge_call_e2ee_key_envelopes

        purge_call_e2ee_key_envelopes(call_id=call.id)
        _safe_delete_livekit_room(call.livekit_room_name)

    return {
        "call": serialize_call_for_viewer(call, viewer_auth_user_id=actor_auth_user_id),
        "ws_events": _build_ws_pair_events(call, event_type="call.cancelled"),
    }


def end_audio_call(
    *,
    call_id: uuid.UUID,
    actor_auth_user_id: uuid.UUID,
    reason: str = "hangup",
) -> dict[str, Any]:
    """Terminate an ongoing or ringing call cleanly, computing connected duration only."""
    _require_active_profile(actor_auth_user_id)
    now = timezone.now()
    clean_reason = (reason or "hangup").strip()[:48] or "hangup"

    scope_hint = (
        AudioCall.objects.filter(id=call_id)
        .values_list("call_scope", "group_conversation_id")
        .first()
    )
    if scope_hint and scope_hint[0] == AudioCall.Scope.GROUP and scope_hint[1] is not None:
        from apps.calls.group_services import end_group_call

        return end_group_call(
            group_id=scope_hint[1],
            call_id=call_id,
            actor_auth_user_id=actor_auth_user_id,
            reason=clean_reason,
        )

    with transaction.atomic():
        call = _load_authorized_call_for_update(
            call_id=call_id, actor_auth_user_id=actor_auth_user_id
        )
        if call.status in AudioCall.TERMINAL_STATUSES:
            return {
                "call": serialize_call_for_viewer(call, viewer_auth_user_id=actor_auth_user_id),
                "ws_events": [],
            }

        if call.status in {AudioCall.Status.INITIATED, AudioCall.Status.RINGING}:
            if actor_auth_user_id == call.caller_auth_user_id:
                call.status = AudioCall.Status.CANCELLED
                call.end_reason = "caller_cancelled"
                ev_type = "call.cancelled"
            else:
                call.status = AudioCall.Status.REJECTED
                call.end_reason = "callee_rejected"
                ev_type = "call.rejected"
            call.duration_seconds = 0
        else:
            call.status = (
                AudioCall.Status.FAILED
                if clean_reason in {"connection_failed", "media_failed", "ice_failed"}
                else AudioCall.Status.ENDED
            )
            call.end_reason = clean_reason
            call.duration_seconds = _compute_connected_duration_seconds(call, now)
            ev_type = "call.failed" if call.status == AudioCall.Status.FAILED else "call.ended"

        call.ended_at = now
        call.ended_by_auth_user_id = actor_auth_user_id
        call.disconnected_at = None
        call.save(
            update_fields=[
                "status",
                "ended_at",
                "duration_seconds",
                "ended_by_auth_user_id",
                "end_reason",
                "disconnected_at",
                "updated_at",
            ]
        )
        AudioCallParticipant.objects.filter(call=call).update(
            state=AudioCallParticipant.State.LEFT, is_active=False, left_at=now, updated_at=now
        )
        AudioCallEvent.objects.create(
            call=call,
            actor_auth_user_id=actor_auth_user_id,
            event_type=ev_type.replace("call.", ""),
            metadata={"reason": call.end_reason, "duration_seconds": call.duration_seconds},
        )
        from apps.e2ee.services import purge_call_e2ee_key_envelopes

        purge_call_e2ee_key_envelopes(call_id=call.id)
        _safe_delete_livekit_room(call.livekit_room_name)

    return {
        "call": serialize_call_for_viewer(call, viewer_auth_user_id=actor_auth_user_id),
        "ws_events": _build_ws_pair_events(
            call, event_type=ev_type, extra={"reason": call.end_reason}
        ),
    }


def update_call_connection_state(
    *,
    call_id: uuid.UUID,
    actor_auth_user_id: uuid.UUID,
    connected: bool,
) -> dict[str, Any]:
    """Record live audio connected_at timestamp or transient RECONNECTING transition."""
    _require_active_profile(actor_auth_user_id)
    now = timezone.now()

    scope_hint = (
        AudioCall.objects.filter(id=call_id)
        .values_list("call_scope", "group_conversation_id")
        .first()
    )
    if scope_hint and scope_hint[0] == AudioCall.Scope.GROUP and scope_hint[1] is not None:
        from apps.calls.group_services import update_group_call_connection

        return update_group_call_connection(
            group_id=scope_hint[1],
            call_id=call_id,
            actor_auth_user_id=actor_auth_user_id,
            connected=connected,
        )

    with transaction.atomic():
        call = _load_authorized_call_for_update(
            call_id=call_id, actor_auth_user_id=actor_auth_user_id
        )
        if call.status in AudioCall.TERMINAL_STATUSES:
            if is_blocked_pair(call.caller_auth_user_id, call.callee_auth_user_id):
                raise PermissionDenied("Calling is not permitted.")
            return {
                "rejected": False,
                "call": serialize_call_for_viewer(call, viewer_auth_user_id=actor_auth_user_id),
                "ws_events": [],
            }

        if is_blocked_pair(call.caller_auth_user_id, call.callee_auth_user_id):
            ws_events = _mark_call_terminated_on_block_in_tx(
                call, actor_auth_user_id=None, now=now
            )
            return {
                "rejected": True,
                "error_detail": "Calling is not permitted.",
                "ws_events": ws_events,
            }

        if call.status in {AudioCall.Status.INITIATED, AudioCall.Status.RINGING}:
            raise ValidationError("Call must be accepted before updating connection state.")

        peer_uid = (
            call.callee_auth_user_id
            if call.caller_auth_user_id == actor_auth_user_id
            else call.caller_auth_user_id
        )
        peer_prof = UserProfile.objects.filter(auth_user_id=peer_uid).first()
        if peer_prof is None or peer_prof.account_status != UserProfile.AccountStatus.ACTIVE:
            ws_events = _finalize_stale_call_in_tx(
                call,
                target_status=AudioCall.Status.ENDED,
                end_reason="unavailable",
                now=now,
            )
            return {
                "rejected": True,
                "error_detail": "Peer account is unavailable.",
                "ws_events": ws_events,
            }

        if connected:
            changed_fields: list[str] = ["updated_at"]
            if call.connected_at is None:
                call.connected_at = now
                changed_fields.append("connected_at")
            if call.disconnected_at is not None:
                call.disconnected_seconds = int(call.disconnected_seconds or 0) + max(
                    0, int((now - call.disconnected_at).total_seconds())
                )
                call.disconnected_at = None
                changed_fields.extend(["disconnected_seconds", "disconnected_at"])
            if call.status == AudioCall.Status.RECONNECTING:
                call.status = AudioCall.Status.ACCEPTED
                changed_fields.append("status")
            call.save(update_fields=changed_fields)
            AudioCallParticipant.objects.filter(
                call=call, auth_user_id=actor_auth_user_id
            ).update(state=AudioCallParticipant.State.JOINED, updated_at=now)
            AudioCallEvent.objects.create(
                call=call,
                actor_auth_user_id=actor_auth_user_id,
                event_type="connected",
                metadata={},
            )
            ev = _build_ws_pair_events(call, event_type="call.state.sync")
        else:
            if call.status == AudioCall.Status.ACCEPTED:
                call.status = AudioCall.Status.RECONNECTING
                call.disconnected_at = call.disconnected_at or now
                call.save(update_fields=["status", "disconnected_at", "updated_at"])
                AudioCallEvent.objects.create(
                    call=call,
                    actor_auth_user_id=actor_auth_user_id,
                    event_type="reconnecting",
                    metadata={},
                )
            ev = _build_ws_pair_events(call, event_type="call.reconnecting")

    return {
        "rejected": False,
        "call": serialize_call_for_viewer(call, viewer_auth_user_id=actor_auth_user_id),
        "ws_events": ev,
    }


def mint_call_token_for_participant(
    *,
    call_id: uuid.UUID,
    actor_auth_user_id: uuid.UUID,
) -> dict[str, Any]:
    """Mint a refreshed short-lived audio-only LiveKit token for an active participant."""
    prof = _require_active_profile(actor_auth_user_id)
    now = timezone.now()

    scope_hint = (
        AudioCall.objects.filter(id=call_id)
        .values_list("call_scope", "group_conversation_id")
        .first()
    )
    if scope_hint and scope_hint[0] == AudioCall.Scope.GROUP and scope_hint[1] is not None:
        from apps.calls.group_services import mint_group_call_token

        return mint_group_call_token(
            group_id=scope_hint[1],
            call_id=call_id,
            actor_auth_user_id=actor_auth_user_id,
        )

    with transaction.atomic():
        call = _load_authorized_call_for_update(
            call_id=call_id, actor_auth_user_id=actor_auth_user_id
        )
        if call.status in AudioCall.TERMINAL_STATUSES:
            if is_blocked_pair(call.caller_auth_user_id, call.callee_auth_user_id):
                raise PermissionDenied("Calling is not permitted for this conversation.")
            raise ValidationError("Call has already ended.")

        if is_blocked_pair(call.caller_auth_user_id, call.callee_auth_user_id):
            ws_events = _mark_call_terminated_on_block_in_tx(
                call, actor_auth_user_id=None, now=now
            )
            return {
                "rejected": True,
                "status_code": 403,
                "error_detail": "Calling is not permitted for this conversation.",
                "ws_events": ws_events,
            }

        peer_uid = (
            call.callee_auth_user_id
            if call.caller_auth_user_id == actor_auth_user_id
            else call.caller_auth_user_id
        )
        peer_prof = UserProfile.objects.filter(auth_user_id=peer_uid).first()
        if peer_prof is None or peer_prof.account_status != UserProfile.AccountStatus.ACTIVE:
            ws_events = _finalize_stale_call_in_tx(
                call,
                target_status=AudioCall.Status.ENDED,
                end_reason="unavailable",
                now=now,
            )
            return {
                "rejected": True,
                "status_code": 403,
                "error_detail": "Recipient account is unavailable for audio calls.",
                "ws_events": ws_events,
            }

        if (
            call.status == AudioCall.Status.RECONNECTING
            and call.disconnected_at is not None
            and now - call.disconnected_at > timedelta(seconds=_reconnect_window_seconds())
        ):
            ws_events = _finalize_stale_call_in_tx(
                call,
                target_status=AudioCall.Status.FAILED,
                end_reason="reconnect_timeout",
                now=now,
            )
            return {
                "rejected": True,
                "status_code": 400,
                "error_detail": "Reconnect window expired for this audio call.",
                "ws_events": ws_events,
            }

        if (
            call.status in {AudioCall.Status.INITIATED, AudioCall.Status.RINGING}
            and now > call.ring_expires_at
        ):
            ws_events = _mark_call_missed_in_tx(call, now)
            return {
                "rejected": True,
                "status_code": 400,
                "error_detail": "Call timed out before connection.",
                "ws_events": ws_events,
            }

        # Security boundary: callee may not obtain a LiveKit room token before accepting the call.
        if (
            call.callee_auth_user_id == actor_auth_user_id
            and call.status in {AudioCall.Status.INITIATED, AudioCall.Status.RINGING}
        ):
            raise PermissionDenied("Accept the call before requesting an audio room token.")

        participant = AudioCallParticipant.objects.get(
            call=call, auth_user_id=actor_auth_user_id
        )
        livekit_payload = _mint_livekit_credentials_for_participant(
            call=call,
            participant=participant,
            display_name=prof.display_name,
        )

    return {
        "rejected": False,
        "call": serialize_call_for_viewer(call, viewer_auth_user_id=actor_auth_user_id),
        "livekit": livekit_payload,
        "ws_events": [],
    }


def get_active_call_for_user(*, actor_auth_user_id: uuid.UUID) -> dict[str, Any]:
    """Expire overdue calls and return user's current active call & group banners."""
    _require_active_profile(actor_auth_user_id)
    from apps.calls.group_services import list_active_group_calls_for_user
    from apps.groups.models import GroupParticipant

    active_gids = list(
        GroupParticipant.objects.filter(
            user_auth_user_id=actor_auth_user_id,
            status=GroupParticipant.Status.ACTIVE,
            group__is_deleted=False,
        ).values_list("group_id", flat=True)
    )
    with rls_elevated_scope("app.allow_call_cleanup"):
        expire_res = expire_overdue_calls(
            filter_user_ids=[actor_auth_user_id],
            filter_group_ids=active_gids or None,
            include_stale_active=True,
        )

    active = (
        AudioCall.objects.select_related("group_conversation")
        .filter(
            status__in=AudioCall.ACTIVE_STATUSES,
            participants__auth_user_id=actor_auth_user_id,
            participants__is_active=True,
        )
        .order_by("-created_at")
        .distinct()
        .first()
    )
    active_group_calls = list_active_group_calls_for_user(
        actor_auth_user_id=actor_auth_user_id
    )

    if active is None:
        return {
            "active_call": None,
            "active_group_calls": active_group_calls,
            "ws_events": expire_res["ws_events"],
        }

    if active.call_scope == AudioCall.Scope.INDIVIDUAL:
        if is_blocked_pair(active.caller_auth_user_id, active.callee_auth_user_id):
            with transaction.atomic():
                locked = AudioCall.objects.select_for_update().get(id=active.id)
                ws_blk = _mark_call_terminated_on_block_in_tx(
                    locked, actor_auth_user_id=None, now=timezone.now()
                )
            return {
                "active_call": None,
                "active_group_calls": active_group_calls,
                "ws_events": [*expire_res["ws_events"], *ws_blk],
            }
    elif active.group_conversation_id not in active_gids:
        return {
            "active_call": None,
            "active_group_calls": active_group_calls,
            "ws_events": expire_res["ws_events"],
        }

    return {
        "active_call": serialize_call_for_viewer(active, viewer_auth_user_id=actor_auth_user_id),
        "active_group_calls": active_group_calls,
        "ws_events": expire_res["ws_events"],
    }


def get_call_detail(*, call_id: uuid.UUID, actor_auth_user_id: uuid.UUID) -> dict[str, Any]:
    _require_active_profile(actor_auth_user_id)
    with rls_elevated_scope("app.allow_call_cleanup"):
        expire_overdue_calls(filter_user_ids=[actor_auth_user_id])
    call = (
        AudioCall.objects.select_related("group_conversation")
        .filter(id=call_id)
        .first()
    )
    if call is None:
        raise PermissionDenied("Audio call not found or access denied.")
    if call.call_scope == AudioCall.Scope.GROUP:
        from apps.groups.models import GroupParticipant

        is_member = GroupParticipant.objects.filter(
            group_id=call.group_conversation_id,
            user_auth_user_id=actor_auth_user_id,
            status=GroupParticipant.Status.ACTIVE,
            group__is_deleted=False,
        ).exists()
        if not is_member:
            raise PermissionDenied("Audio call not found or access denied.")
    elif actor_auth_user_id not in {call.caller_auth_user_id, call.callee_auth_user_id}:
        raise PermissionDenied("Audio call not found or access denied.")
    return serialize_call_for_viewer(call, viewer_auth_user_id=actor_auth_user_id)


def list_call_history(
    *,
    actor_auth_user_id: uuid.UUID,
    missed_only: bool = False,
    cursor_before: str | None = None,
    limit: int = 25,
) -> dict[str, Any]:
    """Return paginated 1:1 & active-group audio call history without phone/LiveKit secrets."""
    _require_active_profile(actor_auth_user_id)
    from apps.groups.models import GroupParticipant

    active_gids = list(
        GroupParticipant.objects.filter(
            user_auth_user_id=actor_auth_user_id,
            status=GroupParticipant.Status.ACTIVE,
            group__is_deleted=False,
        ).values_list("group_id", flat=True)
    )
    with rls_elevated_scope("app.allow_call_cleanup"):
        expire_overdue_calls(
            filter_user_ids=[actor_auth_user_id],
            filter_group_ids=active_gids or None,
        )

    bounded_limit = max(1, min(limit, 50))
    scope_filter = Q(
        call_scope=AudioCall.Scope.INDIVIDUAL,
    ) & (Q(caller_auth_user_id=actor_auth_user_id) | Q(callee_auth_user_id=actor_auth_user_id))
    if active_gids:
        scope_filter |= Q(
            call_scope=AudioCall.Scope.GROUP,
            group_conversation_id__in=active_gids,
        )

    qs = AudioCall.objects.select_related("group_conversation").filter(scope_filter)
    if missed_only:
        qs = qs.filter(
            Q(status__in=[AudioCall.Status.MISSED, AudioCall.Status.REJECTED])
            | Q(
                call_scope=AudioCall.Scope.GROUP,
                participants__auth_user_id=actor_auth_user_id,
                participants__state=AudioCallParticipant.State.MISSED,
            )
        ).distinct()

    if cursor_before:
        raw_cursor = cursor_before.strip()
        if " " in raw_cursor and "+" not in raw_cursor and ":" in raw_cursor.rsplit(" ", 1)[1]:
            head, tail = raw_cursor.rsplit(" ", 1)
            raw_cursor = f"{head}+{tail}"
        try:
            cutoff = datetime.fromisoformat(raw_cursor)
            qs = qs.filter(created_at__lt=cutoff)
        except ValueError as exc:
            raise ValidationError("Invalid pagination cursor.") from exc

    rows = list(qs.order_by("-created_at")[: bounded_limit + 1])
    has_more = len(rows) > bounded_limit
    page_rows = rows[:bounded_limit]

    call_ids = [r.id for r in page_rows]
    parts_by_call: dict[uuid.UUID, list[AudioCallParticipant]] = {}
    uid_set: set[uuid.UUID] = {r.caller_auth_user_id for r in page_rows}
    for r in page_rows:
        if r.callee_auth_user_id is not None:
            uid_set.add(r.callee_auth_user_id)
    for p in AudioCallParticipant.objects.filter(call_id__in=call_ids):
        parts_by_call.setdefault(p.call_id, []).append(p)
        uid_set.add(p.auth_user_id)
    names = _get_display_names_map(list(uid_set))

    results = [
        serialize_call_for_viewer(
            r,
            viewer_auth_user_id=actor_auth_user_id,
            participants=parts_by_call.get(r.id, []),
            display_names=names,
        )
        for r in page_rows
    ]
    next_cursor = page_rows[-1].created_at.isoformat() if has_more and page_rows else None
    return {
        "results": results,
        "has_more": has_more,
        "next_cursor": next_cursor,
    }


def terminate_calls_for_blocked_pair(
    *,
    blocker_auth_user_id: uuid.UUID,
    target_auth_user_id: uuid.UUID,
) -> list[dict[str, Any]]:
    """Terminate or sever active/ringing 1:1 and group calls cleanly when a UserBlock is created."""
    from apps.calls.group_services import _handle_block_in_group_call_tx

    now = timezone.now()
    ws_events: list[dict[str, Any]] = []
    with rls_elevated_scope("app.allow_call_cleanup"):
        calls = (
            AudioCall.objects.select_for_update()
            .filter(
                call_scope=AudioCall.Scope.INDIVIDUAL,
                status__in=AudioCall.ACTIVE_STATUSES,
            )
            .filter(
                Q(
                    caller_auth_user_id=blocker_auth_user_id,
                    callee_auth_user_id=target_auth_user_id,
                )
                | Q(
                    caller_auth_user_id=target_auth_user_id,
                    callee_auth_user_id=blocker_auth_user_id,
                )
            )
            .order_by("id")
        )
        for call in calls:
            ws_events.extend(
                _mark_call_terminated_on_block_in_tx(
                    call, actor_auth_user_id=blocker_auth_user_id, now=now
                )
            )

        group_calls = (
            AudioCall.objects.select_for_update()
            .filter(
                call_scope=AudioCall.Scope.GROUP,
                status__in=AudioCall.ACTIVE_STATUSES,
                participants__auth_user_id=blocker_auth_user_id,
            )
            .filter(participants__auth_user_id=target_auth_user_id)
            .distinct()
            .order_by("id")
        )
        for grp_call in group_calls:
            ws_events.extend(
                _handle_block_in_group_call_tx(
                    grp_call,
                    blocker_auth_user_id=blocker_auth_user_id,
                    target_auth_user_id=target_auth_user_id,
                    now=now,
                )
            )
    return ws_events


def process_livekit_webhook(*, raw_body: str, auth_header: str) -> dict[str, Any]:
    """
    Verify signed LiveKit Webhook event and idempotently reconcile participant/room state.
    Prevents duplicate ledger records, out-of-order participant resurrection, and double billing.
    """
    gateway = get_livekit_gateway()
    parsed = gateway.verify_webhook(raw_body=raw_body, auth_header=auth_header)
    event_name = (parsed.get("event") or "").strip()
    external_id = (parsed.get("id") or "").strip()[:96]
    room_name = (parsed.get("room_name") or "").strip()
    identity = (parsed.get("participant_identity") or "").strip()
    raw_created_at = int(parsed.get("created_at") or 0)
    event_ts = datetime.fromtimestamp(raw_created_at, tz=UTC) if raw_created_at > 0 else None

    if not event_name or not room_name:
        return {"processed": False, "duplicate": False, "reason": "no_room", "ws_events": []}

    now = timezone.now()
    ws_events: list[dict[str, Any]] = []

    with transaction.atomic():
        with rls_elevated_scope("app.allow_call_webhook"):
            if (
                external_id
                and AudioCallEvent.objects.filter(external_event_id=external_id).exists()
            ):
                return {
                    "processed": True,
                    "duplicate": True,
                    "event": event_name,
                    "ws_events": [],
                }

            call = (
                AudioCall.objects.select_for_update()
                .filter(livekit_room_name=room_name)
                .first()
            )
            if call is None:
                return {
                    "processed": False,
                    "duplicate": False,
                    "reason": "unknown_room",
                    "ws_events": [],
                }

            if event_name == "participant_joined" and identity:
                if call.status in AudioCall.TERMINAL_STATUSES:
                    _safe_delete_livekit_room(
                        call.livekit_room_name,
                        call=call,
                        reason="terminal_room_late_join",
                        now=now,
                    )
                    return {
                        "processed": True,
                        "duplicate": False,
                        "ignored": "call_already_terminal",
                        "event": event_name,
                        "ws_events": [],
                    }
                try:
                    ident_uuid = uuid.UUID(identity)
                    part = AudioCallParticipant.objects.filter(
                        call=call, livekit_identity=ident_uuid
                    ).first()
                    if part is not None:
                        if part.left_at and event_ts and event_ts < part.left_at:
                            return {
                                "processed": True,
                                "duplicate": False,
                                "ignored": "stale_out_of_order_join",
                                "event": event_name,
                                "ws_events": [],
                            }
                        if (
                            part.left_at
                            and event_ts is None
                            and part.state == AudioCallParticipant.State.LEFT
                        ):
                            return {
                                "processed": True,
                                "duplicate": False,
                                "ignored": "stale_join_after_left",
                                "event": event_name,
                                "ws_events": [],
                            }
                        if (
                            call.call_scope == AudioCall.Scope.GROUP
                            and part.state == AudioCallParticipant.State.REMOVED
                        ):
                            execute_livekit_participant_eviction(
                                call=call,
                                target_livekit_identity=part.livekit_identity,
                                reason="late_join_after_removal",
                                actor_auth_user_id=part.auth_user_id,
                                emit_pending_event=True,
                                gateway_getter=get_livekit_gateway,
                            )
                            return {
                                "processed": True,
                                "duplicate": False,
                                "ignored": "removed_participant",
                                "event": event_name,
                                "ws_events": [],
                            }
                        if call.call_scope == AudioCall.Scope.GROUP and (
                            not part.is_active
                            or part.state
                            in {
                                AudioCallParticipant.State.LEFT,
                                AudioCallParticipant.State.DECLINED,
                                AudioCallParticipant.State.MISSED,
                            }
                        ):
                            return {
                                "processed": True,
                                "duplicate": False,
                                "ignored": "stale_inactive_participant",
                                "event": event_name,
                                "ws_events": [],
                            }
                        part.state = AudioCallParticipant.State.JOINED
                        part.joined_at = part.joined_at or now
                        if call.call_scope == AudioCall.Scope.GROUP:
                            part.is_active = True
                            part.left_at = None
                            part.save(
                                update_fields=[
                                    "state",
                                    "is_active",
                                    "joined_at",
                                    "left_at",
                                    "updated_at",
                                ]
                            )
                        else:
                            part.save(update_fields=["state", "joined_at", "updated_at"])
                        AudioCallEvent.objects.create(
                            call=call,
                            actor_auth_user_id=part.auth_user_id,
                            event_type="webhook_participant_joined",
                            external_event_id=external_id,
                            metadata={"participant_role": part.role},
                        )
                        if call.call_scope == AudioCall.Scope.GROUP:
                            from apps.calls.group_services import _build_ws_group_call_events

                            active_joined = AudioCallParticipant.objects.filter(
                                call=call,
                                is_active=True,
                                state=AudioCallParticipant.State.JOINED,
                            ).count()
                            if (
                                call.status
                                in {AudioCall.Status.INITIATED, AudioCall.Status.RINGING}
                                and active_joined >= 2
                            ):
                                call.status = AudioCall.Status.ACTIVE
                                call.accepted_at = call.accepted_at or now
                                call.connected_at = call.connected_at or now
                                call.save(
                                    update_fields=[
                                        "status",
                                        "accepted_at",
                                        "connected_at",
                                        "updated_at",
                                    ]
                                )
                            elif (
                                call.status == AudioCall.Status.RECONNECTING
                                and active_joined >= 1
                            ):
                                if call.disconnected_at is not None:
                                    call.disconnected_seconds = int(
                                        call.disconnected_seconds or 0
                                    ) + max(0, int((now - call.disconnected_at).total_seconds()))
                                    call.disconnected_at = None
                                call.status = AudioCall.Status.ACTIVE
                                call.save(
                                    update_fields=[
                                        "status",
                                        "disconnected_seconds",
                                        "disconnected_at",
                                        "updated_at",
                                    ]
                                )
                            ws_events.extend(
                                _build_ws_group_call_events(
                                    call,
                                    event_type="group_call.participant_joined",
                                    filter_blocked_for_active_invite=True,
                                    extra={
                                        "call_e2ee_rotate_required": (
                                            call.encryption_mode
                                            == AudioCall.EncryptionMode.SFRAME_E2EE_V1
                                        )
                                    },
                                )
                            )
                        elif (
                            call.status
                            in {AudioCall.Status.ACCEPTED, AudioCall.Status.RECONNECTING}
                            and call.connected_at is None
                        ):
                            joined_cnt = AudioCallParticipant.objects.filter(
                                call=call, joined_at__isnull=False
                            ).count()
                            if joined_cnt >= 2:
                                call.connected_at = now
                                call.save(update_fields=["connected_at", "updated_at"])
                except ValueError:
                    pass

            elif event_name == "participant_left" and identity:
                if call.status in AudioCall.TERMINAL_STATUSES:
                    return {
                        "processed": True,
                        "duplicate": False,
                        "ignored": "call_already_terminal",
                        "event": event_name,
                        "ws_events": [],
                    }
                try:
                    ident_uuid = uuid.UUID(identity)
                    part = AudioCallParticipant.objects.filter(
                        call=call, livekit_identity=ident_uuid
                    ).first()
                    if part is not None:
                        leave_time = event_ts or now
                        if (
                            event_ts is not None
                            and part.joined_at is not None
                            and event_ts < part.joined_at
                        ):
                            return {
                                "processed": True,
                                "duplicate": False,
                                "ignored": "stale_out_of_order_leave",
                                "event": event_name,
                                "ws_events": [],
                            }
                        if (
                            part.state != AudioCallParticipant.State.REMOVED
                            and (part.left_at is None or leave_time >= part.left_at)
                        ):
                            part.state = AudioCallParticipant.State.LEFT
                            part.left_at = leave_time
                            if call.call_scope == AudioCall.Scope.GROUP:
                                part.is_active = False
                                part.save(
                                    update_fields=["state", "is_active", "left_at", "updated_at"]
                                )
                            else:
                                part.save(update_fields=["state", "left_at", "updated_at"])
                        AudioCallEvent.objects.create(
                            call=call,
                            actor_auth_user_id=part.auth_user_id,
                            event_type="webhook_participant_left",
                            external_event_id=external_id,
                            metadata={"participant_role": part.role},
                        )
                        if call.call_scope == AudioCall.Scope.GROUP:
                            from apps.calls.group_services import _build_ws_group_call_events

                            rem_active = AudioCallParticipant.objects.filter(
                                call=call, is_active=True
                            ).count()
                            if rem_active == 0 and call.status == AudioCall.Status.ACTIVE:
                                call.status = AudioCall.Status.RECONNECTING
                                call.disconnected_at = call.disconnected_at or now
                                call.save(
                                    update_fields=["status", "disconnected_at", "updated_at"]
                                )
                                ws_events.extend(
                                    _build_ws_group_call_events(
                                        call,
                                        event_type="group_call.reconnecting",
                                        filter_blocked_for_active_invite=True,
                                    )
                                )
                            else:
                                ws_events.extend(
                                    _build_ws_group_call_events(
                                        call,
                                        event_type="group_call.participant_left",
                                        filter_blocked_for_active_invite=True,
                                    )
                                )
                        elif call.status == AudioCall.Status.ACCEPTED:
                            active_parts = list(AudioCallParticipant.objects.filter(call=call))
                            both_left = len(active_parts) >= 2 and all(
                                p.joined_at is not None
                                and p.state == AudioCallParticipant.State.LEFT
                                for p in active_parts
                            )
                            if both_left:
                                call.status = AudioCall.Status.RECONNECTING
                                call.disconnected_at = call.disconnected_at or now
                                call.save(
                                    update_fields=["status", "disconnected_at", "updated_at"]
                                )
                                ws_events.extend(
                                    _build_ws_pair_events(call, event_type="call.reconnecting")
                                )
                except ValueError:
                    pass

            elif event_name == "room_finished":
                if call.status not in AudioCall.ACTIVE_STATUSES:
                    return {
                        "processed": True,
                        "duplicate": False,
                        "ignored": "call_already_terminal",
                        "event": event_name,
                        "ws_events": [],
                    }
                if call.status in {AudioCall.Status.INITIATED, AudioCall.Status.RINGING}:
                    ws_events.extend(_mark_call_missed_in_tx(call, now))
                    if external_id:
                        last_ev = (
                            AudioCallEvent.objects.filter(
                                call=call,
                                event_type__in=["missed", "group_missed"],
                                external_event_id="",
                            )
                            .order_by("-created_at")
                            .first()
                        )
                        if last_ev is not None:
                            last_ev.external_event_id = external_id
                            last_ev.save(update_fields=["external_event_id"])
                else:
                    if call.call_scope == AudioCall.Scope.GROUP:
                        from apps.calls.group_services import _end_group_call_in_tx

                        ws_events.extend(
                            _end_group_call_in_tx(
                                call,
                                actor_auth_user_id=None,
                                target_status=AudioCall.Status.ENDED,
                                end_reason="room_finished",
                                now=now,
                            )
                        )
                        if external_id:
                            last_ev = (
                                AudioCallEvent.objects.filter(
                                    call=call, external_event_id=""
                                )
                                .order_by("-created_at")
                                .first()
                            )
                            if last_ev is not None:
                                last_ev.external_event_id = external_id
                                last_ev.save(update_fields=["external_event_id"])
                    else:
                        dur = _compute_connected_duration_seconds(call, now)
                        call.status = AudioCall.Status.ENDED
                        call.ended_at = now
                        call.duration_seconds = dur
                        call.end_reason = "room_finished"
                        call.disconnected_at = None
                        call.save(
                            update_fields=[
                                "status",
                                "ended_at",
                                "duration_seconds",
                                "end_reason",
                                "disconnected_at",
                                "updated_at",
                            ]
                        )
                        AudioCallParticipant.objects.filter(call=call).update(
                            state=AudioCallParticipant.State.LEFT,
                            is_active=False,
                            left_at=now,
                            updated_at=now,
                        )
                        AudioCallEvent.objects.create(
                            call=call,
                            event_type="webhook_room_finished",
                            external_event_id=external_id,
                            metadata={"duration_seconds": dur},
                        )
                        ws_events.extend(
                            _build_ws_pair_events(
                                call, event_type="call.ended", extra={"reason": "room_finished"}
                            )
                        )

    return {
        "processed": True,
        "duplicate": False,
        "event": event_name,
        "ws_events": ws_events,
    }
