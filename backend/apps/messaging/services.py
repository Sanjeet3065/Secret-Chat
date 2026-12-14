"""Direct 1:1 messaging domain services, authorization, idempotency, and safe serialization."""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta
from typing import Any

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from apps.accounts.services import record_audit_event
from apps.common.capability_tokens import sign_capability_token, verify_capability_token
from apps.messaging.models import (
    ConversationParticipant,
    DirectConversation,
    DirectConversationAuthorization,
    DirectMessage,
    MessageReaction,
    MessageReceipt,
    MessageUserHide,
    canonical_uuid_pair,
    compute_direct_pair_hash,
)
from apps.privacy.models import PrivacySettings
from apps.profiles.models import UserProfile

logger = logging.getLogger(__name__)

SUPPORTED_REACTIONS: tuple[str, ...] = (
    "👍",
    "❤️",
    "😂",
    "😮",
    "😢",
    "🙏",
    "🔥",
    "🎉",
    "✅",
    "👀",
)
_SUPPORTED_REACTION_SET = frozenset(SUPPORTED_REACTIONS)
_CLIENT_MSG_ID_MAX_LEN = 64


class MessageConflictError(Exception):
    """Raised when an operation cannot apply cleanly (e.g. non-active or expired window)."""


def authorize_direct_conversation(
    *,
    user_a: uuid.UUID,
    user_b: uuid.UUID,
    granted_by: uuid.UUID | None = None,
    source: str = "direct_grant",
) -> DirectConversationAuthorization:
    """Create or reactivate pairwise authorization between two distinct accounts."""
    if user_a == user_b:
        raise ValidationError("A direct conversation requires two distinct accounts.")

    low_id, high_id = canonical_uuid_pair(user_a, user_b)
    pair_hash = compute_direct_pair_hash(low_id, high_id)
    try:
        with transaction.atomic():
            authz, created = DirectConversationAuthorization.objects.get_or_create(
                user_low_auth_id=low_id,
                user_high_auth_id=high_id,
                defaults={
                    "pair_hash": pair_hash,
                    "granted_by_auth_id": granted_by,
                    "source": source[:24],
                },
            )
    except IntegrityError:
        authz = DirectConversationAuthorization.objects.get(
            user_low_auth_id=low_id,
            user_high_auth_id=high_id,
        )
        created = False

    if not created and authz.revoked_at is not None:
        authz.revoked_at = None
        authz.granted_by_auth_id = granted_by
        authz.source = source[:24]
        authz.save(update_fields=["revoked_at", "granted_by_auth_id", "source", "updated_at"])
    return authz


def issue_recipient_authorization_token(
    *,
    actor_auth_user_id: uuid.UUID,
    recipient_auth_user_id: uuid.UUID,
    expires_in_seconds: int | None = None,
) -> str:
    """
    Mint a server-signed, actor-bound opaque capability token for 1:1 conversation creation.
    Ensures raw recipient user IDs and phone numbers are never accepted directly from clients.
    """
    if actor_auth_user_id == recipient_auth_user_id:
        raise ValidationError("Cannot authorize a conversation with yourself.")
    ttl = int(
        expires_in_seconds
        if expires_in_seconds is not None
        else getattr(settings, "RECIPIENT_TOKEN_TTL_SECONDS", 3600)
    )
    return sign_capability_token(
        purpose="direct_chat",
        actor_auth_user_id=actor_auth_user_id,
        target_auth_user_id=recipient_auth_user_id,
        ttl_seconds=ttl,
    )


def verify_recipient_authorization_token(
    *,
    actor_auth_user_id: uuid.UUID,
    token: str,
) -> uuid.UUID:
    """Verify server signature, expiration, actor binding, and DB pair grant."""
    recipient_id = verify_capability_token(
        token=token,
        expected_purpose="direct_chat",
        actor_auth_user_id=actor_auth_user_id,
    )

    low_id, high_id = canonical_uuid_pair(actor_auth_user_id, recipient_id)
    has_grant = DirectConversationAuthorization.objects.filter(
        user_low_auth_id=low_id,
        user_high_auth_id=high_id,
        revoked_at__isnull=True,
    ).exists()
    if not has_grant:
        raise PermissionDenied("No active conversation authorization exists for this recipient.")

    return recipient_id


def _is_pair_blocked(user_a: uuid.UUID, user_b: uuid.UUID) -> bool:
    if "apps.contacts" not in settings.INSTALLED_APPS:
        return False
    from apps.contacts.services import is_blocked_pair

    return is_blocked_pair(user_a, user_b)


def _ensure_participant_and_active_peer(
    *,
    conversation: DirectConversation,
    actor_auth_user_id: uuid.UUID,
    require_active_accounts: bool = True,
) -> tuple[ConversationParticipant, ConversationParticipant]:
    """Validate actor membership and return `(self_participant, peer_participant)`."""
    if actor_auth_user_id not in (
        conversation.participant_low_auth_id,
        conversation.participant_high_auth_id,
    ):
        raise PermissionDenied("You do not belong to this conversation.")

    participants = list(
        ConversationParticipant.objects.filter(conversation=conversation).order_by("joined_at")
    )
    by_user = {p.user_auth_user_id: p for p in participants}
    self_cp = by_user.get(actor_auth_user_id)
    peer_uid = (
        conversation.participant_high_auth_id
        if conversation.participant_low_auth_id == actor_auth_user_id
        else conversation.participant_low_auth_id
    )
    peer_cp = by_user.get(peer_uid)
    if self_cp is None or peer_cp is None:
        raise PermissionDenied("Conversation membership is incomplete.")

    if require_active_accounts:
        if conversation.status != DirectConversation.Status.ACTIVE:
            raise PermissionDenied("This conversation is closed.")
        profiles = {
            p.auth_user_id: p.account_status
            for p in UserProfile.objects.filter(auth_user_id__in=[actor_auth_user_id, peer_uid])
        }
        if (
            profiles.get(actor_auth_user_id) != UserProfile.AccountStatus.ACTIVE
            or profiles.get(peer_uid) != UserProfile.AccountStatus.ACTIVE
        ):
            raise PermissionDenied("Conversation participant account is not active.")
        if _is_pair_blocked(actor_auth_user_id, peer_uid):
            raise PermissionDenied("Messaging is unavailable for this conversation.")

    return self_cp, peer_cp


