"""REST API views for Phase 08 individual audio calling, LiveKit tokens, & webhooks."""

from __future__ import annotations

import uuid
from typing import Any

from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import status
from rest_framework.exceptions import APIException, PermissionDenied, ValidationError
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.calls.group_services import (
    decline_group_call,
    end_group_call,
    get_active_group_call,
    initiate_group_call,
    join_group_call,
    leave_group_call,
    list_group_call_history,
    mint_group_call_token,
    update_group_call_connection,
)
from apps.calls.livekit_gateway import LiveKitError, LiveKitUnavailableError
from apps.calls.serializers import (
    EndAudioCallSerializer,
    InitiateAudioCallSerializer,
    InitiateGroupAudioCallSerializer,
)
from apps.calls.services import (
    CallConflictError,
    accept_audio_call,
    cancel_audio_call,
    end_audio_call,
    get_active_call_for_user,
    get_call_detail,
    initiate_audio_call,
    list_call_history,
    mint_call_token_for_participant,
    process_livekit_webhook,
    reject_audio_call,
    update_call_connection_state,
)
from apps.common.db_context import rls_user_atomic
from apps.common.permissions import IsSupabaseAuthenticated
from apps.common.rate_limit import enforce_rate_limit
from apps.messaging.realtime import dispatch_group_event_sync, user_group_name


class CallConflictAPIException(APIException):
    status_code = status.HTTP_409_CONFLICT
    default_detail = "Another audio call is already in progress."
    default_code = "call_conflict"


class CallServiceUnavailableAPIException(APIException):
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    default_detail = "Audio calling service is temporarily unavailable or unconfigured."
    default_code = "call_transport_not_configured"


def _dispatch_ws_events(ws_events: list[dict[str, Any]]) -> None:
    for ev in ws_events:
        target_uid = ev.get("target_auth_user_id")
        payload = ev.get("payload")
        if target_uid and isinstance(payload, dict):
            dispatch_group_event_sync(user_group_name(target_uid), payload)


def _translate_call_error(exc: Exception) -> Exception:
    if isinstance(exc, DjangoPermissionDenied):
        return PermissionDenied(str(exc))
    if isinstance(exc, CallConflictError):
        return CallConflictAPIException(str(exc))
    if isinstance(exc, DjangoValidationError):
        msg = exc.messages[0] if hasattr(exc, "messages") and exc.messages else str(exc)
        return ValidationError({"detail": msg})
    if isinstance(exc, LiveKitUnavailableError):
        return CallServiceUnavailableAPIException(str(exc))
    return exc


class AudioCallInitiateView(APIView):
    """POST /api/v1/calls/ — initiate a strict 1:1 audio call & issue caller LiveKit token."""

    permission_classes = [IsSupabaseAuthenticated]

    def post(self, request: Request) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="audio_call_initiate",
            actor=str(principal.auth_user_id),
            limit=15,
            window_seconds=60,
        )
        serializer = InitiateAudioCallSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        v = serializer.validated_data

        try:
            with rls_user_atomic(principal.auth_user_id):
                result = initiate_audio_call(
                    caller_auth_user_id=principal.auth_user_id,
                    conversation_id=v["conversation_id"],
                    client_call_id=v.get("client_call_id", ""),
                    require_sframe_e2ee=v.get("require_sframe_e2ee"),
                )
        except (
            DjangoPermissionDenied,
            DjangoValidationError,
            CallConflictError,
            LiveKitUnavailableError,
        ) as exc:
            raise _translate_call_error(exc) from exc

        _dispatch_ws_events(result.get("ws_events") or [])
        return Response(
            {"call": result["call"], "livekit": result["livekit"]},
            status=status.HTTP_201_CREATED if result.get("created") else status.HTTP_200_OK,
        )


class AudioCallActiveView(APIView):
    """GET /api/v1/calls/active/ — restore active/ringing 1:1 audio call across reconnects."""

    permission_classes = [IsSupabaseAuthenticated]

    def get(self, request: Request) -> Response:
        principal = request.user
        try:
            with rls_user_atomic(principal.auth_user_id):
                res = get_active_call_for_user(actor_auth_user_id=principal.auth_user_id)
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_call_error(exc) from exc

        _dispatch_ws_events(res.get("ws_events") or [])
        return Response(
            {
                "active_call": res["active_call"],
                "active_group_calls": res.get("active_group_calls") or [],
            },
            status=status.HTTP_200_OK,
        )


