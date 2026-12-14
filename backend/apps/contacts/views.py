"""REST API views for contacts, requests, consent invitations, blocking & reporting."""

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
from apps.contacts.serializers import (
    BlockUserSerializer,
    ContactNicknameUpdateSerializer,
    CreateContactInvitationSerializer,
    CreateContactRequestSerializer,
    RedeemInvitationSerializer,
    SubmitReportSerializer,
)
from apps.contacts.services import (
    accept_contact_request,
    block_user,
    cancel_contact_request,
    create_contact_invitation,
    create_contact_request_by_token,
    discover_opted_in_users,
    list_blocked_users,
    list_contact_invitations,
    list_contact_requests,
    list_contacts_for_user,
    redeem_contact_invitation,
    reject_contact_request,
    remove_contact,
    revoke_contact_invitation,
    submit_user_report,
    unblock_user,
    update_contact_nickname,
)


def _translate_error(exc: Exception) -> Exception:
    if isinstance(exc, DjangoPermissionDenied):
        return PermissionDenied(str(exc))
    if isinstance(exc, DjangoValidationError):
        detail = exc.messages if hasattr(exc, "messages") else [str(exc)]
        return ValidationError(detail[0] if len(detail) == 1 else detail)
    return exc


class ContactListView(APIView):
    """GET /api/v1/contacts/"""

    permission_classes = [IsSupabaseAuthenticated]

    def get(self, request: Request) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="contacts_list", actor=str(principal.auth_user_id), limit=120, window_seconds=60
        )
        q = (request.query_params.get("q") or "").strip()[:64]
        with rls_user_atomic(principal.auth_user_id):
            items = list_contacts_for_user(
                owner_auth_user_id=principal.auth_user_id, search_query=q
            )
        paginator = SafePageNumberPagination()
        page = paginator.paginate_queryset(items, request, view=self)
        return paginator.get_paginated_response(page)


