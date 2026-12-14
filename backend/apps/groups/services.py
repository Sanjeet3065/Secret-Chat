"""Phase 06 group management, privacy-strict roster, invitations & messaging services."""

from __future__ import annotations

import secrets
import uuid
from datetime import datetime, timedelta
from typing import Any

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import F, Q
from django.utils import timezone

from apps.accounts.services import record_audit_event
from apps.common.db_context import rls_elevated_scope
from apps.contacts.models import ContactRelationship
from apps.contacts.services import (
    extract_token_from_input,
    hash_invitation_token,
    is_blocked_pair,
)
from apps.groups.models import (
    GroupConversation,
    GroupInvitation,
    GroupJoinRequest,
    GroupMembershipAuditEvent,
    GroupMessage,
    GroupMessageReaction,
    GroupMessageReceipt,
    GroupMessageUserHide,
    GroupParticipant,
)
from apps.messaging.realtime import (
    clear_typing_state_in_redis,
    group_channel_name,
    is_typing_active_in_redis,
    set_typing_state_in_redis,
)
from apps.messaging.services import (
    _SUPPORTED_REACTION_SET,
    _get_caller_read_receipts_enabled,
    validate_client_message_id,
    validate_message_content,
)
from apps.privacy.models import PrivacySettings
from apps.profiles.models import UserProfile

_GROUP_INVITE_URI_PREFIX = "pmp://invite/group?token="


def validate_group_name(raw_name: str) -> str:
    cleaned = " ".join((raw_name or "").strip().split())
    if not cleaned:
        raise ValidationError("Group name cannot be empty.")
    if len(cleaned) > 100:
        raise ValidationError("Group name must be 100 characters or fewer.")
    return cleaned


def validate_group_description(raw_desc: str | None) -> str:
    cleaned = " ".join((raw_desc or "").strip().split())
    if len(cleaned) > 300:
        raise ValidationError("Group description must be 300 characters or fewer.")
    return cleaned


def _require_active_group_member(
    *,
    group_id: uuid.UUID,
    user_auth_user_id: uuid.UUID,
    require_admin: bool = False,
    for_update: bool = False,
) -> tuple[GroupConversation, GroupParticipant]:
    qs = GroupConversation.objects
    if for_update:
        qs = qs.select_for_update()
    group = qs.filter(id=group_id, is_deleted=False).first()
    if group is None:
        raise PermissionDenied("Group not found or access denied.")

    gp_qs = GroupParticipant.objects
    if for_update:
        gp_qs = gp_qs.select_for_update()
    gp = gp_qs.filter(
        group=group,
        user_auth_user_id=user_auth_user_id,
        status=GroupParticipant.Status.ACTIVE,
    ).first()
    if gp is None:
        raise PermissionDenied("You are not an active member of this group.")

    profile = UserProfile.objects.filter(auth_user_id=user_auth_user_id).first()
    if profile is None or profile.account_status != UserProfile.AccountStatus.ACTIVE:
        raise PermissionDenied("Account is not active.")

    if require_admin and gp.role != GroupParticipant.Role.ADMIN:
        raise PermissionDenied("Administrator permission is required for this group action.")

    return group, gp


def _record_group_audit(
    *,
    group: GroupConversation,
    actor_auth_user_id: uuid.UUID,
    event_type: str,
    subject_participant_id: uuid.UUID | None = None,
) -> None:
    GroupMembershipAuditEvent.objects.create(
        group=group,
        actor_auth_user_id=actor_auth_user_id,
        subject_participant_id=subject_participant_id,
        event_type=event_type[:64],
    )


def _add_contacts_under_policy(
    *,
    group: GroupConversation,
    actor_auth_user_id: uuid.UUID,
    contact_ids: list[uuid.UUID],
    initial_epoch: int,
) -> dict[str, int]:
    """Validate accepted contacts, block isolation, and privacy settings before adding/inviting."""
    unique_ids = list(dict.fromkeys(contact_ids))
    if not unique_ids:
        return {"added_count": 0, "invited_count": 0, "skipped_count": 0}

    edges = {
        e.id: e
        for e in ContactRelationship.objects.filter(
            owner_auth_user_id=actor_auth_user_id,
            id__in=unique_ids,
        )
    }
    if len(edges) != len(unique_ids):
        raise ValidationError("All added members must be valid accepted contacts.")

    target_auth_ids = [edges[cid].contact_auth_user_id for cid in unique_ids]
    active_profiles = {
        p.auth_user_id: p
        for p in UserProfile.objects.filter(
            auth_user_id__in=target_auth_ids,
            account_status=UserProfile.AccountStatus.ACTIVE,
        )
    }

    with rls_elevated_scope("app.allow_privacy_eval", "app.allow_block_check"):
        privacy_map = {
            ps.auth_user_id: ps
            for ps in PrivacySettings.objects.filter(auth_user_id__in=target_auth_ids)
        }
        active_members = list(
            GroupParticipant.objects.filter(
                group=group,
                status=GroupParticipant.Status.ACTIVE,
            ).values_list("user_auth_user_id", flat=True)
        )
        current_count = len(active_members)
        added = 0
        invited = 0
        skipped = 0

        for cid in unique_ids:
            target_uid = edges[cid].contact_auth_user_id
            if target_uid == actor_auth_user_id or target_uid in active_members:
                skipped += 1
                continue
            if target_uid not in active_profiles:
                skipped += 1
                continue

            # Reject if blocked with actor/member without leaking blocker identity.
            if is_blocked_pair(actor_auth_user_id, target_uid) or any(
                is_blocked_pair(m_uid, target_uid) for m_uid in active_members
            ):
                skipped += 1
                continue

            if current_count + added >= group.max_members:
                raise ValidationError(f"Group capacity limit ({group.max_members}) reached.")

            ps = privacy_map.get(target_uid)
            add_perm = (
                ps.group_add_permission
                if ps is not None
                else PrivacySettings.GroupAddPermission.INVITE_APPROVAL_ONLY
            )

            if add_perm == PrivacySettings.GroupAddPermission.NOBODY:
                skipped += 1
                continue

            if add_perm == PrivacySettings.GroupAddPermission.INVITE_APPROVAL_ONLY:
                existing_inv = GroupInvitation.objects.filter(
                    group=group,
                    invite_type=GroupInvitation.InviteType.DIRECT,
                    target_auth_user_id=target_uid,
                    revoked_at__isnull=True,
                    accepted_at__isnull=True,
                ).first()
                if existing_inv is None:
                    GroupInvitation.objects.create(
                        group=group,
                        created_by_auth_user_id=actor_auth_user_id,
                        invite_type=GroupInvitation.InviteType.DIRECT,
                        target_auth_user_id=target_uid,
                        max_uses=1,
                        expires_at=timezone.now() + timedelta(days=7),
                    )
                    invited += 1
                else:
                    skipped += 1
                continue

            # group_add_permission == 'contacts'
            gp, gp_created = GroupParticipant.objects.get_or_create(
                group=group,
                user_auth_user_id=target_uid,
                defaults={
                    "role": GroupParticipant.Role.MEMBER,
                    "status": GroupParticipant.Status.ACTIVE,
                    "joined_epoch": initial_epoch,
                    "min_visible_seq": group.last_seq,
                },
            )
            if not gp_created:
                if gp.status != GroupParticipant.Status.ACTIVE:
                    gp.status = GroupParticipant.Status.ACTIVE
                    gp.role = GroupParticipant.Role.MEMBER
                    gp.joined_epoch = initial_epoch
                    gp.min_visible_seq = group.last_seq
                    gp.left_at = None
                    gp.save(
                        update_fields=[
                            "status",
                            "role",
                            "joined_epoch",
                            "min_visible_seq",
                            "left_at",
                            "updated_at",
                        ]
                    )
                else:
                    skipped += 1
                    continue

            active_members.append(target_uid)
            added += 1
            _record_group_audit(
                group=group,
                actor_auth_user_id=actor_auth_user_id,
                event_type="member_added",
                subject_participant_id=gp.id,
            )

    return {"added_count": added, "invited_count": invited, "skipped_count": skipped}


def create_group(
    *,
    creator_auth_user_id: uuid.UUID,
    name: str,
    description: str = "",
    member_contact_ids: list[uuid.UUID] | None = None,
    who_can_add_members: str = GroupConversation.PermissionScope.ADMINS,
    who_can_edit_info: str = GroupConversation.PermissionScope.ADMINS,
    join_approval_required: bool = True,
    invite_links_enabled: bool = False,
    max_members: int | None = None,
) -> tuple[dict[str, Any], dict[str, int]]:
    """Create a group with creator designated admin and contacts added under consent."""
    creator_prof = UserProfile.objects.filter(auth_user_id=creator_auth_user_id).first()
    if creator_prof is None or creator_prof.account_status != UserProfile.AccountStatus.ACTIVE:
        raise PermissionDenied("Active profile required to create a group.")

    clean_name = validate_group_name(name)
    clean_desc = validate_group_description(description)

    if who_can_add_members not in {c for c, _ in GroupConversation.PermissionScope.choices}:
        raise ValidationError("Invalid who_can_add_members setting.")
    if who_can_edit_info not in {c for c, _ in GroupConversation.PermissionScope.choices}:
        raise ValidationError("Invalid who_can_edit_info setting.")

    default_max = int(getattr(settings, "GROUP_MAX_MEMBERS_DEFAULT", 256))
    ceiling = int(getattr(settings, "GROUP_MAX_MEMBERS_CEILING", 1024))
    clean_max = default_max if max_members is None else int(max_members)
    if clean_max < 2 or clean_max > ceiling:
        raise ValidationError(f"max_members must be between 2 and {ceiling}.")

    with rls_elevated_scope("app.allow_group_invite_lookup"):
        with transaction.atomic():
            group = GroupConversation.objects.create(
                name=clean_name,
                description=clean_desc,
                who_can_add_members=who_can_add_members,
                who_can_edit_info=who_can_edit_info,
                join_approval_required=bool(join_approval_required),
                invite_links_enabled=bool(invite_links_enabled),
                max_members=clean_max,
                current_key_epoch=1,
            )
            creator_gp = GroupParticipant.objects.create(
                group=group,
                user_auth_user_id=creator_auth_user_id,
                role=GroupParticipant.Role.ADMIN,
                status=GroupParticipant.Status.ACTIVE,
                joined_epoch=1,
                min_visible_seq=0,
            )
            _record_group_audit(
                group=group,
                actor_auth_user_id=creator_auth_user_id,
                event_type="group_created",
                subject_participant_id=creator_gp.id,
            )
            outcome = _add_contacts_under_policy(
                group=group,
                actor_auth_user_id=creator_auth_user_id,
                contact_ids=list(member_contact_ids or []),
                initial_epoch=1,
            )

    record_audit_event(
        actor_auth_user_id=creator_auth_user_id,
        event_type="group.created",
        event_reference=str(group.id)[:16],
    )
    detail = get_group_detail_for_user(group_id=group.id, user_auth_user_id=creator_auth_user_id)
    return detail, outcome


