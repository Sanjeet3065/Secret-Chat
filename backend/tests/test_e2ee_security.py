"""Phase 10 backend E2EE tests: PoP, MLS commits, anti-downgrade, media & SFrame."""

from __future__ import annotations

import base64
import hashlib
import importlib
import uuid
from urllib.parse import urlparse

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from django.contrib import admin as django_admin
from django.core.management import call_command

from apps.accounts.services import ensure_user_records
from apps.calls.livekit_gateway import InMemoryLiveKitGateway
from apps.calls.models import AudioCall
from apps.common.db_context import rls_user_atomic
from apps.common.logging import scrub_sensitive_text
from apps.contacts.services import (
    accept_contact_request,
    create_contact_invitation,
    redeem_contact_invitation,
)
from apps.e2ee.admin import E2eeDeviceKeyAdmin, E2eeMlsCommitAdmin
from apps.e2ee.crypto_utils import CIPHERSUITE_P256, build_device_pop_challenge
from apps.e2ee.models import (
    AudioCallE2eeKeyEnvelope,
    E2eeEncryptedBackup,
    E2eeKeyPackage,
    E2eeMlsWelcome,
)
from apps.groups.models import GroupMessage
from apps.groups.services import create_group
from apps.media.models import MediaAttachment
from apps.media.storage import InMemoryStorageGateway
from apps.messaging.models import DirectMessage
from apps.messaging.services import authorize_direct_conversation, create_or_get_direct_conversation
from apps.privacy.models import PrivacySettings

e2ee_rls_migration = importlib.import_module("apps.e2ee.migrations.0002_enable_e2ee_postgresql_rls")


def _auth_hdr(
    jwt_keys: dict, uid: uuid.UUID, phone: str, dev_id: uuid.UUID | None = None
) -> dict[str, str]:
    tok = jwt_keys["mint_token"](sub=str(uid), phone=phone, session_id=str(uuid.uuid4()))
    hdrs = {"HTTP_AUTHORIZATION": f"Bearer {tok}"}
    if dev_id is not None:
        hdrs["HTTP_X_CLIENT_DEVICE_ID"] = str(dev_id)
    return hdrs


def _generate_p256_device_bundle(
    auth_user_id: uuid.UUID, device_id: uuid.UUID, key_version: int = 1
) -> dict:
    sig_priv = ec.generate_private_key(ec.SECP256R1())
    id_priv = ec.generate_private_key(ec.SECP256R1())
    sig_raw = sig_priv.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    id_raw = id_priv.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    challenge = build_device_pop_challenge(
        auth_user_id=auth_user_id,
        device_id=device_id,
        ciphersuite=CIPHERSUITE_P256,
        signing_pub_raw=sig_raw,
        identity_pub_raw=id_raw,
        key_version=key_version,
    )
    der_sig = sig_priv.sign(challenge, ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der_sig)
    p1363_sig = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    kps = [
        base64.b64encode(
            hashlib.sha512(f"kp-{device_id}-v{key_version}-{i}".encode()).digest() + b"\xaa" * 32
        ).decode("ascii")
        for i in range(4)
    ]
    return {
        "sig_priv": sig_priv,
        "id_priv": id_priv,
        "ciphersuite": CIPHERSUITE_P256,
        "signing_public_key_b64": base64.b64encode(sig_raw).decode("ascii"),
        "identity_public_key_b64": base64.b64encode(id_raw).decode("ascii"),
        "proof_signature_b64": base64.b64encode(p1363_sig).decode("ascii"),
        "key_packages": kps,
    }


def _seed_connected_users() -> tuple[uuid.UUID, uuid.UUID, str, str]:
    uid_a = uuid.uuid4()
    uid_b = uuid.uuid4()
    for uid, name in ((uid_a, "Aarav"), (uid_b, "Meera")):
        with rls_user_atomic(uid, allow_identity_mapping=True):
            prof, _ = ensure_user_records(auth_user_id=uid)
            prof.display_name = name
            prof.save(update_fields=["display_name"])
            PrivacySettings.objects.filter(auth_user_id=uid).update(group_add_permission="contacts")
    with rls_user_atomic(uid_a):
        authorize_direct_conversation(user_a=uid_a, user_b=uid_b, granted_by=uid_a)
        conv, _ = create_or_get_direct_conversation(
            actor_auth_user_id=uid_a,
            recipient_auth_user_id=uid_b,
        )
        inv = create_contact_invitation(creator_auth_user_id=uid_a, max_uses=2)
    with rls_user_atomic(uid_b):
        req = redeem_contact_invitation(redeemer_auth_user_id=uid_b, raw_token=inv["invite_token"])
    with rls_user_atomic(uid_a):
        c_b = accept_contact_request(actor_auth_user_id=uid_a, request_id=uuid.UUID(req["id"]))
        grp, _ = create_group(
            creator_auth_user_id=uid_a,
            name="Encrypted Project",
            member_contact_ids=[uuid.UUID(c_b["id"])],
        )
    return uid_a, uid_b, str(conv.id), grp["id"]


