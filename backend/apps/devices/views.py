"""Authenticated user device listing endpoint."""

from __future__ import annotations

from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.db_context import rls_user_atomic
from apps.common.pagination import SafePageNumberPagination
from apps.common.permissions import IsSupabaseAuthenticated
from apps.common.rate_limit import enforce_rate_limit
from apps.devices.models import UserDevice
from apps.devices.serializers import UserDeviceSerializer


class MeDevicesListView(APIView):
    """GET /api/v1/me/devices/ returning strictly the authenticated user's own devices."""

    permission_classes = [IsSupabaseAuthenticated]

    def get(self, request: Request) -> Response:
        principal = request.user
        enforce_rate_limit(
            scope="devices_read",
            actor=str(principal.auth_user_id),
            limit=60,
            window_seconds=60,
        )

        with rls_user_atomic(principal.auth_user_id):
            queryset = (
                UserDevice.objects.select_related("e2ee_key")
                .filter(auth_user_id=principal.auth_user_id)
                .order_by("-last_active_at")
            )
            paginator = SafePageNumberPagination()
            page = paginator.paginate_queryset(queryset, request, view=self)
            serializer = UserDeviceSerializer(page, many=True, context={"request": request})
            return paginator.get_paginated_response(serializer.data)
