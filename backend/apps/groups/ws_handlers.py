"""Async WebSocket handlers for Phase 06 real-time group messaging & privacy-safe roster events."""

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
from apps.groups.services import (
    acknowledge_group_delivery,
    acknowledge_group_read,
    build_group_message_event_bundle,
    clear_group_typing_in_redis,
    delete_group_message,
    edit_group_message,
    get_active_group_participant_map,
    get_ordinary_group_roster,
    group_ws_channel_name,
    list_group_messages,
    send_group_message,
    set_group_typing_in_redis,
    toggle_or_set_group_reaction,
    verify_active_group_member_ids,
)
from apps.messaging.realtime import user_group_name

if TYPE_CHECKING:
    from apps.common.ws_auth import AuthWebsocketConsumer

logger = logging.getLogger(__name__)

PHASE06_WS_FRAME_TYPES = frozenset(
    {
        "group.subscribe",
        "group.sync",
        "group.message.send",
        "group.message.delivered",
        "group.message.read",
        "group.message.edit",
        "group.message.delete",
        "group.message.react",
        "group.typing",
        "group.typing.stop",
    }
)


async def _send_grp_error(
    consumer: AuthWebsocketConsumer,
    *,
    code: str,
    message: str,
    **extra: Any,
) -> None:
    payload: dict[str, Any] = {"type": "group.error", "code": code, "message": message}
    payload.update(extra)
    await consumer.send(text_data=json.dumps(payload))