def test_e2ee_rls_sql_admin_and_log_scrubbing() -> None:
    sql = e2ee_rls_migration.E2EE_RLS_FORWARD_SQL
    for tbl in (
        "e2ee_device_keys",
        "e2ee_key_packages",
        "e2ee_mls_commits",
        "e2ee_mls_welcomes",
        "e2ee_peer_verifications",
        "e2ee_device_provisions",
        "e2ee_encrypted_backups",
        "audio_call_e2ee_keys",
    ):
        assert tbl in sql
    assert "ENABLE ROW LEVEL SECURITY" in sql
    assert "FORCE ROW LEVEL SECURITY" in sql
    assert "CREATE OR REPLACE FUNCTION public.can_lookup_user_e2ee_keys" in sql
    assert "CREATE POLICY rls_e2ee_commits_select" in sql
    assert "CREATE POLICY rls_e2ee_commits_insert" in sql
    assert "rls_e2ee_commits_update" not in sql
    assert "REVOKE ALL ON TABLE public.%I FROM anon" in sql

    assert "proof_signature_b64" in E2eeDeviceKeyAdmin.exclude
    assert "commit_b64" in E2eeMlsCommitAdmin.exclude
    assert E2eeMlsWelcome not in django_admin.site._registry
    assert E2eeEncryptedBackup not in django_admin.site._registry
    assert AudioCallE2eeKeyEnvelope not in django_admin.site._registry

    scrubbed = scrub_sensitive_text(
        "ciphertext_b64=abc123private cek_b64=deadbeef call_media_key=xyz private_key=pemdata"
    )
    assert "abc123private" not in scrubbed
    assert "deadbeef" not in scrubbed
    assert "pemdata" not in scrubbed


