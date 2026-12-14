"""Short-lived single-use WebSocket ticket service & authenticated ASGI consumer."""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import uuid
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs

import redis
from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer
from django.conf import settings
from rest_framework import status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.services import ensure_user_records
from apps.common.db_context import rls_user_atomic
from apps.common.permissions import IsSupabaseAuthenticated
from apps.common.rate_limit import enforce_rate_limit
from apps.common.redis_client import (
    RedisUnavailableError,
    build_redis_key,
    hash_identifier,
    is_session_revoked,
    require_redis_client,
    safe_get_json_value,
)

logger = logging.getLogger(__name__)

WS_PURPOSE = "ws_connect"
WS_AUTH_TIMEOUT_SECONDS = 5
WS_MAX_CONNECTIONS_PER_USER = 5
WS_MAX_FRAME_BYTES = 16384


def is_origin_allowed(raw_origin: str | None) -> bool:
    """Validate browser Origin header against strict WS_ALLOWED_ORIGINS allowlist."""
    allowed = [o.rstrip("/") for o in getattr(settings, "WS_ALLOWED_ORIGINS", []) if o.strip()]
    if not allowed or not raw_origin:
        return False
    return raw_origin.strip().rstrip("/") in allowed


def issue_ws_ticket(
    *,
    auth_user_id: uuid.UUID,
    session_reference: str | None,
    purpose: str = WS_PURPOSE,
    client: redis.Redis[str] | None = None,
) -> tuple[str, int]:
    """
    Mint a short-lived, single-use WebSocket ticket stored ONLY as its SHA-256 digest in Redis.
    Returns `(plaintext_ticket, ttl_seconds)`. Never logs plaintext ticket.
    """
    target = client if client is not None else require_redis_client()
    ttl = int(getattr(settings, "WS_TICKET_TTL_SECONDS", 30))
    raw_ticket = secrets.token_urlsafe(32)
    ticket_digest = hash_identifier(raw_ticket)
    key = build_redis_key("ws", "ticket", ticket_digest)
    payload = json.dumps(
        {
            "auth_user_id": str(auth_user_id),
            "session_reference": session_reference or "",
            "purpose": purpose,
        },
        separators=(",", ":"),
    )
    target.setex(key, ttl, payload)
    return raw_ticket, ttl


def consume_ws_ticket(
    raw_ticket: str,
    *,
    expected_purpose: str = WS_PURPOSE,
    client: redis.Redis[str] | None = None,
) -> dict[str, str] | None:
    """Atomically consume a WebSocket ticket once; returns bound identity or None."""
    if not raw_ticket or not raw_ticket.strip():
        return None
    target = client if client is not None else require_redis_client()
    ticket_digest = hash_identifier(raw_ticket.strip())
    key = build_redis_key("ws", "ticket", ticket_digest)
    raw_payload = safe_get_json_value(target, key)
    if not raw_payload:
        return None
    try:
        parsed = json.loads(raw_payload)
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict) or parsed.get("purpose") != expected_purpose:
        return None
    try:
        uuid.UUID(str(parsed.get("auth_user_id", "")))
    except ValueError:
        return None
    return {
        "auth_user_id": str(parsed["auth_user_id"]),
        "session_reference": str(parsed.get("session_reference") or ""),
        "purpose": expected_purpose,
    }


def _track_ws_connection(
    auth_user_id: str,
    *,
    increment: int,
    client: redis.Redis[str] | None = None,
) -> bool:
    """Enforce bounded concurrent WebSocket slots per user when Redis is available."""
    if client is None:
        try:
            client = require_redis_client()
        except RedisUnavailableError:
            return True
    key = build_redis_key("ws", "conn", auth_user_id)
    try:
        if increment > 0:
            count = int(client.incr(key))
            client.expire(key, 3600)
            if count > WS_MAX_CONNECTIONS_PER_USER:
                client.decr(key)
                return False
            return True
        if increment < 0:
            remaining = int(client.decr(key))
            if remaining <= 0:
                client.delete(key)
        return True
    except redis.RedisError:
        return True


