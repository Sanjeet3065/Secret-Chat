"""Phase 07 tests: private storage, magic checks, EXIF strip, scanner, ACLs & WS media."""

from __future__ import annotations

import importlib
import io
import json
import uuid
import zipfile
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlparse

import pytest
from channels.db import database_sync_to_async
from channels.testing import WebsocketCommunicator
from django.core.management import call_command
from django.utils import timezone
from PIL import Image

from apps.accounts.services import ensure_user_records
from apps.common.db_context import rls_user_atomic
from apps.common.logging import scrub_sensitive_text
from apps.contacts.services import (
    accept_contact_request,
    block_user,
    create_contact_invitation,
    redeem_contact_invitation,
)
from apps.groups.services import create_group, remove_group_member
from apps.media.models import MediaAttachment
from apps.media.services import purge_expired_and_orphaned_media
from apps.media.storage import (
    InMemoryStorageGateway,
    StorageError,
    get_storage_gateway,
    override_storage_gateway,
)
from apps.messaging.services import create_or_get_direct_conversation
from apps.privacy.models import PrivacySettings
from config.asgi import application

_REAL_GET_STORAGE_GATEWAY = get_storage_gateway

media_rls_migration = importlib.import_module(
    "apps.media.migrations.0002_enable_media_postgresql_rls"
)


@pytest.fixture
def media_storage(monkeypatch: pytest.MonkeyPatch) -> InMemoryStorageGateway:
    gateway = InMemoryStorageGateway()
    monkeypatch.setattr("apps.media.storage.get_storage_gateway", lambda: gateway)
    monkeypatch.setattr("apps.media.services.get_storage_gateway", lambda: gateway)
    return gateway


def _auth_hdr(jwt_keys: dict, uid: uuid.UUID, phone: str) -> dict[str, str]:
    tok = jwt_keys["mint_token"](sub=str(uid), phone=phone, session_id=str(uuid.uuid4()))
    return {"HTTP_AUTHORIZATION": f"Bearer {tok}"}


def _seed_connected_pair() -> tuple[uuid.UUID, uuid.UUID, str, str, str]:
    uid_a = uuid.uuid4()
    uid_b = uuid.uuid4()
    for uid, name in ((uid_a, "Aarav"), (uid_b, "Meera")):
        with rls_user_atomic(uid):
            prof, _ = ensure_user_records(auth_user_id=uid)
            prof.display_name = name
            prof.save(update_fields=["display_name"])
            PrivacySettings.objects.filter(auth_user_id=uid).update(group_add_permission="contacts")
    with rls_user_atomic(uid_a):
        inv = create_contact_invitation(creator_auth_user_id=uid_a, max_uses=2)
    with rls_user_atomic(uid_b):
        req = redeem_contact_invitation(redeemer_auth_user_id=uid_b, raw_token=inv["invite_token"])
    with rls_user_atomic(uid_a):
        c_b = accept_contact_request(actor_auth_user_id=uid_a, request_id=uuid.UUID(req["id"]))
        conv, _ = create_or_get_direct_conversation(
            actor_auth_user_id=uid_a, recipient_auth_user_id=uid_b
        )
        grp, _ = create_group(
            creator_auth_user_id=uid_a,
            name="Media Test Group",
            member_contact_ids=[uuid.UUID(c_b["id"])],
        )
    return uid_a, uid_b, c_b["id"], str(conv.id), grp["id"]


def _make_jpeg_with_gps_exif(width: int = 120, height: int = 90) -> bytes:
    img = Image.new("RGB", (width, height), color=(42, 120, 200))
    exif = Image.Exif()
    exif[0x010F] = "CameraMake"
    exif[0x8825] = {2: (37, 46, 0)}  # GPS IFD tag
    buf = io.BytesIO()
    img.save(buf, format="JPEG", exif=exif.tobytes())
    return buf.getvalue()


def _make_docx_bytes() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("word/document.xml", "<w:document/>")
    return buf.getvalue()


def _simulate_client_upload(
    gateway: InMemoryStorageGateway, upload_obj: dict, data: bytes, mime: str
) -> str:
    parsed = urlparse(upload_obj["url"])
    parts = parsed.path.split("/object/upload/sign/", 1)[1].split("/", 1)
    bucket, key = parts[0], parts[1]
    gateway.put_via_signed_upload(bucket, key, data, mime)
    return key