@pytest.mark.django_db
def test_device_pop_approval_provisioning_and_revocation(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
) -> None:
    uid_a, uid_b, conv_id, _grp_id = _seed_connected_users()
    dev_a1 = uuid.uuid4()
    bundle_a1 = _generate_p256_device_bundle(uid_a, dev_a1)

    # Reject forbidden private key fields
    bad_priv_resp = api_client.post(
        "/api/v1/e2ee/devices/register/",
        data={
            "device_id": str(dev_a1),
            "device_label": "Primary Desktop",
            "platform": "web",
            "ciphersuite": bundle_a1["ciphersuite"],
            "identity_public_key_b64": bundle_a1["identity_public_key_b64"],
            "signing_public_key_b64": bundle_a1["signing_public_key_b64"],
            "proof_signature_b64": bundle_a1["proof_signature_b64"],
            "private_key": "must-reject",
        },
        format="json",
        **_auth_hdr(jwt_keys, uid_a, "+14155559101"),
    )
    assert bad_priv_resp.status_code == 400

    # Reject forged PoP signature
    forged_resp = api_client.post(
        "/api/v1/e2ee/devices/register/",
        data={
            "device_id": str(dev_a1),
            "device_label": "Primary Desktop",
            "platform": "web",
            "ciphersuite": bundle_a1["ciphersuite"],
            "identity_public_key_b64": bundle_a1["identity_public_key_b64"],
            "signing_public_key_b64": bundle_a1["signing_public_key_b64"],
            "proof_signature_b64": base64.b64encode(b"\x01" * 64).decode("ascii"),
        },
        format="json",
        **_auth_hdr(jwt_keys, uid_a, "+14155559101"),
    )
    assert forged_resp.status_code == 400

    # First device activates automatically
    ok1 = api_client.post(
        "/api/v1/e2ee/devices/register/",
        data={
            "device_id": str(dev_a1),
            "device_label": "Primary Desktop",
            "platform": "web",
            "ciphersuite": bundle_a1["ciphersuite"],
            "identity_public_key_b64": bundle_a1["identity_public_key_b64"],
            "signing_public_key_b64": bundle_a1["signing_public_key_b64"],
            "proof_signature_b64": bundle_a1["proof_signature_b64"],
            "key_packages": bundle_a1["key_packages"],
        },
        format="json",
        **_auth_hdr(jwt_keys, uid_a, "+14155559101"),
    )
    assert ok1.status_code == 201
    assert ok1.json()["trust_state"] == "active"
    assert ok1.json()["available_key_packages"] == 4

    # Second device must land in pending_approval
    dev_a2 = uuid.uuid4()
    bundle_a2 = _generate_p256_device_bundle(uid_a, dev_a2)
    ok2 = api_client.post(
        "/api/v1/e2ee/devices/register/",
        data={
            "device_id": str(dev_a2),
            "device_label": "Mobile Companion",
            "platform": "web",
            "ciphersuite": bundle_a2["ciphersuite"],
            "identity_public_key_b64": bundle_a2["identity_public_key_b64"],
            "signing_public_key_b64": bundle_a2["signing_public_key_b64"],
            "proof_signature_b64": bundle_a2["proof_signature_b64"],
            "key_packages": bundle_a2["key_packages"],
        },
        format="json",
        **_auth_hdr(jwt_keys, uid_a, "+14155559101"),
    )
    assert ok2.status_code == 201
    assert ok2.json()["trust_state"] == "pending_approval"

    # Pending device cannot approve itself
    self_approve = api_client.post(
        f"/api/v1/e2ee/devices/{dev_a2}/approve/",
        data={"approving_device_id": str(dev_a2)},
        format="json",
        **_auth_hdr(jwt_keys, uid_a, "+14155559101", dev_a2),
    )
    assert self_approve.status_code == 403

    # Outsider cannot approve uid_a's device
    outsider_approve = api_client.post(
        f"/api/v1/e2ee/devices/{dev_a2}/approve/",
        data={"approving_device_id": str(dev_a1)},
        format="json",
        **_auth_hdr(jwt_keys, uid_b, "+14155559102"),
    )
    assert outsider_approve.status_code == 403

    # Active device approves dev_a2 with encrypted provisioning envelope
    approve_ok = api_client.post(
        f"/api/v1/e2ee/devices/{dev_a2}/approve/",
        data={
            "approving_device_id": str(dev_a1),
            "provision_envelope": {
                "ephemeral_public_key_b64": bundle_a1["identity_public_key_b64"],
                "nonce_b64": base64.b64encode(b"n" * 12).decode("ascii"),
                "ciphertext_b64": base64.b64encode(b"encrypted-history-key-wrap").decode("ascii"),
            },
        },
        format="json",
        **_auth_hdr(jwt_keys, uid_a, "+14155559101", dev_a1),
    )
    assert approve_ok.status_code == 200
    assert approve_ok.json()["trust_state"] == "active"

    # dev_a2 consumes provisioning envelope ONCE
    prov_get = api_client.get(
        f"/api/v1/e2ee/devices/{dev_a2}/provision/",
        **_auth_hdr(jwt_keys, uid_a, "+14155559101", dev_a2),
    )
    assert prov_get.status_code == 200
    assert prov_get.json()["provision"]["approving_device_id"] == str(dev_a1)
    prov_replay = api_client.get(
        f"/api/v1/e2ee/devices/{dev_a2}/provision/",
        **_auth_hdr(jwt_keys, uid_a, "+14155559101", dev_a2),
    )
    assert prov_replay.status_code == 200
    assert prov_replay.json()["provision"] is None

    # Revoke dev_a2 via /api/v1/me/devices/<id>/revoke/
    rev_resp = api_client.post(
        f"/api/v1/me/devices/{dev_a2}/revoke/",
        **_auth_hdr(jwt_keys, uid_a, "+14155559101", dev_a1),
    )
    assert rev_resp.status_code == 200
    assert rev_resp.json()["revoked"] is True
    assert E2eeKeyPackage.objects.filter(device_id=dev_a2, consumed_at__isnull=True).count() == 0

    # Revoked device cannot approve/re-enroll
    reenroll = api_client.post(
        "/api/v1/e2ee/devices/register/",
        data={
            "device_id": str(dev_a2),
            "ciphersuite": bundle_a2["ciphersuite"],
            "identity_public_key_b64": bundle_a2["identity_public_key_b64"],
            "signing_public_key_b64": bundle_a2["signing_public_key_b64"],
            "proof_signature_b64": bundle_a2["proof_signature_b64"],
        },
        format="json",
        **_auth_hdr(jwt_keys, uid_a, "+14155559101"),
    )
    assert reenroll.status_code == 403

    # Verify zero-knowledge backup enforces PBKDF2 iterations >= 200000
    bad_backup = api_client.put(
        "/api/v1/e2ee/backup/",
        data={
            "kdf_salt_b64": base64.b64encode(b"s" * 16).decode("ascii"),
            "kdf_iterations": 1000,
            "nonce_b64": base64.b64encode(b"n" * 12).decode("ascii"),
            "ciphertext_b64": base64.b64encode(b"cipher" * 6).decode("ascii"),
        },
        format="json",
        **_auth_hdr(jwt_keys, uid_a, "+14155559101", dev_a1),
    )
    assert bad_backup.status_code == 400
    ok_backup = api_client.put(
        "/api/v1/e2ee/backup/",
        data={
            "kdf_salt_b64": base64.b64encode(b"s" * 16).decode("ascii"),
            "kdf_iterations": 600000,
            "nonce_b64": base64.b64encode(b"n" * 12).decode("ascii"),
            "ciphertext_b64": base64.b64encode(b"cipher" * 6).decode("ascii"),
        },
        format="json",
        **_auth_hdr(jwt_keys, uid_a, "+14155559101", dev_a1),
    )
    assert ok_backup.status_code == 200
    get_backup = api_client.get(
        "/api/v1/e2ee/backup/", **_auth_hdr(jwt_keys, uid_a, "+14155559101")
    )
    assert get_backup.status_code == 200
    assert get_backup.json()["backup"]["kdf_iterations"] == 600000
    del_backup = api_client.delete(
        "/api/v1/e2ee/backup/", **_auth_hdr(jwt_keys, uid_a, "+14155559101")
    )
    assert del_backup.status_code == 200


