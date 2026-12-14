"""Minimal unauthenticated health endpoint without exposing secrets or environment state."""

from __future__ import annotations

from django.db import DatabaseError, connection
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.redis_client import check_redis_health


class HealthCheckView(APIView):
    authentication_classes: list[type] = []
    permission_classes = [AllowAny]

    def get(self, request: Request) -> Response:
        db_status = "ok"
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
                cursor.fetchone()
        except DatabaseError:
            db_status = "error"

        _redis_ok, redis_status = check_redis_health()

        overall = "ok" if db_status == "ok" else "degraded"
        http_status = (
            status.HTTP_200_OK if db_status == "ok" else status.HTTP_503_SERVICE_UNAVAILABLE
        )
        return Response(
            {
                "status": overall,
                "service": "privacy-messaging-backend",
                "version": "1",
                "checks": {
                    "database": db_status,
                    "redis": redis_status,
                },
            },
            status=http_status,
        )
