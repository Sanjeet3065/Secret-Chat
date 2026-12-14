"""Async WebSocket handlers for Phase 07 media upload status & attachment removal events."""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import TYPE_CHECKING, Any

from channels.db import database_sync_to_async
from django.core.exceptions import PermissionDenied, ValidationError

from apps.common.db_context import rls_user_atomic
from apps.common.rate_limit import check_rate_limit
from apps.media.models import MediaAttachment
from apps.media.services import (
    _authorize_upload_target,
    cancel_or_delete_upload_session,
    complete_upload_session,
    serialize_attachment_dto,
)
from apps.media.storage import StorageUnavailableError
from apps.messaging.realtime import user_group_name

if TYPE_CHECKING:
    from apps.common.ws_auth import AuthWebsocketConsumer

PHASE07_WS_FRAME_TYPES = frozenset(
    {
        "media.upload.started",
        "media.upload.completed",
        "media.upload.failed",
        "media.attachment.remove",
    }
)


async def _send_media_error(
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


@database_sync_to_async
def _db_verify_upload_started(auth_user_id: str, attachment_id: uuid.UUID) -> dict[str, Any]:
    uid = uuid.UUID(auth_user_id)
    with rls_user_atomic(uid):
        att = MediaAttachment.objects.filter(id=attachment_id, uploader_auth_user_id=uid).first()
        if att is None:
            raise PermissionDenied("Upload session not found or access denied.")
        target_id = att.direct_conversation_id or att.group_id
        if target_id is None:
            raise PermissionDenied("Upload session target unavailable.")
        _authorize_upload_target(
            target_type=att.target_type,
            target_id=target_id,
            actor_auth_user_id=uid,
        )
        return serialize_attachment_dto(att)


@database_sync_to_async
def _db_complete_upload(auth_user_id: str, attachment_id: uuid.UUID) -> dict[str, Any]:
    uid = uuid.UUID(auth_user_id)
    with rls_user_atomic(uid):
        return complete_upload_session(attachment_id=attachment_id, actor_auth_user_id=uid)


@database_sync_to_async
def _db_mark_upload_failed(
    auth_user_id: str, attachment_id: uuid.UUID, reason: str
) -> dict[str, Any]:
    uid = uuid.UUID(auth_user_id)
    with rls_user_atomic(uid):
        att = MediaAttachment.objects.filter(id=attachment_id, uploader_auth_user_id=uid).first()
        if att is None:
            raise PermissionDenied("Upload session not found.")
        if att.status == MediaAttachment.Status.PENDING_UPLOAD:
            att.status = MediaAttachment.Status.FAILED
            att.failure_reason = (reason or "Client reported upload failure.")[:250]
            att.save(update_fields=["status", "failure_reason", "updated_at"])
        return serialize_attachment_dto(att)


@database_sync_to_async
def _db_remove_attachment(auth_user_id: str, attachment_id: uuid.UUID) -> dict[str, Any]:
    uid = uuid.UUID(auth_user_id)
    with rls_user_atomic(uid):
        return cancel_or_delete_upload_session(
            attachment_id=attachment_id,
            actor_auth_user_id=uid,
        )


async def handle_ws_media_frame(consumer: AuthWebsocketConsumer, frame: dict[str, Any]) -> None:
    if not consumer.auth_user_id:
        return
    res = await asyncio.to_thread(
        check_rate_limit,
        scope="ws_media_ops",
        actor=str(consumer.auth_user_id),
        limit=40,
        window_seconds=60,
    )
    if not res.allowed:
        await _send_media_error(
            consumer,
            code="rate_limited",
            message="Media signaling rate limit exceeded.",
            retry_after=res.retry_after_seconds,
        )
        return

    frame_type = frame.get("type")
    try:
        attachment_id = _parse_uuid(frame.get("attachment_id"), "attachment_id")

        if frame_type == "media.upload.started":
            dto = await _db_verify_upload_started(str(consumer.auth_user_id), attachment_id)
            await consumer.send(
                text_data=json.dumps({"type": "media.attachment.created", "attachment": dto})
            )
            return

        if frame_type == "media.upload.completed":
            result = await _db_complete_upload(str(consumer.auth_user_id), attachment_id)
            dto = result["attachment"]
            if result.get("rejected"):
                await consumer.send(
                    text_data=json.dumps(
                        {
                            "type": "media.upload.rejected",
                            "attachment_id": dto["id"],
                            "reason": str(
                                result.get("error_detail") or "Uploaded file failed verification."
                            ),
                        }
                    )
                )
                return
            event_type = "media.upload.ready" if dto["status"] == "ready" else "media.scan.updated"
            payload = (
                {"type": event_type, "attachment": dto}
                if event_type == "media.upload.ready"
                else {
                    "type": event_type,
                    "attachment_id": dto["id"],
                    "status": dto["status"],
                    "scan_status": dto["scan_status"],
                }
            )
            if consumer.channel_layer is not None:
                await consumer.channel_layer.group_send(
                    user_group_name(consumer.auth_user_id),
                    {"type": "messaging.event", "payload": payload},
                )
            return

        if frame_type == "media.upload.failed":
            reason = str(frame.get("reason") or "Upload interrupted")[:200]
            dto = await _db_mark_upload_failed(str(consumer.auth_user_id), attachment_id, reason)
            await consumer.send(
                text_data=json.dumps(
                    {
                        "type": "media.upload.rejected",
                        "attachment_id": dto["id"],
                        "reason": dto.get("failure_reason") or reason,
                    }
                )
            )
            return

        if frame_type == "media.attachment.remove":
            await _db_remove_attachment(str(consumer.auth_user_id), attachment_id)
            payload = {"type": "media.attachment.deleted", "attachment_id": str(attachment_id)}
            if consumer.channel_layer is not None:
                await consumer.channel_layer.group_send(
                    user_group_name(consumer.auth_user_id),
                    {"type": "messaging.event", "payload": payload},
                )
            return
    except PermissionDenied as exc:
        await _send_media_error(consumer, code="forbidden", message=str(exc))
    except ValidationError as exc:
        msg = exc.messages[0] if hasattr(exc, "messages") and exc.messages else str(exc)
        await consumer.send(
            text_data=json.dumps(
                {
                    "type": "media.upload.rejected",
                    "attachment_id": str(frame.get("attachment_id") or ""),
                    "reason": msg,
                }
            )
        )
    except StorageUnavailableError as exc:
        await _send_media_error(consumer, code="storage_not_configured", message=str(exc))