@pytest.mark.django_db
def test_mls_commits_anti_downgrade_verification_and_group_roster_privacy(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
) -> None:
    uid_a, uid_b, conv_id, grp_id = _seed_connected_users()
    uid_outsider = uuid.uuid4()
    with rls_user_atomic(uid_outsider):
        ensure_user_records(auth_user_id=uid_outsider)

    dev_a = uuid.uuid4()
    dev_b = uuid.uuid4()
    b_a = _generate_p256_device_bundle(uid_a, dev_a)
    b_b = _generate_p256_device_bundle(uid_b, dev_b)
    for uid, phone, dev_id, bun in (
        (uid_a, "+14155559201", dev_a, b_a),
        (uid_b, "+14155559202", dev_b, b_b),
    ):
        r = api_client.post(
            "/api/v1/e2ee/devices/register/",
            data={
                "device_id": str(dev_id),
                "ciphersuite": bun["ciphersuite"],
                "identity_public_key_b64": bun["identity_public_key_b64"],
                "signing_public_key_b64": bun["signing_public_key_b64"],
                "proof_signature_b64": bun["proof_signature_b64"],
                "key_packages": bun["key_packages"],
            },
            format="json",
            **_auth_hdr(jwt_keys, uid, phone),
        )
        assert r.status_code == 201

    # Atomically claim one-time KeyPackages for 1:1 conversation
    claim = api_client.post(
        f"/api/v1/e2ee/conversations/{conv_id}/bundles/claim/",
        **_auth_hdr(jwt_keys, uid_a, "+14155559201", dev_a),
    )
    assert claim.status_code == 200
    c_json = claim.json()
    assert len(c_json["devices"]) == 2
    assert c_json["verification"]["safety_number_60"]
    safety_60 = c_json["verification"]["safety_number_60"]

    # Peer safety number is symmetric and verification requires matching digits
    peer_status = api_client.get(
        f"/api/v1/e2ee/conversations/{conv_id}/status/",
        **_auth_hdr(jwt_keys, uid_b, "+14155559202", dev_b),
    )
    assert peer_status.status_code == 200
    assert peer_status.json()["verification"]["safety_number_60"] == safety_60

    bad_verify = api_client.post(
        f"/api/v1/e2ee/conversations/{conv_id}/verify/",
        data={"expected_safety_number_60": "0" * 60},
        format="json",
        **_auth_hdr(jwt_keys, uid_a, "+14155559201", dev_a),
    )
    assert bad_verify.status_code == 409

    good_verify = api_client.post(
        f"/api/v1/e2ee/conversations/{conv_id}/verify/",
        data={"expected_safety_number_60": safety_60},
        format="json",
        **_auth_hdr(jwt_keys, uid_a, "+14155559201", dev_a),
    )
    assert good_verify.status_code == 200
    assert good_verify.json()["verification_state"] == "verified"

    # Commit initial epoch 0 -> 1 on 1:1 conversation
    commit_payload = {
        "sender_device_id": str(dev_a),
        "target_type": "direct_conversation",
        "target_id": conv_id,
        "expected_epoch": 0,
        "commit_kind": "init",
        "commit_b64": base64.b64encode(b"mls-commit-frame-epoch-1").decode("ascii"),
        "ratchet_tree_b64": base64.b64encode(b"mls-ratchet-tree-epoch-1").decode("ascii"),
        "welcomes": [
            {
                "recipient_device_id": str(dev_b),
                "welcome_b64": base64.b64encode(b"mls-welcome-frame-epoch-1").decode("ascii"),
            }
        ],
    }
    commit_ok = api_client.post(
        "/api/v1/e2ee/commits/",
        data=commit_payload,
        format="json",
        **_auth_hdr(jwt_keys, uid_a, "+14155559201", dev_a),
    )
    assert commit_ok.status_code == 201
    assert commit_ok.json()["commit"]["epoch"] == 1

    # Stale expected_epoch returns 409 epoch_mismatch with missed_commits
    commit_conflict = api_client.post(
        "/api/v1/e2ee/commits/",
        data={**commit_payload, "sender_device_id": str(dev_b)},
        format="json",
        **_auth_hdr(jwt_keys, uid_b, "+14155559202", dev_b),
    )
    assert commit_conflict.status_code == 409
    assert commit_conflict.json()["error"]["code"] == "epoch_mismatch"
    assert len(commit_conflict.json()["missed_commits"]) == 1

    # Recipient sees pending welcome & acknowledges
    w_list = api_client.get(
        "/api/v1/e2ee/welcomes/pending/",
        **_auth_hdr(jwt_keys, uid_b, "+14155559202", dev_b),
    )
    assert w_list.status_code == 200
    assert len(w_list.json()["welcomes"]) == 1
    w_id = w_list.json()["welcomes"][0]["id"]
    w_ack = api_client.post(
        f"/api/v1/e2ee/welcomes/{w_id}/ack/",
        **_auth_hdr(jwt_keys, uid_b, "+14155559202", dev_b),
    )
    assert w_ack.status_code == 200

    # Once E2EE is enabled, plaintext downgrade MUST be rejected (409)
    downgrade_resp = api_client.post(
        f"/api/v1/conversations/{conv_id}/messages/",
        data={"content": "Should be blocked", "client_message_id": "msg-plain-1"},
        format="json",
        **_auth_hdr(jwt_keys, uid_a, "+14155559201", dev_a),
    )
    assert downgrade_resp.status_code == 409

    # Valid encrypted message persists ciphertext only, content="" in DB
    cipher_msg = base64.b64encode(b"mls-app-ciphertext-hello-world" * 2).decode("ascii")
    enc_send = api_client.post(
        f"/api/v1/conversations/{conv_id}/messages/",
        data={
            "encryption_version": 1,
            "mls_epoch": 1,
            "sender_device_id": str(dev_a),
            "ciphertext_b64": cipher_msg,
            "client_message_id": "msg-enc-1",
        },
        format="json",
        **_auth_hdr(jwt_keys, uid_a, "+14155559201", dev_a),
    )
    assert enc_send.status_code == 201
    msg_id = enc_send.json()["id"]
    db_msg = DirectMessage.objects.get(id=msg_id)
    assert db_msg.content == ""
    assert db_msg.ciphertext_b64 == cipher_msg
    assert db_msg.encryption_version == 1

    # Reply to encrypted message never leaks excerpt on server
    enc_reply = api_client.post(
        f"/api/v1/conversations/{conv_id}/messages/",
        data={
            "encryption_version": 1,
            "mls_epoch": 1,
            "sender_device_id": str(dev_b),
            "ciphertext_b64": cipher_msg,
            "reply_to_message_id": msg_id,
            "client_message_id": "msg-enc-2",
        },
        format="json",
        **_auth_hdr(jwt_keys, uid_b, "+14155559202", dev_b),
    )
    assert enc_reply.status_code == 201
    assert enc_reply.json()["reply_to"]["excerpt"] == ""

    # Server-side forward is rejected (must client re-encrypt)
    fwd_resp = api_client.post(
        f"/api/v1/messages/{msg_id}/forward/",
        data={"target_conversation_id": conv_id},
        format="json",
        **_auth_hdr(jwt_keys, uid_b, "+14155559202", dev_b),
    )
    assert fwd_resp.status_code == 403

    # Delete for everyone wipes ciphertext_b64 completely
    del_resp = api_client.post(
        f"/api/v1/messages/{msg_id}/delete/",
        data={"scope": "everyone"},
        format="json",
        **_auth_hdr(jwt_keys, uid_a, "+14155559201", dev_a),
    )
    assert del_resp.status_code == 200
    db_msg.refresh_from_db()
    assert db_msg.ciphertext_b64 == ""

    # Peer key rotation flips verified -> identity_changed immediately (no silent re-trust!)
    b_b_rot = _generate_p256_device_bundle(uid_b, dev_b, key_version=2)
    rot_resp = api_client.post(
        "/api/v1/e2ee/devices/register/",
        data={
            "device_id": str(dev_b),
            "ciphersuite": b_b_rot["ciphersuite"],
            "identity_public_key_b64": b_b_rot["identity_public_key_b64"],
            "signing_public_key_b64": b_b_rot["signing_public_key_b64"],
            "proof_signature_b64": b_b_rot["proof_signature_b64"],
        },
        format="json",
        **_auth_hdr(jwt_keys, uid_b, "+14155559202"),
    )
    assert rot_resp.status_code == 201
    after_rot = api_client.get(
        f"/api/v1/e2ee/conversations/{conv_id}/status/",
        **_auth_hdr(jwt_keys, uid_a, "+14155559201", dev_a),
    )
    assert after_rot.status_code == 200
    assert after_rot.json()["verification"]["identity_changed"] is True
    assert after_rot.json()["verification"]["verification_state"] == "identity_changed"
    assert after_rot.json()["mls_rekey_required"] is True

    # Sending encrypted message while mls_rekey_required=True must block until rekey commit
    blocked_send = api_client.post(
        f"/api/v1/conversations/{conv_id}/messages/",
        data={
            "encryption_version": 1,
            "mls_epoch": 1,
            "sender_device_id": str(dev_a),
            "ciphertext_b64": cipher_msg,
            "client_message_id": "msg-enc-rekey-blocked",
        },
        format="json",
        **_auth_hdr(jwt_keys, uid_a, "+14155559201", dev_a),
    )
    assert blocked_send.status_code == 409

    # Group ordinary roster privacy remains strictly display_name ONLY while group E2EE works!
    roster_resp = api_client.get(
        f"/api/v1/groups/{grp_id}/members/",
        **_auth_hdr(jwt_keys, uid_a, "+14155559201", dev_a),
    )
    assert roster_resp.status_code == 200
    for member_entry in roster_resp.json()["members"]:
        assert set(member_entry.keys()) == {"display_name"}

    grp_claim_empty = api_client.post(
        f"/api/v1/e2ee/groups/{grp_id}/bundles/claim/",
        **_auth_hdr(jwt_keys, uid_a, "+14155559201", dev_a),
    )
    assert grp_claim_empty.status_code == 409

    # Replenish KeyPackages for rotated device and re-claim successfully
    replenish = api_client.post(
        "/api/v1/e2ee/devices/key-packages/",
        data={"device_id": str(dev_b), "key_packages": b_b_rot["key_packages"]},
        format="json",
        **_auth_hdr(jwt_keys, uid_b, "+14155559202", dev_b),
    )
    assert replenish.status_code == 201
    assert replenish.json()["available_key_packages"] == 4

    grp_claim = api_client.post(
        f"/api/v1/e2ee/groups/{grp_id}/bundles/claim/",
        **_auth_hdr(jwt_keys, uid_a, "+14155559201", dev_a),
    )
    assert grp_claim.status_code == 200
    grp_commit = api_client.post(
        "/api/v1/e2ee/commits/",
        data={
            "sender_device_id": str(dev_a),
            "target_type": "group",
            "target_id": grp_id,
            "expected_epoch": 0,
            "commit_kind": "init",
            "commit_b64": base64.b64encode(b"mls-group-commit-epoch-1").decode("ascii"),
            "welcomes": [
                {
                    "recipient_device_id": str(dev_b),
                    "welcome_b64": base64.b64encode(b"mls-group-welcome-1").decode("ascii"),
                }
            ],
        },
        format="json",
        **_auth_hdr(jwt_keys, uid_a, "+14155559201", dev_a),
    )
    assert grp_commit.status_code == 201
    grp_msg = api_client.post(
        f"/api/v1/groups/{grp_id}/messages/",
        data={
            "encryption_version": 1,
            "mls_epoch": 1,
            "sender_device_id": str(dev_a),
            "ciphertext_b64": cipher_msg,
            "client_message_id": "grp-enc-1",
        },
        format="json",
        **_auth_hdr(jwt_keys, uid_a, "+14155559201", dev_a),
    )
    assert grp_msg.status_code == 201
    assert GroupMessage.objects.get(id=grp_msg.json()["id"]).content == ""

    # Outsider cannot read group commits
    out_commits = api_client.get(
        f"/api/v1/e2ee/commits/?target_type=group&target_id={grp_id}",
        **_auth_hdr(jwt_keys, uid_outsider, "+14155559999"),
    )
    assert out_commits.status_code == 403


