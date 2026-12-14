"""Async WebSocket handlers for Phase 05 real-time 1:1 messaging events."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from typing import TYPE_CHECKING, Any

from channels.db import database_sync_to_async
from django.core.exceptions import PermissionDenied, ValidationError

from apps.common.db_context import rls_user_atomic
from apps.common.rate_limit import check_rate_limit
from apps.messaging.realtime import (
    clear_typing_state_in_redis,
    conversation_group_name,
    set_typing_state_in_redis,
    user_group_name,
)
from apps.messaging.services import (
    acknowledge_delivery,
    acknowledge_read,
    build_message_event_bundle,
    delete_direct_message,
    edit_direct_message,
    get_active_participant_map,
    list_conversation_messages,
    send_direct_message,
    toggle_or_set_reaction,
    verify_conversation_participant_ids,
)

if TYPE_CHECKING:
    from apps.common.ws_auth import AuthWebsocketConsumer

logger = logging.getLogger(__name__)

PHASE05_WS_FRAME_TYPES = frozenset(
    {
        "message.send",
        "message.delivered",
        "message.read",
        "message.edit",
        "message.delete",
        "message.react",
        "message.typing",
        "message.typing.stop",
        "conversation.sync",
    }
)


async def _send_ws_error(
    consumer: AuthWebsocketConsumer,
    *,
    code: str,
    message: str,
    **extra: Any,
) -> None:
    payload: dict[str, Any] = {"type": "error", "code": code, "message": message}
    payload.update(extra)
    await consumer.send(text_data=json.dumps(payload))


async def _safe_group_send(
    consumer: AuthWebsocketConsumer,
    group: str,
    payload: dict[str, Any],
) -> None:
    if consumer.channel_layer is None:
        return
    try:
        await consumer.channel_layer.group_send(
            group,
            {"type": "messaging.event", "payload": payload},
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("Async WebSocket broadcast skipped (%s).", type(exc).__name__)


def _parse_uuid(raw_val: Any, field_name: str) -> uuid.UUID:
    if not isinstance(raw_val, str) or not raw_val.strip():
        raise ValidationError(f"Valid '{field_name}' UUID is required.")
    try:
        return uuid.UUID(raw_val.strip())
    except ValueError as exc:
        raise ValidationError(f"Invalid '{field_name}' UUID format.") from exc


def _parse_non_neg_int(raw_val: Any, field_name: str) -> int | None:
    if raw_val is None:
        return None
    if isinstance(raw_val, bool):
        raise ValidationError(f"'{field_name}' must be a non-negative integer.")
    try:
        val = int(raw_val)
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"'{field_name}' must be a non-negative integer.") from exc
    if val < 0:
        raise ValidationError(f"'{field_name}' cannot be negative.")
    return val


@database_sync_to_async
def _db_load_participant_map(auth_user_id: str) -> dict[str, tuple[str, str]]:
    uid = uuid.UUID(auth_user_id)
    with rls_user_atomic(uid):
        return get_active_participant_map(uid)


@database_sync_to_async
def _db_verify_and_sync(
    auth_user_id: str,
    conversation_id: uuid.UUID | None,
    after_seq: int | None,
    limit: int,
) -> dict[str, Any]:
    uid = uuid.UUID(auth_user_id)
    with rls_user_atomic(uid):
        p_map = get_active_participant_map(uid)
        if conversation_id is None:
            return {"mode": "global", "participant_map": p_map}
        self_pid, self_name = verify_conversation_participant_ids(
            conversation_id=conversation_id,
            user_auth_user_id=uid,
        )
        p_map[str(conversation_id)] = (self_pid, self_name)
        sync_data = list_conversation_messages(
            conversation_id=conversation_id,
            user_auth_user_id=uid,
            after_seq=after_seq,
            limit=limit,
        )
        return {"mode": "conversation", "participant_map": p_map, "sync": sync_data}


@database_sync_to_async
def _db_send_message(
    auth_user_id: str,
    session_ref: str,
    conversation_id: uuid.UUID,
    content: str,
    client_message_id: str | None,
    reply_to_message_id: uuid.UUID | None,
    attachment_ids: list[uuid.UUID] | None = None,
    encryption_version: int = 0,
    mls_epoch: int | None = None,
    sender_device_id: uuid.UUID | None = None,
    ciphertext_b64: str = "",
    is_forwarded: bool = False,
) -> dict[str, Any]:
    uid = uuid.UUID(auth_user_id)
    with rls_user_atomic(uid):
        msg, created, self_cp, peer_cp = send_direct_message(
            conversation_id=conversation_id,
            sender_auth_user_id=uid,
            content=content,
            client_message_id=client_message_id,
            reply_to_message_id=reply_to_message_id,
            attachment_ids=attachment_ids,
            is_forwarded=is_forwarded,
            encryption_version=encryption_version,
            mls_epoch=mls_epoch,
            sender_device_id=sender_device_id,
            ciphertext_b64=ciphertext_b64,
            session_reference=session_ref,
        )
        bundle = build_message_event_bundle(
            message=msg,
            viewer_auth_user_id=uid,
            self_cp=self_cp,
            peer_cp=peer_cp,
        )
        bundle["created"] = created
        return bundle


@database_sync_to_async
def _db_ack_delivery(
    auth_user_id: str,
    conversation_id: uuid.UUID,
    up_to_seq: int | None,
) -> dict[str, Any]:
    uid = uuid.UUID(auth_user_id)
    with rls_user_atomic(uid):
        return acknowledge_delivery(
            conversation_id=conversation_id,
            recipient_auth_user_id=uid,
            up_to_seq=up_to_seq,
        )


@database_sync_to_async
def _db_ack_read(
    auth_user_id: str,
    conversation_id: uuid.UUID,
    up_to_seq: int | None,
) -> dict[str, Any]:
    uid = uuid.UUID(auth_user_id)
    with rls_user_atomic(uid):
        return acknowledge_read(
            conversation_id=conversation_id,
            reader_auth_user_id=uid,
            up_to_seq=up_to_seq,
        )


@database_sync_to_async
def _db_edit_message(
    auth_user_id: str,
    message_id: uuid.UUID,
    content: str,
    encryption_version: int = 0,
    mls_epoch: int | None = None,
    sender_device_id: uuid.UUID | None = None,
    ciphertext_b64: str = "",
) -> dict[str, Any]:
    uid = uuid.UUID(auth_user_id)
    with rls_user_atomic(uid):
        msg, self_cp, peer_cp = edit_direct_message(
            message_id=message_id,
            actor_auth_user_id=uid,
            content=content,
            encryption_version=encryption_version,
            mls_epoch=mls_epoch,
            sender_device_id=sender_device_id,
            ciphertext_b64=ciphertext_b64,
        )
        return build_message_event_bundle(
            message=msg,
            viewer_auth_user_id=uid,
            self_cp=self_cp,
            peer_cp=peer_cp,
        )


@database_sync_to_async
def _db_delete_message(auth_user_id: str, message_id: uuid.UUID, scope: str) -> dict[str, Any]:
    uid = uuid.UUID(auth_user_id)
    with rls_user_atomic(uid):
        msg, applied_scope, self_cp, _peer_cp = delete_direct_message(
            message_id=message_id,
            actor_auth_user_id=uid,
            scope=scope,
        )
        return {
            "conversation_id": str(msg.conversation_id),
            "message_id": str(msg.id),
            "seq_num": msg.seq_num,
            "scope": applied_scope,
            "deleted_by_participant_id": str(self_cp.id),
            "deleted_at": (
                msg.deleted_for_everyone_at.isoformat() if msg.deleted_for_everyone_at else None
            ),
        }


@database_sync_to_async
def _db_react_message(
    auth_user_id: str,
    message_id: uuid.UUID,
    emoji: str | None,
) -> dict[str, Any]:
    uid = uuid.UUID(auth_user_id)
    with rls_user_atomic(uid):
        msg, action, active_emoji, self_cp, peer_cp = toggle_or_set_reaction(
            message_id=message_id,
            actor_auth_user_id=uid,
            emoji=emoji,
        )
        bundle = build_message_event_bundle(
            message=msg,
            viewer_auth_user_id=uid,
            self_cp=self_cp,
            peer_cp=peer_cp,
        )
        return {
            "conversation_id": bundle["conversation_id"],
            "message_id": str(msg.id),
            "actor_participant_id": bundle["self_participant_id"],
            "action": action,
            "emoji": active_emoji,
            "reactions": bundle["neutral_msg"]["reactions"],
        }


@database_sync_to_async
def _db_verify_typing_member(auth_user_id: str, conversation_id: uuid.UUID) -> tuple[str, str]:
    uid = uuid.UUID(auth_user_id)
    with rls_user_atomic(uid):
        return verify_conversation_participant_ids(
            conversation_id=conversation_id,
            user_auth_user_id=uid,
        )


async def subscribe_initial_conversations(consumer: AuthWebsocketConsumer) -> None:
    """Join authorized direct conversation channel groups after WS auth or new thread event."""
    if not consumer.auth_user_id:
        return
    participant_map = await _db_load_participant_map(consumer.auth_user_id)
    await _sync_consumer_groups(consumer, participant_map)


async def _sync_consumer_groups(
    consumer: AuthWebsocketConsumer,
    participant_map: dict[str, tuple[str, str]],
) -> None:
    for cid, (pid, display_name) in participant_map.items():
        consumer.conversation_participants[cid] = pid
        consumer.conversation_display_names[cid] = display_name
        group = conversation_group_name(cid)
        if group not in consumer.joined_conversation_groups and consumer.channel_layer is not None:
            await consumer.channel_layer.group_add(group, consumer.channel_name)
            consumer.joined_conversation_groups.add(group)


async def cleanup_ws_messaging_state(consumer: AuthWebsocketConsumer) -> None:
    """Clear active typing keys and leave joined conversation channel groups on disconnect."""
    if consumer.auth_user_id and consumer.active_typing_conversations:
        for cid in list(consumer.active_typing_conversations):
            was_active = await asyncio.to_thread(
                clear_typing_state_in_redis,
                conversation_id=cid,
                user_auth_user_id=consumer.auth_user_id,
            )
            pid = consumer.conversation_participants.get(cid)
            if was_active and pid:
                await _safe_group_send(
                    consumer,
                    conversation_group_name(cid),
                    {
                        "type": "typing.stopped",
                        "conversation_id": cid,
                        "participant_id": pid,
                        "_origin_channel": consumer.channel_name,
                    },
                )
        consumer.active_typing_conversations.clear()

    if consumer.channel_layer is not None:
        for group in list(consumer.joined_conversation_groups):
            await consumer.channel_layer.group_discard(group, consumer.channel_name)
        consumer.joined_conversation_groups.clear()


async def handle_ws_messaging_frame(consumer: AuthWebsocketConsumer, frame: dict[str, Any]) -> None:
    """Validate, rate-limit, authorize, persist, and broadcast Phase 05 WS frames."""
    if not consumer.auth_user_id:
        await consumer.close(code=4401)
        return
    frame_type = str(frame.get("type") or "")

    client_msg_ref = (
        {"client_message_id": frame["client_message_id"]}
        if isinstance(frame.get("client_message_id"), str) and frame.get("client_message_id")
        else {}
    )
    try:
        if frame_type == "conversation.sync":
            await _handle_sync(consumer, frame)
        elif frame_type == "message.send":
            await _handle_send(consumer, frame)
        elif frame_type == "message.delivered":
            await _handle_delivered(consumer, frame)
        elif frame_type == "message.read":
            await _handle_read(consumer, frame)
        elif frame_type == "message.edit":
            await _handle_edit(consumer, frame)
        elif frame_type == "message.delete":
            await _handle_delete(consumer, frame)
        elif frame_type == "message.react":
            await _handle_react(consumer, frame)
        elif frame_type in ("message.typing", "message.typing.stop"):
            await _handle_typing(consumer, frame, is_stop=(frame_type == "message.typing.stop"))
    except PermissionDenied as exc:
        code = "forbidden_conversation" if "conversation" in str(exc).lower() else "forbidden"
        await _send_ws_error(consumer, code=code, message=str(exc), **client_msg_ref)
    except ValidationError as exc:
        msg = exc.messages[0] if hasattr(exc, "messages") and exc.messages else str(exc)
        await _send_ws_error(consumer, code="validation_error", message=msg, **client_msg_ref)
    except Exception as exc:  # noqa: BLE001
        from apps.e2ee.services import E2eeConflictError

        if isinstance(exc, E2eeConflictError):
            await _send_ws_error(
                consumer, code=exc.code, message=str(exc), **client_msg_ref, **exc.payload
            )
            return
        raise


async def _enforce_ws_limit(
    consumer: AuthWebsocketConsumer,
    *,
    scope: str,
    limit: int,
    window_seconds: int,
) -> bool:
    res = await asyncio.to_thread(
        check_rate_limit,
        scope=scope,
        actor=str(consumer.auth_user_id),
        limit=limit,
        window_seconds=window_seconds,
    )
    if not res.allowed:
        code = "rate_limiter_unavailable" if res.unavailable else "rate_limited"
        await _send_ws_error(
            consumer,
            code=code,
            message="Rate limit exceeded or coordination temporarily unavailable.",
            retry_after=res.retry_after_seconds,
        )
        return False
    return True


async def _handle_sync(consumer: AuthWebsocketConsumer, frame: dict[str, Any]) -> None:
    if not await _enforce_ws_limit(consumer, scope="ws_msg_sync", limit=60, window_seconds=60):
        return
    raw_cid = frame.get("conversation_id")
    conv_id = _parse_uuid(raw_cid, "conversation_id") if raw_cid is not None else None
    after_seq = _parse_non_neg_int(frame.get("after_seq"), "after_seq")
    limit_val = _parse_non_neg_int(frame.get("limit"), "limit")
    limit = limit_val if limit_val is not None and limit_val > 0 else 50

    result = await _db_verify_and_sync(str(consumer.auth_user_id), conv_id, after_seq, limit)
    await _sync_consumer_groups(consumer, result["participant_map"])

    if result["mode"] == "global":
        await consumer.send(
            text_data=json.dumps(
                {
                    "type": "connection.ready",
                    "protocol_version": 1,
                    "subscribed_conversations": sorted(consumer.conversation_participants.keys()),
                }
            )
        )
        return

    sync_payload = result["sync"]
    await consumer.send(
        text_data=json.dumps(
            {
                "type": "connection.ready",
                "protocol_version": 1,
                "conversation_id": sync_payload["conversation_id"],
                "last_seq": sync_payload["last_seq"],
                "self_last_read_seq": sync_payload["self_last_read_seq"],
                "has_more": sync_payload["has_more"],
                "messages": sync_payload["messages"],
            }
        )
    )


async def _handle_send(consumer: AuthWebsocketConsumer, frame: dict[str, Any]) -> None:
    if not await _enforce_ws_limit(consumer, scope="ws_msg_send", limit=30, window_seconds=10):
        return
    from apps.media.services import parse_ws_attachment_ids

    conv_id = _parse_uuid(frame.get("conversation_id"), "conversation_id")
    raw_reply = frame.get("reply_to_message_id")
    reply_id = _parse_uuid(raw_reply, "reply_to_message_id") if raw_reply else None
    att_ids = parse_ws_attachment_ids(frame.get("attachment_ids"))
    content = frame.get("content", "")
    if not isinstance(content, str):
        raise ValidationError("Message content must be text.")
    client_msg_id = frame.get("client_message_id")
    if client_msg_id is not None and not isinstance(client_msg_id, str):
        raise ValidationError("Invalid client_message_id.")
    enc_ver = _parse_non_neg_int(frame.get("encryption_version"), "encryption_version") or 0
    mls_epoch = _parse_non_neg_int(frame.get("mls_epoch"), "mls_epoch")
    raw_dev = frame.get("sender_device_id")
    sender_device_id = _parse_uuid(raw_dev, "sender_device_id") if raw_dev is not None else None
    ciphertext_b64 = frame.get("ciphertext_b64") or ""
    if not isinstance(ciphertext_b64, str):
        raise ValidationError("ciphertext_b64 must be a base64 string.")
    is_forwarded = bool(frame.get("is_forwarded", False))

    bundle = await _db_send_message(
        str(consumer.auth_user_id),
        consumer.session_reference,
        conv_id,
        content,
        client_msg_id,
        reply_id,
        att_ids,
        enc_ver,
        mls_epoch,
        sender_device_id,
        ciphertext_b64,
        is_forwarded,
    )
    cid = str(conv_id)
    await _sync_consumer_groups(
        consumer,
        {cid: (bundle["self_participant_id"], bundle["self_display_name"])},
    )

    if bundle["created"]:
        was_typing = await asyncio.to_thread(
            clear_typing_state_in_redis,
            conversation_id=cid,
            user_auth_user_id=str(consumer.auth_user_id),
        )
        consumer.active_typing_conversations.discard(cid)
        if was_typing:
            await _safe_group_send(
                consumer,
                conversation_group_name(cid),
                {
                    "type": "typing.stopped",
                    "conversation_id": cid,
                    "participant_id": bundle["self_participant_id"],
                    "_origin_channel": consumer.channel_name,
                },
            )

    await consumer.send(
        text_data=json.dumps(
            {
                "type": "message.sent",
                "conversation_id": cid,
                "client_message_id": bundle["viewer_msg"]["client_message_id"],
                "persisted": True,
                "duplicate": not bundle["created"],
                "message": bundle["viewer_msg"],
            }
        )
    )

    if bundle["created"]:
        await _safe_group_send(
            consumer,
            conversation_group_name(cid),
            {
                "type": "message.created",
                "conversation_id": cid,
                "sender_participant_id": bundle["self_participant_id"],
                "message": bundle["neutral_msg"],
                "_origin_channel": consumer.channel_name,
            },
        )


async def _handle_delivered(consumer: AuthWebsocketConsumer, frame: dict[str, Any]) -> None:
    if not await _enforce_ws_limit(consumer, scope="ws_msg_receipt", limit=60, window_seconds=10):
        return
    conv_id = _parse_uuid(frame.get("conversation_id"), "conversation_id")
    up_to_int = _parse_non_neg_int(frame.get("up_to_seq"), "up_to_seq")
    result = await _db_ack_delivery(str(consumer.auth_user_id), conv_id, up_to_int)
    if result.get("changed"):
        await _safe_group_send(
            consumer,
            conversation_group_name(conv_id),
            {
                "type": "message.delivered",
                "conversation_id": str(conv_id),
                "recipient_participant_id": result["recipient_participant_id"],
                "up_to_seq": result["up_to_seq"],
                "delivered_at": result["delivered_at"],
            },
        )


async def _handle_read(consumer: AuthWebsocketConsumer, frame: dict[str, Any]) -> None:
    if not await _enforce_ws_limit(consumer, scope="ws_msg_receipt", limit=60, window_seconds=10):
        return
    conv_id = _parse_uuid(frame.get("conversation_id"), "conversation_id")
    up_to_int = _parse_non_neg_int(frame.get("up_to_seq"), "up_to_seq")
    result = await _db_ack_read(str(consumer.auth_user_id), conv_id, up_to_int)
    if result.get("changed"):
        await _safe_group_send(
            consumer,
            user_group_name(str(consumer.auth_user_id)),
            {
                "type": "conversation.updated",
                "conversation_id": str(conv_id),
                "reason": "unread_cleared",
                "unread_count": result["unread_count"],
                "last_read_seq": result["up_to_seq"],
            },
        )
    if result.get("broadcast_peer"):
        await _safe_group_send(
            consumer,
            conversation_group_name(conv_id),
            {
                "type": "message.read",
                "conversation_id": str(conv_id),
                "reader_participant_id": result["reader_participant_id"],
                "up_to_seq": result["up_to_seq"],
                "seen_at": result["seen_at"],
            },
        )


async def _handle_edit(consumer: AuthWebsocketConsumer, frame: dict[str, Any]) -> None:
    if not await _enforce_ws_limit(consumer, scope="ws_msg_mutate", limit=30, window_seconds=10):
        return
    msg_id = _parse_uuid(frame.get("message_id"), "message_id")
    content = frame.get("content", "")
    if not isinstance(content, str):
        raise ValidationError("Message content must be text.")
    enc_ver = _parse_non_neg_int(frame.get("encryption_version"), "encryption_version") or 0
    mls_epoch = _parse_non_neg_int(frame.get("mls_epoch"), "mls_epoch")
    raw_dev = frame.get("sender_device_id")
    sender_device_id = _parse_uuid(raw_dev, "sender_device_id") if raw_dev is not None else None
    ciphertext_b64 = frame.get("ciphertext_b64") or ""
    if not isinstance(ciphertext_b64, str):
        raise ValidationError("ciphertext_b64 must be a base64 string.")
    bundle = await _db_edit_message(
        str(consumer.auth_user_id),
        msg_id,
        content,
        enc_ver,
        mls_epoch,
        sender_device_id,
        ciphertext_b64,
    )
    await _safe_group_send(
        consumer,
        conversation_group_name(bundle["conversation_id"]),
        {
            "type": "message.updated",
            "conversation_id": bundle["conversation_id"],
            "sender_participant_id": bundle["self_participant_id"],
            "message": bundle["neutral_msg"],
        },
    )


async def _handle_delete(consumer: AuthWebsocketConsumer, frame: dict[str, Any]) -> None:
    if not await _enforce_ws_limit(consumer, scope="ws_msg_mutate", limit=30, window_seconds=10):
        return
    msg_id = _parse_uuid(frame.get("message_id"), "message_id")
    scope = str(frame.get("scope") or "me")
    res = await _db_delete_message(str(consumer.auth_user_id), msg_id, scope)
    if res["scope"] == "me":
        await _safe_group_send(
            consumer,
            user_group_name(str(consumer.auth_user_id)),
            {
                "type": "message.deleted",
                "conversation_id": res["conversation_id"],
                "message_id": res["message_id"],
                "seq_num": res["seq_num"],
                "scope": "me",
                "deleted_at": None,
            },
        )
    else:
        await _safe_group_send(
            consumer,
            conversation_group_name(res["conversation_id"]),
            {
                "type": "message.deleted",
                "conversation_id": res["conversation_id"],
                "message_id": res["message_id"],
                "seq_num": res["seq_num"],
                "scope": "everyone",
                "deleted_by_participant_id": res["deleted_by_participant_id"],
                "deleted_at": res["deleted_at"],
            },
        )


async def _handle_react(consumer: AuthWebsocketConsumer, frame: dict[str, Any]) -> None:
    if not await _enforce_ws_limit(consumer, scope="ws_msg_mutate", limit=60, window_seconds=10):
        return
    msg_id = _parse_uuid(frame.get("message_id"), "message_id")
    emoji = frame.get("emoji")
    if emoji is not None and not isinstance(emoji, str):
        raise ValidationError("Reaction emoji must be text or null.")
    res = await _db_react_message(str(consumer.auth_user_id), msg_id, emoji)
    await _safe_group_send(
        consumer,
        conversation_group_name(res["conversation_id"]),
        {
            "type": "message.reaction.updated",
            "conversation_id": res["conversation_id"],
            "message_id": res["message_id"],
            "actor_participant_id": res["actor_participant_id"],
            "action": res["action"],
            "emoji": res["emoji"],
            "reactions": res["reactions"],
        },
    )


async def _handle_typing(
    consumer: AuthWebsocketConsumer,
    frame: dict[str, Any],
    *,
    is_stop: bool,
) -> None:
    if not await _enforce_ws_limit(consumer, scope="ws_typing", limit=20, window_seconds=10):
        return
    conv_id = _parse_uuid(frame.get("conversation_id"), "conversation_id")
    cid = str(conv_id)
    pid, display_name = await _db_verify_typing_member(str(consumer.auth_user_id), conv_id)
    if cid not in consumer.conversation_participants:
        await _sync_consumer_groups(consumer, {cid: (pid, display_name)})

    if is_stop:
        consumer.active_typing_conversations.discard(cid)
        await asyncio.to_thread(
            clear_typing_state_in_redis,
            conversation_id=cid,
            user_auth_user_id=str(consumer.auth_user_id),
        )
        await _safe_group_send(
            consumer,
            conversation_group_name(cid),
            {
                "type": "typing.stopped",
                "conversation_id": cid,
                "participant_id": pid,
                "_origin_channel": consumer.channel_name,
            },
        )
        return

    consumer.active_typing_conversations.add(cid)
    should_emit = await asyncio.to_thread(
        set_typing_state_in_redis,
        conversation_id=cid,
        user_auth_user_id=str(consumer.auth_user_id),
    )
    if should_emit:
        await _safe_group_send(
            consumer,
            conversation_group_name(cid),
            {
                "type": "typing.started",
                "conversation_id": cid,
                "participant_id": pid,
                "display_name": display_name,
                "_origin_channel": consumer.channel_name,
            },
        )
