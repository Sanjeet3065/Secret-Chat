"""Async WebSocket handlers for Phase 08 individual audio calling signaling."""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import TYPE_CHECKING, Any

from channels.db import database_sync_to_async
from django.core.exceptions import PermissionDenied, ValidationError

from apps.calls.group_services import (
    decline_group_call,
    end_group_call,
    get_active_group_call,
    initiate_group_call,
    join_group_call,
    leave_group_call,
    update_group_call_connection,
)
from apps.calls.livekit_gateway import LiveKitUnavailableError
from apps.calls.services import (
    CallConflictError,
    accept_audio_call,
    cancel_audio_call,
    end_audio_call,
    get_active_call_for_user,
    initiate_audio_call,
    reject_audio_call,
    update_call_connection_state,
)
from apps.common.db_context import rls_user_atomic
from apps.common.rate_limit import check_rate_limit
from apps.messaging.realtime import user_group_name

if TYPE_CHECKING:
    from apps.common.ws_auth import AuthWebsocketConsumer

PHASE08_WS_FRAME_TYPES = frozenset(
    {
        "call.initiate",
        "call.accept",
        "call.reject",
        "call.cancel",
        "call.end",
        "call.connected",
        "call.reconnecting",
        "call.state.sync",
    }
)

PHASE09_WS_FRAME_TYPES = frozenset(
    {
        "group_call.initiate",
        "group_call.join",
        "group_call.decline",
        "group_call.leave",
        "group_call.end",
        "group_call.connected",
        "group_call.reconnecting",
        "group_call.state.sync",
    }
)


async def _send_call_error(
    consumer: AuthWebsocketConsumer,
    *,
    code: str,
    message: str,
    retry_after: int | None = None,
) -> None:
    payload: dict[str, Any] = {"type": "error", "code": code, "message": message}
    if retry_after is not None:
        payload["retry_after"] = retry_after
    await consumer.send(text_data=json.dumps(payload))


def _parse_uuid(raw_val: Any, field_name: str) -> uuid.UUID:
    if not isinstance(raw_val, str) or not raw_val.strip():
        raise ValidationError(f"Valid '{field_name}' UUID is required.")
    try:
        return uuid.UUID(raw_val.strip())
    except ValueError as exc:
        raise ValidationError(f"Invalid '{field_name}' UUID format.") from exc


async def _broadcast_ws_events(
    consumer: AuthWebsocketConsumer,
    ws_events: list[dict[str, Any]],
) -> None:
    if consumer.channel_layer is None:
        return
    for ev in ws_events:
        target_uid = ev.get("target_auth_user_id")
        payload = ev.get("payload")
        if target_uid and isinstance(payload, dict):
            await consumer.channel_layer.group_send(
                user_group_name(target_uid),
                {"type": "messaging.event", "payload": payload},
            )


@database_sync_to_async
def _db_call_initiate(
    auth_user_id: str, conversation_id: uuid.UUID, client_call_id: str
) -> dict[str, Any]:
    uid = uuid.UUID(auth_user_id)
    with rls_user_atomic(uid):
        return initiate_audio_call(
            caller_auth_user_id=uid,
            conversation_id=conversation_id,
            client_call_id=client_call_id,
        )


@database_sync_to_async
def _db_call_accept(auth_user_id: str, call_id: uuid.UUID) -> dict[str, Any]:
    uid = uuid.UUID(auth_user_id)
    with rls_user_atomic(uid):
        return accept_audio_call(call_id=call_id, actor_auth_user_id=uid)


@database_sync_to_async
def _db_call_reject(auth_user_id: str, call_id: uuid.UUID) -> dict[str, Any]:
    uid = uuid.UUID(auth_user_id)
    with rls_user_atomic(uid):
        return reject_audio_call(call_id=call_id, actor_auth_user_id=uid)


@database_sync_to_async
def _db_call_cancel(auth_user_id: str, call_id: uuid.UUID) -> dict[str, Any]:
    uid = uuid.UUID(auth_user_id)
    with rls_user_atomic(uid):
        return cancel_audio_call(call_id=call_id, actor_auth_user_id=uid)


@database_sync_to_async
def _db_call_end(auth_user_id: str, call_id: uuid.UUID, reason: str) -> dict[str, Any]:
    uid = uuid.UUID(auth_user_id)
    with rls_user_atomic(uid):
        return end_audio_call(call_id=call_id, actor_auth_user_id=uid, reason=reason)


@database_sync_to_async
def _db_call_conn_state(
    auth_user_id: str, call_id: uuid.UUID, connected: bool
) -> dict[str, Any]:
    uid = uuid.UUID(auth_user_id)
    with rls_user_atomic(uid):
        return update_call_connection_state(
            call_id=call_id, actor_auth_user_id=uid, connected=connected
        )


@database_sync_to_async
def _db_call_state_sync(auth_user_id: str) -> dict[str, Any]:
    uid = uuid.UUID(auth_user_id)
    with rls_user_atomic(uid):
        return get_active_call_for_user(actor_auth_user_id=uid)