@database_sync_to_async
def _check_account_active_and_provision(auth_user_id: str, session_ref: str) -> bool:
    uid = uuid.UUID(auth_user_id)
    if session_ref and is_session_revoked(session_ref):
        return False
    with rls_user_atomic(uid):
        profile, _ = ensure_user_records(
            auth_user_id=uid,
            session_reference=session_ref or None,
        )
        return profile.account_status == "active"


class WebSocketTicketView(APIView):
    """Authenticated endpoint issuing single-use short-lived WebSocket connection tickets."""

    permission_classes = [IsSupabaseAuthenticated]

    def post(self, request: Request) -> Response:
        origin = request.headers.get("Origin")
        if origin is not None and not is_origin_allowed(origin):
            return Response(
                {"error": {"code": "forbidden_origin", "message": "Origin not permitted."}},
                status=status.HTTP_403_FORBIDDEN,
            )

        principal = request.user
        enforce_rate_limit(
            scope="ws_ticket",
            actor=str(principal.auth_user_id),
            limit=20,
            window_seconds=60,
        )

        try:
            ticket, ttl = issue_ws_ticket(
                auth_user_id=principal.auth_user_id,
                session_reference=principal.session_reference,
            )
        except (RedisUnavailableError, redis.RedisError):
            return Response(
                {
                    "error": {
                        "code": "realtime_unavailable",
                        "message": "Real-time coordination service is temporarily unavailable.",
                    }
                },
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        return Response(
            {
                "ticket": ticket,
                "expires_in": ttl,
                "purpose": WS_PURPOSE,
            },
            status=status.HTTP_201_CREATED,
        )


class AuthWebsocketConsumer(AsyncWebsocketConsumer):
    """
    Secure WebSocket foundation implementing:
    - Rejection of URL query tokens/tickets (4400)
    - Origin header allowlist verification (4403)
    - 5-second first-frame single-use ticket authentication (4401)
    - Minimal ping/pong health check ONLY (no Phase 05 chat features)
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.auth_user_id: str | None = None
        self.session_reference: str = ""
        self.user_group_name: str | None = None
        self._auth_timeout_task: asyncio.Task[None] | None = None
        self._redis_tracked: bool = False
        self.conversation_participants: dict[str, str] = {}
        self.conversation_display_names: dict[str, str] = {}
        self.joined_conversation_groups: set[str] = set()
        self.active_typing_conversations: set[str] = set()
        self.group_participants: dict[str, str] = {}
        self.group_display_names: dict[str, str] = {}
        self.joined_group_channels: set[str] = set()
        self.active_typing_groups: set[str] = set()

    async def connect(self) -> None:
        raw_qs = self.scope.get("query_string", b"").decode("utf-8", errors="ignore")
        query_params = parse_qs(raw_qs)
        if any(k in query_params for k in ("token", "access_token", "ticket", "jwt")):
            await self.close(code=4400)
            return

        headers = {
            k.decode("latin1").lower(): v.decode("latin1") for k, v in self.scope.get("headers", [])
        }
        origin = headers.get("origin")
        if not is_origin_allowed(origin):
            await self.close(code=4403)
            return

        await self.accept()
        self._auth_timeout_task = asyncio.create_task(self._enforce_auth_deadline())

    async def _enforce_auth_deadline(self) -> None:
        await asyncio.sleep(WS_AUTH_TIMEOUT_SECONDS)
        if not self.auth_user_id:
            await self.close(code=4401)

    async def receive(self, text_data: str | None = None, bytes_data: bytes | None = None) -> None:
        if not text_data or bytes_data is not None:
            await self.close(code=4400)
            return

        if len(text_data.encode("utf-8")) > WS_MAX_FRAME_BYTES:
            await self.send(
                text_data=json.dumps(
                    {
                        "type": "error",
                        "code": "payload_too_large",
                        "message": "WebSocket message payload exceeds allowed size limit.",
                    }
                )
            )
            return

        try:
            frame = json.loads(text_data)
        except json.JSONDecodeError:
            await self.close(code=4400)
            return

        if not isinstance(frame, dict):
            await self.close(code=4400)
            return

        frame_type = frame.get("type")

        if not self.auth_user_id:
            if frame_type != "auth.authenticate":
                await self.close(code=4401)
                return

            raw_ticket = frame.get("ticket")
            if not isinstance(raw_ticket, str) or not raw_ticket.strip():
                await self.close(code=4401)
                return

            try:
                ticket_data = await asyncio.to_thread(consume_ws_ticket, raw_ticket)
            except (RedisUnavailableError, redis.RedisError):
                await self.close(code=4503)
                return

            if not ticket_data:
                await self.close(code=4401)
                return

            try:
                is_active = await _check_account_active_and_provision(
                    ticket_data["auth_user_id"],
                    ticket_data["session_reference"],
                )
            except RedisUnavailableError:
                await self.close(code=4503)
                return

            if not is_active:
                await self.close(code=4403)
                return

            within_limit = await asyncio.to_thread(
                _track_ws_connection,
                ticket_data["auth_user_id"],
                increment=1,
            )
            if not within_limit:
                await self.close(code=4429)
                return

            self.auth_user_id = ticket_data["auth_user_id"]
            self.session_reference = ticket_data["session_reference"]
            self._redis_tracked = True
            self.user_group_name = f"user_{self.auth_user_id}"

            if self._auth_timeout_task:
                self._auth_timeout_task.cancel()
                self._auth_timeout_task = None

            if self.channel_layer is not None:
                await self.channel_layer.group_add(self.user_group_name, self.channel_name)

            from apps.groups.ws_handlers import subscribe_initial_groups
            from apps.messaging.ws_handlers import subscribe_initial_conversations

            await subscribe_initial_conversations(self)
            await subscribe_initial_groups(self)

            logger.info("Authenticated WebSocket connection established.")
            await self.send(
                text_data=json.dumps(
                    {
                        "type": "auth.ready",
                        "status": "connected",
                        "protocol_version": 1,
                    }
                )
            )
            return

        if frame_type == "ping":
            await self.send(
                text_data=json.dumps(
                    {
                        "type": "pong",
                        "ts": datetime.now(UTC).isoformat(),
                    }
                )
            )
            return

        from apps.calls.ws_handlers import (
            PHASE08_WS_FRAME_TYPES,
            PHASE09_WS_FRAME_TYPES,
            handle_ws_call_frame,
        )
        from apps.groups.ws_handlers import PHASE06_WS_FRAME_TYPES, handle_ws_group_frame
        from apps.media.ws_handlers import PHASE07_WS_FRAME_TYPES, handle_ws_media_frame
        from apps.messaging.ws_handlers import PHASE05_WS_FRAME_TYPES, handle_ws_messaging_frame

        if isinstance(frame_type, str) and frame_type in PHASE05_WS_FRAME_TYPES:
            await handle_ws_messaging_frame(self, frame)
            return

        if isinstance(frame_type, str) and frame_type in PHASE06_WS_FRAME_TYPES:
            await handle_ws_group_frame(self, frame)
            return

        if isinstance(frame_type, str) and frame_type in PHASE07_WS_FRAME_TYPES:
            await handle_ws_media_frame(self, frame)
            return

        if isinstance(frame_type, str) and (
            frame_type in PHASE08_WS_FRAME_TYPES or frame_type in PHASE09_WS_FRAME_TYPES
        ):
            await handle_ws_call_frame(self, frame)
            return

        await self.send(
            text_data=json.dumps(
                {
                    "type": "error",
                    "code": "unsupported_phase_operation",
                    "message": "Requested WebSocket operation is not supported.",
                }
            )
        )

    async def messaging_event(self, event: dict[str, Any]) -> None:
        """Forward personalized Phase 05 channel events over the authenticated socket."""
        payload = dict(event.get("payload") or {})
        origin_channel = payload.pop("_origin_channel", None)
        if origin_channel == self.channel_name:
            return

        from apps.groups.ws_handlers import subscribe_initial_groups
        from apps.messaging.realtime import personalize_message_for_viewer
        from apps.messaging.ws_handlers import subscribe_initial_conversations

        event_type = payload.get("type")
        if event_type == "conversation.updated" and payload.get("reason") == "conversation_created":
            await subscribe_initial_conversations(self)

        if event_type == "group.updated" and payload.get("reason") in (
            "group_created",
            "group_joined",
        ):
            await subscribe_initial_groups(self)

        if event_type == "group.member.removed" and payload.get("self_removed"):
            gid_removed = str(payload.get("group_id") or "")
            if gid_removed:
                self.group_participants.pop(gid_removed, None)
                self.group_display_names.pop(gid_removed, None)
                grp_channel = f"grp_{gid_removed}"
                self.joined_group_channels.discard(grp_channel)
                if self.channel_layer is not None:
                    await self.channel_layer.group_discard(grp_channel, self.channel_name)

        conv_id = str(payload.get("conversation_id") or "")
        grp_id = str(payload.get("group_id") or "")
        if (
            grp_id
            and event_type
            and event_type.startswith("group.")
            and not (event_type == "group.member.removed" and payload.get("self_removed"))
            and grp_id not in self.group_participants
        ):
            return

        if event_type == "group.updated" and payload.get("reason") == "group_deleted" and grp_id:
            self.group_participants.pop(grp_id, None)
            self.group_display_names.pop(grp_id, None)
            grp_channel = f"grp_{grp_id}"
            self.joined_group_channels.discard(grp_channel)
            if self.channel_layer is not None:
                await self.channel_layer.group_discard(grp_channel, self.channel_name)

        viewer_pid = self.conversation_participants.get(conv_id)
        group_viewer_pid = self.group_participants.get(grp_id)

        if isinstance(payload.get("message"), dict) and event_type in (
            "message.created",
            "message.updated",
        ):
            payload["message"] = personalize_message_for_viewer(
                payload["message"],
                viewer_participant_id=viewer_pid,
            )
        elif isinstance(payload.get("message"), dict) and event_type in (
            "group.message.created",
            "group.message.updated",
        ):
            payload["message"] = personalize_message_for_viewer(
                payload["message"],
                viewer_participant_id=group_viewer_pid,
            )
        elif event_type in (
            "message.reaction.updated",
            "group.message.reaction.updated",
        ) and isinstance(payload.get("reactions"), list):
            active_viewer_pid = group_viewer_pid if event_type.startswith("group.") else viewer_pid
            payload["reactions"] = [
                {
                    "emoji": r["emoji"],
                    "count": r["count"],
                    "reacted_by_me": bool(
                        active_viewer_pid and active_viewer_pid in (r.get("participant_ids") or [])
                    ),
                }
                for r in payload["reactions"]
            ]

        await self.send(text_data=json.dumps(payload))

    async def disconnect(self, close_code: int) -> None:
        if self._auth_timeout_task:
            self._auth_timeout_task.cancel()
            self._auth_timeout_task = None

        from apps.groups.ws_handlers import cleanup_ws_group_state
        from apps.messaging.ws_handlers import cleanup_ws_messaging_state

        await cleanup_ws_messaging_state(self)
        await cleanup_ws_group_state(self)

        if self._redis_tracked and self.auth_user_id:
            await asyncio.to_thread(_track_ws_connection, self.auth_user_id, increment=-1)
            self._redis_tracked = False

        if self.user_group_name and self.channel_layer is not None:
            await self.channel_layer.group_discard(self.user_group_name, self.channel_name)
