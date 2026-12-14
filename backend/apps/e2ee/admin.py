"""Restricted Django Admin registrations for E2EE tables (metadata only, zero keys/blobs)."""

from django.contrib import admin

from apps.e2ee.models import (
    E2eeDeviceKey,
    E2eeMlsCommit,
)


@admin.register(E2eeDeviceKey)
class E2eeDeviceKeyAdmin(admin.ModelAdmin):
    list_display = ("id", "device", "ciphersuite", "key_version", "trust_state", "created_at")
    list_filter = ("ciphersuite", "trust_state")
    exclude = (
        "auth_user_id",
        "identity_public_key_b64",
        "signing_public_key_b64",
        "proof_signature_b64",
    )


@admin.register(E2eeMlsCommit)
class E2eeMlsCommitAdmin(admin.ModelAdmin):
    list_display = ("id", "target_type", "epoch", "commit_kind", "created_at")
    list_filter = ("target_type", "commit_kind")
    exclude = ("sender_auth_user_id", "commit_b64", "ratchet_tree_b64")
