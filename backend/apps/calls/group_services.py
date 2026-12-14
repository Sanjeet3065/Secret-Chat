"""Authoritative domain services for Phase 09 group audio calling & LiveKit reconciliation."""

from __future__ import annotations

import logging
import secrets
import uuid
from datetime import datetime, timedelta
from typing import Any

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.accounts.services import record_audit_event
from apps.calls.livekit_gateway import get_livekit_gateway
from apps.calls.models import AudioCall, AudioCallEvent, AudioCallParticipant
from apps.calls.recovery import (
    execute_livekit_participant_eviction,
    execute_livekit_room_cleanup,
)
from apps.calls.services import (
    CallConflictError,
    _compute_connected_duration_seconds,
    _get_display_names_map,
    _mint_livekit_credentials_for_participant,
    _reconnect_window_seconds,
    _require_active_profile,
    _ring_timeout_seconds,
    _room_empty_timeout_seconds,
    _safe_delete_livekit_room,
    expire_overdue_calls,
)
from apps.common.db_context import rls_elevated_scope
from apps.contacts.services import get_blocked_peer_ids
from apps.groups.models import GroupConversation, GroupParticipant
from apps.profiles.models import UserProfile

logger = logging.getLogger(__name__)


def _configured_group_max_participants(group: GroupConversation) -> int:
    cfg = int(getattr(settings, "GROUP_AUDIO_CALL_MAX_PARTICIPANTS", 12))
    cfg_bounded = max(2, min(cfg, 50))
    grp_cap = max(2, int(group.max_members or cfg_bounded))
    return min(cfg_bounded, grp_cap)


def _require_active_group_member_for_call(
    *,
    group_id: uuid.UUID,
    user_auth_user_id: uuid.UUID,
    require_admin: bool = False,
    for_update: bool = False,
) -> tuple[GroupConversation, GroupParticipant]:
    qs = GroupConversation.objects.all()
    if for_update:
        qs = qs.select_for_update()
    group = qs.filter(id=group_id, is_deleted=False).first()
    if group is None:
        raise PermissionDenied("Group not found or no longer accessible.")
    gp_qs = GroupParticipant.objects.filter(
        group=group,
        user_auth_user_id=user_auth_user_id,
        status=GroupParticipant.Status.ACTIVE,
    )
    if for_update:
        gp_qs = gp_qs.select_for_update()
    gp = gp_qs.first()
    if gp is None:
        raise PermissionDenied("Active group membership is required for group audio calls.")
    if require_admin and gp.role != GroupParticipant.Role.ADMIN:
        raise PermissionDenied("Group administrator permission is required.")
    return group, gp


def _any_block_with_users(actor_uid: uuid.UUID, peer_uids: list[uuid.UUID]) -> bool:
    if not peer_uids:
        return False
    blocked = get_blocked_peer_ids(actor_uid)
    return any(uid in blocked for uid in peer_uids if uid != actor_uid)