def _build_group_summary_dto(
    *,
    group: GroupConversation,
    self_gp: GroupParticipant,
    member_count: int,
    last_message_dto: dict[str, Any] | None,
) -> dict[str, Any]:
    """Build group DTO exposing ONLY caller's own role — never peer roles or auth IDs."""
    unread = max(0, group.last_seq - max(self_gp.last_read_seq, self_gp.min_visible_seq))
    return {
        "id": str(group.id),
        "name": group.name,
        "description": group.description,
        "who_can_add_members": group.who_can_add_members,
        "who_can_edit_info": group.who_can_edit_info,
        "join_approval_required": group.join_approval_required,
        "invite_links_enabled": group.invite_links_enabled,
        "e2ee_enabled": bool(group.e2ee_enabled),
        "current_key_epoch": int(group.current_key_epoch),
        "current_mls_epoch": int(group.current_mls_epoch),
        "mls_rekey_required": bool(group.mls_rekey_required),
        "max_members": group.max_members,
        "member_count": member_count,
        "my_role": self_gp.role,
        "self_participant_id": str(self_gp.id),
        "last_seq": group.last_seq,
        "last_read_seq": self_gp.last_read_seq,
        "last_delivered_seq": self_gp.last_delivered_seq,
        "unread_count": unread,
        "is_pinned": self_gp.is_pinned,
        "pinned_at": self_gp.pinned_at.isoformat() if self_gp.pinned_at else None,
        "is_archived": self_gp.archived_at is not None,
        "archived_at": self_gp.archived_at.isoformat() if self_gp.archived_at else None,
        "muted_until": self_gp.muted_until.isoformat() if self_gp.muted_until else None,
        "last_message_at": group.last_message_at.isoformat() if group.last_message_at else None,
        "last_message": last_message_dto,
        "photo_upload_supported": True,
        "has_photo": group.photo_attachment_id is not None,
        "photo_attachment_id": str(group.photo_attachment_id)
        if group.photo_attachment_id
        else None,
        "photo_updated_at": group.photo_updated_at.isoformat() if group.photo_updated_at else None,
        "created_at": group.created_at.isoformat(),
        "updated_at": group.updated_at.isoformat(),
    }


def list_groups_for_user(
    *,
    user_auth_user_id: uuid.UUID,
    inbox_filter: str = "all",
    search_query: str = "",
) -> list[dict[str, Any]]:
    my_memberships = list(
        GroupParticipant.objects.filter(
            user_auth_user_id=user_auth_user_id,
            status=GroupParticipant.Status.ACTIVE,
            group__is_deleted=False,
        )
        .select_related("group")
        .order_by("-group__last_message_at", "-group__created_at")
    )
    if not my_memberships:
        return []

    group_ids = [gp.group_id for gp in my_memberships]
    active_counts: dict[uuid.UUID, int] = {}
    for gid in GroupParticipant.objects.filter(
        group_id__in=group_ids,
        status=GroupParticipant.Status.ACTIVE,
    ).values_list("group_id", flat=True):
        active_counts[gid] = active_counts.get(gid, 0) + 1

    hidden_ids = set(
        GroupMessageUserHide.objects.filter(
            user_auth_user_id=user_auth_user_id,
            message__group_id__in=group_ids,
        ).values_list("message_id", flat=True)
    )
    latest_by_group: dict[uuid.UUID, GroupMessage] = {}
    for msg in (
        GroupMessage.objects.filter(group_id__in=group_ids)
        .exclude(id__in=hidden_ids)
        .select_related("reply_to_message")
        .order_by("group_id", "-seq_num")
    ):
        if msg.group_id not in latest_by_group:
            latest_by_group[msg.group_id] = msg

    read_visible = _get_caller_read_receipts_enabled(user_auth_user_id)
    sender_ids = {m.sender_auth_user_id for m in latest_by_group.values()}
    display_names = {
        p.auth_user_id: p.display_name
        for p in UserProfile.objects.filter(auth_user_id__in=sender_ids)
    }

    trimmed_q = search_query.strip().lower()
    pinned_items: list[dict[str, Any]] = []
    unpinned_items: list[dict[str, Any]] = []

    for self_gp in my_memberships:
        grp = self_gp.group
        if inbox_filter == "archived" and self_gp.archived_at is None:
            continue
        if inbox_filter == "pinned" and (not self_gp.is_pinned or self_gp.archived_at is not None):
            continue
        if inbox_filter == "all" and self_gp.archived_at is not None:
            continue
        if trimmed_q and trimmed_q not in grp.name.lower():
            continue

        latest = latest_by_group.get(grp.id)
        last_dto = None
        if latest is not None and latest.seq_num > self_gp.min_visible_seq:
            last_dto = serialize_group_messages_batch(
                group=grp,
                messages=[latest],
                viewer_auth_user_id=user_auth_user_id,
                display_name_map=display_names,
                read_receipts_visible=read_visible,
            )[0]

        dto = _build_group_summary_dto(
            group=grp,
            self_gp=self_gp,
            member_count=active_counts.get(grp.id, 1),
            last_message_dto=last_dto,
        )
        if self_gp.is_pinned:
            pinned_items.append(dto)
        else:
            unpinned_items.append(dto)

    pinned_items.sort(key=lambda item: item["last_message_at"] or item["created_at"], reverse=True)
    unpinned_items.sort(
        key=lambda item: item["last_message_at"] or item["created_at"], reverse=True
    )
    return [*pinned_items, *unpinned_items]


def get_group_detail_for_user(
    *,
    group_id: uuid.UUID,
    user_auth_user_id: uuid.UUID,
) -> dict[str, Any]:
    group, self_gp = _require_active_group_member(
        group_id=group_id,
        user_auth_user_id=user_auth_user_id,
    )
    member_count = GroupParticipant.objects.filter(
        group=group,
        status=GroupParticipant.Status.ACTIVE,
    ).count()
    hidden_ids = GroupMessageUserHide.objects.filter(
        user_auth_user_id=user_auth_user_id,
        message__group=group,
    ).values_list("message_id", flat=True)
    latest = (
        GroupMessage.objects.filter(group=group, seq_num__gt=self_gp.min_visible_seq)
        .exclude(id__in=hidden_ids)
        .select_related("reply_to_message")
        .order_by("-seq_num")
        .first()
    )
    last_dto = None
    if latest is not None:
        names = {
            p.auth_user_id: p.display_name
            for p in UserProfile.objects.filter(auth_user_id=latest.sender_auth_user_id)
        }
        read_visible = _get_caller_read_receipts_enabled(user_auth_user_id)
        last_dto = serialize_group_messages_batch(
            group=group,
            messages=[latest],
            viewer_auth_user_id=user_auth_user_id,
            display_name_map=names,
            read_receipts_visible=read_visible,
        )[0]
    return _build_group_summary_dto(
        group=group,
        self_gp=self_gp,
        member_count=member_count,
        last_message_dto=last_dto,
    )


def update_group_details(
    *,
    group_id: uuid.UUID,
    actor_auth_user_id: uuid.UUID,
    name: str | None = None,
    description: str | None = None,
    who_can_add_members: str | None = None,
    who_can_edit_info: str | None = None,
    join_approval_required: bool | None = None,
    invite_links_enabled: bool | None = None,
) -> dict[str, Any]:
    with transaction.atomic():
        group, self_gp = _require_active_group_member(
            group_id=group_id,
            user_auth_user_id=actor_auth_user_id,
            for_update=True,
        )
        changing_governance = any(
            v is not None
            for v in (
                who_can_add_members,
                who_can_edit_info,
                join_approval_required,
                invite_links_enabled,
            )
        )
        if changing_governance and self_gp.role != GroupParticipant.Role.ADMIN:
            raise PermissionDenied("Only group administrators may update group permissions.")

        changing_info = name is not None or description is not None
        if changing_info and (
            group.who_can_edit_info == GroupConversation.PermissionScope.ADMINS
            and self_gp.role != GroupParticipant.Role.ADMIN
        ):
            raise PermissionDenied("Only group administrators may edit group name or description.")

        update_fields: list[str] = ["updated_at"]
        if name is not None:
            group.name = validate_group_name(name)
            update_fields.append("name")
        if description is not None:
            group.description = validate_group_description(description)
            update_fields.append("description")
        if who_can_add_members is not None:
            group.who_can_add_members = who_can_add_members
            update_fields.append("who_can_add_members")
        if who_can_edit_info is not None:
            group.who_can_edit_info = who_can_edit_info
            update_fields.append("who_can_edit_info")
        if join_approval_required is not None:
            group.join_approval_required = bool(join_approval_required)
            update_fields.append("join_approval_required")
        if invite_links_enabled is not None:
            group.invite_links_enabled = bool(invite_links_enabled)
            update_fields.append("invite_links_enabled")
            if not group.invite_links_enabled:
                GroupInvitation.objects.filter(
                    group=group,
                    invite_type__in=[
                        GroupInvitation.InviteType.LINK,
                        GroupInvitation.InviteType.QR,
                    ],
                    revoked_at__isnull=True,
                ).update(revoked_at=timezone.now(), updated_at=timezone.now())

        group.save(update_fields=list(dict.fromkeys(update_fields)))
    return get_group_detail_for_user(group_id=group_id, user_auth_user_id=actor_auth_user_id)