async def _safe_grp_send(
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
        logger.warning("Async group WebSocket broadcast skipped (%s).", type(exc).__name__)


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
def _db_load_group_participant_map(auth_user_id: str) -> dict[str, tuple[str, str]]:
    uid = uuid.UUID(auth_user_id)
    with rls_user_atomic(uid):
        return get_active_group_participant_map(uid)


@database_sync_to_async
def _db_verify_and_sync_group(
    auth_user_id: str,
    group_id: uuid.UUID | None,
    after_seq: int | None,
    limit: int,
) -> dict[str, Any]:
    uid = uuid.UUID(auth_user_id)
    with rls_user_atomic(uid):
        p_map = get_active_group_participant_map(uid)
        if group_id is None:
            return {"mode": "global", "participant_map": p_map}
        self_pid, self_name = verify_active_group_member_ids(
            group_id=group_id,
            user_auth_user_id=uid,
        )
        p_map[str(group_id)] = (self_pid, self_name)
        sync_data = list_group_messages(
            group_id=group_id,
            user_auth_user_id=uid,
            after_seq=after_seq,
            limit=limit,
        )
        roster = get_ordinary_group_roster(group_id=group_id, user_auth_user_id=uid)
        return {
            "mode": "group",
            "participant_map": p_map,
            "sync": sync_data,
            "roster": roster["members"],
        }


@database_sync_to_async
def _db_send_group_message(
    auth_user_id: str,
    session_ref: str,
    group_id: uuid.UUID,
    content: str,
    client_message_id: str | None,
    reply_to_message_id: uuid.UUID | None,
    attachment_ids: list[uuid.UUID] | None = None,
    encryption_version: int = 0,
    mls_epoch: int | None = None,
    sender_device_id: uuid.UUID | None = None,
    ciphertext_b64: str = "",
) -> dict[str, Any]:
    uid = uuid.UUID(auth_user_id)
    with rls_user_atomic(uid):
        msg, created, self_gp = send_group_message(
            group_id=group_id,
            sender_auth_user_id=uid,
            content=content,
            client_message_id=client_message_id,
            reply_to_message_id=reply_to_message_id,
            attachment_ids=attachment_ids,
            encryption_version=encryption_version,
            mls_epoch=mls_epoch,
            sender_device_id=sender_device_id,
            ciphertext_b64=ciphertext_b64,
            session_reference=session_ref,
        )
        bundle = build_group_message_event_bundle(
            message=msg,
            viewer_auth_user_id=uid,
            self_gp=self_gp,
        )
        bundle["created"] = created
        return bundle


@database_sync_to_async
def _db_ack_group_delivery(
    auth_user_id: str,
    group_id: uuid.UUID,
    up_to_seq: int | None,
) -> dict[str, Any]:
    uid = uuid.UUID(auth_user_id)
    with rls_user_atomic(uid):
        return acknowledge_group_delivery(
            group_id=group_id,
            recipient_auth_user_id=uid,
            up_to_seq=up_to_seq,
        )


@database_sync_to_async
def _db_ack_group_read(
    auth_user_id: str,
    group_id: uuid.UUID,
    up_to_seq: int | None,
) -> dict[str, Any]:
    uid = uuid.UUID(auth_user_id)
    with rls_user_atomic(uid):
        return acknowledge_group_read(
            group_id=group_id,
            reader_auth_user_id=uid,
            up_to_seq=up_to_seq,
        )


@database_sync_to_async
def _db_edit_group_message(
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
        msg, self_gp = edit_group_message(
            message_id=message_id,
            actor_auth_user_id=uid,
            content=content,
            encryption_version=encryption_version,
            mls_epoch=mls_epoch,
            sender_device_id=sender_device_id,
            ciphertext_b64=ciphertext_b64,
        )
        return build_group_message_event_bundle(
            message=msg,
            viewer_auth_user_id=uid,
            self_gp=self_gp,
        )


@database_sync_to_async
def _db_delete_group_message(
    auth_user_id: str, message_id: uuid.UUID, scope: str
) -> dict[str, Any]:
    uid = uuid.UUID(auth_user_id)
    with rls_user_atomic(uid):
        msg, applied_scope, _self_gp = delete_group_message(
            message_id=message_id,
            actor_auth_user_id=uid,
            scope=scope,
        )
        return {
            "group_id": str(msg.group_id),
            "message_id": str(msg.id),
            "seq_num": msg.seq_num,
            "scope": applied_scope,
            "deleted_at": (
                msg.deleted_for_everyone_at.isoformat() if msg.deleted_for_everyone_at else None
            ),
        }


@database_sync_to_async
def _db_react_group_message(
    auth_user_id: str,
    message_id: uuid.UUID,
    emoji: str | None,
) -> dict[str, Any]:
    uid = uuid.UUID(auth_user_id)
    with rls_user_atomic(uid):
        msg, action, active_emoji, self_gp = toggle_or_set_group_reaction(
            message_id=message_id,
            actor_auth_user_id=uid,
            emoji=emoji,
        )
        bundle = build_group_message_event_bundle(
            message=msg,
            viewer_auth_user_id=uid,
            self_gp=self_gp,
        )
        return {
            "group_id": bundle["group_id"],
            "message_id": str(msg.id),
            "action": action,
            "emoji": active_emoji,
            "reactions": bundle["neutral_msg"]["reactions"],
        }


@database_sync_to_async
def _db_verify_group_typing_member(auth_user_id: str, group_id: uuid.UUID) -> tuple[str, str]:
    uid = uuid.UUID(auth_user_id)
    with rls_user_atomic(uid):
        return verify_active_group_member_ids(group_id=group_id, user_auth_user_id=uid)


async def subscribe_initial_groups(consumer: AuthWebsocketConsumer) -> None:
    if not consumer.auth_user_id:
        return
    p_map = await _db_load_group_participant_map(consumer.auth_user_id)
    await _sync_consumer_group_channels(consumer, p_map)


async def _sync_consumer_group_channels(
    consumer: AuthWebsocketConsumer,
    participant_map: dict[str, tuple[str, str]],
) -> None:
    for gid, (pid, display_name) in participant_map.items():
        consumer.group_participants[gid] = pid
        consumer.group_display_names[gid] = display_name
        channel_grp = group_ws_channel_name(gid)
        if channel_grp not in consumer.joined_group_channels and consumer.channel_layer is not None:
            await consumer.channel_layer.group_add(channel_grp, consumer.channel_name)
            consumer.joined_group_channels.add(channel_grp)


async def cleanup_ws_group_state(consumer: AuthWebsocketConsumer) -> None:
    if consumer.auth_user_id and consumer.active_typing_groups:
        for gid in list(consumer.active_typing_groups):
            was_active = await asyncio.to_thread(
                clear_group_typing_in_redis,
                group_id=gid,
                user_auth_user_id=consumer.auth_user_id,
            )
            if was_active:
                pid = consumer.group_participants.get(gid)
                if pid:
                    await _safe_grp_send(
                        consumer,
                        group_ws_channel_name(gid),
                        {
                            "type": "group.typing.stopped",
                            "group_id": gid,
                            "participant_id": pid,
                            "_origin_channel": consumer.channel_name,
                        },
                    )
        consumer.active_typing_groups.clear()

    if consumer.channel_layer is not None and consumer.joined_group_channels:
        for channel_grp in list(consumer.joined_group_channels):
            await consumer.channel_layer.group_discard(channel_grp, consumer.channel_name)
        consumer.joined_group_channels.clear()


async def _enforce_grp_ws_limit(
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
        await _send_grp_error(
            consumer,
            code=code,
            message="Rate limit exceeded or coordination temporarily unavailable.",
            retry_after=res.retry_after_seconds,
        )
        return False
    return True


async def handle_ws_group_frame(consumer: AuthWebsocketConsumer, frame: dict[str, Any]) -> None:
    frame_type = frame.get("type")
    client_msg_ref = (
        {"client_message_id": frame["client_message_id"]}
        if isinstance(frame.get("client_message_id"), str) and frame.get("client_message_id")
        else {}
    )
    try:
        if frame_type in {"group.subscribe", "group.sync"}:
            await _handle_group_sync(consumer, frame)
        elif frame_type == "group.message.send":
            await _handle_group_send(consumer, frame)
        elif frame_type == "group.message.delivered":
            await _handle_group_delivered(consumer, frame)
        elif frame_type == "group.message.read":
            await _handle_group_read(consumer, frame)
        elif frame_type == "group.message.edit":
            await _handle_group_edit(consumer, frame)
        elif frame_type == "group.message.delete":
            await _handle_group_delete(consumer, frame)
        elif frame_type == "group.message.react":
            await _handle_group_react(consumer, frame)
        elif frame_type == "group.typing":
            await _handle_group_typing(consumer, frame, is_stop=False)
        elif frame_type == "group.typing.stop":
            await _handle_group_typing(consumer, frame, is_stop=True)
    except PermissionDenied as exc:
        code = "forbidden_group"
        await _send_grp_error(consumer, code=code, message=str(exc), **client_msg_ref)
    except ValidationError as exc:
        msg = exc.messages[0] if hasattr(exc, "messages") and exc.messages else str(exc)
        await _send_grp_error(consumer, code="validation_error", message=msg, **client_msg_ref)
    except Exception as exc:  # noqa: BLE001
        from apps.e2ee.services import E2eeConflictError

        if isinstance(exc, E2eeConflictError):
            await _send_grp_error(
                consumer, code=exc.code, message=str(exc), **client_msg_ref, **exc.payload
            )
            return
        raise


async def _handle_group_sync(consumer: AuthWebsocketConsumer, frame: dict[str, Any]) -> None:
    if not await _enforce_grp_ws_limit(consumer, scope="ws_grp_sync", limit=60, window_seconds=60):
        return
    raw_gid = frame.get("group_id")
    group_id = _parse_uuid(raw_gid, "group_id") if raw_gid is not None else None
    after_seq = _parse_non_neg_int(frame.get("after_seq"), "after_seq")
    limit_val = _parse_non_neg_int(frame.get("limit"), "limit")
    limit = limit_val if limit_val is not None and limit_val > 0 else 50

    result = await _db_verify_and_sync_group(str(consumer.auth_user_id), group_id, after_seq, limit)
    await _sync_consumer_group_channels(consumer, result["participant_map"])

    if result["mode"] == "global":
        await consumer.send(
            text_data=json.dumps(
                {
                    "type": "group.ready",
                    "protocol_version": 1,
                    "subscribed_groups": sorted(consumer.group_participants.keys()),
                }
            )
        )
        return

    sync_payload = result["sync"]
    await consumer.send(
        text_data=json.dumps(
            {
                "type": "group.ready",
                "protocol_version": 1,
                "group_id": sync_payload["group_id"],
                "last_seq": sync_payload["last_seq"],
                "self_last_read_seq": sync_payload["self_last_read_seq"],
                "has_more": sync_payload["has_more"],
                "messages": sync_payload["messages"],
                "roster": result["roster"],
            }
        )
    )


async def _handle_group_send(consumer: AuthWebsocketConsumer, frame: dict[str, Any]) -> None:
    if not await _enforce_grp_ws_limit(consumer, scope="ws_grp_send", limit=30, window_seconds=10):
        return
    from apps.media.services import parse_ws_attachment_ids

    group_id = _parse_uuid(frame.get("group_id"), "group_id")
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

    bundle = await _db_send_group_message(
        str(consumer.auth_user_id),
        consumer.session_reference,
        group_id,
        content,
        client_msg_id,
        reply_id,
        att_ids,
        enc_ver,
        mls_epoch,
        sender_device_id,
        ciphertext_b64,
    )
    gid = str(group_id)
    await _sync_consumer_group_channels(
        consumer,
        {gid: (bundle["self_participant_id"], bundle["self_display_name"])},
    )

    if bundle["created"]:
        was_typing = await asyncio.to_thread(
            clear_group_typing_in_redis,
            group_id=gid,
            user_auth_user_id=str(consumer.auth_user_id),
        )
        consumer.active_typing_groups.discard(gid)
        if was_typing:
            await _safe_grp_send(
                consumer,
                group_ws_channel_name(gid),
                {
                    "type": "group.typing.stopped",
                    "group_id": gid,
                    "participant_id": bundle["self_participant_id"],
                    "_origin_channel": consumer.channel_name,
                },
            )

    await consumer.send(
        text_data=json.dumps(
            {
                "type": "group.message.sent",
                "group_id": gid,
                "client_message_id": bundle["viewer_msg"]["client_message_id"],
                "persisted": True,
                "duplicate": not bundle["created"],
                "message": bundle["viewer_msg"],
            }
        )
    )

    if bundle["created"]:
        await _safe_grp_send(
            consumer,
            group_ws_channel_name(gid),
            {
                "type": "group.message.created",
                "group_id": gid,
                "sender_participant_id": bundle["self_participant_id"],
                "message": bundle["neutral_msg"],
                "_origin_channel": consumer.channel_name,
            },
        )


async def _handle_group_delivered(consumer: AuthWebsocketConsumer, frame: dict[str, Any]) -> None:
    if not await _enforce_grp_ws_limit(
        consumer, scope="ws_grp_receipt", limit=60, window_seconds=10
    ):
        return
    group_id = _parse_uuid(frame.get("group_id"), "group_id")
    up_to = _parse_non_neg_int(frame.get("up_to_seq"), "up_to_seq")
    res = await _db_ack_group_delivery(str(consumer.auth_user_id), group_id, up_to)
    if res.get("changed"):
        await _safe_grp_send(
            consumer,
            group_ws_channel_name(group_id),
            {
                "type": "group.message.delivered",
                "group_id": str(group_id),
                "up_to_seq": res["up_to_seq"],
                "delivered_at": res["delivered_at"],
            },
        )


async def _handle_group_read(consumer: AuthWebsocketConsumer, frame: dict[str, Any]) -> None:
    if not await _enforce_grp_ws_limit(
        consumer, scope="ws_grp_receipt", limit=60, window_seconds=10
    ):
        return
    group_id = _parse_uuid(frame.get("group_id"), "group_id")
    up_to = _parse_non_neg_int(frame.get("up_to_seq"), "up_to_seq")
    res = await _db_ack_group_read(str(consumer.auth_user_id), group_id, up_to)
    if res.get("changed"):
        await _safe_grp_send(
            consumer,
            user_group_name(str(consumer.auth_user_id)),
            {
                "type": "group.updated",
                "group_id": str(group_id),
                "reason": "unread_cleared",
                "unread_count": res["unread_count"],
                "last_read_seq": res["up_to_seq"],
            },
        )
    if res.get("broadcast_group"):
        await _safe_grp_send(
            consumer,
            group_ws_channel_name(group_id),
            {
                "type": "group.message.read",
                "group_id": str(group_id),
                "up_to_seq": res["up_to_seq"],
                "seen_at": res["seen_at"],
            },
        )


async def _handle_group_edit(consumer: AuthWebsocketConsumer, frame: dict[str, Any]) -> None:
    if not await _enforce_grp_ws_limit(
        consumer, scope="ws_grp_mutate", limit=30, window_seconds=10
    ):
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
    bundle = await _db_edit_group_message(
        str(consumer.auth_user_id),
        msg_id,
        content,
        enc_ver,
        mls_epoch,
        sender_device_id,
        ciphertext_b64,
    )
    await _safe_grp_send(
        consumer,
        group_ws_channel_name(bundle["group_id"]),
        {
            "type": "group.message.updated",
            "group_id": bundle["group_id"],
            "sender_participant_id": bundle["self_participant_id"],
            "message": bundle["neutral_msg"],
        },
    )


async def _handle_group_delete(consumer: AuthWebsocketConsumer, frame: dict[str, Any]) -> None:
    if not await _enforce_grp_ws_limit(
        consumer, scope="ws_grp_mutate", limit=30, window_seconds=10
    ):
        return
    msg_id = _parse_uuid(frame.get("message_id"), "message_id")
    scope = str(frame.get("scope") or "me")
    res = await _db_delete_group_message(str(consumer.auth_user_id), msg_id, scope)
    if res["scope"] == "me":
        await _safe_grp_send(
            consumer,
            user_group_name(str(consumer.auth_user_id)),
            {
                "type": "group.message.deleted",
                "group_id": res["group_id"],
                "message_id": res["message_id"],
                "seq_num": res["seq_num"],
                "scope": "me",
                "deleted_at": None,
            },
        )
    else:
        await _safe_grp_send(
            consumer,
            group_ws_channel_name(res["group_id"]),
            {
                "type": "group.message.deleted",
                "group_id": res["group_id"],
                "message_id": res["message_id"],
                "seq_num": res["seq_num"],
                "scope": "everyone",
                "deleted_at": res["deleted_at"],
            },
        )


async def _handle_group_react(consumer: AuthWebsocketConsumer, frame: dict[str, Any]) -> None:
    if not await _enforce_grp_ws_limit(
        consumer, scope="ws_grp_mutate", limit=60, window_seconds=10
    ):
        return
    msg_id = _parse_uuid(frame.get("message_id"), "message_id")
    emoji = frame.get("emoji")
    if emoji is not None and not isinstance(emoji, str):
        raise ValidationError("Reaction emoji must be text or null.")
    res = await _db_react_group_message(str(consumer.auth_user_id), msg_id, emoji)
    await _safe_grp_send(
        consumer,
        group_ws_channel_name(res["group_id"]),
        {
            "type": "group.message.reaction.updated",
            "group_id": res["group_id"],
            "message_id": res["message_id"],
            "action": res["action"],
            "emoji": res["emoji"],
            "reactions": res["reactions"],
        },
    )


async def _handle_group_typing(
    consumer: AuthWebsocketConsumer,
    frame: dict[str, Any],
    *,
    is_stop: bool,
) -> None:
    if not await _enforce_grp_ws_limit(
        consumer, scope="ws_grp_typing", limit=20, window_seconds=10
    ):
        return
    group_id = _parse_uuid(frame.get("group_id"), "group_id")
    gid = str(group_id)
    pid, display_name = await _db_verify_group_typing_member(str(consumer.auth_user_id), group_id)
    if gid not in consumer.group_participants:
        await _sync_consumer_group_channels(consumer, {gid: (pid, display_name)})

    if is_stop:
        consumer.active_typing_groups.discard(gid)
        await asyncio.to_thread(
            clear_group_typing_in_redis,
            group_id=gid,
            user_auth_user_id=str(consumer.auth_user_id),
        )
        await _safe_grp_send(
            consumer,
            group_ws_channel_name(gid),
            {
                "type": "group.typing.stopped",
                "group_id": gid,
                "participant_id": pid,
                "_origin_channel": consumer.channel_name,
            },
        )
        return

    consumer.active_typing_groups.add(gid)
    should_emit = await asyncio.to_thread(
        set_group_typing_in_redis,
        group_id=gid,
        user_auth_user_id=str(consumer.auth_user_id),
    )
    if should_emit:
        await _safe_grp_send(
            consumer,
            group_ws_channel_name(gid),
            {
                "type": "group.typing.started",
                "group_id": gid,
                "participant_id": pid,
                "display_name": display_name,
                "_origin_channel": consumer.channel_name,
            },
        )
