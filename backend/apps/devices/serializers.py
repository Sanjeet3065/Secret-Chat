from django.utils import timezone
from rest_framework import serializers

from apps.devices.models import UserDevice


class UserDeviceSerializer(serializers.ModelSerializer):
    """Permitted device metadata + public E2EE posture (never private keys)."""

    e2ee_trust_state = serializers.SerializerMethodField()
    e2ee_ciphersuite = serializers.SerializerMethodField()
    identity_fingerprint_sha256 = serializers.SerializerMethodField()
    e2ee_key_version = serializers.SerializerMethodField()
    e2ee_identity_public_key_b64 = serializers.SerializerMethodField()
    e2ee_signing_public_key_b64 = serializers.SerializerMethodField()
    e2ee_proof_signature_b64 = serializers.SerializerMethodField()
    e2ee_endorsed_by_device_id = serializers.SerializerMethodField()
    e2ee_endorsement_signature_b64 = serializers.SerializerMethodField()
    available_key_packages = serializers.SerializerMethodField()
    is_current = serializers.SerializerMethodField()

    class Meta:
        model = UserDevice
        fields = (
            "id",
            "device_label",
            "platform",
            "created_at",
            "last_active_at",
            "revoked_at",
            "e2ee_trust_state",
            "e2ee_ciphersuite",
            "identity_fingerprint_sha256",
            "e2ee_key_version",
            "e2ee_identity_public_key_b64",
            "e2ee_signing_public_key_b64",
            "e2ee_proof_signature_b64",
            "e2ee_endorsed_by_device_id",
            "e2ee_endorsement_signature_b64",
            "available_key_packages",
            "is_current",
        )
        read_only_fields = fields

    def _get_e2ee_key(self, obj: UserDevice):  # type: ignore[no-untyped-def]
        return getattr(obj, "e2ee_key", None)

    def get_e2ee_trust_state(self, obj: UserDevice) -> str:
        if obj.revoked_at is not None:
            return "revoked"
        k = self._get_e2ee_key(obj)
        return k.trust_state if k is not None else "unregistered"

    def get_e2ee_ciphersuite(self, obj: UserDevice) -> str:
        k = self._get_e2ee_key(obj)
        return k.ciphersuite if k is not None else ""

    def get_identity_fingerprint_sha256(self, obj: UserDevice) -> str:
        k = self._get_e2ee_key(obj)
        return k.identity_fingerprint_sha256 if k is not None else ""

    def get_e2ee_key_version(self, obj: UserDevice) -> int | None:
        k = self._get_e2ee_key(obj)
        return k.key_version if k is not None else None

    def get_e2ee_identity_public_key_b64(self, obj: UserDevice) -> str:
        k = self._get_e2ee_key(obj)
        return k.identity_public_key_b64 if k is not None else ""

    def get_e2ee_signing_public_key_b64(self, obj: UserDevice) -> str:
        k = self._get_e2ee_key(obj)
        return k.signing_public_key_b64 if k is not None else ""

    def get_e2ee_proof_signature_b64(self, obj: UserDevice) -> str:
        k = self._get_e2ee_key(obj)
        return k.proof_signature_b64 if k is not None else ""

    def get_e2ee_endorsed_by_device_id(self, obj: UserDevice) -> str | None:
        k = self._get_e2ee_key(obj)
        return str(k.endorsed_by_device_id) if (k is not None and k.endorsed_by_device_id) else None

    def get_e2ee_endorsement_signature_b64(self, obj: UserDevice) -> str:
        k = self._get_e2ee_key(obj)
        return k.endorsement_signature_b64 if k is not None else ""

    def get_available_key_packages(self, obj: UserDevice) -> int:
        if obj.revoked_at is not None:
            return 0
        now = timezone.now()
        return obj.e2ee_key_packages.filter(
            consumed_at__isnull=True,
            expires_at__gt=now,
        ).count()

    def get_is_current(self, obj: UserDevice) -> bool:
        req = self.context.get("request")
        if req is None:
            return False
        raw = (req.headers.get("X-Client-Device-Id") or "").strip()
        return bool(raw and str(obj.id).lower() == raw.lower())
