"""DRF permission classes requiring verified Supabase identity."""

from __future__ import annotations

from typing import TYPE_CHECKING

from rest_framework.permissions import BasePermission
from rest_framework.request import Request

if TYPE_CHECKING:
    from rest_framework.views import APIView


class IsSupabaseAuthenticated(BasePermission):
    """Allow access only when SupabaseJWTAuthentication verified a valid principal."""

    def has_permission(self, request: Request, view: APIView) -> bool:
        user = getattr(request, "user", None)
        return bool(
            user
            and getattr(user, "is_authenticated", False)
            and getattr(user, "auth_user_id", None)
        )