def update_group_preferences(
    *,
    group_id: uuid.UUID,
    actor_auth_user_id: uuid.UUID,
    is_pinned: bool | None = None,
    is_archived: bool | None = None,
    muted_until: datetime | None = None,
    clear_mute: bool = False,
) -> dict[str, Any]:
    with transaction.atomic():
        _group, self_gp = _require_active_group_member(
            group_id=group_id,
            user_auth_user_id=actor_auth_user_id,
            for_update=True,
        )
        now = timezone.now()
        update_fields: list[str] = ["updated_at"]
        if is_pinned is not None and self_gp.is_pinned != is_pinned:
            self_gp.is_pinned = is_pinned
            self_gp.pinned_at = now if is_pinned else None
            update_fields.extend(["is_pinned", "pinned_at"])
        if is_archived is not None:
            if is_archived and self_gp.archived_at is None:
                self_gp.archived_at = now
                self_gp.is_pinned = False
                self_gp.pinned_at = None
                update_fields.extend(["archived_at", "is_pinned", "pinned_at"])
            elif not is_archived and self_gp.archived_at is not None:
                self_gp.archived_at = None
                update_fields.append("archived_at")
        if clear_mute:
            self_gp.muted_until = None
            update_fields.append("muted_until")
        elif muted_until is not None:
            self_gp.muted_until = muted_until
            update_fields.append("muted_until")
        if len(update_fields) > 1:
            self_gp.save(update_fields=list(dict.fromkeys(update_fields)))
    return get_group_detail_for_user(group_id=group_id, user_auth_user_id=actor_auth_user_id)


def delete_group(
    *,
    group_id: uuid.UUID,
    actor_auth_user_id: uuid.UUID,
) -> dict[str, Any]:
    with transaction.atomic():
        group, _self_gp = _require_active_group_member(
            group_id=group_id,
            user_auth_user_id=actor_auth_user_id,
            require_admin=True,
            for_update=True,
        )
        now = timezone.now()
        old_photo = group.photo_attachment
        group.photo_attachment = None
        group.is_deleted = True
        group.deleted_at = now
        group.save(update_fields=["photo_attachment", "is_deleted", "deleted_at", "updated_at"])
        if old_photo is not None:
            from apps.media.models import MediaAttachment
            from apps.media.services import _cleanup_storage_blobs

            old_photo.status = MediaAttachment.Status.DELETED
            old_photo.deleted_at = now
            old_photo.save(update_fields=["status", "deleted_at", "updated_at"])
            _cleanup_storage_blobs(old_photo)
        member_uids = list(
            GroupParticipant.objects.filter(
                group=group,
                status=GroupParticipant.Status.ACTIVE,
            ).values_list("user_auth_user_id", flat=True)
        )
        GroupParticipant.objects.filter(
            group=group,
            status=GroupParticipant.Status.ACTIVE,
        ).update(status=GroupParticipant.Status.REMOVED, left_at=now, updated_at=now)
        GroupInvitation.objects.filter(group=group, revoked_at__isnull=True).update(
            revoked_at=now, updated_at=now
        )
        from apps.calls.group_services import terminate_group_calls_on_group_delete

        call_ws_events = terminate_group_calls_on_group_delete(
            group_id=group.id,
            actor_auth_user_id=actor_auth_user_id,
            member_auth_user_ids=member_uids,
        )
        _record_group_audit(
            group=group,
            actor_auth_user_id=actor_auth_user_id,
            event_type="group_deleted",
        )
    return {"deleted": True, "group_id": str(group_id), "call_ws_events": call_ws_events}


def get_ordinary_group_roster(
    *,
    group_id: uuid.UUID,
    user_auth_user_id: uuid.UUID,
) -> dict[str, Any]:
    """
    NON-NEGOTIABLE GROUP PRIVACY CONTRACT:
    Returns ONLY alphabetically sorted `display_name` values for active members.
    Zero participant IDs, user IDs, roles, avatars, handles, emails, or phones.
    """
    group, _self_gp = _require_active_group_member(
        group_id=group_id,
        user_auth_user_id=user_auth_user_id,
    )
    active_user_ids = list(
        GroupParticipant.objects.filter(
            group=group,
            status=GroupParticipant.Status.ACTIVE,
        ).values_list("user_auth_user_id", flat=True)
    )
    display_names = list(
        UserProfile.objects.filter(auth_user_id__in=active_user_ids).values_list(
            "display_name", flat=True
        )
    )
    display_names.sort(key=lambda name: (name.lower(), name))
    return {
        "group_id": str(group.id),
        "members": [{"display_name": name} for name in display_names],
    }


def get_admin_group_members(
    *,
    group_id: uuid.UUID,
    admin_auth_user_id: uuid.UUID,
) -> list[dict[str, Any]]:
    """Admin-only roster exposing opaque participant_id + role (never auth IDs or phones)."""
    group, _self_gp = _require_active_group_member(
        group_id=group_id,
        user_auth_user_id=admin_auth_user_id,
        require_admin=True,
    )
    rows = list(GroupParticipant.objects.filter(group=group, status=GroupParticipant.Status.ACTIVE))
    names = {
        p.auth_user_id: p.display_name
        for p in UserProfile.objects.filter(auth_user_id__in=[gp.user_auth_user_id for gp in rows])
    }
    items = [
        {
            "participant_id": str(gp.id),
            "display_name": names.get(gp.user_auth_user_id, "Member"),
            "role": gp.role,
            "joined_at": gp.joined_at.isoformat(),
            "is_self": gp.user_auth_user_id == admin_auth_user_id,
        }
        for gp in rows
    ]
    items.sort(key=lambda item: (0 if item["role"] == "admin" else 1, item["display_name"].lower()))
    return items


def add_members_to_group(
    *,
    group_id: uuid.UUID,
    actor_auth_user_id: uuid.UUID,
    contact_ids: list[uuid.UUID],
) -> dict[str, Any]:
    if not contact_ids:
        raise ValidationError("Select at least one accepted contact to add.")

    with transaction.atomic():
        group, self_gp = _require_active_group_member(
            group_id=group_id,
            user_auth_user_id=actor_auth_user_id,
            for_update=True,
        )
        if (
            group.who_can_add_members == GroupConversation.PermissionScope.ADMINS
            and self_gp.role != GroupParticipant.Role.ADMIN
        ):
            raise PermissionDenied("Only group administrators may add members.")

        next_epoch = group.current_key_epoch + 1
        outcome = _add_contacts_under_policy(
            group=group,
            actor_auth_user_id=actor_auth_user_id,
            contact_ids=contact_ids,
            initial_epoch=next_epoch,
        )
        if outcome["added_count"] > 0:
            group.current_key_epoch = next_epoch
            upd_fields = ["current_key_epoch", "updated_at"]
            if group.e2ee_enabled:
                group.mls_rekey_required = True
                upd_fields.append("mls_rekey_required")
            group.save(update_fields=upd_fields)

    return {
        "group_id": str(group.id),
        "e2ee_rekey_required": bool(group.e2ee_enabled and group.mls_rekey_required),
        **outcome,
        "roster": get_ordinary_group_roster(
            group_id=group.id, user_auth_user_id=actor_auth_user_id
        ),
    }