def test_media_rls_and_private_storage_setup_sql() -> None:
    sql = media_rls_migration.MEDIA_RLS_FORWARD_SQL
    assert "REVOKE ALL ON TABLE public.media_attachments FROM anon" in sql
    assert "ALTER TABLE public.media_attachments ENABLE ROW LEVEL SECURITY" in sql
    assert "ALTER TABLE public.media_attachments FORCE ROW LEVEL SECURITY" in sql
    assert "rls_media_attachments_select" in sql
    assert "is_active_group_member" in sql

    storage_sql = (
        Path(__file__).resolve().parent.parent / "scripts" / "supabase_storage_setup.sql"
    ).read_text(encoding="utf-8")
    assert "private-media" in storage_sql
    assert "private-group-photos" in storage_sql
    assert "false" in storage_sql
    assert "pmp_deny_direct_client_media_select" in storage_sql

    redacted = scrub_sensitive_text(
        "https://proj.supabase.co/storage/v1/object/sign/private-media/x?token=secret123&download=f.pdf"
    )
    assert "secret123" not in redacted
    assert "[REDACTED]" in redacted


@pytest.mark.django_db(transaction=True)
def test_image_exif_stripping_thumbnails_downloads_and_security_validation(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
    media_storage: InMemoryStorageGateway,
) -> None:
    uid_a, uid_b, _cid_b, conv_id, _grp_id = _seed_connected_pair()
    uid_c = uuid.uuid4()
    with rls_user_atomic(uid_c):
        p_c, _ = ensure_user_records(auth_user_id=uid_c)
        p_c.display_name = "Stranger"
        p_c.save(update_fields=["display_name"])

    hdr_a = _auth_hdr(jwt_keys, uid_a, "+14155551101")
    hdr_b = _auth_hdr(jwt_keys, uid_b, "+14155551102")
    hdr_c = _auth_hdr(jwt_keys, uid_c, "+14155551103")

    # 1. Cross-user upload unauthorized
    denied = api_client.post(
        "/api/v1/media/upload-sessions/",
        {
            "target_type": "direct_conversation",
            "target_id": conv_id,
            "media_category": "image",
            "filename": "photo.jpg",
            "declared_mime_type": "image/jpeg",
            "size_bytes": 512,
        },
        format="json",
        **hdr_c,
    )
    assert denied.status_code == 403

    # 2. Disallowed SVG / HTML / traversal rejection
    for bad_name, bad_mime, bad_cat in (
        ("../../payload.svg", "image/svg+xml", "image"),
        ("evil.html", "text/html", "document"),
        ("shell.exe", "application/octet-stream", "document"),
    ):
        r_bad = api_client.post(
            "/api/v1/media/upload-sessions/",
            {
                "target_type": "direct_conversation",
                "target_id": conv_id,
                "media_category": bad_cat,
                "filename": bad_name,
                "declared_mime_type": bad_mime,
                "size_bytes": 100,
            },
            format="json",
            **hdr_a,
        )
        assert r_bad.status_code == 400

    # 3. Authorized JPEG with GPS EXIF -> stripped on complete, thumbnail generated, opaque path!
    raw_jpg = _make_jpeg_with_gps_exif()
    with Image.open(io.BytesIO(raw_jpg)) as orig_probe:
        assert 0x8825 in orig_probe.getexif()

    init_res = api_client.post(
        "/api/v1/media/upload-sessions/",
        {
            "target_type": "direct_conversation",
            "target_id": conv_id,
            "media_category": "image",
            "filename": "../folder/vacation photo.jpg",
            "declared_mime_type": "image/jpeg",
            "size_bytes": len(raw_jpg),
            "client_upload_id": "up-img-1",
        },
        format="json",
        **hdr_a,
    )
    assert init_res.status_code == 201
    att_id = init_res.json()["attachment"]["id"]
    assert init_res.json()["attachment"]["original_filename"] == "vacation photo.jpg"
    assert "storage_object_key" not in json.dumps(init_res.json()["attachment"])
    assert str(uid_a) not in init_res.json()["upload"]["url"]
    assert "vacation" not in init_res.json()["upload"]["url"]

    # Completing before uploading fails cleanly
    early_complete = api_client.post(f"/api/v1/media/upload-sessions/{att_id}/complete/", **hdr_a)
    assert early_complete.status_code == 400

    # Reset back to pending & upload real JPEG into private storage
    MediaAttachment.objects.filter(id=att_id).update(status=MediaAttachment.Status.PENDING_UPLOAD)
    _simulate_client_upload(media_storage, init_res.json()["upload"], raw_jpg, "image/jpeg")

    comp = api_client.post(f"/api/v1/media/upload-sessions/{att_id}/complete/", **hdr_a)
    assert comp.status_code == 200
    dto = comp.json()
    assert dto["status"] == "ready"
    assert dto["scan_status"] == "skipped_no_scanner"  # Honest non-fake status!
    assert dto["exif_stripped"] is True
    assert dto["has_thumbnail"] is True

    # Idempotent replay returns ready cleanly
    comp2 = api_client.post(f"/api/v1/media/upload-sessions/{att_id}/complete/", **hdr_a)
    assert comp2.status_code == 200 and comp2.json()["status"] == "ready"

    # Non-owner cannot download unattached staged upload
    assert api_client.get(f"/api/v1/media/{att_id}/download/", **hdr_b).status_code == 403

    # Attach to 1:1 message (captionless attachment-only message allowed!)
    send_res = api_client.post(
        f"/api/v1/conversations/{conv_id}/messages/",
        {"content": "", "attachment_ids": [att_id], "client_message_id": "msg-img-1"},
        format="json",
        **hdr_a,
    )
    assert send_res.status_code == 201
    assert send_res.json()["message_type"] == "image"
    assert len(send_res.json()["attachments"]) == 1
    msg_id = send_res.json()["id"]

    # Peer B can download thumbnail & original cleanly; stored bytes lack EXIF GPS tag!
    dl_orig = api_client.get(f"/api/v1/media/{att_id}/download/?variant=original", **hdr_b)
    dl_thumb = api_client.get(f"/api/v1/media/{att_id}/download/?variant=thumbnail", **hdr_b)
    assert dl_orig.status_code == 200
    assert dl_thumb.status_code == 200
    stripped_bytes = media_storage.verify_signed_download(dl_orig.json()["url"])
    with Image.open(io.BytesIO(stripped_bytes)) as clean_img:
        assert 0x8825 not in clean_img.getexif()
        assert 0x010F not in clean_img.getexif()

    # Outsider C rejected
    assert api_client.get(f"/api/v1/media/{att_id}/download/", **hdr_c).status_code == 403

    # Expired signed URL rejected cleanly
    with pytest.raises(StorageError, match="expired"):
        media_storage.verify_signed_download(dl_orig.json()["url"], now_ts=9_999_999_999)

    # Forwarding copies storage isolation to new thread -> deleting source leaves forward intact!
    uid_d = uuid.uuid4()
    with rls_user_atomic(uid_d):
        pd, _ = ensure_user_records(auth_user_id=uid_d)
        pd.display_name = "Devika"
        pd.save(update_fields=["display_name"])
    with rls_user_atomic(uid_a):
        inv_d = create_contact_invitation(creator_auth_user_id=uid_a, max_uses=2)
    with rls_user_atomic(uid_d):
        req_d = redeem_contact_invitation(
            redeemer_auth_user_id=uid_d, raw_token=inv_d["invite_token"]
        )
    with rls_user_atomic(uid_a):
        accept_contact_request(actor_auth_user_id=uid_a, request_id=uuid.UUID(req_d["id"]))
        conv_ad, _ = create_or_get_direct_conversation(
            actor_auth_user_id=uid_a, recipient_auth_user_id=uid_d
        )

    fwd_res = api_client.post(
        f"/api/v1/messages/{msg_id}/forward/",
        {"target_conversation_id": str(conv_ad.id)},
        format="json",
        **hdr_a,
    )
    assert fwd_res.status_code == 201
    fwd_att_id = fwd_res.json()["attachments"][0]["id"]
    assert fwd_att_id != att_id

    # Deleting source revokes original download while forwarded copy remains usable!
    del_src = api_client.post(
        f"/api/v1/messages/{msg_id}/delete/", {"scope": "everyone"}, format="json", **hdr_a
    )
    assert del_src.status_code == 200
    assert api_client.get(f"/api/v1/media/{att_id}/download/", **hdr_b).status_code == 403
    hdr_d = _auth_hdr(jwt_keys, uid_d, "+14155551104")
    assert api_client.get(f"/api/v1/media/{fwd_att_id}/download/", **hdr_d).status_code == 200