def create_or_get_direct_conversation(
    *,
    actor_auth_user_id: uuid.UUID,
    recipient_auth_user_id: uuid.UUID,
) -> tuple[DirectConversation, bool]:
    """
    Create or retrieve canonical 1:1 conversation for an authorized pair.
    Prevents duplicate threads structurally via `(low, high)` ordering and `direct_pair_hash`.
    """
    if actor_auth_user_id == recipient_auth_user_id:
        raise ValidationError("A direct conversation requires two distinct users.")

    low_id, high_id = canonical_uuid_pair(actor_auth_user_id, recipient_auth_user_id)
    has_grant = DirectConversationAuthorization.objects.filter(
        user_low_auth_id=low_id,
        user_high_auth_id=high_id,
        revoked_at__isnull=True,
    ).exists()
    if not has_grant:
        raise PermissionDenied("Direct conversation is not authorized between these accounts.")

    profiles = {
        p.auth_user_id: p.account_status
        for p in UserProfile.objects.filter(auth_user_id__in=[low_id, high_id])
    }
    if (
        profiles.get(low_id) != UserProfile.AccountStatus.ACTIVE
        or profiles.get(high_id) != UserProfile.AccountStatus.ACTIVE
    ):
        raise PermissionDenied("Both participants must have active profiles.")
    if _is_pair_blocked(actor_auth_user_id, recipient_auth_user_id):
        raise PermissionDenied("Direct conversation is not authorized between these accounts.")

    pair_hash = compute_direct_pair_hash(low_id, high_id)
    try:
        with transaction.atomic():
            conversation, created = DirectConversation.objects.get_or_create(
                participant_low_auth_id=low_id,
                participant_high_auth_id=high_id,
                defaults={"direct_pair_hash": pair_hash},
            )
    except IntegrityError:
        conversation = DirectConversation.objects.get(
            participant_low_auth_id=low_id,
            participant_high_auth_id=high_id,
        )
        created = False

    for member_uid in (low_id, high_id):
        try:
            with transaction.atomic():
                ConversationParticipant.objects.get_or_create(
                    conversation=conversation,
                    user_auth_user_id=member_uid,
                )
        except IntegrityError:
            pass

    if created:
        record_audit_event(
            actor_auth_user_id=actor_auth_user_id,
            event_type="conversation.created",
            event_reference=str(conversation.id)[:16],
        )

    return conversation, created


def validate_message_content(raw_content: str, *, allow_empty: bool = False) -> str:
    """Validate message text against control bytes, optional emptiness, and length caps."""
    if not isinstance(raw_content, str):
        raise ValidationError("Message content must be text.")
    if "\x00" in raw_content:
        raise ValidationError("Message content contains disallowed control characters.")
    trimmed = raw_content.strip()
    if not trimmed:
        if allow_empty:
            return ""
        raise ValidationError("Message content cannot be empty.")
    max_len = int(getattr(settings, "MESSAGE_MAX_LENGTH", 4000))
    if len(trimmed) > max_len:
        raise ValidationError(f"Message content exceeds maximum length of {max_len} characters.")
    return trimmed


def validate_client_message_id(raw_id: str | None) -> str:
    cleaned = (raw_id or "").strip()
    if not cleaned:
        return str(uuid.uuid4())
    if len(cleaned) > _CLIENT_MSG_ID_MAX_LEN or any(c.isspace() for c in cleaned):
        raise ValidationError("Invalid client_message_id format.")
    return cleaned


def _get_caller_read_receipts_enabled(user_auth_user_id: uuid.UUID) -> bool:
    ps = PrivacySettings.objects.filter(auth_user_id=user_auth_user_id).first()
    return bool(ps.read_receipts_enabled) if ps is not None else False


def _serialize_reply_preview(
    reply_msg: DirectMessage | None,
    *,
    viewer_auth_user_id: uuid.UUID,
    hidden_message_ids: set[uuid.UUID],
    display_name_map: dict[uuid.UUID, str],
) -> dict[str, Any] | None:
    from apps.media.services import format_reply_excerpt

    if reply_msg is None:
        return None
    is_deleted = reply_msg.deleted_for_everyone_at is not None or (
        reply_msg.id in hidden_message_ids
    )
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


def _compute_delivery_status(
    message: DirectMessage,
    *,
    peer_cp: ConversationParticipant,
    receipt: MessageReceipt | None,
    viewer_auth_user_id: uuid.UUID,
    read_receipts_visible: bool,
) -> tuple[str, str | None, str | None]:
    if message.sender_auth_user_id != viewer_auth_user_id:
        delivered_iso = (
            receipt.delivered_at.isoformat()
            if receipt is not None and receipt.delivered_at is not None
            else (
                message.created_at.isoformat()
                if peer_cp.last_delivered_seq >= message.seq_num
                else None
            )
        )
        seen_iso = (
            receipt.seen_at.isoformat()
            if read_receipts_visible and receipt is not None and receipt.seen_at is not None
            else None
        )
        status_label = "read" if seen_iso else ("delivered" if delivered_iso else "sent")
        return status_label, delivered_iso, seen_iso

    seen_iso: str | None = None
    if read_receipts_visible and receipt is not None and receipt.seen_at is not None:
        seen_iso = receipt.seen_at.isoformat()
    delivered_iso: str | None = None
    if receipt is not None and receipt.delivered_at is not None:
        delivered_iso = receipt.delivered_at.isoformat()
    elif peer_cp.last_delivered_seq >= message.seq_num:
        delivered_iso = message.created_at.isoformat()

    if seen_iso is not None:
        return "read", delivered_iso or seen_iso, seen_iso
    if delivered_iso is not None:
        return "delivered", delivered_iso, None
    return "sent", None, None