def _leave_active_group_locked(
    *,
    group: GroupConversation,
    self_gp: GroupParticipant,
    new_admin_participant_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    other_active = list(
        GroupParticipant.objects.select_for_update()
        .filter(group=group, status=GroupParticipant.Status.ACTIVE)
        .exclude(id=self_gp.id)
    )
    now = timezone.now()

    if not other_active:
        self_gp.status = GroupParticipant.Status.LEFT
        self_gp.left_at = now
        self_gp.min_visible_seq = group.last_seq
        self_gp.save(update_fields=["status", "left_at", "min_visible_seq", "updated_at"])
        group.is_deleted = True
        group.deleted_at = now
        group.save(update_fields=["is_deleted", "deleted_at", "updated_at"])
        from apps.calls.group_services import terminate_group_calls_on_group_delete

        call_ws_events = terminate_group_calls_on_group_delete(
            group_id=group.id,
            actor_auth_user_id=self_gp.user_auth_user_id,
            member_auth_user_ids=[self_gp.user_auth_user_id],
        )
        _record_group_audit(
            group=group,
            actor_auth_user_id=self_gp.user_auth_user_id,
            event_type="member_left",
            subject_participant_id=self_gp.id,
        )
        return {
            "left": True,
            "group_deleted": True,
            "removed_auth_user_id": self_gp.user_auth_user_id,
            "call_ws_events": call_ws_events,
        }

    other_admins = [gp for gp in other_active if gp.role == GroupParticipant.Role.ADMIN]
    promoted_gp: GroupParticipant | None = None
    if self_gp.role == GroupParticipant.Role.ADMIN and not other_admins:
        if new_admin_participant_id is None:
            raise ValidationError(
                "You are the sole administrator. Transfer admin ownership before leaving."
            )
        target = next((gp for gp in other_active if gp.id == new_admin_participant_id), None)
        if target is None:
            raise ValidationError("Selected new admin must be an active member of this group.")
        target.role = GroupParticipant.Role.ADMIN
        target.save(update_fields=["role", "updated_at"])
        promoted_gp = target
        _record_group_audit(
            group=group,
            actor_auth_user_id=self_gp.user_auth_user_id,
            event_type="admin_transferred",
            subject_participant_id=target.id,
        )

    self_gp.status = GroupParticipant.Status.LEFT
    self_gp.role = GroupParticipant.Role.MEMBER
    self_gp.left_at = now
    self_gp.min_visible_seq = group.last_seq
    self_gp.save(update_fields=["status", "role", "left_at", "min_visible_seq", "updated_at"])
    group.current_key_epoch += 1
    grp_upd = ["current_key_epoch", "updated_at"]
    if group.e2ee_enabled:
        group.mls_rekey_required = True
        grp_upd.append("mls_rekey_required")
    group.save(update_fields=grp_upd)
    from apps.calls.group_services import revoke_member_from_group_calls

    call_ws_events = revoke_member_from_group_calls(
        group_id=group.id,
        target_auth_user_id=self_gp.user_auth_user_id,
        reason="left_group",
    )
    _record_group_audit(
        group=group,
        actor_auth_user_id=self_gp.user_auth_user_id,
        event_type="member_left",
        subject_participant_id=self_gp.id,
    )
    return {
        "left": True,
        "group_deleted": False,
        "admin_changed": promoted_gp is not None,
        "removed_auth_user_id": self_gp.user_auth_user_id,
        "e2ee_rekey_required": bool(group.e2ee_enabled and group.mls_rekey_required),
        "call_ws_events": call_ws_events,
    }


def leave_group(
    *,
    group_id: uuid.UUID,
    actor_auth_user_id: uuid.UUID,
    new_admin_participant_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    with transaction.atomic():
        group, self_gp = _require_active_group_member(
            group_id=group_id,
            user_auth_user_id=actor_auth_user_id,
            for_update=True,
        )
        return _leave_active_group_locked(
            group=group,
            self_gp=self_gp,
            new_admin_participant_id=new_admin_participant_id,
        )


def remove_group_member(
    *,
    group_id: uuid.UUID,
    actor_auth_user_id: uuid.UUID,
    target_participant_id: uuid.UUID,
) -> dict[str, Any]:
    with transaction.atomic():
        group, self_gp = _require_active_group_member(
            group_id=group_id,
            user_auth_user_id=actor_auth_user_id,
            for_update=True,
        )
        if self_gp.id == target_participant_id:
            return _leave_active_group_locked(group=group, self_gp=self_gp)

        if self_gp.role != GroupParticipant.Role.ADMIN:
            raise PermissionDenied("Only group administrators may remove other members.")

        target_gp = (
            GroupParticipant.objects.select_for_update()
            .filter(
                id=target_participant_id,
                group=group,
                status=GroupParticipant.Status.ACTIVE,
            )
            .first()
        )
        if target_gp is None:
            raise PermissionDenied("Target member is not active in this group.")

        now = timezone.now()
        target_gp.status = GroupParticipant.Status.REMOVED
        target_gp.role = GroupParticipant.Role.MEMBER
        target_gp.left_at = now
        target_gp.min_visible_seq = group.last_seq
        target_gp.save(update_fields=["status", "role", "left_at", "min_visible_seq", "updated_at"])
        group.current_key_epoch += 1
        grp_upd = ["current_key_epoch", "updated_at"]
        if group.e2ee_enabled:
            group.mls_rekey_required = True
            grp_upd.append("mls_rekey_required")
        group.save(update_fields=grp_upd)
        GroupInvitation.objects.filter(
            group=group,
            target_auth_user_id=target_gp.user_auth_user_id,
            revoked_at__isnull=True,
        ).update(revoked_at=now, updated_at=now)
        from apps.calls.group_services import revoke_member_from_group_calls

        call_ws_events = revoke_member_from_group_calls(
            group_id=group.id,
            target_auth_user_id=target_gp.user_auth_user_id,
            reason="removed_from_group",
        )
        _record_group_audit(
            group=group,
            actor_auth_user_id=actor_auth_user_id,
            event_type="member_removed",
            subject_participant_id=target_gp.id,
        )
        return {
            "removed": True,
            "participant_id": str(target_gp.id),
            "removed_auth_user_id": target_gp.user_auth_user_id,
            "e2ee_rekey_required": bool(group.e2ee_enabled and group.mls_rekey_required),
            "call_ws_events": call_ws_events,
        }


def transfer_group_admin(
    *,
    group_id: uuid.UUID,
    actor_auth_user_id: uuid.UUID,
    target_participant_id: uuid.UUID,
    demote_self: bool = True,
) -> dict[str, Any]:
    with transaction.atomic():
        group, self_gp = _require_active_group_member(
            group_id=group_id,
            user_auth_user_id=actor_auth_user_id,
            require_admin=True,
            for_update=True,
        )
        target_gp = (
            GroupParticipant.objects.select_for_update()
            .filter(
                id=target_participant_id,
                group=group,
                status=GroupParticipant.Status.ACTIVE,
            )
            .first()
        )
        if target_gp is None:
            raise ValidationError("Target member must be an active participant of this group.")
        if target_gp.id == self_gp.id:
            raise ValidationError("You are already a group administrator.")

        target_gp.role = GroupParticipant.Role.ADMIN
        target_gp.save(update_fields=["role", "updated_at"])
        if demote_self:
            self_gp.role = GroupParticipant.Role.MEMBER
            self_gp.save(update_fields=["role", "updated_at"])

        _record_group_audit(
            group=group,
            actor_auth_user_id=actor_auth_user_id,
            event_type="admin_transferred",
            subject_participant_id=target_gp.id,
        )
    return {
        "group_id": str(group.id),
        "promoted_participant_id": str(target_gp.id),
        "my_role": self_gp.role,
    }


def serialize_group_invitation_dto(
    inv: GroupInvitation,
    *,
    plaintext_token: str | None = None,
    target_display_name: str | None = None,
) -> dict[str, Any]:
    now = timezone.now()
    is_exhausted = inv.max_uses is not None and inv.use_count >= inv.max_uses
    not_expired = inv.expires_at is None or inv.expires_at > now
    is_active = (
        inv.revoked_at is None and inv.accepted_at is None and not_expired and not is_exhausted
    )
    remaining = None if inv.max_uses is None else max(0, inv.max_uses - inv.use_count)
    dto: dict[str, Any] = {
        "id": str(inv.id),
        "group_id": str(inv.group_id),
        "group_name": getattr(inv.group, "name", ""),
        "invite_type": inv.invite_type,
        "target_display_name": target_display_name,
        "max_uses": inv.max_uses,
        "use_count": inv.use_count,
        "remaining_uses": remaining,
        "expires_at": inv.expires_at.isoformat() if inv.expires_at else None,
        "revoked_at": inv.revoked_at.isoformat() if inv.revoked_at else None,
        "accepted_at": inv.accepted_at.isoformat() if inv.accepted_at else None,
        "is_active": is_active,
        "created_at": inv.created_at.isoformat(),
    }
    if plaintext_token is not None:
        dto["invite_token"] = plaintext_token
        dto["qr_payload"] = f"{_GROUP_INVITE_URI_PREFIX}{plaintext_token}"
    return dto


def create_group_invitation(
    *,
    group_id: uuid.UUID,
    actor_auth_user_id: uuid.UUID,
    invite_type: str = GroupInvitation.InviteType.LINK,
    max_uses: int | None = 10,
    expires_in_hours: int = 72,
) -> dict[str, Any]:
    if invite_type not in {GroupInvitation.InviteType.LINK, GroupInvitation.InviteType.QR}:
        raise ValidationError("Invitation type must be 'link' or 'qr'.")
    if expires_in_hours < 1 or expires_in_hours > 24 * 30:
        raise ValidationError("Invitation expiry must be between 1 and 720 hours.")
    if max_uses is not None and (max_uses < 1 or max_uses > 500):
        raise ValidationError("max_uses must be between 1 and 500.")

    with transaction.atomic():
        group, _self_gp = _require_active_group_member(
            group_id=group_id,
            user_auth_user_id=actor_auth_user_id,
            require_admin=True,
            for_update=True,
        )
        if not group.invite_links_enabled:
            raise ValidationError(
                "Group invite links are currently disabled in group privacy settings."
            )

        raw_token = secrets.token_urlsafe(32)
        inv = GroupInvitation.objects.create(
            group=group,
            created_by_auth_user_id=actor_auth_user_id,
            invite_type=invite_type,
            token_hash=hash_invitation_token(raw_token),
            max_uses=max_uses,
            expires_at=timezone.now() + timedelta(hours=expires_in_hours),
        )
        _record_group_audit(
            group=group,
            actor_auth_user_id=actor_auth_user_id,
            event_type="invite_created",
        )
    return serialize_group_invitation_dto(inv, plaintext_token=raw_token)


def list_group_invitations(
    *,
    group_id: uuid.UUID,
    admin_auth_user_id: uuid.UUID,
) -> list[dict[str, Any]]:
    group, _self_gp = _require_active_group_member(
        group_id=group_id,
        user_auth_user_id=admin_auth_user_id,
        require_admin=True,
    )
    rows = list(
        GroupInvitation.objects.filter(group=group)
        .select_related("group")
        .order_by("-created_at")[:50]
    )
    target_ids = [r.target_auth_user_id for r in rows if r.target_auth_user_id is not None]
    names = {
        p.auth_user_id: p.display_name
        for p in UserProfile.objects.filter(auth_user_id__in=target_ids)
    }
    return [
        serialize_group_invitation_dto(
            r,
            target_display_name=(
                names.get(r.target_auth_user_id, "Member") if r.target_auth_user_id else None
            ),
        )
        for r in rows
    ]


def revoke_group_invitation(
    *,
    group_id: uuid.UUID,
    admin_auth_user_id: uuid.UUID,
    invitation_id: uuid.UUID,
) -> dict[str, Any]:
    group, _self_gp = _require_active_group_member(
        group_id=group_id,
        user_auth_user_id=admin_auth_user_id,
        require_admin=True,
    )
    inv = (
        GroupInvitation.objects.filter(id=invitation_id, group=group)
        .select_related("group")
        .first()
    )
    if inv is None:
        raise PermissionDenied("Group invitation not found or access denied.")
    if inv.revoked_at is None:
        inv.revoked_at = timezone.now()
        inv.save(update_fields=["revoked_at", "updated_at"])
        _record_group_audit(
            group=group,
            actor_auth_user_id=admin_auth_user_id,
            event_type="invite_revoked",
        )
    return serialize_group_invitation_dto(inv)


def list_pending_direct_group_invites(*, user_auth_user_id: uuid.UUID) -> list[dict[str, Any]]:
    now = timezone.now()
    rows = list(
        GroupInvitation.objects.filter(
            invite_type=GroupInvitation.InviteType.DIRECT,
            target_auth_user_id=user_auth_user_id,
            revoked_at__isnull=True,
            accepted_at__isnull=True,
            group__is_deleted=False,
        )
        .filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now))
        .select_related("group")
        .order_by("-created_at")
    )
    return [serialize_group_invitation_dto(r) for r in rows]


