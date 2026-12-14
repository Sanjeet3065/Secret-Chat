"""REST API views for Phase 06 group management, privacy-strict rosters, invitations & messaging."""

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
from apps.groups.serializers import (
    AddGroupMembersSerializer,
    CreateGroupInvitationSerializer,
    CreateGroupSerializer,
    GroupJoinRequestCreateSerializer,
    LeaveGroupSerializer,
    RedeemGroupInvitationSerializer,
    TransferGroupAdminSerializer,
    UpdateGroupSerializer,
)
from apps.groups.services import (
    acknowledge_group_delivery,
    acknowledge_group_read,
    add_members_to_group,
    build_group_message_event_bundle,
    clear_group_typing_in_redis,
    create_group,
    create_group_invitation,
    create_group_join_request,
    decline_direct_group_invitation,
    delete_group,
    delete_group_message,
    edit_group_message,
    get_admin_group_members,
    get_group_detail_for_user,
    get_ordinary_group_roster,
    group_ws_channel_name,
    leave_group,
    list_group_invitations,
    list_group_join_requests,
    list_group_messages,
    list_groups_for_user,
    list_pending_direct_group_invites,
    redeem_group_invitation,
    remove_group_member,
    review_group_join_request,
    revoke_group_invitation,
    send_group_message,
    toggle_or_set_group_reaction,
    transfer_group_admin,
    update_group_details,
    update_group_preferences,
)
from apps.messaging.realtime import dispatch_group_event_sync, user_group_name
from apps.messaging.serializers import (
    ConversationPreferencesSerializer,
    DeleteMessageSerializer,
    EditMessageSerializer,
    ReactionMutationSerializer,
    SendMessageSerializer,
    SequenceAckSerializer,
)


def _translate_error(exc: Exception) -> Exception:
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


def _broadcast_roster_update(group_id: uuid.UUID, actor_auth_user_id: uuid.UUID) -> None:
    try:
        with rls_user_atomic(actor_auth_user_id):
            roster = get_ordinary_group_roster(
                group_id=group_id,
                user_auth_user_id=actor_auth_user_id,
            )
    except Exception:  # noqa: BLE001
        return
    dispatch_group_event_sync(
        group_ws_channel_name(group_id),
        {
            "type": "group.roster.sync",
            "group_id": str(group_id),
            "members": roster["members"],
        },
    )


