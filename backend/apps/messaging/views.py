"""REST API views for Phase 05 direct 1:1 conversations, history, and message operations."""

from __future__ import annotations

import uuid

from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import status
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.db_context import rls_user_atomic
from apps.common.pagination import SafePageNumberPagination
from apps.common.permissions import IsSupabaseAuthenticated
from apps.common.rate_limit import enforce_rate_limit
from apps.e2ee.services import E2eeConflictError
from apps.e2ee.views import E2eeConflictAPIException, resolve_optional_device_id
from apps.messaging.realtime import (
    clear_typing_state_in_redis,
    conversation_group_name,
    dispatch_group_event_sync,
    user_group_name,
)
from apps.messaging.serializers import (
    ConversationPreferencesSerializer,
    CreateDirectConversationSerializer,
    DeleteMessageSerializer,
    EditMessageSerializer,
    ForwardMessageSerializer,
    ReactionMutationSerializer,
    SendMessageSerializer,
    SequenceAckSerializer,
)
from apps.messaging.services import (
    acknowledge_delivery,
    acknowledge_read,
    build_message_event_bundle,
    create_or_get_direct_conversation,
    delete_direct_message,
    edit_direct_message,
    forward_direct_message,
    get_conversation_detail_for_user,
    list_conversation_messages,
    list_conversations_for_user,
    send_direct_message,
    toggle_or_set_reaction,
    update_conversation_preferences,
    verify_recipient_authorization_token,
)


def _translate_domain_errors(exc: Exception) -> Exception:
    if isinstance(exc, E2eeConflictError):
        return E2eeConflictAPIException(
            detail={"code": exc.code, "message": str(exc), "detail": str(exc), **exc.payload}
        )
    if isinstance(exc, DjangoPermissionDenied):
        return PermissionDenied(str(exc))
    if isinstance(exc, DjangoValidationError):
        detail = exc.messages if hasattr(exc, "messages") else [str(exc)]
        return ValidationError(detail[0] if len(detail) == 1 else detail)
    return exc


class DirectConversationListCreateView(APIView):
    """GET / POST /api/v1/conversations/ strictly for authorized 1:1 conversations."""

    permission_classes = [IsSupabaseAuthenticated]

    def get(self, request: Request) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="conv_list",
            actor=str(principal.auth_user_id),
            limit=120,
            window_seconds=60,
        )
        inbox_filter = (request.query_params.get("filter") or "all").strip().lower()
        if inbox_filter not in {"all", "pinned", "archived"}:
            raise ValidationError("Filter must be one of: all, pinned, archived.")
        search_query = (request.query_params.get("q") or "").strip()[:64]

        with rls_user_atomic(principal.auth_user_id):
            items = list_conversations_for_user(
                user_auth_user_id=principal.auth_user_id,
                inbox_filter=inbox_filter,
                search_query=search_query,
            )

        paginator = SafePageNumberPagination()
        page = paginator.paginate_queryset(items, request, view=self)
        return paginator.get_paginated_response(page)

    def post(self, request: Request) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="conv_create",
            actor=str(principal.auth_user_id),
            limit=30,
            window_seconds=60,
        )
        serializer = CreateDirectConversationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        token = serializer.validated_data["recipient_token"]

        try:
            with rls_user_atomic(principal.auth_user_id):
                recipient_id = verify_recipient_authorization_token(
                    actor_auth_user_id=principal.auth_user_id,
                    token=token,
                )
                conv, created = create_or_get_direct_conversation(
                    actor_auth_user_id=principal.auth_user_id,
                    recipient_auth_user_id=recipient_id,
                )
                detail = get_conversation_detail_for_user(
                    conversation_id=conv.id,
                    user_auth_user_id=principal.auth_user_id,
                )
                low_uid = conv.participant_low_auth_id
                high_uid = conv.participant_high_auth_id
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_domain_errors(exc) from exc

        if created:
            for participant_uid in (low_uid, high_uid):
                dispatch_group_event_sync(
                    user_group_name(participant_uid),
                    {
                        "type": "conversation.updated",
                        "conversation_id": detail["id"],
                        "reason": "conversation_created",
                    },
                )

        return Response(
            detail,
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )


class DirectConversationDetailView(APIView):
    """GET /api/v1/conversations/<conversation_id>/"""

    permission_classes = [IsSupabaseAuthenticated]

    def get(self, request: Request, conversation_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="conv_detail",
            actor=str(principal.auth_user_id),
            limit=120,
            window_seconds=60,
        )
        try:
            with rls_user_atomic(principal.auth_user_id):
                detail = get_conversation_detail_for_user(
                    conversation_id=conversation_id,
                    user_auth_user_id=principal.auth_user_id,
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_domain_errors(exc) from exc
        return Response(detail, status=status.HTTP_200_OK)


class DirectConversationPreferencesView(APIView):
    """PATCH /api/v1/conversations/<conversation_id>/preferences/"""

    permission_classes = [IsSupabaseAuthenticated]

    def patch(self, request: Request, conversation_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="conv_prefs",
            actor=str(principal.auth_user_id),
            limit=60,
            window_seconds=60,
        )
        serializer = ConversationPreferencesSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        v = serializer.validated_data

        try:
            with rls_user_atomic(principal.auth_user_id):
                updated = update_conversation_preferences(
                    conversation_id=conversation_id,
                    user_auth_user_id=principal.auth_user_id,
                    is_pinned=v.get("is_pinned"),
                    is_archived=v.get("is_archived"),
                    muted_until=v.get("muted_until"),
                    clear_mute=bool(v.get("clear_mute", False)),
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_domain_errors(exc) from exc

        dispatch_group_event_sync(
            user_group_name(principal.auth_user_id),
            {
                "type": "conversation.updated",
                "conversation_id": str(conversation_id),
                "reason": "preferences_updated",
                "conversation": updated,
            },
        )
        return Response(updated, status=status.HTTP_200_OK)


class ConversationMessagesView(APIView):
    """GET (cursor paginated) / POST (idempotent send) /api/v1/conversations/<id>/messages/"""

    permission_classes = [IsSupabaseAuthenticated]

    def get(self, request: Request, conversation_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="msg_history",
            actor=str(principal.auth_user_id),
            limit=180,
            window_seconds=60,
        )
        raw_before = request.query_params.get("before_seq")
        raw_after = request.query_params.get("after_seq")
        raw_limit = request.query_params.get("limit", "50")

        if raw_before is not None and raw_after is not None:
            raise ValidationError("Provide either 'before_seq' or 'after_seq', not both.")

        try:
            before_seq = int(raw_before) if raw_before is not None else None
            after_seq = int(raw_after) if raw_after is not None else None
            limit = int(raw_limit)
        except ValueError as exc:
            raise ValidationError("Cursor and limit query parameters must be integers.") from exc

        if (before_seq is not None and before_seq < 0) or (after_seq is not None and after_seq < 0):
            raise ValidationError("Sequence cursor cannot be negative.")

        try:
            with rls_user_atomic(principal.auth_user_id):
                payload = list_conversation_messages(
                    conversation_id=conversation_id,
                    user_auth_user_id=principal.auth_user_id,
                    before_seq=before_seq,
                    after_seq=after_seq,
                    limit=limit,
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_domain_errors(exc) from exc

        return Response(payload, status=status.HTTP_200_OK)

    def post(self, request: Request, conversation_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="msg_send",
            actor=str(principal.auth_user_id),
            limit=60,
            window_seconds=60,
        )
        serializer = SendMessageSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        v = serializer.validated_data
        sender_device_id = resolve_optional_device_id(request, v.get("sender_device_id"))

        try:
            with rls_user_atomic(principal.auth_user_id):
                msg, created, self_cp, peer_cp = send_direct_message(
                    conversation_id=conversation_id,
                    sender_auth_user_id=principal.auth_user_id,
                    content=v.get("content", ""),
                    client_message_id=v.get("client_message_id"),
                    reply_to_message_id=v.get("reply_to_message_id"),
                    attachment_ids=v.get("attachment_ids") or [],
                    is_forwarded=bool(v.get("is_forwarded", False)),
                    encryption_version=int(v.get("encryption_version") or 0),
                    mls_epoch=v.get("mls_epoch"),
                    sender_device_id=sender_device_id,
                    ciphertext_b64=v.get("ciphertext_b64", ""),
                    session_reference=principal.session_reference or "",
                )
                bundle = build_message_event_bundle(
                    message=msg,
                    viewer_auth_user_id=principal.auth_user_id,
                    self_cp=self_cp,
                    peer_cp=peer_cp,
                )
        except (E2eeConflictError, DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_domain_errors(exc) from exc

        response_msg = bundle["viewer_msg"]
        neutral_msg = bundle["neutral_msg"]

        if created:
            if clear_typing_state_in_redis(
                conversation_id=str(conversation_id),
                user_auth_user_id=str(principal.auth_user_id),
            ):
                dispatch_group_event_sync(
                    conversation_group_name(conversation_id),
                    {
                        "type": "typing.stopped",
                        "conversation_id": str(conversation_id),
                        "participant_id": bundle["self_participant_id"],
                    },
                )
            dispatch_group_event_sync(
                user_group_name(principal.auth_user_id),
                {
                    "type": "message.sent",
                    "conversation_id": str(conversation_id),
                    "client_message_id": response_msg["client_message_id"],
                    "message": response_msg,
                },
            )
            dispatch_group_event_sync(
                conversation_group_name(conversation_id),
                {
                    "type": "message.created",
                    "conversation_id": str(conversation_id),
                    "sender_participant_id": bundle["self_participant_id"],
                    "message": neutral_msg,
                },
            )

        return Response(
            response_msg,
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )


class ConversationDeliveredView(APIView):
    """POST /api/v1/conversations/<conversation_id>/delivered/"""

    permission_classes = [IsSupabaseAuthenticated]

    def post(self, request: Request, conversation_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="msg_receipt",
            actor=str(principal.auth_user_id),
            limit=120,
            window_seconds=60,
        )
        serializer = SequenceAckSerializer(data=request.data or {})
        serializer.is_valid(raise_exception=True)

        try:
            with rls_user_atomic(principal.auth_user_id):
                result = acknowledge_delivery(
                    conversation_id=conversation_id,
                    recipient_auth_user_id=principal.auth_user_id,
                    up_to_seq=serializer.validated_data.get("up_to_seq"),
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_domain_errors(exc) from exc

        if result.get("changed"):
            dispatch_group_event_sync(
                conversation_group_name(conversation_id),
                {
                    "type": "message.delivered",
                    "conversation_id": str(conversation_id),
                    "recipient_participant_id": result["recipient_participant_id"],
                    "up_to_seq": result["up_to_seq"],
                    "delivered_at": result["delivered_at"],
                },
            )
        return Response(result, status=status.HTTP_200_OK)


class ConversationReadView(APIView):
    """POST /api/v1/conversations/<conversation_id>/read/"""

    permission_classes = [IsSupabaseAuthenticated]

    def post(self, request: Request, conversation_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="msg_receipt",
            actor=str(principal.auth_user_id),
            limit=120,
            window_seconds=60,
        )
        serializer = SequenceAckSerializer(data=request.data or {})
        serializer.is_valid(raise_exception=True)

        try:
            with rls_user_atomic(principal.auth_user_id):
                result = acknowledge_read(
                    conversation_id=conversation_id,
                    reader_auth_user_id=principal.auth_user_id,
                    up_to_seq=serializer.validated_data.get("up_to_seq"),
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_domain_errors(exc) from exc

        if result.get("changed"):
            dispatch_group_event_sync(
                user_group_name(principal.auth_user_id),
                {
                    "type": "conversation.updated",
                    "conversation_id": str(conversation_id),
                    "reason": "unread_cleared",
                    "unread_count": result["unread_count"],
                    "last_read_seq": result["up_to_seq"],
                },
            )
        if result.get("broadcast_peer"):
            dispatch_group_event_sync(
                conversation_group_name(conversation_id),
                {
                    "type": "message.read",
                    "conversation_id": str(conversation_id),
                    "reader_participant_id": result["reader_participant_id"],
                    "up_to_seq": result["up_to_seq"],
                    "seen_at": result["seen_at"],
                },
            )
        return Response(result, status=status.HTTP_200_OK)


class MessageEditView(APIView):
    """PATCH /api/v1/messages/<message_id>/"""

    permission_classes = [IsSupabaseAuthenticated]

    def patch(self, request: Request, message_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="msg_edit",
            actor=str(principal.auth_user_id),
            limit=60,
            window_seconds=60,
        )
        serializer = EditMessageSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        v = serializer.validated_data
        sender_device_id = resolve_optional_device_id(request, v.get("sender_device_id"))

        try:
            with rls_user_atomic(principal.auth_user_id):
                msg, self_cp, peer_cp = edit_direct_message(
                    message_id=message_id,
                    actor_auth_user_id=principal.auth_user_id,
                    content=v.get("content", ""),
                    encryption_version=int(v.get("encryption_version") or 0),
                    mls_epoch=v.get("mls_epoch"),
                    sender_device_id=sender_device_id,
                    ciphertext_b64=v.get("ciphertext_b64", ""),
                )
                bundle = build_message_event_bundle(
                    message=msg,
                    viewer_auth_user_id=principal.auth_user_id,
                    self_cp=self_cp,
                    peer_cp=peer_cp,
                )
        except (E2eeConflictError, DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_domain_errors(exc) from exc

        dispatch_group_event_sync(
            conversation_group_name(msg.conversation_id),
            {
                "type": "message.updated",
                "conversation_id": bundle["conversation_id"],
                "sender_participant_id": bundle["self_participant_id"],
                "message": bundle["neutral_msg"],
            },
        )
        return Response(bundle["viewer_msg"], status=status.HTTP_200_OK)


class MessageDeleteView(APIView):
    """POST /api/v1/messages/<message_id>/delete/ (supports 'me' and 'everyone' scopes)."""

    permission_classes = [IsSupabaseAuthenticated]

    def post(self, request: Request, message_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="msg_delete",
            actor=str(principal.auth_user_id),
            limit=60,
            window_seconds=60,
        )
        serializer = DeleteMessageSerializer(data=request.data or {})
        serializer.is_valid(raise_exception=True)

        try:
            with rls_user_atomic(principal.auth_user_id):
                msg, scope, self_cp, _peer_cp = delete_direct_message(
                    message_id=message_id,
                    actor_auth_user_id=principal.auth_user_id,
                    scope=serializer.validated_data["scope"],
                )
                deleted_at_iso = (
                    msg.deleted_for_everyone_at.isoformat() if msg.deleted_for_everyone_at else None
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_domain_errors(exc) from exc

        if scope == "me":
            dispatch_group_event_sync(
                user_group_name(principal.auth_user_id),
                {
                    "type": "message.deleted",
                    "conversation_id": str(msg.conversation_id),
                    "message_id": str(msg.id),
                    "seq_num": msg.seq_num,
                    "scope": "me",
                    "deleted_at": None,
                },
            )
        else:
            dispatch_group_event_sync(
                conversation_group_name(msg.conversation_id),
                {
                    "type": "message.deleted",
                    "conversation_id": str(msg.conversation_id),
                    "message_id": str(msg.id),
                    "seq_num": msg.seq_num,
                    "scope": "everyone",
                    "deleted_by_participant_id": str(self_cp.id),
                    "deleted_at": deleted_at_iso,
                },
            )

        return Response(
            {
                "id": str(msg.id),
                "conversation_id": str(msg.conversation_id),
                "scope": scope,
                "is_deleted": scope == "everyone",
                "deleted_at": deleted_at_iso,
            },
            status=status.HTTP_200_OK,
        )


class MessageForwardView(APIView):
    """POST /api/v1/messages/<message_id>/forward/"""

    permission_classes = [IsSupabaseAuthenticated]

    def post(self, request: Request, message_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="msg_send",
            actor=str(principal.auth_user_id),
            limit=60,
            window_seconds=60,
        )
        serializer = ForwardMessageSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        v = serializer.validated_data

        try:
            with rls_user_atomic(principal.auth_user_id):
                msg, created, self_cp, peer_cp = forward_direct_message(
                    source_message_id=message_id,
                    target_conversation_id=v["target_conversation_id"],
                    actor_auth_user_id=principal.auth_user_id,
                    client_message_id=v.get("client_message_id"),
                    session_reference=principal.session_reference or "",
                )
                bundle = build_message_event_bundle(
                    message=msg,
                    viewer_auth_user_id=principal.auth_user_id,
                    self_cp=self_cp,
                    peer_cp=peer_cp,
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_domain_errors(exc) from exc

        response_msg = bundle["viewer_msg"]
        if created:
            dispatch_group_event_sync(
                user_group_name(principal.auth_user_id),
                {
                    "type": "message.sent",
                    "conversation_id": bundle["conversation_id"],
                    "client_message_id": response_msg["client_message_id"],
                    "message": response_msg,
                },
            )
            dispatch_group_event_sync(
                conversation_group_name(msg.conversation_id),
                {
                    "type": "message.created",
                    "conversation_id": bundle["conversation_id"],
                    "sender_participant_id": bundle["self_participant_id"],
                    "message": bundle["neutral_msg"],
                },
            )
        return Response(
            response_msg,
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )


class MessageReactionView(APIView):
    """POST / DELETE /api/v1/messages/<message_id>/reactions/"""

    permission_classes = [IsSupabaseAuthenticated]

    def _mutate(
        self,
        request: Request,
        message_id: uuid.UUID,
        emoji: str | None,
    ) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="msg_react",
            actor=str(principal.auth_user_id),
            limit=120,
            window_seconds=60,
        )
        try:
            with rls_user_atomic(principal.auth_user_id):
                msg, action, active_emoji, self_cp, peer_cp = toggle_or_set_reaction(
                    message_id=message_id,
                    actor_auth_user_id=principal.auth_user_id,
                    emoji=emoji,
                )
                bundle = build_message_event_bundle(
                    message=msg,
                    viewer_auth_user_id=principal.auth_user_id,
                    self_cp=self_cp,
                    peer_cp=peer_cp,
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_domain_errors(exc) from exc

        dispatch_group_event_sync(
            conversation_group_name(msg.conversation_id),
            {
                "type": "message.reaction.updated",
                "conversation_id": bundle["conversation_id"],
                "message_id": str(msg.id),
                "actor_participant_id": bundle["self_participant_id"],
                "action": action,
                "emoji": active_emoji,
                "reactions": bundle["neutral_msg"]["reactions"],
            },
        )
        return Response(
            {
                "message_id": str(msg.id),
                "action": action,
                "emoji": active_emoji,
                "reactions": bundle["viewer_msg"]["reactions"],
            },
            status=status.HTTP_200_OK,
        )

    def post(self, request: Request, message_id: uuid.UUID) -> Response:
        serializer = ReactionMutationSerializer(data=request.data or {})
        serializer.is_valid(raise_exception=True)
        return self._mutate(request, message_id, serializer.validated_data.get("emoji"))

    def delete(self, request: Request, message_id: uuid.UUID) -> Response:
        return self._mutate(request, message_id, None)