def _admit_user_to_group_locked(
    *,
    group: GroupConversation,
    user_auth_user_id: uuid.UUID,
    actor_auth_user_id: uuid.UUID,
    event_type: str,
) -> GroupParticipant:
    active_ids = list(
        GroupParticipant.objects.filter(
            group=group,
            status=GroupParticipant.Status.ACTIVE,
        ).values_list("user_auth_user_id", flat=True)
    )
    if user_auth_user_id in active_ids:
        raise ValidationError("You are already an active member of this group.")
    if len(active_ids) >= group.max_members:
        raise ValidationError("Group has reached maximum capacity.")

    if any(is_blocked_pair(user_auth_user_id, member_uid) for member_uid in active_ids):
        raise PermissionDenied("Unable to join this group.")

    next_epoch = group.current_key_epoch + 1
    gp, created = GroupParticipant.objects.get_or_create(
        group=group,
        user_auth_user_id=user_auth_user_id,
        defaults={
            "role": GroupParticipant.Role.MEMBER,
            "status": GroupParticipant.Status.ACTIVE,
            "joined_epoch": next_epoch,
            "min_visible_seq": group.last_seq,
        },
    )
    if not created:
        gp.status = GroupParticipant.Status.ACTIVE
        gp.role = GroupParticipant.Role.MEMBER
        gp.joined_epoch = next_epoch
        gp.min_visible_seq = group.last_seq
        gp.left_at = None
        gp.save(
            update_fields=[
                "status",
                "role",
                "joined_epoch",
                "min_visible_seq",
                "left_at",
                "updated_at",
            ]
        )

    group.current_key_epoch = next_epoch
    grp_upd = ["current_key_epoch", "updated_at"]
    if group.e2ee_enabled:
        group.mls_rekey_required = True
        grp_upd.append("mls_rekey_required")
    group.save(update_fields=grp_upd)
    _record_group_audit(
        group=group,
        actor_auth_user_id=actor_auth_user_id,
        event_type=event_type,
        subject_participant_id=gp.id,
    )
    return gp


def redeem_group_invitation(
    *,
    actor_auth_user_id: uuid.UUID,
    raw_token: str | None = None,
    invitation_id: uuid.UUID | None = None,
    note: str = "",
) -> dict[str, Any]:
    prof = UserProfile.objects.filter(auth_user_id=actor_auth_user_id).first()
    if prof is None or prof.account_status != UserProfile.AccountStatus.ACTIVE:
        raise PermissionDenied("Active profile required.")

    now = timezone.now()
    clean_note = " ".join((note or "").strip().split())[:160]

    with rls_elevated_scope("app.allow_group_invite_lookup", "app.allow_block_check"):
        with transaction.atomic():
            if invitation_id is not None:
                inv = (
                    GroupInvitation.objects.select_for_update()
                    .select_related("group")
                    .filter(
                        id=invitation_id,
                        invite_type=GroupInvitation.InviteType.DIRECT,
                        target_auth_user_id=actor_auth_user_id,
                    )
                    .first()
                )
            elif raw_token:
                clean_token = extract_token_from_input(raw_token)
                inv = (
                    GroupInvitation.objects.select_for_update()
                    .select_related("group")
                    .filter(
                        token_hash=hash_invitation_token(clean_token),
                        invite_type__in=[
                            GroupInvitation.InviteType.LINK,
                            GroupInvitation.InviteType.QR,
                        ],
                    )
                    .first()
                )
            else:
                raise ValidationError("Provide an invitation token or invitation_id.")

            if inv is None or inv.group.is_deleted:
                raise PermissionDenied("Invalid or unavailable group invitation.")
            if inv.revoked_at is not None or inv.accepted_at is not None:
                raise PermissionDenied("This group invitation is no longer active.")
            if inv.expires_at is not None and inv.expires_at <= now:
                raise PermissionDenied("This group invitation has expired.")
            if inv.max_uses is not None and inv.use_count >= inv.max_uses:
                raise PermissionDenied("This group invitation has reached its usage limit.")

            group = GroupConversation.objects.select_for_update().get(id=inv.group_id)
            if (
                inv.invite_type in {GroupInvitation.InviteType.LINK, GroupInvitation.InviteType.QR}
                and not group.invite_links_enabled
            ):
                raise PermissionDenied("Group invite links are disabled.")

            # Direct invitations confirm consent immediately; link/QR checks join_approval_required.
            if (
                inv.invite_type in {GroupInvitation.InviteType.LINK, GroupInvitation.InviteType.QR}
                and group.join_approval_required
            ):
                already_active = GroupParticipant.objects.filter(
                    group=group,
                    user_auth_user_id=actor_auth_user_id,
                    status=GroupParticipant.Status.ACTIVE,
                ).exists()
                if already_active:
                    raise ValidationError("You are already an active member of this group.")
                existing_pending = GroupJoinRequest.objects.filter(
                    group=group,
                    requester_auth_user_id=actor_auth_user_id,
                    status=GroupJoinRequest.Status.PENDING,
                ).first()
                if existing_pending is not None:
                    return {
                        "status": "pending_approval",
                        "group_id": str(group.id),
                        "group_name": group.name,
                        "join_request_id": str(existing_pending.id),
                    }

                blocked_admins = list(
                    GroupParticipant.objects.filter(
                        group=group,
                        status=GroupParticipant.Status.ACTIVE,
                        role=GroupParticipant.Role.ADMIN,
                    ).values_list("user_auth_user_id", flat=True)
                )
                if any(is_blocked_pair(actor_auth_user_id, adm_uid) for adm_uid in blocked_admins):
                    raise PermissionDenied("Unable to request access to this group.")

                req = GroupJoinRequest.objects.create(
                    group=group,
                    requester_auth_user_id=actor_auth_user_id,
                    via_invitation=inv,
                    status=GroupJoinRequest.Status.PENDING,
                    note=clean_note,
                )
                GroupInvitation.objects.filter(id=inv.id).update(
                    use_count=F("use_count") + 1, updated_at=now
                )
                return {
                    "status": "pending_approval",
                    "group_id": str(group.id),
                    "group_name": group.name,
                    "join_request_id": str(req.id),
                }

            _admit_user_to_group_locked(
                group=group,
                user_auth_user_id=actor_auth_user_id,
                actor_auth_user_id=actor_auth_user_id,
                event_type="member_joined",
            )
            inv_updates: dict[str, Any] = {"use_count": F("use_count") + 1, "updated_at": now}
            if inv.invite_type == GroupInvitation.InviteType.DIRECT:
                inv_updates["accepted_at"] = now
            GroupInvitation.objects.filter(id=inv.id).update(**inv_updates)

    return {
        "status": "joined",
        "group": get_group_detail_for_user(group_id=group.id, user_auth_user_id=actor_auth_user_id),
    }


def decline_direct_group_invitation(
    *,
    actor_auth_user_id: uuid.UUID,
    invitation_id: uuid.UUID,
) -> dict[str, Any]:
    inv = GroupInvitation.objects.filter(
        id=invitation_id,
        invite_type=GroupInvitation.InviteType.DIRECT,
        target_auth_user_id=actor_auth_user_id,
        revoked_at__isnull=True,
        accepted_at__isnull=True,
    ).first()
    if inv is None:
        raise PermissionDenied("Invitation not found or access denied.")
    inv.revoked_at = timezone.now()
    inv.save(update_fields=["revoked_at", "updated_at"])
    return {"declined": True, "invitation_id": str(inv.id)}


def create_group_join_request(
    *,
    group_id: uuid.UUID,
    actor_auth_user_id: uuid.UUID,
    invite_token: str,
    note: str = "",
) -> dict[str, Any]:
    result = redeem_group_invitation(
        actor_auth_user_id=actor_auth_user_id,
        raw_token=invite_token,
        note=note,
    )
    if result.get("status") == "joined" and "group" in result:
        return result
    if result.get("group_id") != str(group_id):
        raise PermissionDenied("Invite token does not belong to the requested group.")
    return result


def list_group_join_requests(
    *,
    group_id: uuid.UUID,
    admin_auth_user_id: uuid.UUID,
) -> list[dict[str, Any]]:
    group, _self_gp = _require_active_group_member(
        group_id=group_id,
        user_auth_user_id=admin_auth_user_id,
        require_admin=True,
    )
    reqs = list(
        GroupJoinRequest.objects.filter(
            group=group, status=GroupJoinRequest.Status.PENDING
        ).order_by("created_at")
    )
    names = {
        p.auth_user_id: p.display_name
        for p in UserProfile.objects.filter(
            auth_user_id__in=[r.requester_auth_user_id for r in reqs]
        )
    }
    return [
        {
            "id": str(r.id),
            "group_id": str(r.group_id),
            "requester_display_name": names.get(r.requester_auth_user_id, "Member"),
            "status": r.status,
            "note": r.note,
            "created_at": r.created_at.isoformat(),
        }
        for r in reqs
    ]


def review_group_join_request(
    *,
    group_id: uuid.UUID,
    request_id: uuid.UUID,
    admin_auth_user_id: uuid.UUID,
    approve: bool,
) -> dict[str, Any]:
    with rls_elevated_scope("app.allow_block_check"):
        with transaction.atomic():
            group, _self_gp = _require_active_group_member(
                group_id=group_id,
                user_auth_user_id=admin_auth_user_id,
                require_admin=True,
                for_update=True,
            )
            req = (
                GroupJoinRequest.objects.select_for_update()
                .filter(id=request_id, group=group)
                .first()
            )
            if req is None:
                raise PermissionDenied("Join request not found or access denied.")
            if req.status != GroupJoinRequest.Status.PENDING:
                raise ValidationError("Join request has already been reviewed.")

            now = timezone.now()
            req.reviewed_by_auth_user_id = admin_auth_user_id
            req.reviewed_at = now
            if not approve:
                req.status = GroupJoinRequest.Status.REJECTED
                req.save(
                    update_fields=[
                        "status",
                        "reviewed_by_auth_user_id",
                        "reviewed_at",
                        "updated_at",
                    ]
                )
                _record_group_audit(
                    group=group,
                    actor_auth_user_id=admin_auth_user_id,
                    event_type="join_rejected",
                )
                return {
                    "id": str(req.id),
                    "status": req.status,
                    "approved_auth_user_id": None,
                }

            gp = _admit_user_to_group_locked(
                group=group,
                user_auth_user_id=req.requester_auth_user_id,
                actor_auth_user_id=admin_auth_user_id,
                event_type="join_approved",
            )
            req.status = GroupJoinRequest.Status.APPROVED
            req.save(
                update_fields=["status", "reviewed_by_auth_user_id", "reviewed_at", "updated_at"]
            )
            return {
                "id": str(req.id),
                "status": req.status,
                "approved_auth_user_id": req.requester_auth_user_id,
                "participant_id": str(gp.id),
                "e2ee_rekey_required": bool(group.e2ee_enabled and group.mls_rekey_required),
            }


