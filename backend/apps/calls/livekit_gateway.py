"""Official LiveKit Server SDK (livekit-api) integration for strict audio-only 1:1 & group calls."""

from __future__ import annotations

import asyncio
import contextvars
import logging
import secrets
from collections.abc import Coroutine, Iterator
from contextlib import contextmanager
from datetime import timedelta
from typing import Any, Protocol
from urllib.parse import urlparse

from django.conf import settings
from livekit import api

logger = logging.getLogger(__name__)


class LiveKitError(Exception):
    """Base exception for LiveKit signaling, room provisioning, and webhook failures."""


class LiveKitUnavailableError(LiveKitError):
    """Raised when LiveKit Cloud credentials are missing or upstream SFU is unreachable."""


def _derive_ws_url(raw_url: str) -> str:
    parsed = urlparse(raw_url.strip().rstrip("/"))
    if parsed.scheme == "https":
        return f"wss://{parsed.netloc}{parsed.path}"
    if parsed.scheme == "http":
        return f"ws://{parsed.netloc}{parsed.path}"
    return raw_url.strip().rstrip("/")


def _derive_http_url(raw_url: str) -> str:
    parsed = urlparse(raw_url.strip().rstrip("/"))
    if parsed.scheme == "wss":
        return f"https://{parsed.netloc}{parsed.path}"
    if parsed.scheme == "ws":
        return f"http://{parsed.netloc}{parsed.path}"
    return raw_url.strip().rstrip("/")


def _run_sdk_coro(coro: Coroutine[Any, Any, Any]) -> Any:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    import concurrent.futures

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result(timeout=10)


class LiveKitGateway(Protocol):
    def get_public_url(self) -> str: ...

    def create_audio_room(
        self,
        *,
        room_name: str,
        empty_timeout_seconds: int,
        max_participants: int = 2,
    ) -> None: ...

    def delete_room(self, *, room_name: str) -> None: ...

    def remove_participant(self, *, room_name: str, identity: str) -> None: ...

    def mint_participant_audio_token(
        self,
        *,
        room_name: str,
        identity: str,
        display_name: str,
        ttl_seconds: int,
    ) -> tuple[str, int]: ...

    def verify_webhook(self, *, raw_body: str, auth_header: str) -> dict[str, Any]: ...


def mint_strict_audio_access_token(
    *,
    api_key: str,
    api_secret: str,
    room_name: str,
    identity: str,
    display_name: str,
    ttl_seconds: int,
) -> str:
    """
    Generate a strict short-lived LiveKit participant token scoped to ONE room, ONE identity,
    and MICROPHONE audio publication + audio subscription only (never camera/screen/admin).
    """
    grants = api.VideoGrants(
        room_create=False,
        room_list=False,
        room_record=False,
        room_admin=False,
        room_join=True,
        room=room_name,
        can_publish=True,
        can_subscribe=True,
        can_publish_data=False,
        can_publish_sources=["microphone"],
    )
    safe_name = (display_name or "Member").strip()[:64] or "Member"
    token = (
        api.AccessToken(api_key, api_secret)
        .with_identity(identity)
        .with_name(safe_name)
        .with_metadata("")
        .with_ttl(timedelta(seconds=ttl_seconds))
        .with_grants(grants)
    )
    return str(token.to_jwt())


def _is_livekit_not_found(exc: Exception) -> bool:
    code = str(getattr(exc, "code", "") or "").lower()
    status = getattr(exc, "status", None)
    msg = str(exc).lower()
    return (
        code == "not_found"
        or status == 404
        or "not_found" in msg
        or "does not exist" in msg
        or "participant not found" in msg
        or "room does not exist" in msg
    )


