"""Strict request serializers for E2EE public key registry, MLS commits, & backups."""

from __future__ import annotations

from rest_framework import serializers
from rest_framework.settings import api_settings

from apps.e2ee.crypto_utils import CIPHERSUITE_P256, SUPPORTED_CIPHERSUITES

FORBIDDEN_PRIVATE_FIELDS = frozenset(
    {
        "private_key",
        "signing_private_key",
        "identity_private_key",
        "secret_key",
        "raw_secret",
        "passphrase",
        "plaintext",
        "cek",
    }
)


class StrictE2eeSerializer(serializers.Serializer):
    """Reject unknown keys and forbid private-key/plaintext fields strictly."""

    def to_internal_value(self, data: object) -> dict:
        if isinstance(data, dict):
            incoming = {str(k).lower() for k in data.keys()}
            if incoming & FORBIDDEN_PRIVATE_FIELDS:
                raise serializers.ValidationError(
                    {
                        api_settings.NON_FIELD_ERRORS_KEY: [
                            "Private keys or plaintext secrets cannot leave the device."
                        ]
                    }
                )
            unknown = set(data.keys()) - set(self.fields.keys())
            if unknown:
                raise serializers.ValidationError(
                    {
                        api_settings.NON_FIELD_ERRORS_KEY: [
                            f"Unsupported field(s): {', '.join(sorted(unknown))}"
                        ]
                    }
                )
        return super().to_internal_value(data)


class RegisterE2eeDeviceSerializer(StrictE2eeSerializer):
    device_id = serializers.UUIDField(required=False, allow_null=True)
    device_label = serializers.CharField(max_length=64, required=False, default="Web Browser")
    platform = serializers.ChoiceField(
        choices=("web", "ios", "android"), required=False, default="web"
    )
    ciphersuite = serializers.ChoiceField(
        choices=sorted(SUPPORTED_CIPHERSUITES),
        required=False,
        default=CIPHERSUITE_P256,
    )
    identity_public_key_b64 = serializers.CharField(max_length=1024)
    signing_public_key_b64 = serializers.CharField(max_length=1024)
    proof_signature_b64 = serializers.CharField(max_length=512)
    key_packages = serializers.ListField(
        child=serializers.CharField(max_length=32768),
        required=False,
        default=list,
        max_length=100,
    )


class UploadKeyPackagesSerializer(StrictE2eeSerializer):
    device_id = serializers.UUIDField()
    key_packages = serializers.ListField(
        child=serializers.CharField(max_length=32768),
        min_length=1,
        max_length=100,
    )


class DeviceProvisionEnvelopeInputSerializer(StrictE2eeSerializer):
    ephemeral_public_key_b64 = serializers.CharField(max_length=1024)
    nonce_b64 = serializers.CharField(max_length=64, required=False, allow_blank=True, default="")
    ciphertext_b64 = serializers.CharField(max_length=262144)
    signature_b64 = serializers.CharField(
        max_length=512, required=False, allow_blank=True, default=""
    )


class ApproveDeviceSerializer(StrictE2eeSerializer):
    approving_device_id = serializers.UUIDField(required=False)
    endorsement_signature_b64 = serializers.CharField(
        max_length=512, required=False, allow_blank=True, default=""
    )
    provision_envelope = DeviceProvisionEnvelopeInputSerializer(required=False)


class ClaimBundlesSerializer(StrictE2eeSerializer):
    target_device_ids = serializers.ListField(
        child=serializers.UUIDField(),
        required=False,
        default=list,
        max_length=64,
    )


class MlsWelcomeInputSerializer(StrictE2eeSerializer):
    recipient_device_id = serializers.UUIDField()
    welcome_b64 = serializers.CharField(max_length=524288)


class CommitMlsEpochSerializer(StrictE2eeSerializer):
    sender_device_id = serializers.UUIDField(required=False)
    target_type = serializers.ChoiceField(choices=("direct_conversation", "group"))
    target_id = serializers.UUIDField()
    expected_epoch = serializers.IntegerField(min_value=0)
    commit_kind = serializers.ChoiceField(
        choices=("init", "add", "remove", "update", "commit", "rebootstrap"),
        required=False,
        default="commit",
    )
    commit_b64 = serializers.CharField(max_length=524288)
    ratchet_tree_b64 = serializers.CharField(max_length=1048576, required=False, default="")
    welcomes = MlsWelcomeInputSerializer(many=True, required=False, default=list)
    consumed_key_package_hashes = serializers.ListField(
        child=serializers.CharField(max_length=64),
        required=False,
        default=list,
        max_length=256,
    )


class VerifyPeerIdentitySerializer(StrictE2eeSerializer):
    expected_fingerprint = serializers.CharField(max_length=64, required=False, allow_blank=True)
    expected_safety_number_60 = serializers.CharField(
        max_length=128, required=False, allow_blank=True
    )


class EncryptedBackupPutSerializer(StrictE2eeSerializer):
    kdf_salt_b64 = serializers.CharField(max_length=128)
    kdf_iterations = serializers.IntegerField(min_value=600000, max_value=5000000)
    nonce_b64 = serializers.CharField(max_length=64)
    ciphertext_b64 = serializers.CharField(max_length=1048576)
    backup_version = serializers.IntegerField(min_value=1, max_value=2, required=False, default=1)


class CallE2eeKeyEnvelopeInputSerializer(StrictE2eeSerializer):
    recipient_device_id = serializers.UUIDField()
    ciphertext_b64 = serializers.CharField(max_length=131072)


class PublishCallE2eeKeysSerializer(StrictE2eeSerializer):
    sender_device_id = serializers.UUIDField(required=False)
    key_epoch = serializers.IntegerField(min_value=1)
    expected_sframe_key_epoch = serializers.IntegerField(
        min_value=0, required=False, allow_null=True, default=None
    )
    mls_epoch = serializers.IntegerField(min_value=0, required=False, default=0)
    envelopes = CallE2eeKeyEnvelopeInputSerializer(many=True, min_length=1, max_length=64)