# ---------------------------------------------------------------------------
# Group Real-Time Messaging Services (Phase 06)
# ---------------------------------------------------------------------------


def _serialize_group_reply_preview(
    reply_msg: GroupMessage | None,
    *,
    viewer_auth_user_id: uuid.UUID,
    hidden_ids: set[uuid.UUID],
    display_name_map: dict[uuid.UUID, str],
) -> dict[str, Any] | None:
    if reply_msg is None:
        return None
    from apps.media.services import format_reply_excerpt

    is_deleted = reply_msg.deleted_for_everyone_at is not None or reply_msg.id in hidden_ids
    excerpt = (
        ""
        if (is_deleted or reply_msg.encryption_version >= 1)
        else format_reply_excerpt(reply_msg.content, reply_msg.message_type)
    )
    sender_label = (
        "You"
        if reply_msg.sender_auth_user_id == viewer_auth_user_id
        else display_name_map.get(reply_msg.sender_auth_user_id, "Member")
    )
    return {
        "id": str(reply_msg.id),
        "seq_num": reply_msg.seq_num,
        "sender_participant_id": str(reply_msg.sender_participant_id),
        "sender_display_name": sender_label,
        "is_deleted": is_deleted,
        "encryption_version": reply_msg.encryption_version,
        "excerpt": excerpt,
    }


def _group_message_status(
    message: GroupMessage,
    *,
    delivered_iso: str | None,
    seen_iso: str | None,
    read_receipts_visible: bool,
) -> tuple[str, str | None, str | None]:
    if seen_iso is not None and read_receipts_visible:
        return "read", delivered_iso or message.created_at.isoformat(), seen_iso
    if delivered_iso is not None:
        return "delivered", delivered_iso, None
    return "sent", None, None


def serialize_group_messages_batch(
    *,
    group: GroupConversation,
    messages: list[GroupMessage],
    viewer_auth_user_id: uuid.UUID,
    display_name_map: dict[uuid.UUID, str],
    read_receipts_visible: bool,
) -> list[dict[str, Any]]:
    if not messages:
        return []

    msg_ids = [m.id for m in messages]
    hidden_ids = set(
        GroupMessageUserHide.objects.filter(
            user_auth_user_id=viewer_auth_user_id,
            message_id__in=msg_ids,
        ).values_list("message_id", flat=True)
    )

    # Aggregate earliest/latest non-null delivery/seen timestamps without exposing peer identities
    deliv_by_msg: dict[uuid.UUID, str] = {}
    seen_by_msg: dict[uuid.UUID, str] = {}
    for rcpt in GroupMessageReceipt.objects.filter(message_id__in=msg_ids):
        if rcpt.delivered_at is not None and rcpt.message_id not in deliv_by_msg:
            deliv_by_msg[rcpt.message_id] = rcpt.delivered_at.isoformat()
        if rcpt.seen_at is not None and rcpt.message_id not in seen_by_msg:
            seen_by_msg[rcpt.message_id] = rcpt.seen_at.isoformat()

    reactions_raw = list(
        GroupMessageReaction.objects.filter(message_id__in=msg_ids).order_by("created_at")
    )
    reactions_grouped: dict[uuid.UUID, dict[str, dict[str, Any]]] = {}
    for rx in reactions_raw:
        by_emoji = reactions_grouped.setdefault(rx.message_id, {})
        bucket = by_emoji.setdefault(
            rx.emoji, {"emoji": rx.emoji, "count": 0, "reacted_by_me": False}
        )
        bucket["count"] += 1
        if rx.user_auth_user_id == viewer_auth_user_id:
            bucket["reacted_by_me"] = True

    from apps.media.services import fetch_serialized_attachments_map

    attachments_by_msg = fetch_serialized_attachments_map(group_message_ids=msg_ids)

    serialized: list[dict[str, Any]] = []
    for msg in messages:
        is_deleted = msg.deleted_for_everyone_at is not None
        status_lbl, deliv_iso, seen_iso = _group_message_status(
            msg,
            delivered_iso=deliv_by_msg.get(msg.id),
            seen_iso=seen_by_msg.get(msg.id),
            read_receipts_visible=read_receipts_visible,
        )
        serialized.append(
            {
                "id": str(msg.id),
                "conversation_id": str(group.id),
                "group_id": str(group.id),
                "seq_num": msg.seq_num,
                "client_message_id": msg.client_message_id,
                "sender_participant_id": str(msg.sender_participant_id),
                "sender_display_name": display_name_map.get(msg.sender_auth_user_id, "Member"),
                "is_from_self": msg.sender_auth_user_id == viewer_auth_user_id,
                "message_type": msg.message_type,
                "encryption_version": msg.encryption_version,
                "is_encrypted": msg.encryption_version >= 1,
                "mls_epoch": msg.mls_epoch,
                "sender_device_id": str(msg.sender_device_id) if msg.sender_device_id else None,
                "ciphertext_b64": "" if is_deleted else msg.ciphertext_b64,
                "content": "" if (is_deleted or msg.encryption_version >= 1) else msg.content,
                "attachments": [] if is_deleted else attachments_by_msg.get(msg.id, []),
                "is_forwarded": False,
                "is_edited": msg.edited_at is not None and not is_deleted,
                "edited_at": (
                    msg.edited_at.isoformat() if msg.edited_at and not is_deleted else None
                ),
                "is_deleted": is_deleted,
                "deleted_at": (
                    msg.deleted_for_everyone_at.isoformat() if msg.deleted_for_everyone_at else None
                ),
                "reply_to": (
                    None
                    if is_deleted
                    else _serialize_group_reply_preview(
                        msg.reply_to_message,
                        viewer_auth_user_id=viewer_auth_user_id,
                        hidden_ids=hidden_ids,
                        display_name_map=display_name_map,
                    )
                ),
                "reactions": (
                    [] if is_deleted else list(reactions_grouped.get(msg.id, {}).values())
                ),
                "status": status_lbl,
                "delivered_at": deliv_iso,
                "seen_at": seen_iso,
                "created_at": msg.created_at.isoformat(),
                "updated_at": msg.updated_at.isoformat(),
            }
        )
    return serialized