@database_sync_to_async
def _db_group_call_initiate(
    auth_user_id: str, group_id: uuid.UUID, client_call_id: str
) -> dict[str, Any]:
    uid = uuid.UUID(auth_user_id)
    with rls_user_atomic(uid):
        return initiate_group_call(
            caller_auth_user_id=uid,
            group_id=group_id,
            client_call_id=client_call_id,
        )


@database_sync_to_async
def _db_group_call_join(
    auth_user_id: str, group_id: uuid.UUID, call_id: uuid.UUID
) -> dict[str, Any]:
    uid = uuid.UUID(auth_user_id)
    with rls_user_atomic(uid):
        return join_group_call(
            group_id=group_id, call_id=call_id, actor_auth_user_id=uid
        )


@database_sync_to_async
def _db_group_call_decline(
    auth_user_id: str, group_id: uuid.UUID, call_id: uuid.UUID
) -> dict[str, Any]:
    uid = uuid.UUID(auth_user_id)
    with rls_user_atomic(uid):
        return decline_group_call(
            group_id=group_id, call_id=call_id, actor_auth_user_id=uid
        )


@database_sync_to_async
def _db_group_call_leave(
    auth_user_id: str, group_id: uuid.UUID, call_id: uuid.UUID
) -> dict[str, Any]:
    uid = uuid.UUID(auth_user_id)
    with rls_user_atomic(uid):
        return leave_group_call(
            group_id=group_id, call_id=call_id, actor_auth_user_id=uid
        )


@database_sync_to_async
def _db_group_call_end(
    auth_user_id: str, group_id: uuid.UUID, call_id: uuid.UUID, reason: str
) -> dict[str, Any]:
    uid = uuid.UUID(auth_user_id)
    with rls_user_atomic(uid):
        return end_group_call(
            group_id=group_id, call_id=call_id, actor_auth_user_id=uid, reason=reason
        )


@database_sync_to_async
def _db_group_call_conn(
    auth_user_id: str, group_id: uuid.UUID, call_id: uuid.UUID, connected: bool
) -> dict[str, Any]:
    uid = uuid.UUID(auth_user_id)
    with rls_user_atomic(uid):
        return update_group_call_connection(
            group_id=group_id, call_id=call_id, actor_auth_user_id=uid, connected=connected
        )


@database_sync_to_async
def _db_group_call_state_sync(auth_user_id: str, group_id: uuid.UUID) -> dict[str, Any]:
    uid = uuid.UUID(auth_user_id)
    with rls_user_atomic(uid):
        return get_active_group_call(group_id=group_id, actor_auth_user_id=uid)