def serialize_group_call_for_viewer(
    call: AudioCall,
    *,
    viewer_auth_user_id: uuid.UUID,
    participants: list[AudioCallParticipant] | None = None,
    display_names: dict[uuid.UUID, str] | None = None,
    viewer_is_group_admin: bool | None = None,
) -> dict[str, Any]:
    """
    Serialize a group audio call strictly scoped for one viewer.
    Ordinary participant list exposes ONLY {display_name, state, is_self}:
    never phone numbers, emails, user IDs, roles, internal participant UUIDs, or room names.
    """
    parts = (
        participants
        if participants is not None
        else list(AudioCallParticipant.objects.filter(call=call))
    )
    user_ids_needed = list({call.caller_auth_user_id, *(p.auth_user_id for p in parts)})
    names = display_names if display_names is not None else _get_display_names_map(user_ids_needed)

    group = call.group_conversation
    group_name = group.name if group is not None else "Group"
    is_initiator = call.caller_auth_user_id == viewer_auth_user_id
    my_part = next((p for p in parts if p.auth_user_id == viewer_auth_user_id), None)

    if viewer_is_group_admin is None and call.group_conversation_id is not None:
        viewer_is_group_admin = GroupParticipant.objects.filter(
            group_id=call.group_conversation_id,
            user_auth_user_id=viewer_auth_user_id,
            status=GroupParticipant.Status.ACTIVE,
            role=GroupParticipant.Role.ADMIN,
        ).exists()

    is_terminal = call.status in AudioCall.TERMINAL_STATUSES
    if is_terminal:
        active_count = sum(1 for p in parts if p.joined_at is not None)
        visible_parts = [
            p
            for p in parts
            if p.joined_at is not None and p.state != AudioCallParticipant.State.REMOVED
        ]
    else:
        active_count = sum(
            1
            for p in parts
            if p.state == AudioCallParticipant.State.JOINED and p.is_active
        )
        visible_parts = [
            p
            for p in parts
            if p.state
            in {
                AudioCallParticipant.State.JOINED,
                AudioCallParticipant.State.DISCONNECTED,
                AudioCallParticipant.State.RINGING,
                AudioCallParticipant.State.INVITED,
                AudioCallParticipant.State.INITIATED,
            }
        ]

    visible_parts_sorted = sorted(
        visible_parts,
        key=lambda p: (
            0 if p.auth_user_id == viewer_auth_user_id else 1,
            0 if p.state == AudioCallParticipant.State.JOINED else 1,
            names.get(p.auth_user_id, "Member").lower(),
        ),
    )

    participant_dtos = [
        {
            "display_name": names.get(p.auth_user_id, "Member"),
            "state": p.state,
            "is_self": bool(p.auth_user_id == viewer_auth_user_id),
        }
        for p in visible_parts_sorted
    ]

    public_end_reason = call.end_reason
    if (
        call.end_reason == "blocked"
        and call.ended_by_auth_user_id != viewer_auth_user_id
    ):
        public_end_reason = "unavailable"

    return {
        "id": str(call.id),
        "conversation_id": str(call.group_conversation_id),
        "group_id": str(call.group_conversation_id),
        "group_name": group_name,
        "call_scope": call.call_scope,
        "media_mode": call.media_mode,
        "encryption_mode": call.encryption_mode,
        "e2ee_enabled": call.encryption_mode == AudioCall.EncryptionMode.SFRAME_E2EE_V1,
        "sframe_required": bool(call.sframe_required),
        "sframe_key_epoch": int(call.sframe_key_epoch),
        "direction": "outgoing" if is_initiator else "incoming",
        "my_role": my_part.role if my_part else ("initiator" if is_initiator else "member"),
        "is_initiator": is_initiator,
        "can_end_call": bool(is_initiator or viewer_is_group_admin),
        "peer_display_name": group_name,
        "initiator_display_name": names.get(call.caller_auth_user_id, "Member"),
        "status": call.status,
        "my_participant_state": my_part.state if my_part else "",
        "peer_participant_state": "",
        "max_participants": int(call.max_participants),
        "active_participant_count": active_count,
        "participants": participant_dtos,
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


def _build_ws_group_call_events(
    call: AudioCall,
    *,
    event_type: str,
    target_user_ids: list[uuid.UUID] | None = None,
    filter_blocked_for_active_invite: bool = False,
    extra: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    if call.group_conversation_id is None:
        return []
    participants = list(AudioCallParticipant.objects.filter(call=call))
    active_member_rows = list(
        GroupParticipant.objects.filter(
            group_id=call.group_conversation_id,
            status=GroupParticipant.Status.ACTIVE,
        )
    )
    admin_uids = {
        gp.user_auth_user_id
        for gp in active_member_rows
        if gp.role == GroupParticipant.Role.ADMIN
    }
    if target_user_ids is not None:
        recipients = list(dict.fromkeys(target_user_ids))
    else:
        recipients = [gp.user_auth_user_id for gp in active_member_rows]

    all_uids = list(
        {
            call.caller_auth_user_id,
            *(p.auth_user_id for p in participants),
            *recipients,
        }
    )
    names = _get_display_names_map(all_uids)

    active_call_uids = [
        p.auth_user_id
        for p in participants
        if p.is_active and p.state == AudioCallParticipant.State.JOINED
    ]
    part_by_uid = {p.auth_user_id: p for p in participants}

    events: list[dict[str, Any]] = []
    for uid in recipients:
        if filter_blocked_for_active_invite:
            p = part_by_uid.get(uid)
            if p is not None and p.state == AudioCallParticipant.State.REMOVED:
                continue
            check_against = list({call.caller_auth_user_id, *active_call_uids})
            if _any_block_with_users(uid, check_against):
                continue

        payload: dict[str, Any] = {
            "type": event_type,
            "group_id": str(call.group_conversation_id),
            "call": serialize_group_call_for_viewer(
                call,
                viewer_auth_user_id=uid,
                participants=participants,
                display_names=names,
                viewer_is_group_admin=(uid in admin_uids),
            ),
        }
        if extra:
            payload.update(extra)
        events.append({"target_auth_user_id": str(uid), "payload": payload})
    return events


def initiate_group_call(
    *,
    caller_auth_user_id: uuid.UUID,
    group_id: uuid.UUID,
    client_call_id: str = "",
    require_sframe_e2ee: bool | None = None,
) -> dict[str, Any]:
    """
    Start a strict audio-only group call in an active GroupConversation.
    Only active members without blocks with initiator receive ringing notifications.
    """
    caller_prof = _require_active_profile(caller_auth_user_id)
    cleaned_cid = (client_call_id or "").strip()[:64]

    _require_active_group_member_for_call(
        group_id=group_id,
        user_auth_user_id=caller_auth_user_id,
    )

    with rls_elevated_scope("app.allow_call_cleanup"):
        expire_res = expire_overdue_calls(
            filter_user_ids=[caller_auth_user_id],
            filter_group_ids=[group_id],
            include_stale_active=True,
        )

    ws_events: list[dict[str, Any]] = list(expire_res["ws_events"])
    created_room_name: str | None = None
    now = timezone.now()
    ring_expires = now + timedelta(seconds=_ring_timeout_seconds())
    gateway = get_livekit_gateway()

    try:
        with transaction.atomic():
            group_locked, _caller_gp = _require_active_group_member_for_call(
                group_id=group_id,
                user_auth_user_id=caller_auth_user_id,
                for_update=True,
            )

            if cleaned_cid:
                existing = AudioCall.objects.filter(
                    caller_auth_user_id=caller_auth_user_id,
                    client_call_id=cleaned_cid,
                ).first()
                if existing is not None:
                    if (
                        existing.call_scope != AudioCall.Scope.GROUP
                        or existing.group_conversation_id != group_id
                    ):
                        raise ValidationError("Idempotency key belongs to another conversation.")
                    parts = list(AudioCallParticipant.objects.filter(call=existing))
                    caller_part = next(
                        (p for p in parts if p.auth_user_id == caller_auth_user_id), None
                    )
                    if (
                        caller_part is not None
                        and caller_part.state == AudioCallParticipant.State.REMOVED
                    ):
                        raise PermissionDenied("Calling is not permitted for this session.")
                    livekit_payload = None
                    if (
                        existing.status in AudioCall.ACTIVE_STATUSES
                        and caller_part is not None
                        and caller_part.is_active
                        and caller_part.state == AudioCallParticipant.State.JOINED
                    ):
                        livekit_payload = _mint_livekit_credentials_for_participant(
                            call=existing,
                            participant=caller_part,
                            display_name=caller_prof.display_name,
                        )
                    return {
                        "created": False,
                        "call": serialize_group_call_for_viewer(
                            existing,
                            viewer_auth_user_id=caller_auth_user_id,
                            participants=parts,
                        ),
                        "livekit": livekit_payload,
                        "ws_events": ws_events,
                    }

            if (
                AudioCallParticipant.objects.filter(
                    auth_user_id=caller_auth_user_id,
                    is_active=True,
                    call__status__in=AudioCall.ACTIVE_STATUSES,
                )
                .exists()
            ):
                raise CallConflictError("You already have an active audio call.")

            existing_group_call = AudioCall.objects.filter(
                group_conversation=group_locked,
                call_scope=AudioCall.Scope.GROUP,
                status__in=AudioCall.ACTIVE_STATUSES,
            ).first()
            if existing_group_call is not None:
                raise CallConflictError("An audio call is already active in this group.")

            member_rows = list(
                GroupParticipant.objects.filter(
                    group=group_locked,
                    status=GroupParticipant.Status.ACTIVE,
                )
            )
            member_uids = [gp.user_auth_user_id for gp in member_rows]
            active_profiles = {
                p.auth_user_id: p
                for p in UserProfile.objects.filter(
                    auth_user_id__in=member_uids,
                    account_status=UserProfile.AccountStatus.ACTIVE,
                )
            }
            blocked_with_caller = get_blocked_peer_ids(caller_auth_user_id)
            eligible_peers = [
                uid
                for uid in member_uids
                if uid != caller_auth_user_id
                and uid in active_profiles
                and uid not in blocked_with_caller
            ]
            if not eligible_peers:
                raise ValidationError(
                    "At least one other eligible active group member is required to start a call."
                )

            max_p = _configured_group_max_participants(group_locked)
            created_room_name = f"grp_{secrets.token_urlsafe(18)}"
            sframe_req = (
                bool(require_sframe_e2ee)
                if require_sframe_e2ee is not None
                else bool(group_locked.e2ee_enabled)
            )
            gateway.create_audio_room(
                room_name=created_room_name,
                empty_timeout_seconds=_room_empty_timeout_seconds(),
                max_participants=max_p,
            )

            try:
                with transaction.atomic():
                    call = AudioCall.objects.create(
                        direct_conversation=None,
                        group_conversation=group_locked,
                        call_scope=AudioCall.Scope.GROUP,
                        media_mode=AudioCall.MediaMode.AUDIO_ONLY,
                        caller_auth_user_id=caller_auth_user_id,
                        callee_auth_user_id=None,
                        max_participants=max_p,
                        client_call_id=cleaned_cid,
                        livekit_room_name=created_room_name,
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
                    AudioCallParticipant.objects.create(
                        call=call,
                        auth_user_id=caller_auth_user_id,
                        role=AudioCallParticipant.Role.INITIATOR,
                        state=AudioCallParticipant.State.JOINED,
                        is_active=True,
                        joined_at=now,
                    )
                    for peer_uid in eligible_peers:
                        AudioCallParticipant.objects.create(
                            call=call,
                            auth_user_id=peer_uid,
                            role=AudioCallParticipant.Role.MEMBER,
                            state=AudioCallParticipant.State.RINGING,
                            is_active=False,
                        )
            except IntegrityError as exc:
                raise CallConflictError(
                    "An active audio call already exists for this group or participant."
                ) from exc

            initiator_part = AudioCallParticipant.objects.get(
                call=call, auth_user_id=caller_auth_user_id
            )
            AudioCallEvent.objects.create(
                call=call,
                actor_auth_user_id=caller_auth_user_id,
                event_type="group_initiated",
                metadata={"max_participants": max_p, "eligible_invited": len(eligible_peers)},
            )
            record_audit_event(
                actor_auth_user_id=caller_auth_user_id,
                event_type="group_audio_call_initiated",
                event_reference=str(call.id)[:16],
            )
            livekit_payload = _mint_livekit_credentials_for_participant(
                call=call,
                participant=initiator_part,
                display_name=caller_prof.display_name,
            )

            parts = list(AudioCallParticipant.objects.filter(call=call))
            names = {uid: p.display_name for uid, p in active_profiles.items()}
            call_dto = serialize_group_call_for_viewer(
                call,
                viewer_auth_user_id=caller_auth_user_id,
                participants=parts,
                display_names=names,
            )

            # Personalized events: initiator sees outgoing ringing; eligible peers see incoming.
            peer_events = _build_ws_group_call_events(
                call,
                event_type="group_call.incoming",
                target_user_ids=eligible_peers,
                filter_blocked_for_active_invite=True,
            )
            initiator_events = _build_ws_group_call_events(
                call,
                event_type="group_call.ringing",
                target_user_ids=[caller_auth_user_id],
            )
            ws_events.extend(initiator_events)
            ws_events.extend(peer_events)
    except Exception:
        if created_room_name is not None:
            _safe_delete_livekit_room(created_room_name)
        raise

    return {
        "created": True,
        "call": call_dto,
        "livekit": livekit_payload,
        "ws_events": ws_events,
    }


def _load_authorized_group_call_for_update(
    *,
    group_id: uuid.UUID,
    call_id: uuid.UUID,
    actor_auth_user_id: uuid.UUID,
) -> tuple[AudioCall, GroupParticipant]:
    # Canonical lock order: GroupConversation -> GroupParticipant -> AudioCall -> Participants.
    # Prevents Read Committed races between remove_group_member/leave_group and join/token ops.
    _group, gp = _require_active_group_member_for_call(
        group_id=group_id,
        user_auth_user_id=actor_auth_user_id,
        for_update=True,
    )
    call = (
        AudioCall.objects.select_for_update()
        .filter(
            id=call_id,
            group_conversation_id=group_id,
            call_scope=AudioCall.Scope.GROUP,
        )
        .first()
    )
    if call is None:
        raise PermissionDenied("Group audio call not found or access denied.")
    return call, gp


def join_group_call(
    *,
    group_id: uuid.UUID,
    call_id: uuid.UUID,
    actor_auth_user_id: uuid.UUID,
) -> dict[str, Any]:
    """
    Explicitly join a ringing, active, or reconnecting group audio call.
    Enforces group membership, block isolation, single-active-call lock, and capacity ceiling.
    """
    prof = _require_active_profile(actor_auth_user_id)
    now = timezone.now()

    with rls_elevated_scope("app.allow_call_cleanup"):
        with transaction.atomic():
            call, actor_gp = _load_authorized_group_call_for_update(
                group_id=group_id,
                call_id=call_id,
                actor_auth_user_id=actor_auth_user_id,
            )

            if call.status in AudioCall.TERMINAL_STATUSES:
                return {
                    "rejected": True,
                    "status_code": 400,
                    "error_detail": "Group call has already ended.",
                    "ws_events": [],
                }

            if (
                call.status in {AudioCall.Status.INITIATED, AudioCall.Status.RINGING}
                and now > call.ring_expires_at
            ):
                ws_miss = _mark_group_call_missed_in_tx(call, now)
                return {
                    "rejected": True,
                    "status_code": 400,
                    "error_detail": "Group call ring timed out.",
                    "ws_events": ws_miss,
                }

            if (
                call.status == AudioCall.Status.RECONNECTING
                and call.disconnected_at is not None
                and now - call.disconnected_at > timedelta(seconds=_reconnect_window_seconds())
            ):
                ws_fail = _finalize_group_stale_call_in_tx(
                    call,
                    target_status=AudioCall.Status.FAILED,
                    end_reason="reconnect_timeout",
                    now=now,
                )
                return {
                    "rejected": True,
                    "status_code": 400,
                    "error_detail": "Reconnect window expired for this group audio call.",
                    "ws_events": ws_fail,
                }

            parts = list(AudioCallParticipant.objects.select_for_update().filter(call=call))
            existing_part = next(
                (p for p in parts if p.auth_user_id == actor_auth_user_id), None
            )
            if (
                existing_part is not None
                and existing_part.state == AudioCallParticipant.State.REMOVED
            ):
                raise PermissionDenied("You cannot rejoin this group audio call.")

            active_uids = [
                p.auth_user_id
                for p in parts
                if p.is_active and p.auth_user_id != actor_auth_user_id
            ]
            if _any_block_with_users(actor_auth_user_id, [call.caller_auth_user_id, *active_uids]):
                raise PermissionDenied("Joining this group audio call is not permitted.")

            if (
                AudioCallParticipant.objects.filter(
                    auth_user_id=actor_auth_user_id,
                    is_active=True,
                )
                .exclude(call=call)
                .exists()
            ):
                raise CallConflictError(
                    "Finish your active audio call before joining another call."
                )

            other_active_count = len(active_uids)
            if other_active_count >= int(call.max_participants):
                raise CallConflictError(
                    "This group audio call has reached its maximum participant capacity."
                )

            was_already_active = (
                existing_part is not None
                and existing_part.state == AudioCallParticipant.State.JOINED
                and existing_part.is_active
            )

            try:
                with transaction.atomic():
                    if existing_part is None:
                        existing_part = AudioCallParticipant.objects.create(
                            call=call,
                            auth_user_id=actor_auth_user_id,
                            role=AudioCallParticipant.Role.MEMBER,
                            state=AudioCallParticipant.State.JOINED,
                            is_active=True,
                            joined_at=now,
                        )
                    else:
                        if not was_already_active:
                            existing_part.joined_at = now
                        existing_part.state = AudioCallParticipant.State.JOINED
                        existing_part.is_active = True
                        existing_part.left_at = None
                        existing_part.save(
                            update_fields=[
                                "state",
                                "is_active",
                                "joined_at",
                                "left_at",
                                "updated_at",
                            ]
                        )
            except IntegrityError as exc:
                raise CallConflictError(
                    "Finish your active audio call before joining another call."
                ) from exc

            changed_fields: list[str] = ["updated_at"]
            became_active = False
            if call.status in {AudioCall.Status.INITIATED, AudioCall.Status.RINGING}:
                if other_active_count >= 1:
                    call.status = AudioCall.Status.ACTIVE
                    call.accepted_at = call.accepted_at or now
                    call.connected_at = call.connected_at or now
                    changed_fields.extend(["status", "accepted_at", "connected_at"])
                    became_active = True
            elif call.status == AudioCall.Status.RECONNECTING:
                if call.disconnected_at is not None:
                    call.disconnected_seconds = int(call.disconnected_seconds or 0) + max(
                        0, int((now - call.disconnected_at).total_seconds())
                    )
                    call.disconnected_at = None
                    changed_fields.extend(["disconnected_seconds", "disconnected_at"])
                call.status = AudioCall.Status.ACTIVE
                changed_fields.append("status")

            if len(changed_fields) > 1:
                call.save(update_fields=changed_fields)

            AudioCallEvent.objects.create(
                call=call,
                actor_auth_user_id=actor_auth_user_id,
                event_type="group_rejoined" if was_already_active else "group_joined",
                metadata={"role": actor_gp.role},
            )
            livekit_payload = _mint_livekit_credentials_for_participant(
                call=call,
                participant=existing_part,
                display_name=prof.display_name,
            )

            call_dto = serialize_group_call_for_viewer(
                call,
                viewer_auth_user_id=actor_auth_user_id,
                viewer_is_group_admin=(actor_gp.role == GroupParticipant.Role.ADMIN),
            )
            ws_events = _build_ws_group_call_events(
                call,
                event_type="group_call.participant_joined",
                filter_blocked_for_active_invite=True,
                extra={
                    "became_active": became_active,
                    "call_e2ee_rotate_required": (
                        call.encryption_mode == AudioCall.EncryptionMode.SFRAME_E2EE_V1
                    ),
                },
            )

    return {
        "rejected": False,
        "call": call_dto,
        "livekit": livekit_payload,
        "ws_events": ws_events,
    }


def decline_group_call(
    *,
    group_id: uuid.UUID,
    call_id: uuid.UUID,
    actor_auth_user_id: uuid.UUID,
) -> dict[str, Any]:
    """Decline a group call invitation locally for one member without ending it for others."""
    _require_active_profile(actor_auth_user_id)

    with rls_elevated_scope("app.allow_call_cleanup"):
        with transaction.atomic():
            call, actor_gp = _load_authorized_group_call_for_update(
                group_id=group_id,
                call_id=call_id,
                actor_auth_user_id=actor_auth_user_id,
            )
            if call.status in AudioCall.TERMINAL_STATUSES:
                return {
                    "call": serialize_group_call_for_viewer(
                        call,
                        viewer_auth_user_id=actor_auth_user_id,
                        viewer_is_group_admin=(actor_gp.role == GroupParticipant.Role.ADMIN),
                    ),
                    "ws_events": [],
                }

            part, _ = AudioCallParticipant.objects.get_or_create(
                call=call,
                auth_user_id=actor_auth_user_id,
                defaults={
                    "role": AudioCallParticipant.Role.MEMBER,
                    "state": AudioCallParticipant.State.DECLINED,
                    "is_active": False,
                },
            )
            if part.state in {
                AudioCallParticipant.State.RINGING,
                AudioCallParticipant.State.INVITED,
            }:
                part.state = AudioCallParticipant.State.DECLINED
                part.is_active = False
                part.save(update_fields=["state", "is_active", "updated_at"])
                AudioCallEvent.objects.create(
                    call=call,
                    actor_auth_user_id=actor_auth_user_id,
                    event_type="group_declined",
                    metadata={},
                )

            call_dto = serialize_group_call_for_viewer(
                call,
                viewer_auth_user_id=actor_auth_user_id,
                viewer_is_group_admin=(actor_gp.role == GroupParticipant.Role.ADMIN),
            )
            ws_events = _build_ws_group_call_events(
                call,
                event_type="group_call.declined",
                target_user_ids=[actor_auth_user_id],
            )
            ws_events.extend(
                _build_ws_group_call_events(
                    call,
                    event_type="group_call.participant_updated",
                    filter_blocked_for_active_invite=True,
                )
            )

    return {"call": call_dto, "ws_events": ws_events}


def _end_group_call_in_tx(
    call: AudioCall,
    *,
    actor_auth_user_id: uuid.UUID | None,
    target_status: str,
    end_reason: str,
    now: datetime,
    extra_target_uids: list[uuid.UUID] | None = None,
) -> list[dict[str, Any]]:
    participants = list(AudioCallParticipant.objects.filter(call=call))
    dur = (
        0
        if target_status
        in {
            AudioCall.Status.CANCELLED,
            AudioCall.Status.MISSED,
        }
        or (target_status == AudioCall.Status.FAILED and call.connected_at is None)
        else _compute_connected_duration_seconds(call, now)
    )
    call.status = target_status
    call.ended_at = now
    call.duration_seconds = dur
    call.ended_by_auth_user_id = actor_auth_user_id
    call.end_reason = end_reason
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

    for p in participants:
        if p.state in {
            AudioCallParticipant.State.RINGING,
            AudioCallParticipant.State.INVITED,
        }:
            new_state = (
                AudioCallParticipant.State.MISSED
                if target_status == AudioCall.Status.MISSED
                else AudioCallParticipant.State.LEFT
            )
            p.state = new_state
            p.is_active = False
            p.save(update_fields=["state", "is_active", "updated_at"])
        elif p.state in {
            AudioCallParticipant.State.JOINED,
            AudioCallParticipant.State.DISCONNECTED,
            AudioCallParticipant.State.INITIATED,
        } or p.is_active:
            p.state = AudioCallParticipant.State.LEFT
            p.is_active = False
            p.left_at = p.left_at or now
            p.save(update_fields=["state", "is_active", "left_at", "updated_at"])

    AudioCallEvent.objects.create(
        call=call,
        actor_auth_user_id=actor_auth_user_id,
        event_type=f"group_{target_status}",
        metadata={"reason": end_reason, "duration_seconds": dur},
    )

    from apps.e2ee.services import purge_call_e2ee_key_envelopes

    purge_call_e2ee_key_envelopes(call_id=call.id)
    execute_livekit_room_cleanup(
        call=call,
        participant_identities=[
            p.livekit_identity for p in participants if p.joined_at is not None
        ],
        reason=end_reason,
        actor_auth_user_id=actor_auth_user_id,
        emit_pending_event=True,
        now=now,
        gateway_getter=get_livekit_gateway,
    )

    target_uids: list[uuid.UUID] | None = None
    if extra_target_uids:
        member_uids = list(
            GroupParticipant.objects.filter(
                group_id=call.group_conversation_id,
                status=GroupParticipant.Status.ACTIVE,
            ).values_list("user_auth_user_id", flat=True)
        )
        target_uids = [*member_uids, *extra_target_uids]

    ev_type = (
        "group_call.missed"
        if target_status == AudioCall.Status.MISSED
        else "group_call.ended"
    )
    return _build_ws_group_call_events(
        call,
        event_type=ev_type,
        target_user_ids=target_uids,
        extra={"reason": end_reason},
    )


def _mark_group_call_missed_in_tx(call: AudioCall, now: datetime) -> list[dict[str, Any]]:
    return _end_group_call_in_tx(
        call,
        actor_auth_user_id=None,
        target_status=AudioCall.Status.MISSED,
        end_reason="ring_timeout",
        now=now,
    )


def _finalize_group_stale_call_in_tx(
    call: AudioCall,
    *,
    target_status: str,
    end_reason: str,
    now: datetime,
) -> list[dict[str, Any]]:
    return _end_group_call_in_tx(
        call,
        actor_auth_user_id=None,
        target_status=target_status,
        end_reason=end_reason,
        now=now,
    )


def leave_group_call(
    *,
    group_id: uuid.UUID,
    call_id: uuid.UUID,
    actor_auth_user_id: uuid.UUID,
) -> dict[str, Any]:
    """
    Leave an active group audio call cleanly.
    Removes ONLY the caller from the LiveKit room; ends the call only if 0 active remain.
    """
    _require_active_profile(actor_auth_user_id)
    now = timezone.now()

    with rls_elevated_scope("app.allow_call_cleanup"):
        with transaction.atomic():
            call, actor_gp = _load_authorized_group_call_for_update(
                group_id=group_id,
                call_id=call_id,
                actor_auth_user_id=actor_auth_user_id,
            )
            if call.status in AudioCall.TERMINAL_STATUSES:
                return {
                    "call": serialize_group_call_for_viewer(
                        call,
                        viewer_auth_user_id=actor_auth_user_id,
                        viewer_is_group_admin=(actor_gp.role == GroupParticipant.Role.ADMIN),
                    ),
                    "ended": True,
                    "ws_events": [],
                }

            part = AudioCallParticipant.objects.filter(
                call=call, auth_user_id=actor_auth_user_id
            ).first()
            should_remove_from_room = False
            if part is not None and part.is_active:
                part.state = AudioCallParticipant.State.LEFT
                part.is_active = False
                part.left_at = now
                part.save(update_fields=["state", "is_active", "left_at", "updated_at"])
                should_remove_from_room = True
                AudioCallEvent.objects.create(
                    call=call,
                    actor_auth_user_id=actor_auth_user_id,
                    event_type="group_left",
                    metadata={},
                )

            remaining_active = AudioCallParticipant.objects.filter(
                call=call, is_active=True
            ).count()

            if remaining_active == 0:
                if call.status in {AudioCall.Status.INITIATED, AudioCall.Status.RINGING}:
                    ws_events = _end_group_call_in_tx(
                        call,
                        actor_auth_user_id=actor_auth_user_id,
                        target_status=AudioCall.Status.CANCELLED,
                        end_reason="initiator_cancelled",
                        now=now,
                    )
                else:
                    ws_events = _end_group_call_in_tx(
                        call,
                        actor_auth_user_id=actor_auth_user_id,
                        target_status=AudioCall.Status.ENDED,
                        end_reason="all_participants_left",
                        now=now,
                    )
                ended = True
            else:
                if should_remove_from_room and part is not None:
                    execute_livekit_participant_eviction(
                        call=call,
                        target_livekit_identity=part.livekit_identity,
                        reason="leave",
                        actor_auth_user_id=actor_auth_user_id,
                        emit_pending_event=True,
                        now=now,
                        gateway_getter=get_livekit_gateway,
                    )
                ws_events = _build_ws_group_call_events(
                    call,
                    event_type="group_call.participant_left",
                    filter_blocked_for_active_invite=True,
                    extra={
                        "call_e2ee_rotate_required": (
                            call.encryption_mode == AudioCall.EncryptionMode.SFRAME_E2EE_V1
                        )
                    },
                )
                ws_events.extend(
                    _build_ws_group_call_events(
                        call,
                        event_type="group_call.participant_left",
                        target_user_ids=[actor_auth_user_id],
                    )
                )
                from apps.e2ee.services import purge_call_e2ee_key_envelopes

                purge_call_e2ee_key_envelopes(
                    call_id=call.id, target_auth_user_id=actor_auth_user_id
                )
                ended = False

            call_dto = serialize_group_call_for_viewer(
                call,
                viewer_auth_user_id=actor_auth_user_id,
                viewer_is_group_admin=(actor_gp.role == GroupParticipant.Role.ADMIN),
            )

    return {"call": call_dto, "ended": ended, "ws_events": ws_events}


def end_group_call(
    *,
    group_id: uuid.UUID,
    call_id: uuid.UUID,
    actor_auth_user_id: uuid.UUID,
    reason: str = "hangup",
) -> dict[str, Any]:
    """
    Force-end a group audio call for ALL participants.
    Strictly authorized for the call initiator OR an active group administrator only.
    """
    _require_active_profile(actor_auth_user_id)
    now = timezone.now()
    clean_reason = (reason or "hangup").strip()[:48] or "hangup"

    with rls_elevated_scope("app.allow_call_cleanup"):
        with transaction.atomic():
            call, actor_gp = _load_authorized_group_call_for_update(
                group_id=group_id,
                call_id=call_id,
                actor_auth_user_id=actor_auth_user_id,
            )
            if (
                call.caller_auth_user_id != actor_auth_user_id
                and actor_gp.role != GroupParticipant.Role.ADMIN
            ):
                raise PermissionDenied(
                    "Only the call initiator or a group administrator "
                    "can end this call for everyone."
                )

            if call.status in AudioCall.TERMINAL_STATUSES:
                return {
                    "call": serialize_group_call_for_viewer(
                        call,
                        viewer_auth_user_id=actor_auth_user_id,
                        viewer_is_group_admin=(actor_gp.role == GroupParticipant.Role.ADMIN),
                    ),
                    "ws_events": [],
                }

            target_status = (
                AudioCall.Status.CANCELLED
                if call.status in {AudioCall.Status.INITIATED, AudioCall.Status.RINGING}
                else AudioCall.Status.ENDED
            )
            eff_reason = (
                "initiator_cancelled"
                if target_status == AudioCall.Status.CANCELLED
                else clean_reason
            )
            ws_events = _end_group_call_in_tx(
                call,
                actor_auth_user_id=actor_auth_user_id,
                target_status=target_status,
                end_reason=eff_reason,
                now=now,
            )
            call_dto = serialize_group_call_for_viewer(
                call,
                viewer_auth_user_id=actor_auth_user_id,
                viewer_is_group_admin=(actor_gp.role == GroupParticipant.Role.ADMIN),
            )

    return {"call": call_dto, "ws_events": ws_events}


def mint_group_call_token(
    *,
    group_id: uuid.UUID,
    call_id: uuid.UUID,
    actor_auth_user_id: uuid.UUID,
) -> dict[str, Any]:
    """Mint a refreshed audio-only LiveKit token for a currently joined group call participant."""
    prof = _require_active_profile(actor_auth_user_id)
    now = timezone.now()

    with rls_elevated_scope("app.allow_call_cleanup"):
        with transaction.atomic():
            call, actor_gp = _load_authorized_group_call_for_update(
                group_id=group_id,
                call_id=call_id,
                actor_auth_user_id=actor_auth_user_id,
            )
            if call.status in AudioCall.TERMINAL_STATUSES:
                return {
                    "rejected": True,
                    "status_code": 400,
                    "error_detail": "Group audio call has already ended.",
                    "ws_events": [],
                }

            if (
                call.status in {AudioCall.Status.INITIATED, AudioCall.Status.RINGING}
                and now > call.ring_expires_at
            ):
                ws_miss = _mark_group_call_missed_in_tx(call, now)
                return {
                    "rejected": True,
                    "status_code": 400,
                    "error_detail": "Group call timed out.",
                    "ws_events": ws_miss,
                }

            if (
                call.status == AudioCall.Status.RECONNECTING
                and call.disconnected_at is not None
                and now - call.disconnected_at > timedelta(seconds=_reconnect_window_seconds())
            ):
                ws_fail = _finalize_group_stale_call_in_tx(
                    call,
                    target_status=AudioCall.Status.FAILED,
                    end_reason="reconnect_timeout",
                    now=now,
                )
                return {
                    "rejected": True,
                    "status_code": 400,
                    "error_detail": "Reconnect window expired.",
                    "ws_events": ws_fail,
                }

            parts = list(AudioCallParticipant.objects.filter(call=call))
            participant = next(
                (p for p in parts if p.auth_user_id == actor_auth_user_id), None
            )
            if (
                participant is None
                or participant.state == AudioCallParticipant.State.REMOVED
                or not participant.is_active
            ):
                raise PermissionDenied("Join the group audio call before requesting a room token.")

            active_uids = [
                p.auth_user_id
                for p in parts
                if p.is_active and p.auth_user_id != actor_auth_user_id
            ]
            if _any_block_with_users(actor_auth_user_id, [call.caller_auth_user_id, *active_uids]):
                raise PermissionDenied("Calling is not permitted for this group session.")

            livekit_payload = _mint_livekit_credentials_for_participant(
                call=call,
                participant=participant,
                display_name=prof.display_name,
            )
            call_dto = serialize_group_call_for_viewer(
                call,
                viewer_auth_user_id=actor_auth_user_id,
                participants=parts,
                viewer_is_group_admin=(actor_gp.role == GroupParticipant.Role.ADMIN),
            )

    return {
        "rejected": False,
        "call": call_dto,
        "livekit": livekit_payload,
        "ws_events": [],
    }


def update_group_call_connection(
    *,
    group_id: uuid.UUID,
    call_id: uuid.UUID,
    actor_auth_user_id: uuid.UUID,
    connected: bool,
) -> dict[str, Any]:
    """Update a joined member's WebRTC connection state without affecting live peers."""
    _require_active_profile(actor_auth_user_id)
    now = timezone.now()

    with rls_elevated_scope("app.allow_call_cleanup"):
        with transaction.atomic():
            call, actor_gp = _load_authorized_group_call_for_update(
                group_id=group_id,
                call_id=call_id,
                actor_auth_user_id=actor_auth_user_id,
            )
            if call.status in AudioCall.TERMINAL_STATUSES:
                return {
                    "rejected": False,
                    "call": serialize_group_call_for_viewer(
                        call,
                        viewer_auth_user_id=actor_auth_user_id,
                        viewer_is_group_admin=(actor_gp.role == GroupParticipant.Role.ADMIN),
                    ),
                    "ws_events": [],
                }

            part = AudioCallParticipant.objects.filter(
                call=call, auth_user_id=actor_auth_user_id
            ).first()
            if (
                part is None
                or part.state == AudioCallParticipant.State.REMOVED
                or not part.is_active
            ):
                return {
                    "rejected": True,
                    "error_detail": "Group audio call access revoked.",
                    "ws_events": [],
                }

            active_uids = list(
                AudioCallParticipant.objects.filter(call=call, is_active=True)
                .exclude(auth_user_id=actor_auth_user_id)
                .values_list("auth_user_id", flat=True)
            )
            if _any_block_with_users(actor_auth_user_id, [call.caller_auth_user_id, *active_uids]):
                return {
                    "rejected": True,
                    "error_detail": "Calling is not permitted.",
                    "ws_events": [],
                }

            if connected:
                part.state = AudioCallParticipant.State.JOINED
                part.save(update_fields=["state", "updated_at"])
                changed: list[str] = ["updated_at"]
                if call.disconnected_at is not None:
                    call.disconnected_seconds = int(call.disconnected_seconds or 0) + max(
                        0, int((now - call.disconnected_at).total_seconds())
                    )
                    call.disconnected_at = None
                    changed.extend(["disconnected_seconds", "disconnected_at"])
                if call.status == AudioCall.Status.RECONNECTING:
                    call.status = AudioCall.Status.ACTIVE
                    changed.append("status")
                if len(changed) > 1:
                    call.save(update_fields=changed)
                AudioCallEvent.objects.create(
                    call=call,
                    actor_auth_user_id=actor_auth_user_id,
                    event_type="group_connected",
                    metadata={},
                )
            else:
                part.state = AudioCallParticipant.State.DISCONNECTED
                part.save(update_fields=["state", "updated_at"])
                remaining_connected = AudioCallParticipant.objects.filter(
                    call=call,
                    is_active=True,
                    state=AudioCallParticipant.State.JOINED,
                ).count()
                if remaining_connected == 0 and call.status == AudioCall.Status.ACTIVE:
                    call.status = AudioCall.Status.RECONNECTING
                    call.disconnected_at = call.disconnected_at or now
                    call.save(update_fields=["status", "disconnected_at", "updated_at"])
                AudioCallEvent.objects.create(
                    call=call,
                    actor_auth_user_id=actor_auth_user_id,
                    event_type="group_reconnecting",
                    metadata={},
                )

            call_dto = serialize_group_call_for_viewer(
                call,
                viewer_auth_user_id=actor_auth_user_id,
                viewer_is_group_admin=(actor_gp.role == GroupParticipant.Role.ADMIN),
            )
            ws_events = _build_ws_group_call_events(
                call,
                event_type="group_call.participant_updated",
                filter_blocked_for_active_invite=True,
            )

    return {"rejected": False, "call": call_dto, "ws_events": ws_events}


def get_active_group_call(
    *,
    group_id: uuid.UUID,
    actor_auth_user_id: uuid.UUID,
) -> dict[str, Any]:
    """Return active/ringing group call for an eligible active member, or None."""
    _require_active_profile(actor_auth_user_id)
    _group, actor_gp = _require_active_group_member_for_call(
        group_id=group_id,
        user_auth_user_id=actor_auth_user_id,
    )
    with rls_elevated_scope("app.allow_call_cleanup"):
        expire_res = expire_overdue_calls(
            filter_user_ids=[actor_auth_user_id],
            filter_group_ids=[group_id],
            include_stale_active=True,
        )

    call = (
        AudioCall.objects.filter(
            group_conversation_id=group_id,
            call_scope=AudioCall.Scope.GROUP,
            status__in=AudioCall.ACTIVE_STATUSES,
        )
        .order_by("-created_at")
        .first()
    )
    if call is None:
        return {"active_call": None, "ws_events": expire_res["ws_events"]}

    parts = list(AudioCallParticipant.objects.filter(call=call))
    my_part = next((p for p in parts if p.auth_user_id == actor_auth_user_id), None)
    if my_part is not None and my_part.state == AudioCallParticipant.State.REMOVED:
        return {"active_call": None, "ws_events": expire_res["ws_events"]}

    active_uids = [p.auth_user_id for p in parts if p.is_active]
    if _any_block_with_users(actor_auth_user_id, [call.caller_auth_user_id, *active_uids]):
        return {"active_call": None, "ws_events": expire_res["ws_events"]}

    return {
        "active_call": serialize_group_call_for_viewer(
            call,
            viewer_auth_user_id=actor_auth_user_id,
            participants=parts,
            viewer_is_group_admin=(actor_gp.role == GroupParticipant.Role.ADMIN),
        ),
        "ws_events": expire_res["ws_events"],
    }


def list_active_group_calls_for_user(*, actor_auth_user_id: uuid.UUID) -> list[dict[str, Any]]:
    """Return currently active/ringing group calls where user is active & eligible."""
    active_gps = list(
        GroupParticipant.objects.filter(
            user_auth_user_id=actor_auth_user_id,
            status=GroupParticipant.Status.ACTIVE,
            group__is_deleted=False,
        )
    )
    if not active_gps:
        return []
    group_ids = [gp.group_id for gp in active_gps]
    admin_gids = {gp.group_id for gp in active_gps if gp.role == GroupParticipant.Role.ADMIN}
    active_calls = list(
        AudioCall.objects.select_related("group_conversation")
        .filter(
            group_conversation_id__in=group_ids,
            call_scope=AudioCall.Scope.GROUP,
            status__in=AudioCall.ACTIVE_STATUSES,
        )
        .order_by("-created_at")
    )
    if not active_calls:
        return []

    blocked = get_blocked_peer_ids(actor_auth_user_id)
    call_ids = [c.id for c in active_calls]
    parts_by_call: dict[uuid.UUID, list[AudioCallParticipant]] = {}
    all_uids: set[uuid.UUID] = {c.caller_auth_user_id for c in active_calls}
    for p in AudioCallParticipant.objects.filter(call_id__in=call_ids):
        parts_by_call.setdefault(p.call_id, []).append(p)
        all_uids.add(p.auth_user_id)
    names = _get_display_names_map(list(all_uids))

    out: list[dict[str, Any]] = []
    for c in active_calls:
        parts = parts_by_call.get(c.id, [])
        my_part = next((p for p in parts if p.auth_user_id == actor_auth_user_id), None)
        if my_part is not None and my_part.state == AudioCallParticipant.State.REMOVED:
            continue
        active_uids = [p.auth_user_id for p in parts if p.is_active]
        if c.caller_auth_user_id in blocked or any(
            uid in blocked for uid in active_uids if uid != actor_auth_user_id
        ):
            continue
        out.append(
            serialize_group_call_for_viewer(
                c,
                viewer_auth_user_id=actor_auth_user_id,
                participants=parts,
                display_names=names,
                viewer_is_group_admin=(c.group_conversation_id in admin_gids),
            )
        )
    return out


def list_group_call_history(
    *,
    group_id: uuid.UUID,
    actor_auth_user_id: uuid.UUID,
    cursor_before: str | None = None,
    limit: int = 25,
) -> dict[str, Any]:
    """Return paginated group audio call history strictly for current active group members."""
    _require_active_profile(actor_auth_user_id)
    _group, actor_gp = _require_active_group_member_for_call(
        group_id=group_id,
        user_auth_user_id=actor_auth_user_id,
    )
    with rls_elevated_scope("app.allow_call_cleanup"):
        expire_overdue_calls(filter_user_ids=[actor_auth_user_id], filter_group_ids=[group_id])

    bounded_limit = max(1, min(limit, 50))
    qs = AudioCall.objects.select_related("group_conversation").filter(
        group_conversation_id=group_id,
        call_scope=AudioCall.Scope.GROUP,
    )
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
    for p in AudioCallParticipant.objects.filter(call_id__in=call_ids):
        parts_by_call.setdefault(p.call_id, []).append(p)
        uid_set.add(p.auth_user_id)
    names = _get_display_names_map(list(uid_set))
    is_admin = actor_gp.role == GroupParticipant.Role.ADMIN

    results = [
        serialize_group_call_for_viewer(
            r,
            viewer_auth_user_id=actor_auth_user_id,
            participants=parts_by_call.get(r.id, []),
            display_names=names,
            viewer_is_group_admin=is_admin,
        )
        for r in page_rows
    ]
    next_cursor = page_rows[-1].created_at.isoformat() if has_more and page_rows else None
    return {"results": results, "has_more": has_more, "next_cursor": next_cursor}


def revoke_member_from_group_calls(
    *,
    group_id: uuid.UUID,
    target_auth_user_id: uuid.UUID,
    reason: str = "removed_from_group",
) -> list[dict[str, Any]]:
    """
    Immediately kick and block a removed/departed group member from any active group audio call.
    Safe to run inside an existing transaction (acquires RLS cleanup scope cleanly).
    """
    now = timezone.now()
    ws_events: list[dict[str, Any]] = []
    target_state = (
        AudioCallParticipant.State.LEFT
        if reason == "left_group"
        else AudioCallParticipant.State.REMOVED
    )

    with rls_elevated_scope("app.allow_call_cleanup"):
        calls = list(
            AudioCall.objects.select_for_update()
            .filter(
                group_conversation_id=group_id,
                call_scope=AudioCall.Scope.GROUP,
                status__in=AudioCall.ACTIVE_STATUSES,
            )
            .order_by("id")
        )
        for call in calls:
            part = AudioCallParticipant.objects.filter(
                call=call, auth_user_id=target_auth_user_id
            ).first()
            was_active = bool(part and part.is_active)
            if part is not None and part.state not in {
                AudioCallParticipant.State.REMOVED,
                AudioCallParticipant.State.LEFT,
            }:
                part.state = target_state
                part.is_active = False
                if was_active:
                    part.left_at = now
                part.save(update_fields=["state", "is_active", "left_at", "updated_at"])
                AudioCallEvent.objects.create(
                    call=call,
                    actor_auth_user_id=target_auth_user_id,
                    event_type="group_member_revoked",
                    metadata={"reason": reason},
                )
                if was_active:
                    execute_livekit_participant_eviction(
                        call=call,
                        target_livekit_identity=part.livekit_identity,
                        reason=reason,
                        actor_auth_user_id=target_auth_user_id,
                        emit_pending_event=True,
                        now=now,
                        gateway_getter=get_livekit_gateway,
                    )

            remaining_active = AudioCallParticipant.objects.filter(
                call=call, is_active=True
            ).count()
            if remaining_active == 0:
                ws_events.extend(
                    _end_group_call_in_tx(
                        call,
                        actor_auth_user_id=None,
                        target_status=(
                            AudioCall.Status.CANCELLED
                            if call.status in {AudioCall.Status.INITIATED, AudioCall.Status.RINGING}
                            else AudioCall.Status.ENDED
                        ),
                        end_reason=reason,
                        now=now,
                        extra_target_uids=[target_auth_user_id],
                    )
                )
            elif part is not None:
                # Notify target so their overlay/banner dismisses, plus update group peers.
                ws_events.extend(
                    _build_ws_group_call_events(
                        call,
                        event_type="group_call.participant_removed",
                        target_user_ids=[target_auth_user_id],
                        extra={"self_removed": True, "reason": "unavailable"},
                    )
                )
                ws_events.extend(
                    _build_ws_group_call_events(
                        call,
                        event_type="group_call.participant_left",
                        filter_blocked_for_active_invite=True,
                        extra={
                            "call_e2ee_rotate_required": (
                                call.encryption_mode == AudioCall.EncryptionMode.SFRAME_E2EE_V1
                            )
                        },
                    )
                )
                from apps.e2ee.services import purge_call_e2ee_key_envelopes

                purge_call_e2ee_key_envelopes(
                    call_id=call.id, target_auth_user_id=target_auth_user_id
                )
    return ws_events


def terminate_group_calls_on_group_delete(
    *,
    group_id: uuid.UUID,
    actor_auth_user_id: uuid.UUID,
    member_auth_user_ids: list[uuid.UUID] | None = None,
) -> list[dict[str, Any]]:
    """Terminate all active group audio calls immediately when a GroupConversation is deleted."""
    now = timezone.now()
    ws_events: list[dict[str, Any]] = []
    with rls_elevated_scope("app.allow_call_cleanup"):
        calls = list(
            AudioCall.objects.select_for_update()
            .filter(
                group_conversation_id=group_id,
                call_scope=AudioCall.Scope.GROUP,
                status__in=AudioCall.ACTIVE_STATUSES,
            )
            .order_by("id")
        )
        for call in calls:
            ws_events.extend(
                _end_group_call_in_tx(
                    call,
                    actor_auth_user_id=actor_auth_user_id,
                    target_status=AudioCall.Status.ENDED,
                    end_reason="group_deleted",
                    now=now,
                    extra_target_uids=member_auth_user_ids or [],
                )
            )
    return ws_events


def _handle_block_in_group_call_tx(
    call: AudioCall,
    *,
    blocker_auth_user_id: uuid.UUID,
    target_auth_user_id: uuid.UUID,
    now: datetime,
) -> list[dict[str, Any]]:
    """
    Prevent a blocked pair from remaining together in the same active group audio call.
    Never exposes 'blocked' to the blocked party ('unavailable' only).
    """
    parts = list(AudioCallParticipant.objects.select_for_update().filter(call=call))
    blocker_part = next((p for p in parts if p.auth_user_id == blocker_auth_user_id), None)
    target_part = next((p for p in parts if p.auth_user_id == target_auth_user_id), None)
    if blocker_part is None and target_part is None:
        return []

    removed_uid: uuid.UUID | None = None
    removed_part: AudioCallParticipant | None = None

    if call.caller_auth_user_id == blocker_auth_user_id or (
        blocker_part is not None and blocker_part.is_active
    ):
        removed_uid = target_auth_user_id
        removed_part = target_part
    elif target_part is not None and (
        call.caller_auth_user_id == target_auth_user_id or target_part.is_active
    ):
        # Blocker wasn't active in target's call; suppress blocker's ringing notice.
        removed_uid = blocker_auth_user_id
        removed_part = blocker_part

    ws_events: list[dict[str, Any]] = []
    if removed_part is not None and removed_uid is not None:
        if removed_part.is_active or removed_part.state in {
            AudioCallParticipant.State.RINGING,
            AudioCallParticipant.State.INVITED,
        }:
            was_active = removed_part.is_active
            removed_part.state = AudioCallParticipant.State.REMOVED
            removed_part.is_active = False
            if was_active:
                removed_part.left_at = now
            removed_part.save(update_fields=["state", "is_active", "left_at", "updated_at"])
            AudioCallEvent.objects.create(
                call=call,
                actor_auth_user_id=None,
                event_type="blocked_participant_removed",
                metadata={"reason": "blocked"},
            )
            if was_active:
                execute_livekit_participant_eviction(
                    call=call,
                    target_livekit_identity=removed_part.livekit_identity,
                    reason="blocked",
                    actor_auth_user_id=None,
                    emit_pending_event=True,
                    now=now,
                    gateway_getter=get_livekit_gateway,
                )

        remaining_active = AudioCallParticipant.objects.filter(
            call=call, is_active=True
        ).count()
        if remaining_active == 0:
            ws_events.extend(
                _end_group_call_in_tx(
                    call,
                    actor_auth_user_id=blocker_auth_user_id,
                    target_status=AudioCall.Status.ENDED,
                    end_reason="blocked",
                    now=now,
                    extra_target_uids=[removed_uid],
                )
            )
        else:
            viewer_reason = "blocked" if removed_uid == blocker_auth_user_id else "unavailable"
            ws_events.extend(
                _build_ws_group_call_events(
                    call,
                    event_type="group_call.participant_removed",
                    target_user_ids=[removed_uid],
                    extra={"self_removed": True, "reason": viewer_reason},
                )
            )
            ws_events.extend(
                _build_ws_group_call_events(
                    call,
                    event_type="group_call.participant_left",
                    filter_blocked_for_active_invite=True,
                    extra={
                        "call_e2ee_rotate_required": (
                            call.encryption_mode == AudioCall.EncryptionMode.SFRAME_E2EE_V1
                        )
                    },
                )
            )
            from apps.e2ee.services import purge_call_e2ee_key_envelopes

            purge_call_e2ee_key_envelopes(
                call_id=call.id, target_auth_user_id=removed_uid
            )
    return ws_events
