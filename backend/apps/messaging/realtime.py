"""Shared realtime event builders, Redis typing state (TTL), and post-commit broadcast."""

from __future__ import annotations

import logging
import uuid
from typing import Any

import redis
from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer

from apps.common import redis_client as common_redis
from apps.common.redis_client import build_redis_key, hash_identifier
from apps.messaging.models import DirectMessage, MessageReaction

logger = logging.getLogger(__name__)

TYPING_KEY_TTL_SECONDS = 5
TYPING_EMIT_THROTTLE_SECONDS = 2


def conversation_group_name(conversation_id: uuid.UUID | str) -> str:
    return f"conv_{conversation_id}"


def group_channel_name(group_id: uuid.UUID | str) -> str:
    return f"grp_{group_id}"


def user_group_name(auth_user_id: uuid.UUID | str) -> str:
    return f"user_{auth_user_id}"


def serialize_neutral_message_event(
    *,
    message: DirectMessage,
    sender_display_name: str,
) -> dict[str, Any]:
    """Serialize message state without viewer-specific secrets so consumers personalize cleanly."""
    from apps.media.services import fetch_serialized_attachments_map, format_reply_excerpt

    is_deleted = message.deleted_for_everyone_at is not None
    reply_msg = message.reply_to_message
    reply_payload: dict[str, Any] | None = None
    if not is_deleted and reply_msg is not None:
        reply_deleted = reply_msg.deleted_for_everyone_at is not None
        reply_payload = {
            "id": str(reply_msg.id),
            "seq_num": reply_msg.seq_num,
            "sender_participant_id": str(reply_msg.sender_participant_id),
            "is_deleted": reply_deleted,
            "encryption_version": reply_msg.encryption_version,
            "excerpt": (
                ""
                if (reply_deleted or reply_msg.encryption_version >= 1)
                else format_reply_excerpt(reply_msg.content, reply_msg.message_type)
            ),
        }

    grouped_emojis: dict[str, list[str]] = {}
    attachments: list[dict[str, Any]] = []
    if not is_deleted:
        for rx in MessageReaction.objects.filter(message=message).order_by("created_at"):
            grouped_emojis.setdefault(rx.emoji, []).append(str(rx.participant_id))
        attachments = fetch_serialized_attachments_map(direct_message_ids=[message.id]).get(
            message.id, []
        )

    reactions_neutral = [
        {"emoji": emoji, "count": len(p_ids), "participant_ids": p_ids}
        for emoji, p_ids in grouped_emojis.items()
    ]

    return {
        "id": str(message.id),
        "conversation_id": str(message.conversation_id),
        "seq_num": message.seq_num,
        "client_message_id": message.client_message_id,
        "sender_participant_id": str(message.sender_participant_id),
        "sender_display_name": sender_display_name,
        "message_type": message.message_type,
        "encryption_version": message.encryption_version,
        "is_encrypted": message.encryption_version >= 1,
        "mls_epoch": message.mls_epoch,
        "sender_device_id": str(message.sender_device_id) if message.sender_device_id else None,
        "ciphertext_b64": "" if is_deleted else message.ciphertext_b64,
        "content": "" if (is_deleted or message.encryption_version >= 1) else message.content,
        "attachments": attachments,
        "is_forwarded": False if is_deleted else message.is_forwarded,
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


def personalize_message_for_viewer(
    neutral_msg: dict[str, Any],
    *,
    viewer_participant_id: str | None,
) -> dict[str, Any]:
    """Attach viewer-relative `is_from_self` and `reacted_by_me` without revealing global IDs."""
    cloned = dict(neutral_msg)
    cloned["is_from_self"] = bool(
        viewer_participant_id and neutral_msg.get("sender_participant_id") == viewer_participant_id
    )
    raw_reactions = neutral_msg.get("reactions") or []
    personalized_reactions: list[dict[str, Any]] = []
    for entry in raw_reactions:
        p_ids = entry.get("participant_ids") or []
        personalized_reactions.append(
            {
                "emoji": entry["emoji"],
                "count": entry["count"],
                "reacted_by_me": bool(viewer_participant_id and viewer_participant_id in p_ids),
            }
        )
    cloned["reactions"] = personalized_reactions
    return cloned


def set_typing_state_in_redis(
    *,
    conversation_id: str,
    user_auth_user_id: str,
    client: Any = None,
    namespace: str = "typing",
    throttle_namespace: str = "typing_emit",
) -> bool:
    """
    Record short-lived Redis typing state (`TTL 5s`) without touching PostgreSQL.
    Returns True if a fresh typing broadcast should be emitted (throttled every 2s).
    """
    target = client if client is not None else common_redis.get_redis_client()
    actor_digest = hash_identifier(user_auth_user_id)
    state_key = build_redis_key(namespace, conversation_id, actor_digest)
    throttle_key = build_redis_key(throttle_namespace, conversation_id, actor_digest)
    if target is None:
        return True
    try:
        target.setex(state_key, TYPING_KEY_TTL_SECONDS, "1")
        should_emit = bool(target.set(throttle_key, "1", ex=TYPING_EMIT_THROTTLE_SECONDS, nx=True))
        return should_emit
    except redis.RedisError as exc:
        logger.warning("Redis typing set failed (%s).", type(exc).__name__)
        return True


def clear_typing_state_in_redis(
    *,
    conversation_id: str,
    user_auth_user_id: str,
    client: Any = None,
    namespace: str = "typing",
    throttle_namespace: str = "typing_emit",
) -> bool:
    """Delete Redis typing key immediately; returns True if key was active."""
    target = client if client is not None else common_redis.get_redis_client()
    if target is None:
        return False
    actor_digest = hash_identifier(user_auth_user_id)
    state_key = build_redis_key(namespace, conversation_id, actor_digest)
    throttle_key = build_redis_key(throttle_namespace, conversation_id, actor_digest)
    try:
        deleted = int(target.delete(state_key))
        target.delete(throttle_key)
        return deleted > 0
    except redis.RedisError as exc:
        logger.warning("Redis typing clear failed (%s).", type(exc).__name__)
        return False


def is_typing_active_in_redis(
    *,
    conversation_id: str,
    user_auth_user_id: str,
    client: Any = None,
    namespace: str = "typing",
) -> bool:
    """Inspect active Redis typing key (primarily for testing TTL expiration)."""
    target = client if client is not None else common_redis.get_redis_client()
    if target is None:
        return False
    actor_digest = hash_identifier(user_auth_user_id)
    state_key = build_redis_key(namespace, conversation_id, actor_digest)
    try:
        return bool(target.exists(state_key))
    except redis.RedisError:
        return False


def dispatch_group_event_sync(group: str, payload: dict[str, Any]) -> bool:
    """Best-effort post-commit publish from synchronous REST views cleanly handling outages."""
    layer = get_channel_layer()
    if layer is None:
        return False
    try:
        async_to_sync(layer.group_send)(
            group,
            {
                "type": "messaging.event",
                "payload": payload,
            },
        )
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("Post-commit WebSocket broadcast skipped (%s).", type(exc).__name__)
        return False