class ContactDetailView(APIView):
    """PATCH / DELETE /api/v1/contacts/<uuid:contact_id>/"""

    permission_classes = [IsSupabaseAuthenticated]

    def patch(self, request: Request, contact_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="contacts_mutate", actor=str(principal.auth_user_id), limit=60, window_seconds=60
        )
        serializer = ContactNicknameUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            with rls_user_atomic(principal.auth_user_id):
                updated = update_contact_nickname(
                    owner_auth_user_id=principal.auth_user_id,
                    contact_id=contact_id,
                    local_nickname=serializer.validated_data["local_nickname"],
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc
        return Response(updated, status=status.HTTP_200_OK)

    def delete(self, request: Request, contact_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="contacts_mutate", actor=str(principal.auth_user_id), limit=60, window_seconds=60
        )
        try:
            with rls_user_atomic(principal.auth_user_id):
                result = remove_contact(
                    owner_auth_user_id=principal.auth_user_id, contact_id=contact_id
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc
        return Response(result, status=status.HTTP_200_OK)


class ContactDiscoverySearchView(APIView):
    """GET /api/v1/contacts/discover/?q=<display_name> — opt-in only, non-enumerating."""

    permission_classes = [IsSupabaseAuthenticated]

    def get(self, request: Request) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="contacts_discover",
            actor=str(principal.auth_user_id),
            limit=15,
            window_seconds=60,
        )
        q = request.query_params.get("q") or ""
        try:
            with rls_user_atomic(principal.auth_user_id):
                matches = discover_opted_in_users(
                    actor_auth_user_id=principal.auth_user_id, query=q
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc
        return Response({"results": matches}, status=status.HTTP_200_OK)


class ContactRequestListCreateView(APIView):
    """GET / POST /api/v1/contact-requests/"""

    permission_classes = [IsSupabaseAuthenticated]

    def get(self, request: Request) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="contact_req_list",
            actor=str(principal.auth_user_id),
            limit=120,
            window_seconds=60,
        )
        direction = (request.query_params.get("direction") or "all").strip().lower()
        req_status = (request.query_params.get("status") or "pending").strip().lower()
        if direction not in {"all", "incoming", "outgoing"}:
            raise ValidationError("Invalid direction filter.")
        if req_status not in {"pending", "accepted", "rejected", "cancelled", "all"}:
            raise ValidationError("Invalid status filter.")
        with rls_user_atomic(principal.auth_user_id):
            items = list_contact_requests(
                user_auth_user_id=principal.auth_user_id,
                direction=direction,
                status_filter=req_status,
            )
        paginator = SafePageNumberPagination()
        page = paginator.paginate_queryset(items, request, view=self)
        return paginator.get_paginated_response(page)

    def post(self, request: Request) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="contact_req_create",
            actor=str(principal.auth_user_id),
            limit=20,
            window_seconds=60,
        )
        serializer = CreateContactRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        v = serializer.validated_data
        try:
            with rls_user_atomic(principal.auth_user_id):
                created = create_contact_request_by_token(
                    requester_auth_user_id=principal.auth_user_id,
                    discovery_token=v.get("discovery_token"),
                    invite_token=v.get("invite_token"),
                    intro_note=v.get("intro_note", ""),
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc
        return Response(created, status=status.HTTP_201_CREATED)


class ContactRequestActionView(APIView):
    """POST /api/v1/contact-requests/<uuid:request_id>/<action>/"""

    permission_classes = [IsSupabaseAuthenticated]
    action_type = ""

    def post(self, request: Request, request_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="contact_req_action",
            actor=str(principal.auth_user_id),
            limit=60,
            window_seconds=60,
        )
        try:
            with rls_user_atomic(principal.auth_user_id):
                if self.action_type == "accept":
                    payload = accept_contact_request(
                        actor_auth_user_id=principal.auth_user_id,
                        request_id=request_id,
                    )
                elif self.action_type == "reject":
                    payload = reject_contact_request(
                        actor_auth_user_id=principal.auth_user_id,
                        request_id=request_id,
                    )
                elif self.action_type == "cancel":
                    payload = cancel_contact_request(
                        actor_auth_user_id=principal.auth_user_id,
                        request_id=request_id,
                    )
                else:
                    raise ValidationError("Unsupported request action.")
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc
        return Response(payload, status=status.HTTP_200_OK)


class InvitationListCreateView(APIView):
    """GET / POST /api/v1/invitations/"""

    permission_classes = [IsSupabaseAuthenticated]

    def get(self, request: Request) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="invite_list", actor=str(principal.auth_user_id), limit=60, window_seconds=60
        )
        with rls_user_atomic(principal.auth_user_id):
            items = list_contact_invitations(creator_auth_user_id=principal.auth_user_id)
        return Response({"results": items}, status=status.HTTP_200_OK)

    def post(self, request: Request) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="invite_create", actor=str(principal.auth_user_id), limit=15, window_seconds=60
        )
        serializer = CreateContactInvitationSerializer(data=request.data or {})
        serializer.is_valid(raise_exception=True)
        v = serializer.validated_data
        try:
            with rls_user_atomic(principal.auth_user_id):
                created = create_contact_invitation(
                    creator_auth_user_id=principal.auth_user_id,
                    label=v.get("label", ""),
                    max_uses=v.get("max_uses", 1),
                    expires_in_hours=v.get("expires_in_hours", 72),
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc
        return Response(created, status=status.HTTP_201_CREATED)


class InvitationRevokeView(APIView):
    """DELETE /api/v1/invitations/<uuid:invitation_id>/"""

    permission_classes = [IsSupabaseAuthenticated]

    def delete(self, request: Request, invitation_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="invite_revoke", actor=str(principal.auth_user_id), limit=30, window_seconds=60
        )
        try:
            with rls_user_atomic(principal.auth_user_id):
                revoked = revoke_contact_invitation(
                    creator_auth_user_id=principal.auth_user_id,
                    invitation_id=invitation_id,
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc
        return Response(revoked, status=status.HTTP_200_OK)


class InvitationRedeemView(APIView):
    """POST /api/v1/invitations/redeem/"""

    permission_classes = [IsSupabaseAuthenticated]

    def post(self, request: Request) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="invite_redeem", actor=str(principal.auth_user_id), limit=10, window_seconds=60
        )
        serializer = RedeemInvitationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        v = serializer.validated_data
        try:
            with rls_user_atomic(principal.auth_user_id):
                created = redeem_contact_invitation(
                    redeemer_auth_user_id=principal.auth_user_id,
                    raw_token=v["token"],
                    intro_note=v.get("intro_note", ""),
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc
        return Response(created, status=status.HTTP_201_CREATED)


class BlockListCreateView(APIView):
    """GET / POST /api/v1/blocks/"""

    permission_classes = [IsSupabaseAuthenticated]

    def get(self, request: Request) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="blocks_list", actor=str(principal.auth_user_id), limit=60, window_seconds=60
        )
        with rls_user_atomic(principal.auth_user_id):
            items = list_blocked_users(blocker_auth_user_id=principal.auth_user_id)
        return Response({"results": items}, status=status.HTTP_200_OK)

    def post(self, request: Request) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="blocks_mutate", actor=str(principal.auth_user_id), limit=30, window_seconds=60
        )
        serializer = BlockUserSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        v = serializer.validated_data
        try:
            with rls_user_atomic(principal.auth_user_id):
                entry = block_user(
                    blocker_auth_user_id=principal.auth_user_id,
                    target_type=v["target_type"],
                    target_id=v["target_id"],
                    group_id=v.get("group_id"),
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc
        return Response(entry, status=status.HTTP_201_CREATED)


class BlockDeleteView(APIView):
    """DELETE /api/v1/blocks/<uuid:block_id>/"""

    permission_classes = [IsSupabaseAuthenticated]

    def delete(self, request: Request, block_id: uuid.UUID) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="blocks_mutate", actor=str(principal.auth_user_id), limit=30, window_seconds=60
        )
        try:
            with rls_user_atomic(principal.auth_user_id):
                res = unblock_user(blocker_auth_user_id=principal.auth_user_id, block_id=block_id)
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc
        return Response(res, status=status.HTTP_200_OK)


class ReportCreateView(APIView):
    """POST /api/v1/reports/"""

    permission_classes = [IsSupabaseAuthenticated]

    def post(self, request: Request) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="reports_submit", actor=str(principal.auth_user_id), limit=10, window_seconds=60
        )
        serializer = SubmitReportSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        v = serializer.validated_data
        try:
            with rls_user_atomic(principal.auth_user_id):
                created = submit_user_report(
                    reporter_auth_user_id=principal.auth_user_id,
                    target_type=v["target_type"],
                    target_id=v["target_id"],
                    category=v["category"],
                    description=v["description"],
                    group_id=v.get("group_id"),
                )
        except (DjangoPermissionDenied, DjangoValidationError) as exc:
            raise _translate_error(exc) from exc
        return Response(created, status=status.HTTP_201_CREATED)