def list_group_messages(
    *,
    group_id: uuid.UUID,
    user_auth_user_id: uuid.UUID,
    before_seq: int | None = None,
    after_seq: int | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    group, self_gp = _require_active_group_member(
        group_id=group_id,
        user_auth_user_id=user_auth_user_id,
    )
    bounded_limit = max(1, min(int(limit), 100))

    hidden_ids = GroupMessageUserHide.objects.filter(
        user_auth_user_id=user_auth_user_id,
        message__group=group,
    ).values_list("message_id", flat=True)

    qs = (
        GroupMessage.objects.filter(group=group, seq_num__gt=self_gp.min_visible_seq)
        .exclude(id__in=hidden_ids)
        .select_related("reply_to_message")
    )
    if after_seq is not None:
        rows = list(qs.filter(seq_num__gt=after_seq).order_by("seq_num")[: bounded_limit + 1])
        has_more = len(rows) > bounded_limit
        rows = rows[:bounded_limit]
    else:
        filtered = qs.filter(seq_num__lt=before_seq) if before_seq is not None else qs
        rows = list(filtered.order_by("-seq_num")[: bounded_limit + 1])
        has_more = len(rows) > bounded_limit
        rows = list(reversed(rows[:bounded_limit]))

    sender_ids = {m.sender_auth_user_id for m in rows}
    if rows:
        for m in rows:
            if m.reply_to_message is not None:
                sender_ids.add(m.reply_to_message.sender_auth_user_id)
    display_names = {
        p.auth_user_id: p.display_name
        for p in UserProfile.objects.filter(auth_user_id__in=sender_ids)
    }
    read_visible = _get_caller_read_receipts_enabled(user_auth_user_id)
    return {
        "group_id": str(group.id),
        "conversation_id": str(group.id),
        "last_seq": group.last_seq,
        "self_last_read_seq": self_gp.last_read_seq,
        "has_more": has_more,
        "messages": serialize_group_messages_batch(
            group=group,
            messages=rows,
            viewer_auth_user_id=user_auth_user_id,
            display_name_map=display_names,
            read_receipts_visible=read_visible,
        ),
    }


def send_group_message(
    *,
    group_id: uuid.UUID,
    sender_auth_user_id: uuid.UUID,
    content: str,
    client_message_id: str | None = None,
    reply_to_message_id: uuid.UUID | None = None,
    attachment_ids: list[uuid.UUID] | None = None,
    encryption_version: int = 0,
    mls_epoch: int | None = None,
    sender_device_id: uuid.UUID | None = None,
    ciphertext_b64: str = "",
    session_reference: str = "",
) -> tuple[GroupMessage, bool, GroupParticipant]:
    from apps.e2ee.services import E2eeConflictError, validate_e2ee_message_submission
    from apps.media.services import (
        attach_ready_media_to_group_message,
        derive_message_type_for_attachments,
    )

    clean_client_id = validate_client_message_id(client_message_id)

    group_locked, self_gp = _require_active_group_member(
        group_id=group_id,
        user_auth_user_id=sender_auth_user_id,
        for_update=True,
    )

    if group_locked.e2ee_enabled and int(encryption_version or 0) < 1:
        raise E2eeConflictError(
            "e2ee_downgrade_rejected",
            "Plaintext messages are prohibited once group end-to-end encryption is active.",
            payload={"current_mls_epoch": int(group_locked.current_mls_epoch)},
        )

    existing = (
        GroupMessage.objects.filter(
            group=group_locked,
            sender_auth_user_id=sender_auth_user_id,
            client_message_id=clean_client_id,
        )
        .select_related("reply_to_message")
        .first()
    )
    if existing is not None:
        return existing, False, self_gp

    enc_ver, validated_epoch, validated_dev_id, clean_ct = validate_e2ee_message_submission(
        scope_obj=group_locked,
        sender_auth_user_id=sender_auth_user_id,
        content=content,
        encryption_version=int(encryption_version or 0),
        mls_epoch=mls_epoch,
        sender_device_id=sender_device_id,
        ciphertext_b64=ciphertext_b64,
    )
    clean_content = (
        "" if enc_ver >= 1 else validate_message_content(content, allow_empty=bool(attachment_ids))
    )

    reply_msg: GroupMessage | None = None
    if reply_to_message_id is not None:
        reply_msg = GroupMessage.objects.filter(
            id=reply_to_message_id,
            group=group_locked,
            seq_num__gt=self_gp.min_visible_seq,
        ).first()
        if reply_msg is None:
            raise ValidationError("Referenced reply message does not belong to this group.")
        is_hidden = GroupMessageUserHide.objects.filter(
            message=reply_msg,
            user_auth_user_id=sender_auth_user_id,
        ).exists()
        if is_hidden:
            raise ValidationError("Referenced reply message is unavailable.")

    now = timezone.now()
    next_seq = group_locked.last_seq + 1
    group_locked.last_seq = next_seq
    group_locked.last_message_at = now
    group_locked.save(update_fields=["last_seq", "last_message_at", "updated_at"])

    try:
        with transaction.atomic():
            msg = GroupMessage.objects.create(
                group=group_locked,
                seq_num=next_seq,
                sender_auth_user_id=sender_auth_user_id,
                sender_participant=self_gp,
                sender_session_ref=session_reference[:64],
                client_message_id=clean_client_id,
                message_type=GroupMessage.MessageType.TEXT,
                key_epoch=group_locked.current_key_epoch,
                encryption_version=enc_ver,
                mls_epoch=validated_epoch,
                sender_device_id=validated_dev_id,
                ciphertext_b64=clean_ct,
                content=clean_content,
                reply_to_message=reply_msg,
            )
            if attachment_ids:
                bound_atts = attach_ready_media_to_group_message(
                    attachment_ids=attachment_ids,
                    group=group_locked,
                    sender_auth_user_id=sender_auth_user_id,
                    message_id=msg.id,
                )
                derived_type = derive_message_type_for_attachments(clean_content, bound_atts)
                if msg.message_type != derived_type:
                    msg.message_type = derived_type
                    msg.save(update_fields=["message_type", "updated_at"])
    except IntegrityError:
        existing_race = GroupMessage.objects.filter(
            group=group_locked,
            sender_auth_user_id=sender_auth_user_id,
            client_message_id=clean_client_id,
        ).first()
        if existing_race is None:
            raise
        return existing_race, False, self_gp

    updates: list[str] = []
    if self_gp.last_read_seq < next_seq:
        self_gp.last_read_seq = next_seq
        updates.append("last_read_seq")
    if self_gp.last_delivered_seq < next_seq:
        self_gp.last_delivered_seq = next_seq
        updates.append("last_delivered_seq")
    if updates:
        updates.append("updated_at")
        self_gp.save(update_fields=updates)

    return msg, True, self_gp


def acknowledge_group_delivery(
    *,
    group_id: uuid.UUID,
    recipient_auth_user_id: uuid.UUID,
    up_to_seq: int | None = None,
) -> dict[str, Any]:
    group, self_gp = _require_active_group_member(
        group_id=group_id,
        user_auth_user_id=recipient_auth_user_id,
    )
    target_seq = min(group.last_seq if up_to_seq is None else int(up_to_seq), group.last_seq)
    if target_seq <= self_gp.min_visible_seq:
        return {"changed": False, "up_to_seq": self_gp.last_delivered_seq, "delivered_at": None}

    now = timezone.now()
    incoming = list(
        GroupMessage.objects.filter(
            group=group,
            seq_num__gt=self_gp.min_visible_seq,
            seq_num__lte=target_seq,
        )
        .exclude(sender_auth_user_id=recipient_auth_user_id)
        .order_by("-seq_num")[:100]
    )
    existing = {
        r.message_id: r
        for r in GroupMessageReceipt.objects.filter(
            group=group,
            recipient_auth_user_id=recipient_auth_user_id,
            message_id__in=[m.id for m in incoming],
        )
    }
    changed = 0
    highest_seq = self_gp.last_delivered_seq
    for msg in incoming:
        highest_seq = max(highest_seq, msg.seq_num)
        rcpt = existing.get(msg.id)
        if rcpt is None:
            try:
                with transaction.atomic():
                    GroupMessageReceipt.objects.create(
                        group=group,
                        message=msg,
                        recipient_auth_user_id=recipient_auth_user_id,
                        delivered_at=now,
                    )
                    changed += 1
            except IntegrityError:
                pass
        elif rcpt.delivered_at is None:
            rcpt.delivered_at = now
            rcpt.save(update_fields=["delivered_at", "updated_at"])
            changed += 1

    if highest_seq > self_gp.last_delivered_seq:
        self_gp.last_delivered_seq = highest_seq
        self_gp.save(update_fields=["last_delivered_seq", "updated_at"])

    return {
        "changed": changed > 0 or target_seq > 0,
        "group_id": str(group.id),
        "up_to_seq": highest_seq,
        "delivered_at": now.isoformat(),
    }


def acknowledge_group_read(
    *,
    group_id: uuid.UUID,
    reader_auth_user_id: uuid.UUID,
    up_to_seq: int | None = None,
) -> dict[str, Any]:
    group, self_gp = _require_active_group_member(
        group_id=group_id,
        user_auth_user_id=reader_auth_user_id,
    )
    target_seq = min(group.last_seq if up_to_seq is None else int(up_to_seq), group.last_seq)
    if target_seq <= self_gp.min_visible_seq:
        unread = max(0, group.last_seq - max(self_gp.last_read_seq, self_gp.min_visible_seq))
        return {
            "changed": False,
            "up_to_seq": self_gp.last_read_seq,
            "unread_count": unread,
            "broadcast_group": False,
            "seen_at": None,
        }

    now = timezone.now()
    cp_updates: list[str] = []
    if self_gp.last_read_seq < target_seq:
        self_gp.last_read_seq = target_seq
        cp_updates.append("last_read_seq")
    if self_gp.last_delivered_seq < target_seq:
        self_gp.last_delivered_seq = target_seq
        cp_updates.append("last_delivered_seq")
    if cp_updates:
        cp_updates.append("updated_at")
        self_gp.save(update_fields=cp_updates)

    read_allowed = _get_caller_read_receipts_enabled(reader_auth_user_id)
    incoming = list(
        GroupMessage.objects.filter(
            group=group,
            seq_num__gt=self_gp.min_visible_seq,
            seq_num__lte=target_seq,
        )
        .exclude(sender_auth_user_id=reader_auth_user_id)
        .order_by("-seq_num")[:100]
    )
    existing = {
        r.message_id: r
        for r in GroupMessageReceipt.objects.filter(
            group=group,
            recipient_auth_user_id=reader_auth_user_id,
            message_id__in=[m.id for m in incoming],
        )
    }
    rcpt_updates = 0
    for msg in incoming:
        rcpt = existing.get(msg.id)
        desired_seen = now if read_allowed else None
        if rcpt is None:
            try:
                with transaction.atomic():
                    GroupMessageReceipt.objects.create(
                        group=group,
                        message=msg,
                        recipient_auth_user_id=reader_auth_user_id,
                        delivered_at=now,
                        seen_at=desired_seen,
                    )
                    rcpt_updates += 1
            except IntegrityError:
                pass
        else:
            flds: list[str] = []
            if rcpt.delivered_at is None:
                rcpt.delivered_at = now
                flds.append("delivered_at")
            if read_allowed and rcpt.seen_at is None:
                rcpt.seen_at = now
                flds.append("seen_at")
            if flds:
                flds.append("updated_at")
                rcpt.save(update_fields=flds)
                rcpt_updates += 1

    return {
        "changed": bool(cp_updates) or rcpt_updates > 0,
        "group_id": str(group.id),
        "up_to_seq": self_gp.last_read_seq,
        "unread_count": max(
            0, group.last_seq - max(self_gp.last_read_seq, self_gp.min_visible_seq)
        ),
        "broadcast_group": read_allowed and (bool(cp_updates) or rcpt_updates > 0),
        "seen_at": now.isoformat() if read_allowed else None,
    }


def edit_group_message(
    *,
    message_id: uuid.UUID,
    actor_auth_user_id: uuid.UUID,
    content: str = "",
    encryption_version: int = 0,
    mls_epoch: int | None = None,
    sender_device_id: uuid.UUID | None = None,
    ciphertext_b64: str = "",
) -> tuple[GroupMessage, GroupParticipant]:
    from apps.e2ee.services import validate_e2ee_message_submission

    msg = (
        GroupMessage.objects.select_related("group", "reply_to_message")
        .filter(id=message_id)
        .first()
    )
    if msg is None:
        raise PermissionDenied("Message not found or access denied.")
    group_locked, self_gp = _require_active_group_member(
        group_id=msg.group_id,
        user_auth_user_id=actor_auth_user_id,
    )
    if msg.sender_auth_user_id != actor_auth_user_id:
        raise PermissionDenied("You can only edit your own group messages.")
    if msg.deleted_for_everyone_at is not None:
        raise ValidationError("Deleted messages cannot be edited.")
    if GroupMessageUserHide.objects.filter(
        message=msg, user_auth_user_id=actor_auth_user_id
    ).exists():
        raise ValidationError("Hidden messages cannot be edited.")

    edit_window = int(getattr(settings, "MESSAGE_EDIT_WINDOW_SECONDS", 900))
    if timezone.now() - msg.created_at > timedelta(seconds=edit_window):
        raise ValidationError("The edit time window for this message has expired.")

    enc_ver, validated_epoch, validated_dev_id, clean_ct = validate_e2ee_message_submission(
        scope_obj=group_locked,
        sender_auth_user_id=actor_auth_user_id,
        content=content,
        encryption_version=int(encryption_version or 0),
        mls_epoch=mls_epoch,
        sender_device_id=sender_device_id,
        ciphertext_b64=ciphertext_b64,
        existing_message_encrypted=msg.encryption_version >= 1,
    )
    clean_content = "" if enc_ver >= 1 else validate_message_content(content)
    msg.encryption_version = enc_ver
    msg.mls_epoch = validated_epoch
    msg.sender_device_id = validated_dev_id
    msg.ciphertext_b64 = clean_ct
    msg.content = clean_content
    msg.edit_count += 1
    msg.edited_at = timezone.now()
    msg.save(
        update_fields=[
            "encryption_version",
            "mls_epoch",
            "sender_device_id",
            "ciphertext_b64",
            "content",
            "edit_count",
            "edited_at",
            "updated_at",
        ]
    )
    return msg, self_gp


def delete_group_message(
    *,
    message_id: uuid.UUID,
    actor_auth_user_id: uuid.UUID,
    scope: str,
) -> tuple[GroupMessage, str, GroupParticipant]:
    clean_scope = (scope or "").strip().lower()
    if clean_scope not in {"me", "everyone"}:
        raise ValidationError("Delete scope must be 'me' or 'everyone'.")

    msg = GroupMessage.objects.select_related("group").filter(id=message_id).first()
    if msg is None:
        raise PermissionDenied("Message not found or access denied.")
    _group, self_gp = _require_active_group_member(
        group_id=msg.group_id,
        user_auth_user_id=actor_auth_user_id,
    )
    if msg.seq_num <= self_gp.min_visible_seq:
        raise PermissionDenied("Message not found or access denied.")

    if clean_scope == "me":
        GroupMessageUserHide.objects.get_or_create(
            message=msg,
            user_auth_user_id=actor_auth_user_id,
        )
        return msg, "me", self_gp

    # Group moderation delete: sender OR active group admin
    is_sender = msg.sender_auth_user_id == actor_auth_user_id
    is_admin = self_gp.role == GroupParticipant.Role.ADMIN
    if not (is_sender or is_admin):
        raise PermissionDenied("Only the message sender or a group admin can delete for everyone.")

    if msg.deleted_for_everyone_at is None:
        msg.content = ""
        msg.ciphertext_b64 = ""
        msg.deleted_for_everyone_at = timezone.now()
        msg.deleted_by_auth_user_id = actor_auth_user_id
        msg.save(
            update_fields=[
                "content",
                "ciphertext_b64",
                "deleted_for_everyone_at",
                "deleted_by_auth_user_id",
                "updated_at",
            ]
        )
        GroupMessageReaction.objects.filter(message=msg).delete()
        from apps.media.services import soft_delete_message_attachments

        soft_delete_message_attachments(group_message_id=msg.id)
    return msg, "everyone", self_gp


def toggle_or_set_group_reaction(
    *,
    message_id: uuid.UUID,
    actor_auth_user_id: uuid.UUID,
    emoji: str | None,
) -> tuple[GroupMessage, str, str | None, GroupParticipant]:
    msg = GroupMessage.objects.select_related("group").filter(id=message_id).first()
    if msg is None:
        raise PermissionDenied("Message not found or access denied.")
    _group, self_gp = _require_active_group_member(
        group_id=msg.group_id,
        user_auth_user_id=actor_auth_user_id,
    )
    if msg.seq_num <= self_gp.min_visible_seq:
        raise PermissionDenied("Message not found or access denied.")
    if msg.deleted_for_everyone_at is not None:
        raise ValidationError("Cannot react to a deleted message.")
    if GroupMessageUserHide.objects.filter(
        message=msg, user_auth_user_id=actor_auth_user_id
    ).exists():
        raise ValidationError("Cannot react to a hidden message.")

    clean_emoji = None if emoji is None else emoji.strip()
    if clean_emoji:
        if clean_emoji not in _SUPPORTED_REACTION_SET:
            raise ValidationError("Unsupported emoji reaction value.")
    else:
        clean_emoji = None

    existing = GroupMessageReaction.objects.filter(
        message=msg,
        user_auth_user_id=actor_auth_user_id,
    ).first()

    if clean_emoji is None or (existing is not None and existing.emoji == clean_emoji):
        if existing is not None:
            existing.delete()
        return msg, "removed", None, self_gp

    if existing is not None:
        existing.emoji = clean_emoji
        existing.save(update_fields=["emoji", "updated_at"])
        return msg, "updated", clean_emoji, self_gp

    try:
        with transaction.atomic():
            GroupMessageReaction.objects.create(
                message=msg,
                user_auth_user_id=actor_auth_user_id,
                participant=self_gp,
                emoji=clean_emoji,
            )
    except IntegrityError:
        existing_race = GroupMessageReaction.objects.get(
            message=msg,
            user_auth_user_id=actor_auth_user_id,
        )
        existing_race.emoji = clean_emoji
        existing_race.save(update_fields=["emoji", "updated_at"])

    return msg, "added", clean_emoji, self_gp


def build_group_message_event_bundle(
    *,
    message: GroupMessage,
    viewer_auth_user_id: uuid.UUID,
    self_gp: GroupParticipant,
) -> dict[str, Any]:
    names = {
        p.auth_user_id: p.display_name
        for p in UserProfile.objects.filter(
            auth_user_id__in=[viewer_auth_user_id, message.sender_auth_user_id]
        )
    }
    read_visible = _get_caller_read_receipts_enabled(viewer_auth_user_id)
    viewer_msg = serialize_group_messages_batch(
        group=message.group,
        messages=[message],
        viewer_auth_user_id=viewer_auth_user_id,
        display_name_map=names,
        read_receipts_visible=read_visible,
    )[0]

    from apps.media.services import fetch_serialized_attachments_map, format_reply_excerpt

    is_deleted = message.deleted_for_everyone_at is not None
    reply_msg = message.reply_to_message
    reply_payload = None
    if not is_deleted and reply_msg is not None:
        r_del = reply_msg.deleted_for_everyone_at is not None
        reply_payload = {
            "id": str(reply_msg.id),
            "seq_num": reply_msg.seq_num,
            "sender_participant_id": str(reply_msg.sender_participant_id),
            "is_deleted": r_del,
            "encryption_version": reply_msg.encryption_version,
            "excerpt": (
                ""
                if (r_del or reply_msg.encryption_version >= 1)
                else format_reply_excerpt(reply_msg.content, reply_msg.message_type)
            ),
        }

    grouped_emojis: dict[str, list[str]] = {}
    neutral_attachments: list[dict[str, Any]] = []
    if not is_deleted:
        for rx in GroupMessageReaction.objects.filter(message=message).order_by("created_at"):
            grouped_emojis.setdefault(rx.emoji, []).append(str(rx.participant_id))
        neutral_attachments = fetch_serialized_attachments_map(group_message_ids=[message.id]).get(
            message.id, []
        )

    reactions_neutral = [
        {"emoji": emoji, "count": len(p_ids), "participant_ids": p_ids}
        for emoji, p_ids in grouped_emojis.items()
    ]
    neutral_msg = {
        "id": str(message.id),
        "conversation_id": str(message.group_id),
        "group_id": str(message.group_id),
        "seq_num": message.seq_num,
        "client_message_id": message.client_message_id,
        "sender_participant_id": str(message.sender_participant_id),
        "sender_display_name": names.get(message.sender_auth_user_id, "Member"),
        "message_type": message.message_type,
        "encryption_version": message.encryption_version,
        "is_encrypted": message.encryption_version >= 1,
        "mls_epoch": message.mls_epoch,
        "sender_device_id": str(message.sender_device_id) if message.sender_device_id else None,
        "ciphertext_b64": "" if is_deleted else message.ciphertext_b64,
        "content": "" if (is_deleted or message.encryption_version >= 1) else message.content,
        "attachments": neutral_attachments,
        "is_forwarded": False,
        "is_edited": message.edited_at is not None and not is_deleted,
        "edited_at": (
            message.edited_at.isoformat() if message.edited_at and not is_deleted else None
        ),
        "is_deleted": is_deleted,
        "deleted_at": (
            message.deleted_for_everyone_at.isoformat() if message.deleted_for_everyone_at else None
        ),
        "reply_to": reply_payload,
        "reactions": reactions_neutral,
        "status": "sent",
        "delivered_at": None,
        "seen_at": None,
        "created_at": message.created_at.isoformat(),
        "updated_at": message.updated_at.isoformat(),
    }
    return {
        "group_id": str(message.group_id),
        "viewer_msg": viewer_msg,
        "neutral_msg": neutral_msg,
        "self_participant_id": str(self_gp.id),
        "self_display_name": names.get(viewer_auth_user_id, "Member"),
    }


def get_active_group_participant_map(user_auth_user_id: uuid.UUID) -> dict[str, tuple[str, str]]:
    profile = UserProfile.objects.filter(auth_user_id=user_auth_user_id).first()
    self_name = profile.display_name if profile is not None else "Member"
    rows = GroupParticipant.objects.filter(
        user_auth_user_id=user_auth_user_id,
        status=GroupParticipant.Status.ACTIVE,
        group__is_deleted=False,
    ).values_list("group_id", "id")[:200]
    return {str(gid): (str(pid), self_name) for gid, pid in rows}


def verify_active_group_member_ids(
    *,
    group_id: uuid.UUID,
    user_auth_user_id: uuid.UUID,
) -> tuple[str, str]:
    _group, self_gp = _require_active_group_member(
        group_id=group_id,
        user_auth_user_id=user_auth_user_id,
    )
    prof = UserProfile.objects.filter(auth_user_id=user_auth_user_id).first()
    return str(self_gp.id), (prof.display_name if prof is not None else "Member")


def set_group_typing_in_redis(*, group_id: str, user_auth_user_id: str) -> bool:
    return set_typing_state_in_redis(
        conversation_id=group_id,
        user_auth_user_id=user_auth_user_id,
        namespace="gtyping",
        throttle_namespace="gtyping_emit",
    )


def clear_group_typing_in_redis(*, group_id: str, user_auth_user_id: str) -> bool:
    return clear_typing_state_in_redis(
        conversation_id=group_id,
        user_auth_user_id=user_auth_user_id,
        namespace="gtyping",
        throttle_namespace="gtyping_emit",
    )


def is_group_typing_active_in_redis(*, group_id: str, user_auth_user_id: str) -> bool:
    return is_typing_active_in_redis(
        conversation_id=group_id,
        user_auth_user_id=user_auth_user_id,
        namespace="gtyping",
    )


def group_ws_channel_name(group_id: uuid.UUID | str) -> str:
    return group_channel_name(group_id)