class GroupListCreateView(APIView):
    """GET / POST /api/v1/groups/"""

    permission_classes = [IsSupabaseAuthenticated]

    def get(self, request: Request) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="grp_list", actor=str(principal.auth_user_id), limit=120, window_seconds=60
        )
        inbox_filter = (request.query_params.get("filter") or "all").strip().lower()
        if inbox_filter not in {"all", "pinned", "archived"}:
            raise ValidationError("Filter must be one of: all, pinned, archived.")
        q = (request.query_params.get("q") or "").strip()[:64]
        with rls_user_atomic(principal.auth_user_id):
            items = list_groups_for_user(
                user_auth_user_id=principal.auth_user_id,
                inbox_filter=inbox_filter,
                search_query=q,
            )
        paginator = SafePageNumberPagination()
        page = paginator.paginate_queryset(items, request, view=self)
        return paginator.get_paginated_response(page)

    def post(self, request: Request) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="grp_create", actor=str(principal.auth_user_id), limit=15, window_seconds=60
        )
        serializer = CreateGroupSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        v = serializer.validated_data
        try:
            with rls_user_atomic(principal.auth_user_id):
                detail, outcome = create_group(
                    creator_auth_user_id=principal.auth_user_id,
                    name=v["name"],
                    description=v.get("description", ""),
                    member_contact_ids=v.get("member_contact_ids") or [],
                    who_can_add_members=v.get("who_can_add_members", "admins"),
                    who_can_edit_info=v.get("who_can_edit_info", "admins"),
                    join_approval_required=v.get("join_approval_required", True),
                    invite_links_enabled=v.get("invite_links_enabled", False),
                    max_members=v.get("max_members"),
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc

        dispatch_group_event_sync(
            user_group_name(principal.auth_user_id),
            {
                "type": "group.updated",
                "group_id": detail["id"],
                "reason": "group_created",
            },
        )
        return Response({"group": detail, **outcome}, status=status.HTTP_201_CREATED)


class GroupDetailUpdateDeleteView(APIView):
    """GET / PATCH / DELETE /api/v1/groups/<uuid:group_id>/"""

    permission_classes = [IsSupabaseAuthenticated]

    def get(self, request: Request, group_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="grp_detail", actor=str(principal.auth_user_id), limit=120, window_seconds=60
        )
        try:
            with rls_user_atomic(principal.auth_user_id):
                detail = get_group_detail_for_user(
                    group_id=group_id,
                    user_auth_user_id=principal.auth_user_id,
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc
        return Response(detail, status=status.HTTP_200_OK)

    def patch(self, request: Request, group_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="grp_update", actor=str(principal.auth_user_id), limit=60, window_seconds=60
        )
        serializer = UpdateGroupSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        v = serializer.validated_data
        try:
            with rls_user_atomic(principal.auth_user_id):
                updated = update_group_details(
                    group_id=group_id,
                    actor_auth_user_id=principal.auth_user_id,
                    name=v.get("name"),
                    description=v.get("description"),
                    who_can_add_members=v.get("who_can_add_members"),
                    who_can_edit_info=v.get("who_can_edit_info"),
                    join_approval_required=v.get("join_approval_required"),
                    invite_links_enabled=v.get("invite_links_enabled"),
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc

        dispatch_group_event_sync(
            group_ws_channel_name(group_id),
            {"type": "group.updated", "group_id": str(group_id), "reason": "settings_updated"},
        )
        return Response(updated, status=status.HTTP_200_OK)

    def delete(self, request: Request, group_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="grp_delete", actor=str(principal.auth_user_id), limit=20, window_seconds=60
        )
        try:
            with rls_user_atomic(principal.auth_user_id):
                result = delete_group(group_id=group_id, actor_auth_user_id=principal.auth_user_id)
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc

        call_ws_events = result.pop("call_ws_events", None) or []
        for ev in call_ws_events:
            target_uid = ev.get("target_auth_user_id")
            ev_payload = ev.get("payload")
            if target_uid and isinstance(ev_payload, dict):
                dispatch_group_event_sync(user_group_name(target_uid), ev_payload)
        dispatch_group_event_sync(
            group_ws_channel_name(group_id),
            {"type": "group.updated", "group_id": str(group_id), "reason": "group_deleted"},
        )
        return Response(result, status=status.HTTP_200_OK)


class GroupPreferencesView(APIView):
    """PATCH /api/v1/groups/<uuid:group_id>/preferences/"""

    permission_classes = [IsSupabaseAuthenticated]

    def patch(self, request: Request, group_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="grp_prefs", actor=str(principal.auth_user_id), limit=60, window_seconds=60
        )
        serializer = ConversationPreferencesSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        v = serializer.validated_data
        try:
            with rls_user_atomic(principal.auth_user_id):
                updated = update_group_preferences(
                    group_id=group_id,
                    actor_auth_user_id=principal.auth_user_id,
                    is_pinned=v.get("is_pinned"),
                    is_archived=v.get("is_archived"),
                    muted_until=v.get("muted_until"),
                    clear_mute=bool(v.get("clear_mute", False)),
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc

        dispatch_group_event_sync(
            user_group_name(principal.auth_user_id),
            {
                "type": "group.updated",
                "group_id": str(group_id),
                "reason": "preferences_updated",
                "group": updated,
            },
        )
        return Response(updated, status=status.HTTP_200_OK)


class GroupMembersView(APIView):
    """
    GET / POST /api/v1/groups/<uuid:group_id>/members/
    GET returns STRICTLY alphabetical display_name list ONLY (`members: [{ display_name }]`).
    """

    permission_classes = [IsSupabaseAuthenticated]

    def get(self, request: Request, group_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="grp_roster", actor=str(principal.auth_user_id), limit=120, window_seconds=60
        )
        try:
            with rls_user_atomic(principal.auth_user_id):
                roster = get_ordinary_group_roster(
                    group_id=group_id,
                    user_auth_user_id=principal.auth_user_id,
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc
        return Response(roster, status=status.HTTP_200_OK)

    def post(self, request: Request, group_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="grp_members_add", actor=str(principal.auth_user_id), limit=30, window_seconds=60
        )
        serializer = AddGroupMembersSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            with rls_user_atomic(principal.auth_user_id):
                result = add_members_to_group(
                    group_id=group_id,
                    actor_auth_user_id=principal.auth_user_id,
                    contact_ids=serializer.validated_data["contact_ids"],
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc

        if result.get("added_count", 0) > 0:
            dispatch_group_event_sync(
                group_ws_channel_name(group_id),
                {
                    "type": "group.member.added",
                    "group_id": str(group_id),
                    "added_count": result["added_count"],
                },
            )
            if result.get("e2ee_rekey_required"):
                dispatch_group_event_sync(
                    group_ws_channel_name(group_id),
                    {
                        "type": "e2ee.rekey_required",
                        "target_type": "group",
                        "target_id": str(group_id),
                        "group_id": str(group_id),
                        "reason": "member_added",
                    },
                )
            _broadcast_roster_update(group_id, principal.auth_user_id)
        return Response(result, status=status.HTTP_200_OK)


class GroupAdminMembersView(APIView):
    """GET /api/v1/groups/<uuid:group_id>/admin/members/ — strictly admin-only."""

    permission_classes = [IsSupabaseAuthenticated]

    def get(self, request: Request, group_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="grp_admin_roster", actor=str(principal.auth_user_id), limit=60, window_seconds=60
        )
        try:
            with rls_user_atomic(principal.auth_user_id):
                items = get_admin_group_members(
                    group_id=group_id,
                    admin_auth_user_id=principal.auth_user_id,
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc
        return Response({"group_id": str(group_id), "members": items}, status=status.HTTP_200_OK)


class GroupMemberDeleteView(APIView):
    """DELETE /api/v1/groups/<uuid:group_id>/members/<uuid:participant_id>/"""

    permission_classes = [IsSupabaseAuthenticated]

    def delete(self, request: Request, group_id: uuid.UUID, participant_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="grp_members_remove",
            actor=str(principal.auth_user_id),
            limit=30,
            window_seconds=60,
        )
        try:
            with rls_user_atomic(principal.auth_user_id):
                result = remove_group_member(
                    group_id=group_id,
                    actor_auth_user_id=principal.auth_user_id,
                    target_participant_id=participant_id,
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc

        call_ws_events = result.pop("call_ws_events", None) or []
        for ev in call_ws_events:
            target_uid = ev.get("target_auth_user_id")
            ev_payload = ev.get("payload")
            if target_uid and isinstance(ev_payload, dict):
                dispatch_group_event_sync(user_group_name(target_uid), ev_payload)
        removed_uid = result.pop("removed_auth_user_id", None)
        if removed_uid is not None:
            dispatch_group_event_sync(
                user_group_name(removed_uid),
                {"type": "group.member.removed", "group_id": str(group_id), "self_removed": True},
            )
        if not result.get("group_deleted"):
            if result.get("left"):
                dispatch_group_event_sync(
                    group_ws_channel_name(group_id),
                    {"type": "group.member.left", "group_id": str(group_id)},
                )
            else:
                dispatch_group_event_sync(
                    group_ws_channel_name(group_id),
                    {"type": "group.member.removed", "group_id": str(group_id)},
                )
                if result.get("e2ee_rekey_required"):
                    dispatch_group_event_sync(
                        group_ws_channel_name(group_id),
                        {
                            "type": "e2ee.rekey_required",
                            "target_type": "group",
                            "target_id": str(group_id),
                            "group_id": str(group_id),
                            "reason": "member_removed",
                        },
                    )
                _broadcast_roster_update(group_id, principal.auth_user_id)
        return Response(result, status=status.HTTP_200_OK)


class GroupLeaveView(APIView):
    """POST /api/v1/groups/<uuid:group_id>/leave/"""

    permission_classes = [IsSupabaseAuthenticated]

    def post(self, request: Request, group_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="grp_leave", actor=str(principal.auth_user_id), limit=20, window_seconds=60
        )
        serializer = LeaveGroupSerializer(data=request.data or {})
        serializer.is_valid(raise_exception=True)
        try:
            with rls_user_atomic(principal.auth_user_id):
                result = leave_group(
                    group_id=group_id,
                    actor_auth_user_id=principal.auth_user_id,
                    new_admin_participant_id=serializer.validated_data.get(
                        "new_admin_participant_id"
                    ),
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc

        call_ws_events = result.pop("call_ws_events", None) or []
        for ev in call_ws_events:
            target_uid = ev.get("target_auth_user_id")
            ev_payload = ev.get("payload")
            if target_uid and isinstance(ev_payload, dict):
                dispatch_group_event_sync(user_group_name(target_uid), ev_payload)
        result.pop("removed_auth_user_id", None)
        dispatch_group_event_sync(
            user_group_name(principal.auth_user_id),
            {"type": "group.member.removed", "group_id": str(group_id), "self_removed": True},
        )
        if not result.get("group_deleted"):
            dispatch_group_event_sync(
                group_ws_channel_name(group_id),
                {"type": "group.member.left", "group_id": str(group_id)},
            )
            if result.get("e2ee_rekey_required"):
                dispatch_group_event_sync(
                    group_ws_channel_name(group_id),
                    {
                        "type": "e2ee.rekey_required",
                        "target_type": "group",
                        "target_id": str(group_id),
                        "group_id": str(group_id),
                        "reason": "member_left",
                    },
                )
            if result.get("admin_changed"):
                dispatch_group_event_sync(
                    group_ws_channel_name(group_id),
                    {"type": "group.admin.changed", "group_id": str(group_id)},
                )
        return Response(result, status=status.HTTP_200_OK)


class GroupTransferAdminView(APIView):
    """POST /api/v1/groups/<uuid:group_id>/transfer-admin/"""

    permission_classes = [IsSupabaseAuthenticated]

    def post(self, request: Request, group_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="grp_admin_transfer",
            actor=str(principal.auth_user_id),
            limit=20,
            window_seconds=60,
        )
        serializer = TransferGroupAdminSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        v = serializer.validated_data
        try:
            with rls_user_atomic(principal.auth_user_id):
                res = transfer_group_admin(
                    group_id=group_id,
                    actor_auth_user_id=principal.auth_user_id,
                    target_participant_id=v["target_participant_id"],
                    demote_self=v.get("demote_self", True),
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc

        dispatch_group_event_sync(
            group_ws_channel_name(group_id),
            {"type": "group.admin.changed", "group_id": str(group_id)},
        )
        return Response(res, status=status.HTTP_200_OK)


class GroupInvitationListCreateView(APIView):
    """GET / POST /api/v1/groups/<uuid:group_id>/invitations/"""

    permission_classes = [IsSupabaseAuthenticated]

    def get(self, request: Request, group_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="grp_inv_list", actor=str(principal.auth_user_id), limit=60, window_seconds=60
        )
        try:
            with rls_user_atomic(principal.auth_user_id):
                items = list_group_invitations(
                    group_id=group_id,
                    admin_auth_user_id=principal.auth_user_id,
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc
        return Response({"results": items}, status=status.HTTP_200_OK)

    def post(self, request: Request, group_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="grp_inv_create", actor=str(principal.auth_user_id), limit=20, window_seconds=60
        )
        serializer = CreateGroupInvitationSerializer(data=request.data or {})
        serializer.is_valid(raise_exception=True)
        v = serializer.validated_data
        try:
            with rls_user_atomic(principal.auth_user_id):
                created = create_group_invitation(
                    group_id=group_id,
                    actor_auth_user_id=principal.auth_user_id,
                    invite_type=v.get("invite_type", "link"),
                    max_uses=v.get("max_uses", 10),
                    expires_in_hours=v.get("expires_in_hours", 72),
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc
        return Response(created, status=status.HTTP_201_CREATED)


class GroupInvitationRevokeView(APIView):
    """DELETE /api/v1/groups/<uuid:group_id>/invitations/<uuid:invitation_id>/"""

    permission_classes = [IsSupabaseAuthenticated]

    def delete(
        self,
        request: Request,
        group_id: uuid.UUID,
        invitation_id: uuid.UUID,
    ) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="grp_inv_revoke", actor=str(principal.auth_user_id), limit=30, window_seconds=60
        )
        try:
            with rls_user_atomic(principal.auth_user_id):
                revoked = revoke_group_invitation(
                    group_id=group_id,
                    admin_auth_user_id=principal.auth_user_id,
                    invitation_id=invitation_id,
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc
        return Response(revoked, status=status.HTTP_200_OK)


class PendingDirectGroupInvitesView(APIView):
    """GET /api/v1/groups/invitations/pending/"""

    permission_classes = [IsSupabaseAuthenticated]

    def get(self, request: Request) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="grp_inv_pending", actor=str(principal.auth_user_id), limit=60, window_seconds=60
        )
        with rls_user_atomic(principal.auth_user_id):
            items = list_pending_direct_group_invites(user_auth_user_id=principal.auth_user_id)
        return Response({"results": items}, status=status.HTTP_200_OK)


class GroupInvitationDeclineView(APIView):
    """POST /api/v1/groups/invitations/<uuid:invitation_id>/decline/"""

    permission_classes = [IsSupabaseAuthenticated]

    def post(self, request: Request, invitation_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="grp_inv_decline", actor=str(principal.auth_user_id), limit=30, window_seconds=60
        )
        try:
            with rls_user_atomic(principal.auth_user_id):
                res = decline_direct_group_invitation(
                    actor_auth_user_id=principal.auth_user_id,
                    invitation_id=invitation_id,
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc
        return Response(res, status=status.HTTP_200_OK)


class GroupInvitationRedeemView(APIView):
    """POST /api/v1/groups/invitations/redeem/"""

    permission_classes = [IsSupabaseAuthenticated]

    def post(self, request: Request) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="grp_inv_redeem", actor=str(principal.auth_user_id), limit=10, window_seconds=60
        )
        serializer = RedeemGroupInvitationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        v = serializer.validated_data
        try:
            with rls_user_atomic(principal.auth_user_id):
                result = redeem_group_invitation(
                    actor_auth_user_id=principal.auth_user_id,
                    raw_token=v.get("token"),
                    invitation_id=v.get("invitation_id"),
                    note=v.get("note", ""),
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc

        if result.get("status") == "joined" and "group" in result:
            gid = uuid.UUID(result["group"]["id"])
            dispatch_group_event_sync(
                user_group_name(principal.auth_user_id),
                {"type": "group.updated", "group_id": str(gid), "reason": "group_joined"},
            )
            if result["group"].get("mls_rekey_required"):
                dispatch_group_event_sync(
                    group_ws_channel_name(gid),
                    {
                        "type": "e2ee.rekey_required",
                        "target_type": "group",
                        "target_id": str(gid),
                        "group_id": str(gid),
                        "reason": "member_joined",
                    },
                )
            _broadcast_roster_update(gid, principal.auth_user_id)
        return Response(result, status=status.HTTP_200_OK)


class GroupJoinRequestListCreateView(APIView):
    """GET / POST /api/v1/groups/<uuid:group_id>/join-requests/"""

    permission_classes = [IsSupabaseAuthenticated]

    def get(self, request: Request, group_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="grp_jreq_list", actor=str(principal.auth_user_id), limit=60, window_seconds=60
        )
        try:
            with rls_user_atomic(principal.auth_user_id):
                items = list_group_join_requests(
                    group_id=group_id,
                    admin_auth_user_id=principal.auth_user_id,
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc
        return Response({"results": items}, status=status.HTTP_200_OK)

    def post(self, request: Request, group_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="grp_jreq_create", actor=str(principal.auth_user_id), limit=10, window_seconds=60
        )
        serializer = GroupJoinRequestCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        v = serializer.validated_data
        try:
            with rls_user_atomic(principal.auth_user_id):
                res = create_group_join_request(
                    group_id=group_id,
                    actor_auth_user_id=principal.auth_user_id,
                    invite_token=v["invite_token"],
                    note=v.get("note", ""),
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc
        return Response(res, status=status.HTTP_201_CREATED)


class GroupJoinRequestReviewView(APIView):
    """POST /api/v1/groups/<uuid:group_id>/join-requests/<uuid:request_id>/<approve|reject>/"""

    permission_classes = [IsSupabaseAuthenticated]
    approve_decision = False

    def post(
        self,
        request: Request,
        group_id: uuid.UUID,
        request_id: uuid.UUID,
    ) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="grp_jreq_review", actor=str(principal.auth_user_id), limit=30, window_seconds=60
        )
        try:
            with rls_user_atomic(principal.auth_user_id):
                res = review_group_join_request(
                    group_id=group_id,
                    request_id=request_id,
                    admin_auth_user_id=principal.auth_user_id,
                    approve=self.approve_decision,
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc

        approved_uid = res.pop("approved_auth_user_id", None)
        e2ee_rekey_req = bool(res.get("e2ee_rekey_required"))
        if approved_uid is not None:
            dispatch_group_event_sync(
                user_group_name(approved_uid),
                {"type": "group.updated", "group_id": str(group_id), "reason": "group_joined"},
            )
            _broadcast_roster_update(group_id, principal.auth_user_id)
            if e2ee_rekey_req:
                dispatch_group_event_sync(
                    group_ws_channel_name(group_id),
                    {
                        "type": "e2ee.rekey_required",
                        "target_type": "group",
                        "target_id": str(group_id),
                        "group_id": str(group_id),
                        "reason": "member_added",
                    },
                )
        return Response(res, status=status.HTTP_200_OK)


class GroupMessagesView(APIView):
    """GET / POST /api/v1/groups/<uuid:group_id>/messages/"""

    permission_classes = [IsSupabaseAuthenticated]

    def get(self, request: Request, group_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="grp_msg_history", actor=str(principal.auth_user_id), limit=120, window_seconds=60
        )

        def _parse_opt_int(raw_val: str | None, name: str) -> int | None:
            if raw_val is None or raw_val == "":
                return None
            try:
                val = int(raw_val)
            except ValueError as exc:
                raise ValidationError(f"Invalid '{name}' query parameter.") from exc
            if val < 0:
                raise ValidationError(f"'{name}' must be non-negative.")
            return val

        before_seq = _parse_opt_int(request.query_params.get("before_seq"), "before_seq")
        after_seq = _parse_opt_int(request.query_params.get("after_seq"), "after_seq")
        limit = _parse_opt_int(request.query_params.get("limit"), "limit") or 50

        try:
            with rls_user_atomic(principal.auth_user_id):
                data = list_group_messages(
                    group_id=group_id,
                    user_auth_user_id=principal.auth_user_id,
                    before_seq=before_seq,
                    after_seq=after_seq,
                    limit=limit,
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc
        return Response(data, status=status.HTTP_200_OK)

    def post(self, request: Request, group_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="grp_msg_send", actor=str(principal.auth_user_id), limit=60, window_seconds=60
        )
        serializer = SendMessageSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        v = serializer.validated_data
        sender_device_id = resolve_optional_device_id(request, v.get("sender_device_id"))
        try:
            with rls_user_atomic(principal.auth_user_id):
                msg, created, self_gp = send_group_message(
                    group_id=group_id,
                    sender_auth_user_id=principal.auth_user_id,
                    content=v.get("content", ""),
                    client_message_id=v.get("client_message_id"),
                    reply_to_message_id=v.get("reply_to_message_id"),
                    attachment_ids=v.get("attachment_ids") or [],
                    encryption_version=int(v.get("encryption_version") or 0),
                    mls_epoch=v.get("mls_epoch"),
                    sender_device_id=sender_device_id,
                    ciphertext_b64=v.get("ciphertext_b64", ""),
                    session_reference=principal.session_reference or "",
                )
                bundle = build_group_message_event_bundle(
                    message=msg,
                    viewer_auth_user_id=principal.auth_user_id,
                    self_gp=self_gp,
                )
        except (E2eeConflictError, DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc

        viewer_msg = bundle["viewer_msg"]
        if created:
            if clear_group_typing_in_redis(
                group_id=str(group_id),
                user_auth_user_id=str(principal.auth_user_id),
            ):
                dispatch_group_event_sync(
                    group_ws_channel_name(group_id),
                    {
                        "type": "group.typing.stopped",
                        "group_id": str(group_id),
                        "participant_id": bundle["self_participant_id"],
                    },
                )
            dispatch_group_event_sync(
                user_group_name(principal.auth_user_id),
                {
                    "type": "group.message.sent",
                    "group_id": str(group_id),
                    "client_message_id": viewer_msg["client_message_id"],
                    "message": viewer_msg,
                },
            )
            dispatch_group_event_sync(
                group_ws_channel_name(group_id),
                {
                    "type": "group.message.created",
                    "group_id": str(group_id),
                    "sender_participant_id": bundle["self_participant_id"],
                    "message": bundle["neutral_msg"],
                },
            )
        return Response(
            viewer_msg, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK
        )


class GroupDeliveredView(APIView):
    """POST /api/v1/groups/<uuid:group_id>/delivered/"""

    permission_classes = [IsSupabaseAuthenticated]

    def post(self, request: Request, group_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="grp_receipt", actor=str(principal.auth_user_id), limit=120, window_seconds=60
        )
        serializer = SequenceAckSerializer(data=request.data or {})
        serializer.is_valid(raise_exception=True)
        try:
            with rls_user_atomic(principal.auth_user_id):
                result = acknowledge_group_delivery(
                    group_id=group_id,
                    recipient_auth_user_id=principal.auth_user_id,
                    up_to_seq=serializer.validated_data.get("up_to_seq"),
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc

        if result.get("changed"):
            dispatch_group_event_sync(
                group_ws_channel_name(group_id),
                {
                    "type": "group.message.delivered",
                    "group_id": str(group_id),
                    "up_to_seq": result["up_to_seq"],
                    "delivered_at": result["delivered_at"],
                },
            )
        return Response(result, status=status.HTTP_200_OK)


class GroupReadView(APIView):
    """POST /api/v1/groups/<uuid:group_id>/read/"""

    permission_classes = [IsSupabaseAuthenticated]

    def post(self, request: Request, group_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="grp_receipt", actor=str(principal.auth_user_id), limit=120, window_seconds=60
        )
        serializer = SequenceAckSerializer(data=request.data or {})
        serializer.is_valid(raise_exception=True)
        try:
            with rls_user_atomic(principal.auth_user_id):
                result = acknowledge_group_read(
                    group_id=group_id,
                    reader_auth_user_id=principal.auth_user_id,
                    up_to_seq=serializer.validated_data.get("up_to_seq"),
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc

        if result.get("changed"):
            dispatch_group_event_sync(
                user_group_name(principal.auth_user_id),
                {
                    "type": "group.updated",
                    "group_id": str(group_id),
                    "reason": "unread_cleared",
                    "unread_count": result["unread_count"],
                    "last_read_seq": result["up_to_seq"],
                },
            )
        if result.get("broadcast_group"):
            dispatch_group_event_sync(
                group_ws_channel_name(group_id),
                {
                    "type": "group.message.read",
                    "group_id": str(group_id),
                    "up_to_seq": result["up_to_seq"],
                    "seen_at": result["seen_at"],
                },
            )
        return Response(result, status=status.HTTP_200_OK)


class GroupMessageEditView(APIView):
    """PATCH /api/v1/groups/messages/<uuid:message_id>/"""

    permission_classes = [IsSupabaseAuthenticated]

    def patch(self, request: Request, message_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="grp_msg_edit", actor=str(principal.auth_user_id), limit=60, window_seconds=60
        )
        serializer = EditMessageSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        v = serializer.validated_data
        sender_device_id = resolve_optional_device_id(request, v.get("sender_device_id"))
        try:
            with rls_user_atomic(principal.auth_user_id):
                msg, self_gp = edit_group_message(
                    message_id=message_id,
                    actor_auth_user_id=principal.auth_user_id,
                    content=v.get("content", ""),
                    encryption_version=int(v.get("encryption_version") or 0),
                    mls_epoch=v.get("mls_epoch"),
                    sender_device_id=sender_device_id,
                    ciphertext_b64=v.get("ciphertext_b64", ""),
                )
                bundle = build_group_message_event_bundle(
                    message=msg,
                    viewer_auth_user_id=principal.auth_user_id,
                    self_gp=self_gp,
                )
        except (E2eeConflictError, DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc

        dispatch_group_event_sync(
            group_ws_channel_name(msg.group_id),
            {
                "type": "group.message.updated",
                "group_id": bundle["group_id"],
                "sender_participant_id": bundle["self_participant_id"],
                "message": bundle["neutral_msg"],
            },
        )
        return Response(bundle["viewer_msg"], status=status.HTTP_200_OK)


class GroupMessageDeleteView(APIView):
    """POST /api/v1/groups/messages/<uuid:message_id>/delete/"""

    permission_classes = [IsSupabaseAuthenticated]

    def post(self, request: Request, message_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="grp_msg_delete", actor=str(principal.auth_user_id), limit=60, window_seconds=60
        )
        serializer = DeleteMessageSerializer(data=request.data or {})
        serializer.is_valid(raise_exception=True)
        try:
            with rls_user_atomic(principal.auth_user_id):
                msg, scope, _self_gp = delete_group_message(
                    message_id=message_id,
                    actor_auth_user_id=principal.auth_user_id,
                    scope=serializer.validated_data["scope"],
                )
                deleted_at_iso = (
                    msg.deleted_for_everyone_at.isoformat() if msg.deleted_for_everyone_at else None
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc

        if scope == "me":
            dispatch_group_event_sync(
                user_group_name(principal.auth_user_id),
                {
                    "type": "group.message.deleted",
                    "group_id": str(msg.group_id),
                    "message_id": str(msg.id),
                    "seq_num": msg.seq_num,
                    "scope": "me",
                    "deleted_at": None,
                },
            )
        else:
            dispatch_group_event_sync(
                group_ws_channel_name(msg.group_id),
                {
                    "type": "group.message.deleted",
                    "group_id": str(msg.group_id),
                    "message_id": str(msg.id),
                    "seq_num": msg.seq_num,
                    "scope": "everyone",
                    "deleted_at": deleted_at_iso,
                },
            )

        return Response(
            {
                "id": str(msg.id),
                "group_id": str(msg.group_id),
                "scope": scope,
                "is_deleted": scope == "everyone",
                "deleted_at": deleted_at_iso,
            },
            status=status.HTTP_200_OK,
        )


class GroupMessageReactionView(APIView):
    """POST / DELETE /api/v1/groups/messages/<uuid:message_id>/reactions/"""

    permission_classes = [IsSupabaseAuthenticated]

    def _mutate(
        self,
        request: Request,
        message_id: uuid.UUID,
        emoji: str | None,
    ) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="grp_msg_react", actor=str(principal.auth_user_id), limit=120, window_seconds=60
        )
        try:
            with rls_user_atomic(principal.auth_user_id):
                msg, action, active_emoji, self_gp = toggle_or_set_group_reaction(
                    message_id=message_id,
                    actor_auth_user_id=principal.auth_user_id,
                    emoji=emoji,
                )
                bundle = build_group_message_event_bundle(
                    message=msg,
                    viewer_auth_user_id=principal.auth_user_id,
                    self_gp=self_gp,
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc

        dispatch_group_event_sync(
            group_ws_channel_name(msg.group_id),
            {
                "type": "group.message.reaction.updated",
                "group_id": bundle["group_id"],
                "message_id": str(msg.id),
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