def serialize_messages_batch(
    *,
    conversation: DirectConversation,
    messages: list[DirectMessage],
    viewer_auth_user_id: uuid.UUID,
    self_cp: ConversationParticipant,
    peer_cp: ConversationParticipant,
    display_name_map: dict[uuid.UUID, str],
    read_receipts_visible: bool,
) -> list[dict[str, Any]]:
    """Serialize a page of messages in O(1) queries with zero phone or auth_user_id leaks."""
    if not messages:
        return []

    msg_ids = [m.id for m in messages]
    reply_ids = [m.reply_to_message_id for m in messages if m.reply_to_message_id is not None]
    hidden_ids = set(
        MessageUserHide.objects.filter(
            user_auth_user_id=viewer_auth_user_id,
            message_id__in=list(set(msg_ids + reply_ids)),
        ).values_list("message_id", flat=True)
    )

    receipt_by_msg: dict[uuid.UUID, MessageReceipt] = {
        rcpt.message_id: rcpt
        for rcpt in MessageReceipt.objects.filter(
            conversation=conversation,
            message_id__in=msg_ids,
            recipient_auth_user_id=peer_cp.user_auth_user_id,
        )
    }

    reactions_by_msg: dict[uuid.UUID, list[dict[str, Any]]] = {}
    grouped_emojis: dict[uuid.UUID, dict[str, dict[str, Any]]] = {}
    for rx in MessageReaction.objects.filter(message_id__in=msg_ids).order_by("created_at"):
        msg_bucket = grouped_emojis.setdefault(rx.message_id, {})
        bucket = msg_bucket.setdefault(
            rx.emoji,
            {"emoji": rx.emoji, "count": 0, "reacted_by_me": False},
        )
        bucket["count"] += 1
        if rx.user_auth_user_id == viewer_auth_user_id:
            bucket["reacted_by_me"] = True
    for mid, emoji_map in grouped_emojis.items():
        reactions_by_msg[mid] = list(emoji_map.values())

    from apps.media.services import fetch_serialized_attachments_map

    attachments_by_msg = fetch_serialized_attachments_map(direct_message_ids=msg_ids)

    serialized: list[dict[str, Any]] = []
    for msg in messages:
        if msg.id in hidden_ids:
            continue
        is_deleted = msg.deleted_for_everyone_at is not None
        status_label, delivered_at_iso, seen_at_iso = _compute_delivery_status(
            msg,
            peer_cp=peer_cp,
            receipt=receipt_by_msg.get(msg.id),
            viewer_auth_user_id=viewer_auth_user_id,
            read_receipts_visible=read_receipts_visible,
        )
        serialized.append(
            {
                "id": str(msg.id),
                "conversation_id": str(conversation.id),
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
                "is_forwarded": False if is_deleted else msg.is_forwarded,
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
                    else _serialize_reply_preview(
                        msg.reply_to_message,
                        viewer_auth_user_id=viewer_auth_user_id,
                        hidden_message_ids=hidden_ids,
                        display_name_map=display_name_map,
                    )
                ),
                "reactions": [] if is_deleted else reactions_by_msg.get(msg.id, []),
                "status": status_label,
                "delivered_at": delivered_at_iso,
                "seen_at": seen_at_iso,
                "created_at": msg.created_at.isoformat(),
                "updated_at": msg.updated_at.isoformat(),
            }
        )
    return serialized


def build_conversation_dto(
    *,
    conversation: DirectConversation,
    self_cp: ConversationParticipant,
    peer_cp: ConversationParticipant,
    peer_display_name: str,
    last_message_dto: dict[str, Any] | None,
) -> dict[str, Any]:
    return {
        "id": str(conversation.id),
        "status": conversation.status,
        "e2ee_enabled": bool(conversation.e2ee_enabled),
        "current_mls_epoch": int(conversation.current_mls_epoch),
        "mls_rekey_required": bool(conversation.mls_rekey_required),
        "peer_display_name": peer_display_name or "Member",
        "self_participant_id": str(self_cp.id),
        "peer_participant_id": str(peer_cp.id),
        "last_seq": conversation.last_seq,
        "last_read_seq": self_cp.last_read_seq,
        "last_delivered_seq": self_cp.last_delivered_seq,
        "unread_count": max(0, conversation.last_seq - self_cp.last_read_seq),
        "is_pinned": self_cp.is_pinned,
        "pinned_at": self_cp.pinned_at.isoformat() if self_cp.pinned_at else None,
        "is_archived": self_cp.archived_at is not None,
        "archived_at": self_cp.archived_at.isoformat() if self_cp.archived_at else None,
        "muted_until": self_cp.muted_until.isoformat() if self_cp.muted_until else None,
        "last_message_at": (
            conversation.last_message_at.isoformat() if conversation.last_message_at else None
        ),
        "last_message": last_message_dto,
        "created_at": conversation.created_at.isoformat(),
        "updated_at": conversation.updated_at.isoformat(),
    }


