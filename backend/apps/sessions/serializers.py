import hmac

from rest_framework import serializers

from apps.sessions.models import UserSession


class UserSessionSerializer(serializers.ModelSerializer):
    """Returns safe session metadata ONLY: omits session_reference, auth_user_id, and tokens."""

    is_current = serializers.SerializerMethodField()

    class Meta:
        model = UserSession
        fields = ("id", "created_at", "last_active_at", "revoked_at", "is_current")
        read_only_fields = fields

    def get_is_current(self, obj: UserSession) -> bool:
        current_ref = self.context.get("current_session_reference") or ""
        if not current_ref or not obj.session_reference:
            return False
        return hmac.compare_digest(obj.session_reference, current_ref)