class AudioCallHistoryView(APIView):
    """GET /api/v1/calls/history/ — paginated personal 1:1 audio call history."""

    permission_classes = [IsSupabaseAuthenticated]

    def get(self, request: Request) -> Response:
        principal = request.user
        missed_only = (request.query_params.get("missed") or "").strip().lower() in {
            "1",
            "true",
            "yes",
        }
        cursor_before = (request.query_params.get("before") or "").strip() or None
        raw_limit = request.query_params.get("limit")
        try:
            limit = int(raw_limit) if raw_limit else 25
        except ValueError as exc:
            raise ValidationError({"limit": "Limit must be an integer."}) from exc

        try:
            with rls_user_atomic(principal.auth_user_id):
                payload = list_call_history(
                    actor_auth_user_id=principal.auth_user_id,
                    missed_only=missed_only,
                    cursor_before=cursor_before,
                    limit=limit,
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_call_error(exc) from exc

        return Response(payload, status=status.HTTP_200_OK)


class AudioCallDetailView(APIView):
    """GET /api/v1/calls/<uuid:call_id>/"""

    permission_classes = [IsSupabaseAuthenticated]

    def get(self, request: Request, call_id: uuid.UUID) -> Response:
        principal = request.user
        try:
            with rls_user_atomic(principal.auth_user_id):
                dto = get_call_detail(call_id=call_id, actor_auth_user_id=principal.auth_user_id)
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_call_error(exc) from exc
        return Response(dto, status=status.HTTP_200_OK)


class AudioCallAcceptView(APIView):
    """POST /api/v1/calls/<uuid:call_id>/accept/"""

    permission_classes = [IsSupabaseAuthenticated]

    def post(self, request: Request, call_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="audio_call_action",
            actor=str(principal.auth_user_id),
            limit=30,
            window_seconds=60,
        )
        try:
            with rls_user_atomic(principal.auth_user_id):
                res = accept_audio_call(
                    call_id=call_id, actor_auth_user_id=principal.auth_user_id
                )
        except (
            DjangoPermissionDenied,
            DjangoValidationError,
            CallConflictError,
            LiveKitUnavailableError,
        ) as exc:
            raise _translate_call_error(exc) from exc

        _dispatch_ws_events(res.get("ws_events") or [])
        if res.get("rejected"):
            if res.get("status_code") == 403:
                raise PermissionDenied(res.get("error_detail") or "Call rejected.")
            raise ValidationError({"detail": res.get("error_detail") or "Call rejected."})
        return Response(
            {"call": res["call"], "livekit": res["livekit"]},
            status=status.HTTP_200_OK,
        )


class AudioCallRejectView(APIView):
    """POST /api/v1/calls/<uuid:call_id>/reject/"""

    permission_classes = [IsSupabaseAuthenticated]

    def post(self, request: Request, call_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="audio_call_action",
            actor=str(principal.auth_user_id),
            limit=30,
            window_seconds=60,
        )
        try:
            with rls_user_atomic(principal.auth_user_id):
                res = reject_audio_call(
                    call_id=call_id, actor_auth_user_id=principal.auth_user_id
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_call_error(exc) from exc

        _dispatch_ws_events(res.get("ws_events") or [])
        return Response({"call": res["call"]}, status=status.HTTP_200_OK)


class AudioCallCancelView(APIView):
    """POST /api/v1/calls/<uuid:call_id>/cancel/"""

    permission_classes = [IsSupabaseAuthenticated]

    def post(self, request: Request, call_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="audio_call_action",
            actor=str(principal.auth_user_id),
            limit=30,
            window_seconds=60,
        )
        try:
            with rls_user_atomic(principal.auth_user_id):
                res = cancel_audio_call(
                    call_id=call_id, actor_auth_user_id=principal.auth_user_id
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_call_error(exc) from exc

        _dispatch_ws_events(res.get("ws_events") or [])
        return Response({"call": res["call"]}, status=status.HTTP_200_OK)


class AudioCallEndView(APIView):
    """POST /api/v1/calls/<uuid:call_id>/end/"""

    permission_classes = [IsSupabaseAuthenticated]

    def post(self, request: Request, call_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="audio_call_action",
            actor=str(principal.auth_user_id),
            limit=30,
            window_seconds=60,
        )
        serializer = EndAudioCallSerializer(data=request.data or {})
        serializer.is_valid(raise_exception=True)
        reason = serializer.validated_data.get("reason") or "hangup"

        try:
            with rls_user_atomic(principal.auth_user_id):
                res = end_audio_call(
                    call_id=call_id,
                    actor_auth_user_id=principal.auth_user_id,
                    reason=reason,
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_call_error(exc) from exc

        _dispatch_ws_events(res.get("ws_events") or [])
        return Response({"call": res["call"]}, status=status.HTTP_200_OK)


class AudioCallTokenView(APIView):
    """POST /api/v1/calls/<uuid:call_id>/token/ — mint refreshed audio-only LiveKit token."""

    permission_classes = [IsSupabaseAuthenticated]

    def post(self, request: Request, call_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="audio_call_token",
            actor=str(principal.auth_user_id),
            limit=30,
            window_seconds=60,
        )
        try:
            with rls_user_atomic(principal.auth_user_id):
                res = mint_call_token_for_participant(
                    call_id=call_id, actor_auth_user_id=principal.auth_user_id
                )
        except (
            DjangoPermissionDenied,
            DjangoValidationError,
            LiveKitUnavailableError,
        ) as exc:
            raise _translate_call_error(exc) from exc

        _dispatch_ws_events(res.get("ws_events") or [])
        if res.get("rejected"):
            if res.get("status_code") == 403:
                raise PermissionDenied(res.get("error_detail") or "Call access denied.")
            raise ValidationError({"detail": res.get("error_detail") or "Call unavailable."})
        return Response(
            {"call": res["call"], "livekit": res["livekit"]},
            status=status.HTTP_200_OK,
        )


class AudioCallConnectionStateView(APIView):
    """POST /api/v1/calls/<uuid:call_id>/connection/ — confirm audio connected/reconnecting."""

    permission_classes = [IsSupabaseAuthenticated]

    def post(self, request: Request, call_id: uuid.UUID) -> Response:
        principal = request.user
        connected = bool(request.data.get("connected", True))
        try:
            with rls_user_atomic(principal.auth_user_id):
                res = update_call_connection_state(
                    call_id=call_id,
                    actor_auth_user_id=principal.auth_user_id,
                    connected=connected,
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_call_error(exc) from exc

        _dispatch_ws_events(res.get("ws_events") or [])
        if res.get("rejected"):
            raise PermissionDenied(res.get("error_detail") or "Call terminated.")
        return Response({"call": res["call"]}, status=status.HTTP_200_OK)


class LiveKitWebhookView(APIView):
    """POST /api/v1/webhooks/livekit/ — SHA-256 JWT-verified LiveKit Cloud webhook handler."""

    authentication_classes: list[Any] = []
    permission_classes: list[Any] = []

    def post(self, request: Request) -> Response:
        client_ip = (request.META.get("REMOTE_ADDR") or "unknown").strip()
        enforce_rate_limit(
            scope="livekit_webhook",
            actor=client_ip,
            limit=120,
            window_seconds=60,
        )
        raw_body = request.body.decode("utf-8", errors="strict")
        auth_header = (request.META.get("HTTP_AUTHORIZATION") or "").strip()

        try:
            res = process_livekit_webhook(raw_body=raw_body, auth_header=auth_header)
        except LiveKitUnavailableError as exc:
            raise CallServiceUnavailableAPIException(str(exc)) from exc
        except LiveKitError as exc:
            raise PermissionDenied(str(exc)) from exc

        _dispatch_ws_events(res.get("ws_events") or [])
        return Response(
            {
                "ok": True,
                "processed": res.get("processed", False),
                "duplicate": bool(res.get("duplicate", False)),
            },
            status=status.HTTP_200_OK,
        )


class GroupCallInitiateView(APIView):
    """POST /api/v1/groups/<uuid:group_id>/calls/ — start strict audio-only group call."""

    permission_classes = [IsSupabaseAuthenticated]

    def post(self, request: Request, group_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="group_call_initiate",
            actor=str(principal.auth_user_id),
            limit=12,
            window_seconds=60,
        )
        serializer = InitiateGroupAudioCallSerializer(data=request.data or {})
        serializer.is_valid(raise_exception=True)
        client_cid = serializer.validated_data.get("client_call_id", "")
        require_sframe = serializer.validated_data.get("require_sframe_e2ee")
        try:
            with rls_user_atomic(principal.auth_user_id):
                result = initiate_group_call(
                    caller_auth_user_id=principal.auth_user_id,
                    group_id=group_id,
                    client_call_id=client_cid,
                    require_sframe_e2ee=require_sframe,
                )
        except (
            DjangoPermissionDenied,
            DjangoValidationError,
            CallConflictError,
            LiveKitUnavailableError,
        ) as exc:
            raise _translate_call_error(exc) from exc

        _dispatch_ws_events(result.get("ws_events") or [])
        return Response(
            {"call": result["call"], "livekit": result["livekit"]},
            status=status.HTTP_201_CREATED if result.get("created") else status.HTTP_200_OK,
        )


class GroupCallActiveView(APIView):
    """GET /api/v1/groups/<uuid:group_id>/calls/active/"""

    permission_classes = [IsSupabaseAuthenticated]

    def get(self, request: Request, group_id: uuid.UUID) -> Response:
        principal = request.user
        try:
            with rls_user_atomic(principal.auth_user_id):
                res = get_active_group_call(
                    group_id=group_id, actor_auth_user_id=principal.auth_user_id
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_call_error(exc) from exc

        _dispatch_ws_events(res.get("ws_events") or [])
        return Response({"active_call": res["active_call"]}, status=status.HTTP_200_OK)


class GroupCallHistoryView(APIView):
    """GET /api/v1/groups/<uuid:group_id>/calls/history/"""

    permission_classes = [IsSupabaseAuthenticated]

    def get(self, request: Request, group_id: uuid.UUID) -> Response:
        principal = request.user
        cursor_before = (request.query_params.get("before") or "").strip() or None
        raw_limit = request.query_params.get("limit")
        try:
            limit = int(raw_limit) if raw_limit else 25
        except ValueError as exc:
            raise ValidationError({"limit": "Limit must be an integer."}) from exc

        try:
            with rls_user_atomic(principal.auth_user_id):
                payload = list_group_call_history(
                    group_id=group_id,
                    actor_auth_user_id=principal.auth_user_id,
                    cursor_before=cursor_before,
                    limit=limit,
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_call_error(exc) from exc

        return Response(payload, status=status.HTTP_200_OK)


class GroupCallJoinView(APIView):
    """POST /api/v1/groups/<uuid:group_id>/calls/<uuid:call_id>/join/"""

    permission_classes = [IsSupabaseAuthenticated]

    def post(
        self, request: Request, group_id: uuid.UUID, call_id: uuid.UUID
    ) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="group_call_action",
            actor=str(principal.auth_user_id),
            limit=30,
            window_seconds=60,
        )
        try:
            with rls_user_atomic(principal.auth_user_id):
                res = join_group_call(
                    group_id=group_id,
                    call_id=call_id,
                    actor_auth_user_id=principal.auth_user_id,
                )
        except (
            DjangoPermissionDenied,
            DjangoValidationError,
            CallConflictError,
            LiveKitUnavailableError,
        ) as exc:
            raise _translate_call_error(exc) from exc

        _dispatch_ws_events(res.get("ws_events") or [])
        if res.get("rejected"):
            if res.get("status_code") == 403:
                raise PermissionDenied(res.get("error_detail") or "Group call join denied.")
            raise ValidationError({"detail": res.get("error_detail") or "Group call unavailable."})
        return Response(
            {"call": res["call"], "livekit": res["livekit"]},
            status=status.HTTP_200_OK,
        )


class GroupCallDeclineView(APIView):
    """POST /api/v1/groups/<uuid:group_id>/calls/<uuid:call_id>/decline/"""

    permission_classes = [IsSupabaseAuthenticated]

    def post(
        self, request: Request, group_id: uuid.UUID, call_id: uuid.UUID
    ) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="group_call_action",
            actor=str(principal.auth_user_id),
            limit=30,
            window_seconds=60,
        )
        try:
            with rls_user_atomic(principal.auth_user_id):
                res = decline_group_call(
                    group_id=group_id,
                    call_id=call_id,
                    actor_auth_user_id=principal.auth_user_id,
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_call_error(exc) from exc

        _dispatch_ws_events(res.get("ws_events") or [])
        return Response({"call": res["call"]}, status=status.HTTP_200_OK)


class GroupCallLeaveView(APIView):
    """POST /api/v1/groups/<uuid:group_id>/calls/<uuid:call_id>/leave/"""

    permission_classes = [IsSupabaseAuthenticated]

    def post(
        self, request: Request, group_id: uuid.UUID, call_id: uuid.UUID
    ) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="group_call_action",
            actor=str(principal.auth_user_id),
            limit=30,
            window_seconds=60,
        )
        try:
            with rls_user_atomic(principal.auth_user_id):
                res = leave_group_call(
                    group_id=group_id,
                    call_id=call_id,
                    actor_auth_user_id=principal.auth_user_id,
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_call_error(exc) from exc

        _dispatch_ws_events(res.get("ws_events") or [])
        return Response({"call": res["call"]}, status=status.HTTP_200_OK)


class GroupCallEndView(APIView):
    """POST /api/v1/groups/<uuid:group_id>/calls/<uuid:call_id>/end/"""

    permission_classes = [IsSupabaseAuthenticated]

    def post(
        self, request: Request, group_id: uuid.UUID, call_id: uuid.UUID
    ) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="group_call_action",
            actor=str(principal.auth_user_id),
            limit=30,
            window_seconds=60,
        )
        serializer = EndAudioCallSerializer(data=request.data or {})
        serializer.is_valid(raise_exception=True)
        reason = serializer.validated_data.get("reason") or "hangup"
        try:
            with rls_user_atomic(principal.auth_user_id):
                res = end_group_call(
                    group_id=group_id,
                    call_id=call_id,
                    actor_auth_user_id=principal.auth_user_id,
                    reason=reason,
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_call_error(exc) from exc

        _dispatch_ws_events(res.get("ws_events") or [])
        return Response({"call": res["call"]}, status=status.HTTP_200_OK)


class GroupCallTokenView(APIView):
    """POST /api/v1/groups/<uuid:group_id>/calls/<uuid:call_id>/token/"""

    permission_classes = [IsSupabaseAuthenticated]

    def post(
        self, request: Request, group_id: uuid.UUID, call_id: uuid.UUID
    ) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="group_call_token",
            actor=str(principal.auth_user_id),
            limit=30,
            window_seconds=60,
        )
        try:
            with rls_user_atomic(principal.auth_user_id):
                res = mint_group_call_token(
                    group_id=group_id,
                    call_id=call_id,
                    actor_auth_user_id=principal.auth_user_id,
                )
        except (
            DjangoPermissionDenied,
            DjangoValidationError,
            LiveKitUnavailableError,
        ) as exc:
            raise _translate_call_error(exc) from exc

        _dispatch_ws_events(res.get("ws_events") or [])
        if res.get("rejected"):
            if res.get("status_code") == 403:
                raise PermissionDenied(res.get("error_detail") or "Group call access denied.")
            raise ValidationError({"detail": res.get("error_detail") or "Group call unavailable."})
        return Response(
            {"call": res["call"], "livekit": res["livekit"]},
            status=status.HTTP_200_OK,
        )


class GroupCallConnectionView(APIView):
    """POST /api/v1/groups/<uuid:group_id>/calls/<uuid:call_id>/connection/"""

    permission_classes = [IsSupabaseAuthenticated]

    def post(
        self, request: Request, group_id: uuid.UUID, call_id: uuid.UUID
    ) -> Response:
        principal = request.user
        connected = bool(request.data.get("connected", True))
        try:
            with rls_user_atomic(principal.auth_user_id):
                res = update_group_call_connection(
                    group_id=group_id,
                    call_id=call_id,
                    actor_auth_user_id=principal.auth_user_id,
                    connected=connected,
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_call_error(exc) from exc

        _dispatch_ws_events(res.get("ws_events") or [])
        if res.get("rejected"):
            raise PermissionDenied(res.get("error_detail") or "Group call access revoked.")
        return Response({"call": res["call"]}, status=status.HTTP_200_OK)