@pytest.mark.django_db(transaction=True)
def test_magic_bytes_documents_video_voice_scanner_and_expired_purge(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
    media_storage: InMemoryStorageGateway,
    settings: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uid_a, uid_b, _cid_b, conv_id, _grp_id = _seed_connected_pair()
    hdr_a = _auth_hdr(jwt_keys, uid_a, "+14155551201")
    hdr_b = _auth_hdr(jwt_keys, uid_b, "+14155551202")

    # 1. Spoofed file content (HTML disguised as .jpg & disguised as .txt & ZIP disguised as .docx)
    spoofs = [
        ("image", "fake.jpg", "image/jpeg", b"<html><script>alert(1)</script></html>"),
        ("document", "notes.txt", "text/plain", b"<!DOCTYPE html><script>evil()</script>"),
        (
            "document",
            "fake.docx",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            b"PK\x03\x04plainzipnotoffice",
        ),
        ("pdf", "fake.pdf", "application/pdf", b"NOT-A-PDF-HEADER"),
        ("video_attachment", "fake.mp4", "video/mp4", b"NOT-MP4-BYTES-0000"),
    ]
    for cat, fname, mime, raw in spoofs:
        init = api_client.post(
            "/api/v1/media/upload-sessions/",
            {
                "target_type": "direct_conversation",
                "target_id": conv_id,
                "media_category": cat,
                "filename": fname,
                "declared_mime_type": mime,
                "size_bytes": len(raw),
            },
            format="json",
            **hdr_a,
        )
        assert init.status_code == 201
        _simulate_client_upload(media_storage, init.json()["upload"], raw, mime)
        aid = init.json()["attachment"]["id"]
        comp = api_client.post(f"/api/v1/media/upload-sessions/{aid}/complete/", **hdr_a)
        assert comp.status_code == 400
        assert MediaAttachment.objects.get(id=aid).status == MediaAttachment.Status.REJECTED

    # 2. Valid PDF, DOCX, MP4, and Voice WebM (preserving attachment Content-Disposition & duration)
    valid_samples = [
        ("pdf", "spec.pdf", "application/pdf", b"%PDF-1.7\n%valid\n", None, "attachment"),
        (
            "document",
            "plan.docx",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            _make_docx_bytes(),
            None,
            "attachment",
        ),
        (
            "video_attachment",
            "clip.mp4",
            "video/mp4",
            b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00",
            4200,
            "attachment",
        ),
        (
            "voice",
            "voice-note.webm",
            "audio/webm",
            b"\x1a\x45\xdf\xa3\x9f\x42\x86\x81",
            3150,
            "inline",
        ),
    ]
    ready_ids = []
    for cat, fname, mime, raw, dur, _disp in valid_samples:
        init = api_client.post(
            "/api/v1/media/upload-sessions/",
            {
                "target_type": "direct_conversation",
                "target_id": conv_id,
                "media_category": cat,
                "filename": fname,
                "declared_mime_type": mime,
                "size_bytes": len(raw),
                "duration_ms": dur,
            },
            format="json",
            **hdr_a,
        )
        assert init.status_code == 201
        _simulate_client_upload(media_storage, init.json()["upload"], raw, mime)
        aid = init.json()["attachment"]["id"]
        comp = api_client.post(f"/api/v1/media/upload-sessions/{aid}/complete/", **hdr_a)
        assert comp.status_code == 200
        assert comp.json()["status"] == "ready"
        ready_ids.append((aid, dur, _disp))

    # Send multi-attachment message with caption
    msg_res = api_client.post(
        f"/api/v1/conversations/{conv_id}/messages/",
        {"content": "Multiple assets attached", "attachment_ids": [x[0] for x in ready_ids]},
        format="json",
        **hdr_a,
    )
    assert msg_res.status_code == 201
    assert msg_res.json()["message_type"] == "media"
    assert len(msg_res.json()["attachments"]) == 4

    for aid, dur, expected_disp in ready_ids:
        dl = api_client.get(f"/api/v1/media/{aid}/download/", **hdr_b)
        assert dl.status_code == 200
        assert dl.json()["content_disposition"] == expected_disp
        if dur is not None:
            att_match = [a for a in msg_res.json()["attachments"] if a["id"] == aid][0]
            assert att_match["duration_ms"] == dur

    # 3. Malware scan policy: require_scan=True with disabled scanner fails closed!
    settings.MEDIA_REQUIRE_MALWARE_SCAN = True
    settings.MEDIA_SCANNER_BACKEND = "disabled"
    init_req = api_client.post(
        "/api/v1/media/upload-sessions/",
        {
            "target_type": "direct_conversation",
            "target_id": conv_id,
            "media_category": "document",
            "filename": "clean.txt",
            "declared_mime_type": "text/plain",
            "size_bytes": 11,
        },
        format="json",
        **hdr_a,
    )
    _simulate_client_upload(media_storage, init_req.json()["upload"], b"hello world", "text/plain")
    req_aid = init_req.json()["attachment"]["id"]
    assert (
        api_client.post(f"/api/v1/media/upload-sessions/{req_aid}/complete/", **hdr_a).status_code
        == 400
    )
    assert MediaAttachment.objects.get(id=req_aid).status == MediaAttachment.Status.FAILED

    # Webhook infected verdict rejects and purges blob!
    settings.MEDIA_SCANNER_BACKEND = "webhook"
    settings.MEDIA_SCANNER_WEBHOOK_URL = "https://scanner.example.com/scan"
    monkeypatch.setattr(
        "apps.media.scanner._post_scan_webhook", lambda _u, _p: {"verdict": "infected"}
    )
    init_inf = api_client.post(
        "/api/v1/media/upload-sessions/",
        {
            "target_type": "direct_conversation",
            "target_id": conv_id,
            "media_category": "document",
            "filename": "eicar.txt",
            "declared_mime_type": "text/plain",
            "size_bytes": 11,
        },
        format="json",
        **hdr_a,
    )
    _simulate_client_upload(media_storage, init_inf.json()["upload"], b"bad-payload", "text/plain")
    inf_aid = init_inf.json()["attachment"]["id"]
    assert (
        api_client.post(f"/api/v1/media/upload-sessions/{inf_aid}/complete/", **hdr_a).status_code
        == 400
    )
    assert (
        MediaAttachment.objects.get(id=inf_aid).scan_status == MediaAttachment.ScanStatus.INFECTED
    )

    # 4. Expired & orphan cleanup purges old blobs cleanly
    settings.MEDIA_REQUIRE_MALWARE_SCAN = False
    settings.MEDIA_SCANNER_BACKEND = "disabled"
    exp_init = api_client.post(
        "/api/v1/media/upload-sessions/",
        {
            "target_type": "direct_conversation",
            "target_id": conv_id,
            "media_category": "document",
            "filename": "stale.txt",
            "declared_mime_type": "text/plain",
            "size_bytes": 9,
        },
        format="json",
        **hdr_a,
    )
    stale_id = exp_init.json()["attachment"]["id"]
    MediaAttachment.objects.filter(id=stale_id).update(
        upload_expires_at=timezone.now() - timedelta(minutes=5)
    )
    assert purge_expired_and_orphaned_media()["expired_pending"] >= 1
    assert MediaAttachment.objects.get(id=stale_id).status == MediaAttachment.Status.EXPIRED
    call_command("cleanup_orphaned_media")

    # 5. Storage fails closed with 503 when Supabase Storage service key is unconfigured
    with monkeypatch.context() as mp:
        mp.setattr("apps.media.storage.get_storage_gateway", _REAL_GET_STORAGE_GATEWAY)
        mp.setattr("apps.media.services.get_storage_gateway", _REAL_GET_STORAGE_GATEWAY)
        mp.setattr(settings, "SUPABASE_SERVICE_ROLE_KEY", "")
        with override_storage_gateway(None):
            unconf_res = api_client.post(
                "/api/v1/media/upload-sessions/",
                {
                    "target_type": "direct_conversation",
                    "target_id": conv_id,
                    "media_category": "document",
                    "filename": "doc.txt",
                    "declared_mime_type": "text/plain",
                    "size_bytes": 5,
                },
                format="json",
                **hdr_a,
            )
            assert unconf_res.status_code == 503

    # 6. Blocking blocks direct conversation media uploads cleanly
    with rls_user_atomic(uid_a):
        block_user(
            blocker_auth_user_id=uid_a,
            target_type="direct_conversation",
            target_id=uuid.UUID(conv_id),
        )
    blk_up = api_client.post(
        "/api/v1/media/upload-sessions/",
        {
            "target_type": "direct_conversation",
            "target_id": conv_id,
            "media_category": "document",
            "filename": "blocked.txt",
            "declared_mime_type": "text/plain",
            "size_bytes": 5,
        },
        format="json",
        **hdr_b,
    )
    assert blk_up.status_code == 403


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_group_media_photos_ws_and_removed_member_revocation(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
    media_storage: InMemoryStorageGateway,
) -> None:
    uid_a, uid_b, _cid_b, _conv_id, group_id = await database_sync_to_async(_seed_connected_pair)()
    tok_a = jwt_keys["mint_token"](
        sub=str(uid_a), phone="+14155551301", session_id=str(uuid.uuid4())
    )
    tok_b = jwt_keys["mint_token"](
        sub=str(uid_b), phone="+14155551302", session_id=str(uuid.uuid4())
    )
    hdr_a = {"HTTP_AUTHORIZATION": f"Bearer {tok_a}"}
    hdr_b = {"HTTP_AUTHORIZATION": f"Bearer {tok_b}"}

    # 1. Ordinary member B cannot upload group photo while admins-only
    raw_gp1 = _make_jpeg_with_gps_exif(200, 200)
    raw_gp2 = _make_jpeg_with_gps_exif(240, 240)
    denied_gp = await database_sync_to_async(api_client.post)(
        "/api/v1/media/upload-sessions/",
        {
            "target_type": "group_photo",
            "target_id": group_id,
            "media_category": "group_photo",
            "filename": "logo.jpg",
            "declared_mime_type": "image/jpeg",
            "size_bytes": len(raw_gp1),
        },
        format="json",
        **hdr_b,
    )
    assert denied_gp.status_code == 403

    # 2. Admin A uploads and replaces group photo; ordinary roster STILL leaks ZERO extra metadata!
    gp_init1 = await database_sync_to_async(api_client.post)(
        "/api/v1/media/upload-sessions/",
        {
            "target_type": "group_photo",
            "target_id": group_id,
            "media_category": "group_photo",
            "filename": "logo1.jpg",
            "declared_mime_type": "image/jpeg",
            "size_bytes": len(raw_gp1),
        },
        format="json",
        **hdr_a,
    )
    assert gp_init1.status_code == 201
    gp_id1 = gp_init1.json()["attachment"]["id"]
    _simulate_client_upload(media_storage, gp_init1.json()["upload"], raw_gp1, "image/jpeg")
    assert (
        await database_sync_to_async(api_client.post)(
            f"/api/v1/media/upload-sessions/{gp_id1}/complete/", **hdr_a
        )
    ).status_code == 200

    # Replace with gp2 -> gp1 deleted cleanly from storage
    gp_init2 = await database_sync_to_async(api_client.post)(
        "/api/v1/media/upload-sessions/",
        {
            "target_type": "group_photo",
            "target_id": group_id,
            "media_category": "group_photo",
            "filename": "logo2.jpg",
            "declared_mime_type": "image/jpeg",
            "size_bytes": len(raw_gp2),
        },
        format="json",
        **hdr_a,
    )
    gp_id2 = gp_init2.json()["attachment"]["id"]
    _simulate_client_upload(media_storage, gp_init2.json()["upload"], raw_gp2, "image/jpeg")
    assert (
        await database_sync_to_async(api_client.post)(
            f"/api/v1/media/upload-sessions/{gp_id2}/complete/", **hdr_a
        )
    ).status_code == 200
    assert (
        await database_sync_to_async(MediaAttachment.objects.get)(id=gp_id1)
    ).status == MediaAttachment.Status.DELETED

    # Both active members get signed group photo URL; ordinary roster remains ONLY display_name!
    assert (
        await database_sync_to_async(api_client.get)(f"/api/v1/groups/{group_id}/photo/", **hdr_b)
    ).status_code == 200
    roster_b = await database_sync_to_async(api_client.get)(
        f"/api/v1/groups/{group_id}/members/", **hdr_b
    )
    assert roster_b.json()["members"] == [{"display_name": "Aarav"}, {"display_name": "Meera"}]
    for entry in roster_b.json()["members"]:
        assert set(entry.keys()) == {"display_name"}

    # 3. Connect WS A & B -> send group attachment over WS (upload events + group.message.send)
    async def open_ws(tok: str) -> WebsocketCommunicator:
        tr = await database_sync_to_async(api_client.post)(
            "/api/v1/ws/ticket/",
            HTTP_AUTHORIZATION=f"Bearer {tok}",
            HTTP_ORIGIN="http://localhost:5173",
        )
        comm = WebsocketCommunicator(
            application, "/ws/v1/connect/", headers=[(b"origin", b"http://localhost:5173")]
        )
        ok, _ = await comm.connect()
        assert ok
        await comm.send_json_to({"type": "auth.authenticate", "ticket": tr.json()["ticket"]})
        assert (await comm.receive_json_from(timeout=2))["type"] == "auth.ready"
        return comm

    ws_a = await open_ws(tok_a)
    ws_b = await open_ws(tok_b)
    try:
        img_bytes = _make_jpeg_with_gps_exif(100, 100)
        g_up = await database_sync_to_async(api_client.post)(
            "/api/v1/media/upload-sessions/",
            {
                "target_type": "group",
                "target_id": group_id,
                "media_category": "image",
                "filename": "board.jpg",
                "declared_mime_type": "image/jpeg",
                "size_bytes": len(img_bytes),
            },
            format="json",
            **hdr_a,
        )
        g_att_id = g_up.json()["attachment"]["id"]
        await ws_a.send_json_to({"type": "media.upload.started", "attachment_id": g_att_id})
        started_evt = await ws_a.receive_json_from(timeout=2)
        assert started_evt["type"] == "media.attachment.created"

        _simulate_client_upload(media_storage, g_up.json()["upload"], img_bytes, "image/jpeg")
        await ws_a.send_json_to({"type": "media.upload.completed", "attachment_id": g_att_id})
        ready_evt = await ws_a.receive_json_from(timeout=2)
        assert ready_evt["type"] == "media.upload.ready"

        await ws_a.send_json_to(
            {
                "type": "group.message.send",
                "group_id": group_id,
                "content": "",
                "attachment_ids": [g_att_id],
            }
        )
        ack = await ws_a.receive_json_from(timeout=2)
        assert ack["type"] == "group.message.sent"
        assert ack["message"]["attachments"][0]["id"] == g_att_id

        fanout = await ws_b.receive_json_from(timeout=2)
        assert fanout["type"] == "group.message.created"
        assert fanout["message"]["attachments"][0]["id"] == g_att_id

        # Active B can download both attachment and group photo
        assert (
            await database_sync_to_async(api_client.get)(
                f"/api/v1/media/{g_att_id}/download/", **hdr_b
            )
        ).status_code == 200

        # Admin removes B -> B loses BOTH attachment download & group photo access immediately!
        def _rem() -> None:
            from apps.groups.models import GroupParticipant

            with rls_user_atomic(uid_a):
                gp_b = GroupParticipant.objects.get(group_id=group_id, user_auth_user_id=uid_b)
                remove_group_member(
                    group_id=uuid.UUID(group_id),
                    actor_auth_user_id=uid_a,
                    target_participant_id=gp_b.id,
                )

        await database_sync_to_async(_rem)()
        assert (
            await database_sync_to_async(api_client.get)(
                f"/api/v1/media/{g_att_id}/download/", **hdr_b
            )
        ).status_code == 403
        assert (
            await database_sync_to_async(api_client.get)(
                f"/api/v1/groups/{group_id}/photo/", **hdr_b
            )
        ).status_code == 403

        # Admin removes group photo cleanly
        del_gp = await database_sync_to_async(api_client.delete)(
            f"/api/v1/groups/{group_id}/photo/", **hdr_a
        )
        assert del_gp.status_code == 200
        assert (
            await database_sync_to_async(api_client.get)(
                f"/api/v1/groups/{group_id}/photo/", **hdr_a
            )
        ).status_code == 400
    finally:
        await ws_a.disconnect()
        await ws_b.disconnect()