@pytest.mark.django_db
def test_e2ee_media_encryption_and_call_sframe_keys(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gateway = InMemoryStorageGateway()
    monkeypatch.setattr("apps.media.storage.get_storage_gateway", lambda: gateway)
    monkeypatch.setattr("apps.media.services.get_storage_gateway", lambda: gateway)
    lk = InMemoryLiveKitGateway()
    monkeypatch.setattr("apps.calls.services.get_livekit_gateway", lambda: lk)
    monkeypatch.setattr("apps.calls.group_services.get_livekit_gateway", lambda: lk)

    uid_a, uid_b, conv_id, grp_id = _seed_connected_users()
    dev_a = uuid.uuid4()
    dev_b = uuid.uuid4()
    b_a = _generate_p256_device_bundle(uid_a, dev_a)
    b_b = _generate_p256_device_bundle(uid_b, dev_b)
    for uid, phone, dev_id, bun in (
        (uid_a, "+14155559301", dev_a, b_a),
        (uid_b, "+14155559302", dev_b, b_b),
    ):
        api_client.post(
            "/api/v1/e2ee/devices/register/",
            data={
                "device_id": str(dev_id),
                "ciphersuite": bun["ciphersuite"],
                "identity_public_key_b64": bun["identity_public_key_b64"],
                "signing_public_key_b64": bun["signing_public_key_b64"],
                "proof_signature_b64": bun["proof_signature_b64"],
                "key_packages": bun["key_packages"],
            },
            format="json",
            **_auth_hdr(jwt_keys, uid, phone),
        )

    # Enable conversation E2EE epoch 1
    api_client.post(
        "/api/v1/e2ee/commits/",
        data={
            "sender_device_id": str(dev_a),
            "target_type": "direct_conversation",
            "target_id": conv_id,
            "expected_epoch": 0,
            "commit_kind": "init",
            "commit_b64": base64.b64encode(b"mls-commit-media-test").decode("ascii"),
        },
        format="json",
        **_auth_hdr(jwt_keys, uid_a, "+14155559301", dev_a),
    )

    # Plaintext attachment upload refused once E2EE enabled
    plain_att = api_client.post(
        "/api/v1/media/upload-sessions/",
        data={
            "target_type": "direct_conversation",
            "target_id": conv_id,
            "media_category": "image",
            "filename": "leak_secret.jpg",
            "declared_mime_type": "image/jpeg",
            "size_bytes": 1200,
        },
        format="json",
        **_auth_hdr(jwt_keys, uid_a, "+14155559301", dev_a),
    )
    assert plain_att.status_code == 400

    # E2EE encrypted attachment + thumbnail anonymizes filename/MIME and validates SHA-256
    cipher_blob = b"\x99\xaa\xbb" + b"opaque-aes-gcm-ciphertext" * 4
    thumb_blob = b"\x77\x88" + b"opaque-thumb-aes-gcm" * 2
    cipher_sha = hashlib.sha256(cipher_blob).hexdigest()
    init_e2ee_att = api_client.post(
        "/api/v1/media/upload-sessions/",
        data={
            "target_type": "direct_conversation",
            "target_id": conv_id,
            "media_category": "image",
            "filename": "should-be-anonymized.png",
            "declared_mime_type": "image/png",
            "size_bytes": len(cipher_blob),
            "encryption_scheme": "client_e2ee_aes_gcm",
            "ciphertext_sha256": cipher_sha,
            "has_encrypted_thumbnail": True,
            "thumbnail_size_bytes": len(thumb_blob),
        },
        format="json",
        **_auth_hdr(jwt_keys, uid_a, "+14155559301", dev_a),
    )
    assert init_e2ee_att.status_code == 201
    init_json = init_e2ee_att.json()
    att_id = init_json["attachment"]["id"]
    assert init_json["attachment"]["original_filename"] == "encrypted.bin"
    assert init_json["attachment"]["mime_type"] == "application/octet-stream"
    assert "thumbnail_upload" in init_json

    for up_obj, payload in (
        (init_json["upload"], cipher_blob),
        (init_json["thumbnail_upload"], thumb_blob),
    ):
        parsed = urlparse(up_obj["url"])
        bucket, key = parsed.path.split("/object/upload/sign/", 1)[1].split("/", 1)
        gateway.put_via_signed_upload(bucket, key, payload, "application/octet-stream")

    comp = api_client.post(
        f"/api/v1/media/upload-sessions/{att_id}/complete/",
        **_auth_hdr(jwt_keys, uid_a, "+14155559301", dev_a),
    )
    assert comp.status_code == 200
    assert comp.json()["status"] == "ready"
    att_db = MediaAttachment.objects.get(id=att_id)
    assert att_db.encryption_scheme == MediaAttachment.EncryptionScheme.CLIENT_E2EE_AES_GCM
    assert att_db.original_filename == "encrypted.bin"

    # Bind encrypted attachment to E2EE message
    msg_with_att = api_client.post(
        f"/api/v1/conversations/{conv_id}/messages/",
        data={
            "encryption_version": 1,
            "mls_epoch": 1,
            "sender_device_id": str(dev_a),
            "ciphertext_b64": base64.b64encode(b"mls-wrapped-file-cek-metadata").decode("ascii"),
            "attachment_ids": [att_id],
            "client_message_id": "enc-media-1",
        },
        format="json",
        **_auth_hdr(jwt_keys, uid_a, "+14155559301", dev_a),
    )
    assert msg_with_att.status_code == 201
    dl = api_client.get(
        f"/api/v1/media/{att_id}/download/?variant=thumbnail",
        **_auth_hdr(jwt_keys, uid_b, "+14155559302", dev_b),
    )
    assert dl.status_code == 200
    assert dl.json()["filename"] == "encrypted.bin"
    assert dl.json()["mime_type"] == "application/octet-stream"

    # Group audio call SFrame E2EE distribution and removal purge
    call_resp = api_client.post(
        f"/api/v1/groups/{grp_id}/calls/",
        data={"client_call_id": "grp-call-e2ee-1"},
        format="json",
        **_auth_hdr(jwt_keys, uid_a, "+14155559301", dev_a),
    )
    assert call_resp.status_code == 201
    call_id = call_resp.json()["call"]["id"]
    assert call_resp.json()["call"]["e2ee_enabled"] is False  # Not claimed before key distribution!

    # B joins group call
    join_b = api_client.post(
        f"/api/v1/groups/{grp_id}/calls/{call_id}/join/",
        **_auth_hdr(jwt_keys, uid_b, "+14155559302", dev_b),
    )
    assert join_b.status_code == 200

    # A distributes wrapped SFrame media keys to A and B active devices
    pub_keys = api_client.post(
        f"/api/v1/calls/{call_id}/e2ee-keys/",
        data={
            "sender_device_id": str(dev_a),
            "key_epoch": 1,
            "mls_epoch": 1,
            "envelopes": [
                {
                    "recipient_device_id": str(dev_a),
                    "ciphertext_b64": base64.b64encode(b"wrapped-sframe-key-for-a").decode("ascii"),
                },
                {
                    "recipient_device_id": str(dev_b),
                    "ciphertext_b64": base64.b64encode(b"wrapped-sframe-key-for-b").decode("ascii"),
                },
            ],
        },
        format="json",
        **_auth_hdr(jwt_keys, uid_a, "+14155559301", dev_a),
    )
    assert pub_keys.status_code == 201
    assert pub_keys.json()["encryption_mode"] == AudioCall.EncryptionMode.SFRAME_E2EE_V1

    # B fetches wrapped key for dev_b only
    fetch_b = api_client.get(
        f"/api/v1/calls/{call_id}/e2ee-keys/",
        **_auth_hdr(jwt_keys, uid_b, "+14155559302", dev_b),
    )
    assert fetch_b.status_code == 200
    assert fetch_b.json()["envelopes"][0]["recipient_device_id"] == str(dev_b)

    # Admin A removes B from group -> B's call envelopes must be purged immediately & access denied
    roster_admin = api_client.get(
        f"/api/v1/groups/{grp_id}/admin/members/",
        **_auth_hdr(jwt_keys, uid_a, "+14155559301", dev_a),
    )
    pid_b = next(m["participant_id"] for m in roster_admin.json()["members"] if not m["is_self"])
    rem_b = api_client.delete(
        f"/api/v1/groups/{grp_id}/members/{pid_b}/",
        **_auth_hdr(jwt_keys, uid_a, "+14155559301", dev_a),
    )
    assert rem_b.status_code == 200
    assert (
        AudioCallE2eeKeyEnvelope.objects.filter(
            call_id=call_id, recipient_auth_user_id=uid_b
        ).count()
        == 0
    )
    fetch_b_after = api_client.get(
        f"/api/v1/calls/{call_id}/e2ee-keys/",
        **_auth_hdr(jwt_keys, uid_b, "+14155559302", dev_b),
    )
    assert fetch_b_after.status_code == 403

    # Verify check command runs cleanly with all new migrations present
    call_command("check")


def test_user_devices_peer_lookup_rls_migration_sql() -> None:
    import importlib

    mod = importlib.import_module("apps.e2ee.migrations.0007_user_devices_peer_lookup_rls")
    sql = mod.USER_DEVICES_PEER_RLS_FORWARD_SQL
    assert "CREATE POLICY rls_user_devices_select ON public.user_devices" in sql
    assert "USING (public.can_lookup_user_e2ee_keys(auth_user_id))" in sql
    for verb in ("insert", "update", "delete"):
        assert f"CREATE POLICY rls_user_devices_{verb} ON public.user_devices" in sql
    assert "pg_catalog.current_setting('app.current_auth_user_id', true)" in sql
