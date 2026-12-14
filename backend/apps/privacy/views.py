"""Self-only privacy settings API endpoints."""

from __future__ import annotations

from rest_framework import status
from rest_framework.exceptions import PermissionDenied
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.services import ensure_user_records, record_audit_event
from apps.common.db_context import rls_user_atomic
from apps.common.permissions import IsSupabaseAuthenticated
from apps.common.rate_limit import enforce_rate_limit
from apps.privacy.serializers import PrivacySettingsSerializer
from apps.profiles.models import UserProfile


class MePrivacyView(APIView):
    """GET / PATCH /api/v1/me/privacy/ strictly scoped to authenticated owner."""

    permission_classes = [IsSupabaseAuthenticated]

    def get(self, request: Request) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="privacy_read",
            actor=str(principal.auth_user_id),
            limit=120,
            window_seconds=60,
        )

        with rls_user_atomic(principal.auth_user_id):
            _profile, settings_obj = ensure_user_records(
                auth_user_id=principal.auth_user_id,
                session_reference=principal.session_reference,
            )
            data = PrivacySettingsSerializer(settings_obj).data

        return Response(data, status=status.HTTP_200_OK)

    def patch(self, request: Request) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="privacy_write",
            actor=str(principal.auth_user_id),
            limit=30,
            window_seconds=60,
        )

        with rls_user_atomic(principal.auth_user_id):
            profile, settings_obj = ensure_user_records(
                auth_user_id=principal.auth_user_id,
                session_reference=principal.session_reference,
            )
            if profile.account_status != UserProfile.AccountStatus.ACTIVE:
                raise PermissionDenied("Account is not active.")

            serializer = PrivacySettingsSerializer(settings_obj, data=request.data, partial=True)
            serializer.is_valid(raise_exception=True)
            serializer.save()

            record_audit_event(
                actor_auth_user_id=principal.auth_user_id,
                event_type="privacy.updated",
                event_reference="self_privacy_settings",
            )
            data = serializer.data

        return Response(data, status=status.HTTP_200_OK)