async def handle_ws_call_frame(consumer: AuthWebsocketConsumer, frame: dict[str, Any]) -> None:
    if not consumer.auth_user_id:
        return

    res = await asyncio.to_thread(
        check_rate_limit,
        scope="ws_call_signaling",
        actor=str(consumer.auth_user_id),
        limit=30,
        window_seconds=60,
    )
    if not res.allowed:
        await _send_call_error(
            consumer,
            code="rate_limited",
            message="Call signaling rate limit exceeded.",
            retry_after=res.retry_after_seconds,
        )
        return

    frame_type = frame.get("type")
    try:
        if frame_type == "call.state.sync":
            res_sync = await _db_call_state_sync(str(consumer.auth_user_id))
            await _broadcast_ws_events(consumer, res_sync.get("ws_events") or [])
            await consumer.send(
                text_data=json.dumps(
                    {
                        "type": "call.state.sync",
                        "call": res_sync["active_call"],
                        "active_group_calls": res_sync.get("active_group_calls") or [],
                    }
                )
            )
            return

        if frame_type == "group_call.state.sync":
            grp_id = _parse_uuid(frame.get("group_id"), "group_id")
            res_sync = await _db_group_call_state_sync(str(consumer.auth_user_id), grp_id)
            await _broadcast_ws_events(consumer, res_sync.get("ws_events") or [])
            await consumer.send(
                text_data=json.dumps(
                    {
                        "type": "group_call.state.sync",
                        "group_id": str(grp_id),
                        "call": res_sync["active_call"],
                    }
                )
            )
            return

        if frame_type == "group_call.initiate":
            grp_id = _parse_uuid(frame.get("group_id"), "group_id")
            cid = str(frame.get("client_call_id") or "")[:64]
            result = await _db_group_call_initiate(str(consumer.auth_user_id), grp_id, cid)
            await consumer.send(
                text_data=json.dumps(
                    {
                        "type": "group_call.ringing",
                        "group_id": str(grp_id),
                        "call": result["call"],
                        "livekit": result["livekit"],
                    }
                )
            )
            ws_evs = [
                ev
                for ev in (result.get("ws_events") or [])
                if ev.get("payload", {}).get("type") != "group_call.ringing"
                or ev.get("target_auth_user_id") != str(consumer.auth_user_id)
            ]
            await _broadcast_ws_events(consumer, ws_evs)
            return

        if frame_type in {
            "group_call.join",
            "group_call.decline",
            "group_call.leave",
            "group_call.end",
            "group_call.connected",
            "group_call.reconnecting",
        }:
            grp_id = _parse_uuid(frame.get("group_id"), "group_id")
            call_id = _parse_uuid(frame.get("call_id"), "call_id")
            uid_str = str(consumer.auth_user_id)

            if frame_type == "group_call.join":
                result = await _db_group_call_join(uid_str, grp_id, call_id)
                await _broadcast_ws_events(consumer, result.get("ws_events") or [])
                if result.get("rejected"):
                    err_code = (
                        "forbidden" if result.get("status_code") == 403 else "call_unavailable"
                    )
                    await _send_call_error(
                        consumer,
                        code=err_code,
                        message=str(result.get("error_detail") or "Group call unavailable."),
                    )
                    return
                await consumer.send(
                    text_data=json.dumps(
                        {
                            "type": "group_call.joined",
                            "group_id": str(grp_id),
                            "call": result["call"],
                            "livekit": result["livekit"],
                        }
                    )
                )
                return

            if frame_type == "group_call.decline":
                result = await _db_group_call_decline(uid_str, grp_id, call_id)
                await _broadcast_ws_events(consumer, result.get("ws_events") or [])
                return

            if frame_type == "group_call.leave":
                result = await _db_group_call_leave(uid_str, grp_id, call_id)
                await _broadcast_ws_events(consumer, result.get("ws_events") or [])
                return

            if frame_type == "group_call.end":
                reason = str(frame.get("reason") or "hangup")[:48]
                result = await _db_group_call_end(uid_str, grp_id, call_id, reason)
                await _broadcast_ws_events(consumer, result.get("ws_events") or [])
                return

            connected = frame_type == "group_call.connected"
            result = await _db_group_call_conn(uid_str, grp_id, call_id, connected)
            await _broadcast_ws_events(consumer, result.get("ws_events") or [])
            if result.get("rejected"):
                await _send_call_error(
                    consumer,
                    code="forbidden",
                    message=str(result.get("error_detail") or "Calling is not permitted."),
                )
            return

        if frame_type == "call.initiate":
            conv_id = _parse_uuid(frame.get("conversation_id"), "conversation_id")
            cid = str(frame.get("client_call_id") or "")[:64]
            result = await _db_call_initiate(str(consumer.auth_user_id), conv_id, cid)
            # Send LiveKit credentials ONLY directly back to the initiating caller socket;
            # broadcast token-free ringing/incoming notices to peer sessions.
            await consumer.send(
                text_data=json.dumps(
                    {
                        "type": "call.ringing",
                        "call": result["call"],
                        "livekit": result["livekit"],
                    }
                )
            )
            ws_evs = [
                ev
                for ev in (result.get("ws_events") or [])
                if ev.get("payload", {}).get("type") != "call.ringing"
                or ev.get("target_auth_user_id") != str(consumer.auth_user_id)
            ]
            await _broadcast_ws_events(consumer, ws_evs)
            return

        call_id = _parse_uuid(frame.get("call_id"), "call_id")

        if frame_type == "call.accept":
            result = await _db_call_accept(str(consumer.auth_user_id), call_id)
            await _broadcast_ws_events(consumer, result.get("ws_events") or [])
            if result.get("rejected"):
                await _send_call_error(
                    consumer,
                    code="forbidden" if result.get("status_code") == 403 else "call_unavailable",
                    message=str(result.get("error_detail") or "Call is unavailable."),
                )
                return
            await consumer.send(
                text_data=json.dumps(
                    {
                        "type": "call.accepted",
                        "call": result["call"],
                        "livekit": result["livekit"],
                    }
                )
            )
            return

        if frame_type == "call.reject":
            result = await _db_call_reject(str(consumer.auth_user_id), call_id)
            await _broadcast_ws_events(consumer, result.get("ws_events") or [])
            return

        if frame_type == "call.cancel":
            result = await _db_call_cancel(str(consumer.auth_user_id), call_id)
            await _broadcast_ws_events(consumer, result.get("ws_events") or [])
            return

        if frame_type == "call.end":
            reason = str(frame.get("reason") or "hangup")[:48]
            result = await _db_call_end(str(consumer.auth_user_id), call_id, reason)
            await _broadcast_ws_events(consumer, result.get("ws_events") or [])
            return

        if frame_type in {"call.connected", "call.reconnecting"}:
            connected = frame_type == "call.connected"
            result = await _db_call_conn_state(
                str(consumer.auth_user_id), call_id, connected
            )
            await _broadcast_ws_events(consumer, result.get("ws_events") or [])
            if result.get("rejected"):
                await _send_call_error(
                    consumer,
                    code="forbidden",
                    message=str(result.get("error_detail") or "Calling is not permitted."),
                )
            return

    except PermissionDenied as exc:
        await _send_call_error(consumer, code="forbidden", message=str(exc))
    except CallConflictError as exc:
        await _send_call_error(consumer, code="call_conflict", message=str(exc))
    except ValidationError as exc:
        msg = exc.messages[0] if hasattr(exc, "messages") and exc.messages else str(exc)
        await _send_call_error(consumer, code="validation_error", message=msg)
    except LiveKitUnavailableError as exc:
        await _send_call_error(
            consumer, code="call_transport_not_configured", message=str(exc)
        )
