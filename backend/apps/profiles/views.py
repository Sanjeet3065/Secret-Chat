"""Self-profile and account status REST API views."""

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
from apps.profiles.models import UserProfile
from apps.profiles.serializers import AccountStatusSerializer, SelfProfileSerializer


def _extract_safe_device_hint(request: Request) -> tuple[str | None, str | None]:
    raw_label = request.headers.get("X-Client-Device", "").strip()
    if not raw_label:
        return None, None
    raw_platform = request.headers.get("X-Client-Platform", "web").strip().lower()
    return raw_label[:64], raw_platform if raw_platform in {"web", "ios", "android"} else "web"


class MeProfileView(APIView):
    """GET / PATCH /api/v1/me/ strictly scoped to authenticated Supabase principal."""

    permission_classes = [IsSupabaseAuthenticated]

    def get(self, request: Request) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="profile_read",
            actor=str(principal.auth_user_id),
            limit=120,
            window_seconds=60,
        )
        device_label, platform = _extract_safe_device_hint(request)

        with rls_user_atomic(
            principal.auth_user_id,
            allow_identity_mapping=principal.jwt_phone_hmac is not None,
        ):
            profile, _ = ensure_user_records(
                auth_user_id=principal.auth_user_id,
                session_reference=principal.session_reference,
                jwt_phone_hmac=principal.jwt_phone_hmac,
                device_label=device_label,
                platform=platform,
            )
            serialized = SelfProfileSerializer(profile).data

        return Response(serialized, status=status.HTTP_200_OK)

    def patch(self, request: Request) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="profile_write",
            actor=str(principal.auth_user_id),
            limit=30,
            window_seconds=60,
        )

        with rls_user_atomic(
            principal.auth_user_id,
            allow_identity_mapping=principal.jwt_phone_hmac is not None,
        ):
            profile, _ = ensure_user_records(
                auth_user_id=principal.auth_user_id,
                session_reference=principal.session_reference,
                jwt_phone_hmac=principal.jwt_phone_hmac,
            )
            if profile.account_status != UserProfile.AccountStatus.ACTIVE:
                raise PermissionDenied("Account is not active.")

            serializer = SelfProfileSerializer(profile, data=request.data, partial=True)
            serializer.is_valid(raise_exception=True)
            serializer.save()

            record_audit_event(
                actor_auth_user_id=principal.auth_user_id,
                event_type="profile.updated",
                event_reference="self_display_name",
            )
            serialized = serializer.data

        return Response(serialized, status=status.HTTP_200_OK)


class MeStatusView(APIView):
    """GET /api/v1/me/status/ returning non-PII account operational status."""

    permission_classes = [IsSupabaseAuthenticated]

    def get(self, request: Request) -> Response:
        principal = request.user
        with rls_user_atomic(
            principal.auth_user_id,
            allow_identity_mapping=principal.jwt_phone_hmac is not None,
        ):
            profile, privacy = ensure_user_records(
                auth_user_id=principal.auth_user_id,
                session_reference=principal.session_reference,
                jwt_phone_hmac=principal.jwt_phone_hmac,
            )
            payload = AccountStatusSerializer(
                {
                    "account_status": profile.account_status,
                    "profile_initialized": bool(profile.display_name.strip()),
                    "privacy_configured": privacy is not None,
                    "updated_at": profile.updated_at,
                }
            ).data

        return Response(payload, status=status.HTTP_200_OK)