class CloudLiveKitGateway:
    """Production LiveKit Cloud adapter using official livekit.api Server SDK."""

    def __init__(self, *, url: str, api_key: str, api_secret: str) -> None:
        self.ws_url = _derive_ws_url(url)
        self.http_url = _derive_http_url(url)
        self.api_key = api_key
        self.api_secret = api_secret

    def get_public_url(self) -> str:
        return self.ws_url

    def create_audio_room(
        self,
        *,
        room_name: str,
        empty_timeout_seconds: int,
        max_participants: int = 2,
    ) -> None:
        bounded_max = max(2, min(int(max_participants), 50))

        async def _op() -> None:
            async with api.LiveKitAPI(
                url=self.http_url,
                api_key=self.api_key,
                api_secret=self.api_secret,
            ) as lk:
                await lk.room.create_room(
                    api.CreateRoomRequest(
                        name=room_name,
                        max_participants=bounded_max,
                        empty_timeout=empty_timeout_seconds,
                        departure_timeout=20,
                    )
                )

        try:
            _run_sdk_coro(_op())
        except Exception as exc:
            logger.warning("LiveKit create_room failed (%s).", type(exc).__name__)
            raise LiveKitUnavailableError(
                "Audio calling service could not provision room."
            ) from exc

    def delete_room(self, *, room_name: str) -> None:
        async def _op() -> None:
            async with api.LiveKitAPI(
                url=self.http_url,
                api_key=self.api_key,
                api_secret=self.api_secret,
            ) as lk:
                await lk.room.delete_room(api.DeleteRoomRequest(room=room_name))

        try:
            _run_sdk_coro(_op())
        except Exception as exc:  # noqa: BLE001
            if _is_livekit_not_found(exc):
                logger.info(
                    "LiveKit delete_room already absent (%s).",
                    type(exc).__name__,
                )
                return
            logger.warning("LiveKit delete_room failed (%s).", type(exc).__name__)
            raise LiveKitUnavailableError(
                "Audio calling service could not delete room cleanly."
            ) from exc

    def remove_participant(self, *, room_name: str, identity: str) -> None:
        async def _op() -> None:
            async with api.LiveKitAPI(
                url=self.http_url,
                api_key=self.api_key,
                api_secret=self.api_secret,
            ) as lk:
                await lk.room.remove_participant(
                    api.RoomParticipantIdentity(room=room_name, identity=identity)
                )

        try:
            _run_sdk_coro(_op())
        except Exception as exc:  # noqa: BLE001
            if _is_livekit_not_found(exc):
                logger.info(
                    "LiveKit remove_participant already absent (%s).",
                    type(exc).__name__,
                )
                return
            logger.warning("LiveKit remove_participant failed (%s).", type(exc).__name__)
            raise LiveKitUnavailableError(
                "Audio calling service could not remove participant cleanly."
            ) from exc

    def mint_participant_audio_token(
        self,
        *,
        room_name: str,
        identity: str,
        display_name: str,
        ttl_seconds: int,
    ) -> tuple[str, int]:
        jwt_str = mint_strict_audio_access_token(
            api_key=self.api_key,
            api_secret=self.api_secret,
            room_name=room_name,
            identity=identity,
            display_name=display_name,
            ttl_seconds=ttl_seconds,
        )
        return jwt_str, ttl_seconds

    def verify_webhook(self, *, raw_body: str, auth_header: str) -> dict[str, Any]:
        if not auth_header:
            raise LiveKitError("Missing LiveKit webhook Authorization signature.")
        try:
            verifier = api.TokenVerifier(self.api_key, self.api_secret)
            receiver = api.WebhookReceiver(verifier)
            event = receiver.receive(raw_body, auth_header)
        except Exception as exc:
            raise LiveKitError("Invalid LiveKit webhook signature.") from exc

        room_obj = getattr(event, "room", None)
        participant_obj = getattr(event, "participant", None)
        return {
            "event": str(getattr(event, "event", "") or ""),
            "id": str(getattr(event, "id", "") or ""),
            "created_at": int(getattr(event, "created_at", 0) or 0),
            "room_name": str(getattr(room_obj, "name", "") or "") if room_obj else "",
            "participant_identity": (
                str(getattr(participant_obj, "identity", "") or "") if participant_obj else ""
            ),
        }


class InMemoryLiveKitGateway:
    """
    Test adapter exercising real livekit.api JWT minting + WebhookReceiver verification
    locally without external network calls.
    """

    def __init__(
        self,
        *,
        ws_url: str = "wss://livekit-test.example.invalid",
        api_key: str | None = None,
        api_secret: str | None = None,
    ) -> None:
        self.ws_url = ws_url
        self.api_key = api_key or f"lk_test_{secrets.token_hex(8)}"
        self.api_secret = api_secret or secrets.token_urlsafe(32)
        self.rooms: dict[str, dict[str, Any]] = {}
        self.deleted_rooms: list[str] = []
        self.removed_participants: list[tuple[str, str]] = []
        self.minted_tokens: list[dict[str, Any]] = []

    def get_public_url(self) -> str:
        return self.ws_url

    def create_audio_room(
        self,
        *,
        room_name: str,
        empty_timeout_seconds: int,
        max_participants: int = 2,
    ) -> None:
        bounded_max = max(2, min(int(max_participants), 50))
        self.rooms[room_name] = {
            "max_participants": bounded_max,
            "empty_timeout_seconds": empty_timeout_seconds,
        }

    def delete_room(self, *, room_name: str) -> None:
        self.rooms.pop(room_name, None)
        if room_name not in self.deleted_rooms:
            self.deleted_rooms.append(room_name)

    def remove_participant(self, *, room_name: str, identity: str) -> None:
        self.removed_participants.append((room_name, identity))

    def mint_participant_audio_token(
        self,
        *,
        room_name: str,
        identity: str,
        display_name: str,
        ttl_seconds: int,
    ) -> tuple[str, int]:
        token = mint_strict_audio_access_token(
            api_key=self.api_key,
            api_secret=self.api_secret,
            room_name=room_name,
            identity=identity,
            display_name=display_name,
            ttl_seconds=ttl_seconds,
        )
        self.minted_tokens.append(
            {
                "room_name": room_name,
                "identity": identity,
                "display_name": display_name,
                "ttl_seconds": ttl_seconds,
            }
        )
        return token, ttl_seconds

    def verify_webhook(self, *, raw_body: str, auth_header: str) -> dict[str, Any]:
        return CloudLiveKitGateway(
            url=self.ws_url,
            api_key=self.api_key,
            api_secret=self.api_secret,
        ).verify_webhook(raw_body=raw_body, auth_header=auth_header)


_livekit_override: contextvars.ContextVar[LiveKitGateway | None] = contextvars.ContextVar(
    "livekit_gateway_override", default=None
)


@contextmanager
def override_livekit_gateway(gateway: LiveKitGateway | None) -> Iterator[None]:
    tok = _livekit_override.set(gateway)
    try:
        yield
    finally:
        _livekit_override.reset(tok)


def get_livekit_gateway() -> LiveKitGateway:
    override = _livekit_override.get()
    if override is not None:
        return override

    url = (getattr(settings, "LIVEKIT_URL", "") or "").strip()
    api_key = (getattr(settings, "LIVEKIT_API_KEY", "") or "").strip()
    api_secret = (getattr(settings, "LIVEKIT_API_SECRET", "") or "").strip()
    if not url or not api_key or not api_secret:
        raise LiveKitUnavailableError(
            "Audio calling is not configured on the server (missing LiveKit credentials)."
        )
    return CloudLiveKitGateway(url=url, api_key=api_key, api_secret=api_secret)