def list_conversations_for_user(
    *,
    user_auth_user_id: uuid.UUID,
    inbox_filter: str = "all",
    search_query: str = "",
) -> list[dict[str, Any]]:
    """List direct conversations for caller cleanly in batch queries (no N+1)."""
    convs = list(
        DirectConversation.objects.filter(
            Q(participant_low_auth_id=user_auth_user_id)
            | Q(participant_high_auth_id=user_auth_user_id)
        )
        .prefetch_related("participants")
        .order_by("-last_message_at", "-created_at")
    )
    if not convs:
        return []

    conv_ids = [c.id for c in convs]
    peer_ids: list[uuid.UUID] = []
    for c in convs:
        peer_uid = (
            c.participant_high_auth_id
            if c.participant_low_auth_id == user_auth_user_id
            else c.participant_low_auth_id
        )
        peer_ids.append(peer_uid)

    profile_names = {
        p.auth_user_id: p.display_name
        for p in UserProfile.objects.filter(auth_user_id__in=[user_auth_user_id, *peer_ids])
    }
    read_receipts_visible = _get_caller_read_receipts_enabled(user_auth_user_id)

    hidden_msg_ids = set(
        MessageUserHide.objects.filter(
            user_auth_user_id=user_auth_user_id,
            message__conversation_id__in=conv_ids,
        ).values_list("message_id", flat=True)
    )
    latest_msg_by_conv: dict[uuid.UUID, DirectMessage] = {}
    recent_msgs = (
        DirectMessage.objects.filter(conversation_id__in=conv_ids)
        .exclude(id__in=hidden_msg_ids)
        .select_related("reply_to_message")
        .order_by("conversation_id", "-seq_num")
    )
    for msg in recent_msgs:
        if msg.conversation_id not in latest_msg_by_conv:
            latest_msg_by_conv[msg.conversation_id] = msg

    trimmed_q = search_query.strip().lower()
    results: list[dict[str, Any]] = []
    for conv in convs:
        parts = {p.user_auth_user_id: p for p in conv.participants.all()}
        self_cp = parts.get(user_auth_user_id)
        peer_uid = (
            conv.participant_high_auth_id
            if conv.participant_low_auth_id == user_auth_user_id
            else conv.participant_low_auth_id
        )
        peer_cp = parts.get(peer_uid)
        if self_cp is None or peer_cp is None:
            continue

        if inbox_filter == "archived" and self_cp.archived_at is None:
            continue
        if inbox_filter == "pinned" and (not self_cp.is_pinned or self_cp.archived_at is not None):
            continue
        if inbox_filter == "all" and self_cp.archived_at is not None:
            continue

        peer_name = profile_names.get(peer_uid, "Member")
        if trimmed_q and trimmed_q not in peer_name.lower():
            continue

        latest_msg = latest_msg_by_conv.get(conv.id)
        last_msg_dto = None
        if latest_msg is not None:
            last_msg_dto = serialize_messages_batch(
                conversation=conv,
                messages=[latest_msg],
                viewer_auth_user_id=user_auth_user_id,
                self_cp=self_cp,
                peer_cp=peer_cp,
                display_name_map=profile_names,
                read_receipts_visible=read_receipts_visible,
            )[0]

        results.append(
            build_conversation_dto(
                conversation=conv,
                self_cp=self_cp,
                peer_cp=peer_cp,
                peer_display_name=peer_name,
                last_message_dto=last_msg_dto,
            )
        )

    pinned_items = [r for r in results if r["is_pinned"]]
    unpinned_items = [r for r in results if not r["is_pinned"]]
    pinned_items.sort(
        key=lambda item: item["last_message_at"] or item["created_at"],
        reverse=True,
    )
    unpinned_items.sort(
        key=lambda item: item["last_message_at"] or item["created_at"],
        reverse=True,
    )
    return [*pinned_items, *unpinned_items]


def get_conversation_detail_for_user(
    *,
    conversation_id: uuid.UUID,
    user_auth_user_id: uuid.UUID,
) -> dict[str, Any]:
    conv = DirectConversation.objects.filter(id=conversation_id).first()
    if conv is None:
        raise PermissionDenied("Conversation not found or access denied.")

    self_cp, peer_cp = _ensure_participant_and_active_peer(
        conversation=conv,
        actor_auth_user_id=user_auth_user_id,
        require_active_accounts=False,
    )
    profile_names = {
        p.auth_user_id: p.display_name
        for p in UserProfile.objects.filter(
            auth_user_id__in=[self_cp.user_auth_user_id, peer_cp.user_auth_user_id]
        )
    }
    hidden_ids = MessageUserHide.objects.filter(
        user_auth_user_id=user_auth_user_id,
        message__conversation=conv,
    ).values_list("message_id", flat=True)
    latest_msg = (
        DirectMessage.objects.filter(conversation=conv)
        .exclude(id__in=hidden_ids)
        .select_related("reply_to_message")
        .order_by("-seq_num")
        .first()
    )
    last_msg_dto = None
    if latest_msg is not None:
        read_visible = _get_caller_read_receipts_enabled(user_auth_user_id)
        last_msg_dto = serialize_messages_batch(
            conversation=conv,
            messages=[latest_msg],
            viewer_auth_user_id=user_auth_user_id,
            self_cp=self_cp,
            peer_cp=peer_cp,
            display_name_map=profile_names,
            read_receipts_visible=read_visible,
        )[0]

    return build_conversation_dto(
        conversation=conv,
        self_cp=self_cp,
        peer_cp=peer_cp,
        peer_display_name=profile_names.get(peer_cp.user_auth_user_id, "Member"),
        last_message_dto=last_msg_dto,
    )


def update_conversation_preferences(
    *,
    conversation_id: uuid.UUID,
    user_auth_user_id: uuid.UUID,
    is_pinned: bool | None = None,
    is_archived: bool | None = None,
    muted_until: datetime | None = None,
    clear_mute: bool = False,
) -> dict[str, Any]:
    conv = DirectConversation.objects.filter(id=conversation_id).first()
    if conv is None:
        raise PermissionDenied("Conversation not found or access denied.")
    self_cp, _peer_cp = _ensure_participant_and_active_peer(
        conversation=conv,
        actor_auth_user_id=user_auth_user_id,
        require_active_accounts=True,
    )

    update_fields: list[str] = ["updated_at"]
    now = timezone.now()
    if is_pinned is not None and self_cp.is_pinned != is_pinned:
        self_cp.is_pinned = is_pinned
        self_cp.pinned_at = now if is_pinned else None
        update_fields.extend(["is_pinned", "pinned_at"])
    if is_archived is not None:
        if is_archived and self_cp.archived_at is None:
            self_cp.archived_at = now
            self_cp.is_pinned = False
            self_cp.pinned_at = None
            update_fields.extend(["archived_at", "is_pinned", "pinned_at"])
        elif not is_archived and self_cp.archived_at is not None:
            self_cp.archived_at = None
            update_fields.append("archived_at")
    if clear_mute:
        self_cp.muted_until = None
        update_fields.append("muted_until")
    elif muted_until is not None:
        self_cp.muted_until = muted_until
        update_fields.append("muted_until")

    if len(update_fields) > 1:
        self_cp.save(update_fields=list(dict.fromkeys(update_fields)))

    return get_conversation_detail_for_user(
        conversation_id=conversation_id,
        user_auth_user_id=user_auth_user_id,
    )


def list_conversation_messages(
    *,
    conversation_id: uuid.UUID,
    user_auth_user_id: uuid.UUID,
    before_seq: int | None = None,
    after_seq: int | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Retrieve deterministic cursor-paginated or catch-up history for caller."""
    conv = DirectConversation.objects.filter(id=conversation_id).first()
    if conv is None:
        raise PermissionDenied("Conversation not found or access denied.")

    self_cp, peer_cp = _ensure_participant_and_active_peer(
        conversation=conv,
        actor_auth_user_id=user_auth_user_id,
        require_active_accounts=False,
    )
    bounded_limit = max(1, min(int(limit), 100))

    hidden_ids = MessageUserHide.objects.filter(
        user_auth_user_id=user_auth_user_id,
        message__conversation=conv,
    ).values_list("message_id", flat=True)

    qs = (
        DirectMessage.objects.filter(conversation=conv)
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

    display_names = {
        p.auth_user_id: p.display_name
        for p in UserProfile.objects.filter(
            auth_user_id__in=[self_cp.user_auth_user_id, peer_cp.user_auth_user_id]
        )
    }
    read_visible = _get_caller_read_receipts_enabled(user_auth_user_id)
    serialized = serialize_messages_batch(
        conversation=conv,
        messages=rows,
        viewer_auth_user_id=user_auth_user_id,
        self_cp=self_cp,
        peer_cp=peer_cp,
        display_name_map=display_names,
        read_receipts_visible=read_visible,
    )
    return {
        "conversation_id": str(conv.id),
        "last_seq": conv.last_seq,
        "self_last_read_seq": self_cp.last_read_seq,
        "has_more": has_more,
        "messages": serialized,
    }


def send_direct_message(
    *,
    conversation_id: uuid.UUID,
    sender_auth_user_id: uuid.UUID,
    content: str,
    client_message_id: str | None = None,
    reply_to_message_id: uuid.UUID | None = None,
    attachment_ids: list[uuid.UUID] | None = None,
    forwarded_attachments: list[Any] | None = None,
    is_forwarded: bool = False,
    encryption_version: int = 0,
    mls_epoch: int | None = None,
    sender_device_id: uuid.UUID | None = None,
    ciphertext_b64: str = "",
    session_reference: str = "",
) -> tuple[DirectMessage, bool, ConversationParticipant, ConversationParticipant]:
    """Persist a direct message atomically before ACK with client_message_id idempotency."""
    from apps.e2ee.services import E2eeConflictError, validate_e2ee_message_submission
    from apps.media.services import (
        attach_ready_media_to_direct_message,
        clone_attachments_for_forward,
        derive_message_type_for_attachments,
    )

    has_media = bool(attachment_ids) or bool(forwarded_attachments)
    clean_client_id = validate_client_message_id(client_message_id)

    conv_locked = DirectConversation.objects.select_for_update().filter(id=conversation_id).first()
    if conv_locked is None:
        raise PermissionDenied("Conversation not found or access denied.")

    self_cp, peer_cp = _ensure_participant_and_active_peer(
        conversation=conv_locked,
        actor_auth_user_id=sender_auth_user_id,
        require_active_accounts=True,
    )

    if conv_locked.e2ee_enabled and int(encryption_version or 0) < 1:
        raise E2eeConflictError(
            "e2ee_downgrade_rejected",
            "Plaintext messages are prohibited once end-to-end encryption is active.",
            payload={"current_mls_epoch": int(conv_locked.current_mls_epoch)},
        )

    existing = (
        DirectMessage.objects.filter(
            conversation=conv_locked,
            sender_auth_user_id=sender_auth_user_id,
            client_message_id=clean_client_id,
        )
        .select_related("reply_to_message")
        .first()
    )
    if existing is not None:
        return existing, False, self_cp, peer_cp

    enc_ver, validated_epoch, validated_dev_id, clean_ct = validate_e2ee_message_submission(
        scope_obj=conv_locked,
        sender_auth_user_id=sender_auth_user_id,
        content=content,
        encryption_version=int(encryption_version or 0),
        mls_epoch=mls_epoch,
        sender_device_id=sender_device_id,
        ciphertext_b64=ciphertext_b64,
    )
    clean_content = "" if enc_ver >= 1 else validate_message_content(content, allow_empty=has_media)

    reply_msg: DirectMessage | None = None
    if reply_to_message_id is not None:
        reply_msg = DirectMessage.objects.filter(
            id=reply_to_message_id,
            conversation=conv_locked,
        ).first()
        if reply_msg is None:
            raise ValidationError("Referenced reply message does not belong to this conversation.")
        is_hidden_for_sender = MessageUserHide.objects.filter(
            message=reply_msg,
            user_auth_user_id=sender_auth_user_id,
        ).exists()
        if is_hidden_for_sender:
            raise ValidationError("Referenced reply message is unavailable.")

    now = timezone.now()
    next_seq = conv_locked.last_seq + 1
    conv_locked.last_seq = next_seq
    conv_locked.last_message_at = now
    conv_locked.save(update_fields=["last_seq", "last_message_at", "updated_at"])

    try:
        with transaction.atomic():
            msg = DirectMessage.objects.create(
                conversation=conv_locked,
                seq_num=next_seq,
                sender_auth_user_id=sender_auth_user_id,
                sender_participant=self_cp,
                sender_session_ref=session_reference[:64],
                client_message_id=clean_client_id,
                message_type=DirectMessage.MessageType.TEXT,
                encryption_version=enc_ver,
                mls_epoch=validated_epoch,
                sender_device_id=validated_dev_id,
                ciphertext_b64=clean_ct,
                content=clean_content,
                reply_to_message=reply_msg,
                is_forwarded=is_forwarded,
            )
            bound_atts = []
            if attachment_ids:
                bound_atts = attach_ready_media_to_direct_message(
                    attachment_ids=attachment_ids,
                    conversation=conv_locked,
                    sender_auth_user_id=sender_auth_user_id,
                    message_id=msg.id,
                )
            elif forwarded_attachments:
                bound_atts = clone_attachments_for_forward(
                    source_attachments=forwarded_attachments,
                    target_conversation=conv_locked,
                    forwarder_auth_user_id=sender_auth_user_id,
                    new_message_id=msg.id,
                )
            if bound_atts:
                derived_type = derive_message_type_for_attachments(clean_content, bound_atts)
                if msg.message_type != derived_type:
                    msg.message_type = derived_type
                    msg.save(update_fields=["message_type", "updated_at"])
    except IntegrityError:
        existing_race = DirectMessage.objects.filter(
            conversation=conv_locked,
            sender_auth_user_id=sender_auth_user_id,
            client_message_id=clean_client_id,
        ).first()
        if existing_race is None:
            raise
        return existing_race, False, self_cp, peer_cp

    cp_updates: list[str] = []
    if self_cp.last_read_seq < next_seq:
        self_cp.last_read_seq = next_seq
        cp_updates.append("last_read_seq")
    if self_cp.last_delivered_seq < next_seq:
        self_cp.last_delivered_seq = next_seq
        cp_updates.append("last_delivered_seq")
    if cp_updates:
        cp_updates.append("updated_at")
        self_cp.save(update_fields=cp_updates)

    return msg, True, self_cp, peer_cp


def acknowledge_delivery(
    *,
    conversation_id: uuid.UUID,
    recipient_auth_user_id: uuid.UUID,
    up_to_seq: int | None = None,
) -> dict[str, Any]:
    """Record genuine recipient delivery acknowledgement up to `up_to_seq`."""
    conv = DirectConversation.objects.filter(id=conversation_id).first()
    if conv is None:
        raise PermissionDenied("Conversation not found or access denied.")

    self_cp, peer_cp = _ensure_participant_and_active_peer(
        conversation=conv,
        actor_auth_user_id=recipient_auth_user_id,
        require_active_accounts=False,
    )
    target_seq = min(
        conv.last_seq if up_to_seq is None else int(up_to_seq),
        conv.last_seq,
    )
    if target_seq <= 0:
        return {"changed": False, "up_to_seq": self_cp.last_delivered_seq, "delivered_at": None}

    now = timezone.now()
    incoming_msgs = list(
        DirectMessage.objects.filter(
            conversation=conv,
            seq_num__lte=target_seq,
        )
        .exclude(sender_auth_user_id=recipient_auth_user_id)
        .order_by("seq_num")
    )
    existing_rcpts = {
        r.message_id: r
        for r in MessageReceipt.objects.filter(
            conversation=conv,
            recipient_auth_user_id=recipient_auth_user_id,
            message_id__in=[m.id for m in incoming_msgs],
        )
    }

    updated_count = 0
    highest_seq = self_cp.last_delivered_seq
    for msg in incoming_msgs:
        highest_seq = max(highest_seq, msg.seq_num)
        rcpt = existing_rcpts.get(msg.id)
        if rcpt is None:
            try:
                with transaction.atomic():
                    MessageReceipt.objects.create(
                        conversation=conv,
                        message=msg,
                        recipient_auth_user_id=recipient_auth_user_id,
                        delivered_at=now,
                    )
                    updated_count += 1
            except IntegrityError:
                pass
        elif rcpt.delivered_at is None:
            rcpt.delivered_at = now
            rcpt.save(update_fields=["delivered_at", "updated_at"])
            updated_count += 1

    if highest_seq > self_cp.last_delivered_seq:
        self_cp.last_delivered_seq = highest_seq
        self_cp.save(update_fields=["last_delivered_seq", "updated_at"])

    return {
        "changed": updated_count > 0 or target_seq > 0,
        "conversation_id": str(conv.id),
        "recipient_participant_id": str(self_cp.id),
        "peer_participant_id": str(peer_cp.id),
        "up_to_seq": highest_seq,
        "delivered_at": now.isoformat(),
    }


def acknowledge_read(
    *,
    conversation_id: uuid.UUID,
    reader_auth_user_id: uuid.UUID,
    up_to_seq: int | None = None,
) -> dict[str, Any]:
    """
    Advance caller's read cursor monotonically and update per-message read receipts
    strictly respecting `PrivacySettings.read_receipts_enabled` for peer broadcast.
    """
    conv = DirectConversation.objects.filter(id=conversation_id).first()
    if conv is None:
        raise PermissionDenied("Conversation not found or access denied.")

    self_cp, peer_cp = _ensure_participant_and_active_peer(
        conversation=conv,
        actor_auth_user_id=reader_auth_user_id,
        require_active_accounts=False,
    )
    target_seq = min(
        conv.last_seq if up_to_seq is None else int(up_to_seq),
        conv.last_seq,
    )
    if target_seq <= self_cp.last_read_seq and target_seq <= self_cp.last_delivered_seq:
        return {
            "changed": False,
            "conversation_id": str(conv.id),
            "up_to_seq": self_cp.last_read_seq,
            "unread_count": max(0, conv.last_seq - self_cp.last_read_seq),
            "broadcast_peer": False,
            "seen_at": None,
        }

    now = timezone.now()
    cp_updates: list[str] = []
    if target_seq > self_cp.last_delivered_seq:
        self_cp.last_delivered_seq = target_seq
        cp_updates.append("last_delivered_seq")
    if target_seq > self_cp.last_read_seq:
        self_cp.last_read_seq = target_seq
        cp_updates.append("last_read_seq")
    if cp_updates:
        cp_updates.append("updated_at")
        self_cp.save(update_fields=cp_updates)

    read_receipts_allowed = _get_caller_read_receipts_enabled(reader_auth_user_id)
    incoming_msgs = list(
        DirectMessage.objects.filter(
            conversation=conv,
            seq_num__lte=target_seq,
        ).exclude(sender_auth_user_id=reader_auth_user_id)
    )
    existing_rcpts = {
        r.message_id: r
        for r in MessageReceipt.objects.filter(
            conversation=conv,
            recipient_auth_user_id=reader_auth_user_id,
            message_id__in=[m.id for m in incoming_msgs],
        )
    }

    receipt_updates = 0
    for msg in incoming_msgs:
        rcpt = existing_rcpts.get(msg.id)
        desired_seen = now if read_receipts_allowed else None
        if rcpt is None:
            try:
                with transaction.atomic():
                    MessageReceipt.objects.create(
                        conversation=conv,
                        message=msg,
                        recipient_auth_user_id=reader_auth_user_id,
                        delivered_at=now,
                        seen_at=desired_seen,
                    )
                    receipt_updates += 1
            except IntegrityError:
                pass
        else:
            changed_fields: list[str] = []
            if rcpt.delivered_at is None:
                rcpt.delivered_at = now
                changed_fields.append("delivered_at")
            if read_receipts_allowed and rcpt.seen_at is None:
                rcpt.seen_at = now
                changed_fields.append("seen_at")
            if changed_fields:
                changed_fields.append("updated_at")
                rcpt.save(update_fields=changed_fields)
                receipt_updates += 1

    return {
        "changed": bool(cp_updates) or receipt_updates > 0,
        "conversation_id": str(conv.id),
        "reader_participant_id": str(self_cp.id),
        "peer_participant_id": str(peer_cp.id),
        "up_to_seq": self_cp.last_read_seq,
        "unread_count": max(0, conv.last_seq - self_cp.last_read_seq),
        "broadcast_peer": read_receipts_allowed and (bool(cp_updates) or receipt_updates > 0),
        "seen_at": now.isoformat() if read_receipts_allowed else None,
    }


def edit_direct_message(
    *,
    message_id: uuid.UUID,
    actor_auth_user_id: uuid.UUID,
    content: str = "",
    encryption_version: int = 0,
    mls_epoch: int | None = None,
    sender_device_id: uuid.UUID | None = None,
    ciphertext_b64: str = "",
) -> tuple[DirectMessage, ConversationParticipant, ConversationParticipant]:
    """Edit sender's own non-deleted text message within configured edit window."""
    from apps.e2ee.services import validate_e2ee_message_submission

    msg = (
        DirectMessage.objects.select_related("conversation", "reply_to_message")
        .filter(id=message_id)
        .first()
    )
    if msg is None:
        raise PermissionDenied("Message not found or access denied.")

    self_cp, peer_cp = _ensure_participant_and_active_peer(
        conversation=msg.conversation,
        actor_auth_user_id=actor_auth_user_id,
        require_active_accounts=True,
    )
    if msg.sender_auth_user_id != actor_auth_user_id:
        raise PermissionDenied("You can only edit your own messages.")
    if msg.deleted_for_everyone_at is not None:
        raise ValidationError("Deleted messages cannot be edited.")
    if MessageUserHide.objects.filter(message=msg, user_auth_user_id=actor_auth_user_id).exists():
        raise ValidationError("Hidden messages cannot be edited.")

    edit_window = int(getattr(settings, "MESSAGE_EDIT_WINDOW_SECONDS", 900))
    if timezone.now() - msg.created_at > timedelta(seconds=edit_window):
        raise ValidationError("The edit time window for this message has expired.")

    enc_ver, validated_epoch, validated_dev_id, clean_ct = validate_e2ee_message_submission(
        scope_obj=msg.conversation,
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
    msg.edit_count = msg.edit_count + 1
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

    record_audit_event(
        actor_auth_user_id=actor_auth_user_id,
        event_type="message.edited",
        event_reference=str(msg.id)[:16],
    )
    return msg, self_cp, peer_cp


def delete_direct_message(
    *,
    message_id: uuid.UUID,
    actor_auth_user_id: uuid.UUID,
    scope: str,
) -> tuple[DirectMessage, str, ConversationParticipant, ConversationParticipant]:
    """Delete message for caller only (`me`) or tombstone for both participants (`everyone`)."""
    clean_scope = (scope or "").strip().lower()
    if clean_scope not in {"me", "everyone"}:
        raise ValidationError("Delete scope must be 'me' or 'everyone'.")

    msg = (
        DirectMessage.objects.select_related("conversation", "reply_to_message")
        .filter(id=message_id)
        .first()
    )
    if msg is None:
        raise PermissionDenied("Message not found or access denied.")

    self_cp, peer_cp = _ensure_participant_and_active_peer(
        conversation=msg.conversation,
        actor_auth_user_id=actor_auth_user_id,
        require_active_accounts=False,
    )

    if clean_scope == "me":
        try:
            with transaction.atomic():
                MessageUserHide.objects.get_or_create(
                    message=msg,
                    user_auth_user_id=actor_auth_user_id,
                )
        except IntegrityError:
            pass
        return msg, "me", self_cp, peer_cp

    if msg.sender_auth_user_id != actor_auth_user_id:
        raise PermissionDenied("Only the sender can delete a message for everyone.")

    if msg.deleted_for_everyone_at is None:
        msg.content = ""
        msg.ciphertext_b64 = ""
        msg.deleted_for_everyone_at = timezone.now()
        msg.deleted_by_auth_user_id = actor_auth_user_id
        msg.is_forwarded = False
        msg.save(
            update_fields=[
                "content",
                "ciphertext_b64",
                "deleted_for_everyone_at",
                "deleted_by_auth_user_id",
                "is_forwarded",
                "updated_at",
            ]
        )
        MessageReaction.objects.filter(message=msg).delete()
        from apps.media.services import soft_delete_message_attachments

        soft_delete_message_attachments(direct_message_id=msg.id)
        record_audit_event(
            actor_auth_user_id=actor_auth_user_id,
            event_type="message.deleted_everyone",
            event_reference=str(msg.id)[:16],
        )

    return msg, "everyone", self_cp, peer_cp


def forward_direct_message(
    *,
    source_message_id: uuid.UUID,
    target_conversation_id: uuid.UUID,
    actor_auth_user_id: uuid.UUID,
    client_message_id: str | None = None,
    session_reference: str = "",
) -> tuple[DirectMessage, bool, ConversationParticipant, ConversationParticipant]:
    """
    Forward an eligible message cleanly into another authorized direct conversation
    without exposing any metadata from the source conversation or original sender.
    """
    source_msg = (
        DirectMessage.objects.select_related("conversation").filter(id=source_message_id).first()
    )
    if source_msg is None:
        raise PermissionDenied("Source message not found or access denied.")

    _ensure_participant_and_active_peer(
        conversation=source_msg.conversation,
        actor_auth_user_id=actor_auth_user_id,
        require_active_accounts=False,
    )
    if source_msg.deleted_for_everyone_at is not None:
        raise ValidationError("Deleted messages cannot be forwarded.")
    if MessageUserHide.objects.filter(
        message=source_msg,
        user_auth_user_id=actor_auth_user_id,
    ).exists():
        raise ValidationError("Hidden messages cannot be forwarded.")

    if source_msg.encryption_version >= 1 or source_msg.conversation.e2ee_enabled:
        raise PermissionDenied(
            "Encrypted messages cannot be server-forwarded; re-encrypt on the client instead."
        )

    from apps.media.models import MediaAttachment

    source_atts = list(
        MediaAttachment.objects.filter(
            direct_message=source_msg,
            status=MediaAttachment.Status.READY,
        ).order_by("created_at")
    )

    return send_direct_message(
        conversation_id=target_conversation_id,
        sender_auth_user_id=actor_auth_user_id,
        content=source_msg.content,
        client_message_id=client_message_id,
        reply_to_message_id=None,
        forwarded_attachments=source_atts,
        is_forwarded=True,
        session_reference=session_reference,
    )


def toggle_or_set_reaction(
    *,
    message_id: uuid.UUID,
    actor_auth_user_id: uuid.UUID,
    emoji: str | None,
) -> tuple[DirectMessage, str, str | None, ConversationParticipant, ConversationParticipant]:
    """Add, toggle off, or remove caller's single reaction on a visible non-deleted message."""
    msg = DirectMessage.objects.select_related("conversation").filter(id=message_id).first()
    if msg is None:
        raise PermissionDenied("Message not found or access denied.")

    self_cp, peer_cp = _ensure_participant_and_active_peer(
        conversation=msg.conversation,
        actor_auth_user_id=actor_auth_user_id,
        require_active_accounts=True,
    )
    if msg.deleted_for_everyone_at is not None:
        raise ValidationError("Cannot react to a deleted message.")
    if MessageUserHide.objects.filter(message=msg, user_auth_user_id=actor_auth_user_id).exists():
        raise ValidationError("Cannot react to a hidden message.")

    clean_emoji = None if emoji is None else emoji.strip()
    if clean_emoji is not None and clean_emoji != "":
        if clean_emoji not in _SUPPORTED_REACTION_SET:
            raise ValidationError("Unsupported emoji reaction value.")
    else:
        clean_emoji = None

    existing = MessageReaction.objects.filter(
        message=msg,
        user_auth_user_id=actor_auth_user_id,
    ).first()

    if clean_emoji is None or (existing is not None and existing.emoji == clean_emoji):
        if existing is not None:
            existing.delete()
        return msg, "removed", None, self_cp, peer_cp

    if existing is not None:
        existing.emoji = clean_emoji
        existing.save(update_fields=["emoji", "updated_at"])
        return msg, "updated", clean_emoji, self_cp, peer_cp

    try:
        with transaction.atomic():
            MessageReaction.objects.create(
                message=msg,
                user_auth_user_id=actor_auth_user_id,
                participant=self_cp,
                emoji=clean_emoji,
            )
    except IntegrityError:
        existing_race = MessageReaction.objects.get(
            message=msg,
            user_auth_user_id=actor_auth_user_id,
        )
        existing_race.emoji = clean_emoji
        existing_race.save(update_fields=["emoji", "updated_at"])

    return msg, "added", clean_emoji, self_cp, peer_cp


def get_active_participant_map(user_auth_user_id: uuid.UUID) -> dict[str, tuple[str, str]]:
    """
    Return `{conversation_id: (self_participant_id, self_display_name)}` for active threads.
    """
    profile = UserProfile.objects.filter(auth_user_id=user_auth_user_id).first()
    self_name = profile.display_name if profile is not None else "Member"
    rows = ConversationParticipant.objects.filter(
        user_auth_user_id=user_auth_user_id,
        conversation__status=DirectConversation.Status.ACTIVE,
    ).values_list("conversation_id", "id")[:200]
    return {str(cid): (str(pid), self_name) for cid, pid in rows}


def build_message_event_bundle(
    *,
    message: DirectMessage,
    viewer_auth_user_id: uuid.UUID,
    self_cp: ConversationParticipant,
    peer_cp: ConversationParticipant,
) -> dict[str, Any]:
    """Build viewer-personalized DTO and neutral channel-broadcast payload together."""
    from apps.messaging.realtime import serialize_neutral_message_event

    names = {
        p.auth_user_id: p.display_name
        for p in UserProfile.objects.filter(
            auth_user_id__in=[viewer_auth_user_id, peer_cp.user_auth_user_id]
        )
    }
    read_visible = _get_caller_read_receipts_enabled(viewer_auth_user_id)
    viewer_msg = serialize_messages_batch(
        conversation=message.conversation,
        messages=[message],
        viewer_auth_user_id=viewer_auth_user_id,
        self_cp=self_cp,
        peer_cp=peer_cp,
        display_name_map=names,
        read_receipts_visible=read_visible,
    )[0]
    neutral_msg = serialize_neutral_message_event(
        message=message,
        sender_display_name=names.get(message.sender_auth_user_id, "Member"),
    )
    return {
        "viewer_msg": viewer_msg,
        "neutral_msg": neutral_msg,
        "self_participant_id": str(self_cp.id),
        "self_display_name": names.get(viewer_auth_user_id, "Member"),
        "conversation_id": str(message.conversation_id),
    }


def verify_conversation_participant_ids(
    *,
    conversation_id: uuid.UUID,
    user_auth_user_id: uuid.UUID,
) -> tuple[str, str]:
    """Validate membership in an active direct conversation; returns `(self_pid, self_name)`."""
    conv = DirectConversation.objects.filter(id=conversation_id).first()
    if conv is None:
        raise PermissionDenied("Conversation not found or access denied.")
    self_cp, _peer_cp = _ensure_participant_and_active_peer(
        conversation=conv,
        actor_auth_user_id=user_auth_user_id,
        require_active_accounts=True,
    )
    profile = UserProfile.objects.filter(auth_user_id=user_auth_user_id).first()
    return str(self_cp.id), (profile.display_name if profile is not None else "Member")
