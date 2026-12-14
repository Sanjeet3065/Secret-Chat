"""Backend tests for Phase 05 direct conversations, messages CRUD, RLS SQL, and privacy."""

from __future__ import annotations

import importlib
import json
import re
import uuid
from datetime import timedelta

import pytest
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.accounts.models import AuditEvent
from apps.accounts.services import ensure_user_records
from apps.common.db_context import rls_user_atomic
from apps.messaging.models import (
    DirectConversation,
    DirectMessage,
    MessageReaction,
    MessageReceipt,
)
from apps.messaging.services import (
    authorize_direct_conversation,
    create_or_get_direct_conversation,
    issue_recipient_authorization_token,
)
from apps.profiles.models import UserProfile

E164_REGEX = re.compile(r"\+[1-9]\d{6,14}")
messaging_rls_migration = importlib.import_module(
    "apps.messaging.migrations.0002_enable_messaging_postgresql_rls"
)


def _setup_active_user(user_id: uuid.UUID, display_name: str, phone: str) -> None:
    with rls_user_atomic(user_id, allow_identity_mapping=True):
        profile, _privacy = ensure_user_records(auth_user_id=user_id)
        profile.display_name = display_name
        profile.save(update_fields=["display_name"])


def test_messaging_rls_sql_covers_all_tables_and_prevents_recursion() -> None:
    sql = messaging_rls_migration.MESSAGING_RLS_FORWARD_SQL
    for tbl in (
        "direct_conversation_authorizations",
        "direct_conversations",
        "conversation_participants",
        "direct_messages",
        "message_user_hides",
        "message_receipts",
        "message_reactions",
    ):
        assert tbl in sql

    assert "ENABLE ROW LEVEL SECURITY" in sql
    assert "FORCE ROW LEVEL SECURITY" in sql
    assert "REVOKE ALL ON TABLE public.%I FROM anon" in sql
    assert "REVOKE ALL ON TABLE public.%I FROM authenticated" in sql
    assert "GRANT SELECT, INSERT, UPDATE ON TABLE public.direct_messages TO pmp_app_runtime;" in sql
    assert "rls_user_profiles_select" in sql


@pytest.mark.django_db
def test_authorized_conversation_creation_dedup_and_authorization_boundaries(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
) -> None:
    uid_a = uuid.uuid4()
    uid_b = uuid.uuid4()
    uid_c = uuid.uuid4()
    _setup_active_user(uid_a, "Aarav Sharma", "+14155551001")
    _setup_active_user(uid_b, "Meera Patel", "+14155551002")
    _setup_active_user(uid_c, "Rohan Verma", "+14155551003")

    tok_a = jwt_keys["mint_token"](sub=str(uid_a), phone="+14155551001")
    tok_b = jwt_keys["mint_token"](sub=str(uid_b), phone="+14155551002")
    tok_c = jwt_keys["mint_token"](sub=str(uid_c), phone="+14155551003")

    # Unauthenticated access denied
    assert api_client.get("/api/v1/conversations/").status_code == 401
    assert api_client.post("/api/v1/conversations/", {}, format="json").status_code == 401

    # Client supplying raw recipient UUID or phone number is strictly rejected
    raw_attempt = api_client.post(
        "/api/v1/conversations/",
        {"recipient_token": "x", "user_id": str(uid_b)},
        format="json",
        HTTP_AUTHORIZATION=f"Bearer {tok_a}",
    )
    assert raw_attempt.status_code == 400

    # Forged / ungranted recipient token rejected with 403
    forged = api_client.post(
        "/api/v1/conversations/",
        {"recipient_token": "forged.token"},
        format="json",
        HTTP_AUTHORIZATION=f"Bearer {tok_a}",
    )
    assert forged.status_code == 403

    ungranted_token = issue_recipient_authorization_token(
        actor_auth_user_id=uid_a,
        recipient_auth_user_id=uid_b,
    )
    ungranted_resp = api_client.post(
        "/api/v1/conversations/",
        {"recipient_token": ungranted_token},
        format="json",
        HTTP_AUTHORIZATION=f"Bearer {tok_a}",
    )
    assert ungranted_resp.status_code == 403

    # Grant pair authorization and verify canonical conversation creation & deduplication
    authorize_direct_conversation(user_a=uid_a, user_b=uid_b, granted_by=uid_a)
    # Token bound to uid_a cannot be replayed by uid_c
    assert (
        api_client.post(
            "/api/v1/conversations/",
            {"recipient_token": ungranted_token},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {tok_c}",
        ).status_code
        == 403
    )

    resp_1 = api_client.post(
        "/api/v1/conversations/",
        {"recipient_token": ungranted_token},
        format="json",
        HTTP_AUTHORIZATION=f"Bearer {tok_a}",
    )
    assert resp_1.status_code == 201
    conv_data = resp_1.json()
    conv_id = conv_data["id"]
    assert conv_data["peer_display_name"] == "Meera Patel"
    serialized_conv = json.dumps(conv_data)
    assert str(uid_b) not in serialized_conv
    assert str(uid_a) not in serialized_conv
    assert not E164_REGEX.search(serialized_conv)

    # Reverse direction with B->A token retrieves exact same canonical conversation (no duplicate)
    tok_b_to_a = issue_recipient_authorization_token(
        actor_auth_user_id=uid_b,
        recipient_auth_user_id=uid_a,
    )
    resp_2 = api_client.post(
        "/api/v1/conversations/",
        {"recipient_token": tok_b_to_a},
        format="json",
        HTTP_AUTHORIZATION=f"Bearer {tok_b}",
    )
    assert resp_2.status_code == 200
    assert resp_2.json()["id"] == conv_id
    assert resp_2.json()["peer_display_name"] == "Aarav Sharma"
    assert DirectConversation.objects.count() == 1

    # DB unique constraint forbids duplicate reversed direct pair
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            DirectConversation.objects.create(
                participant_low_auth_id=min(uid_a, uid_b),
                participant_high_auth_id=max(uid_a, uid_b),
                direct_pair_hash=b"x" * 32,
            )

    # Non-participant C is blocked from reading, mutating prefs, or sending to A-B thread
    assert (
        api_client.get(
            f"/api/v1/conversations/{conv_id}/",
            HTTP_AUTHORIZATION=f"Bearer {tok_c}",
        ).status_code
        == 403
    )
    assert (
        api_client.get(
            f"/api/v1/conversations/{conv_id}/messages/",
            HTTP_AUTHORIZATION=f"Bearer {tok_c}",
        ).status_code
        == 403
    )
    assert (
        api_client.post(
            f"/api/v1/conversations/{conv_id}/messages/",
            {"content": "intrusion"},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {tok_c}",
        ).status_code
        == 403
    )


@pytest.mark.django_db
def test_message_lifecycle_idempotency_pagination_reply_edit_delete_forward_reactions(
    api_client: object,
    jwt_keys: dict,
    fake_redis: object,
    settings: object,
) -> None:
    uid_a = uuid.uuid4()
    uid_b = uuid.uuid4()
    uid_c = uuid.uuid4()
    _setup_active_user(uid_a, "Aarav", "+14155552001")
    _setup_active_user(uid_b, "Meera", "+14155552002")
    _setup_active_user(uid_c, "Kiran", "+14155552003")

    authorize_direct_conversation(user_a=uid_a, user_b=uid_b)
    authorize_direct_conversation(user_a=uid_a, user_b=uid_c)
    conv_ab, _ = create_or_get_direct_conversation(
        actor_auth_user_id=uid_a,
        recipient_auth_user_id=uid_b,
    )
    conv_ac, _ = create_or_get_direct_conversation(
        actor_auth_user_id=uid_a,
        recipient_auth_user_id=uid_c,
    )

    tok_a = jwt_keys["mint_token"](sub=str(uid_a), phone="+14155552001")
    tok_b = jwt_keys["mint_token"](sub=str(uid_b), phone="+14155552002")
    tok_c = jwt_keys["mint_token"](sub=str(uid_c), phone="+14155552003")

    # 1. Validation: empty / whitespace / over-max-length rejected
    settings.MESSAGE_MAX_LENGTH = 50
    for bad_content in ("", "   \n  ", "x" * 51, "hello\x00world"):
        bad_resp = api_client.post(
            f"/api/v1/conversations/{conv_ab.id}/messages/",
            {"content": bad_content},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {tok_a}",
        )
        assert bad_resp.status_code == 400
    settings.MESSAGE_MAX_LENGTH = 4000

    # 2. Idempotent send with client_message_id prevents duplicates on retry
    idem_id = f"client-{uuid.uuid4()}"
    m1_resp = api_client.post(
        f"/api/v1/conversations/{conv_ab.id}/messages/",
        {"content": "Hello Meera", "client_message_id": idem_id},
        format="json",
        HTTP_AUTHORIZATION=f"Bearer {tok_a}",
    )
    assert m1_resp.status_code == 201
    m1 = m1_resp.json()
    assert m1["seq_num"] == 1
    assert m1["status"] == "sent"
    assert m1["is_from_self"] is True

    m1_retry = api_client.post(
        f"/api/v1/conversations/{conv_ab.id}/messages/",
        {"content": "Hello Meera", "client_message_id": idem_id},
        format="json",
        HTTP_AUTHORIZATION=f"Bearer {tok_a}",
    )
    assert m1_retry.status_code == 200
    assert m1_retry.json()["id"] == m1["id"]
    assert m1_retry.json()["seq_num"] == 1
    assert DirectMessage.objects.filter(conversation=conv_ab).count() == 1

    # 3. Reply (valid within same conversation; cross-conversation rejected)
    m2_resp = api_client.post(
        f"/api/v1/conversations/{conv_ab.id}/messages/",
        {"content": "Got it, replying here", "reply_to_message_id": m1["id"]},
        format="json",
        HTTP_AUTHORIZATION=f"Bearer {tok_b}",
    )
    assert m2_resp.status_code == 201
    m2 = m2_resp.json()
    assert m2["seq_num"] == 2
    assert m2["reply_to"]["id"] == m1["id"]
    assert m2["reply_to"]["excerpt"] == "Hello Meera"

    cross_reply = api_client.post(
        f"/api/v1/conversations/{conv_ac.id}/messages/",
        {"content": "Cross conv leak", "reply_to_message_id": m1["id"]},
        format="json",
        HTTP_AUTHORIZATION=f"Bearer {tok_a}",
    )
    assert cross_reply.status_code == 400

    # 4. Edit (sender allowed; peer denied 403; expired window rejected 400)
    assert (
        api_client.patch(
            f"/api/v1/messages/{m1['id']}/",
            {"content": "Tampered"},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {tok_b}",
        ).status_code
        == 403
    )
    edit_ok = api_client.patch(
        f"/api/v1/messages/{m1['id']}/",
        {"content": "Hello Meera (edited)"},
        format="json",
        HTTP_AUTHORIZATION=f"Bearer {tok_a}",
    )
    assert edit_ok.status_code == 200
    assert edit_ok.json()["is_edited"] is True
    assert edit_ok.json()["content"] == "Hello Meera (edited)"

    # Simulate expired edit window
    DirectMessage.objects.filter(id=uuid.UUID(m1["id"])).update(
        created_at=timezone.now() - timedelta(minutes=30)
    )
    edit_expired = api_client.patch(
        f"/api/v1/messages/{m1['id']}/",
        {"content": "Too late"},
        format="json",
        HTTP_AUTHORIZATION=f"Bearer {tok_a}",
    )
    assert edit_expired.status_code == 400

    # 5. Reactions (add, invalid rejected, toggle off)
    bad_rx = api_client.post(
        f"/api/v1/messages/{m2['id']}/reactions/",
        {"emoji": "<script>alert(1)</script>"},
        format="json",
        HTTP_AUTHORIZATION=f"Bearer {tok_a}",
    )
    assert bad_rx.status_code == 400

    rx_add = api_client.post(
        f"/api/v1/messages/{m2['id']}/reactions/",
        {"emoji": "👍"},
        format="json",
        HTTP_AUTHORIZATION=f"Bearer {tok_a}",
    )
    assert rx_add.status_code == 200
    assert rx_add.json()["reactions"] == [{"emoji": "👍", "count": 1, "reacted_by_me": True}]

    # Duplicate/toggle same emoji removes reaction cleanly; DB uniqueness holds
    rx_swap = api_client.post(
        f"/api/v1/messages/{m2['id']}/reactions/",
        {"emoji": "❤️"},
        format="json",
        HTTP_AUTHORIZATION=f"Bearer {tok_a}",
    )
    assert rx_swap.status_code == 200
    assert rx_swap.json()["reactions"] == [{"emoji": "❤️", "count": 1, "reacted_by_me": True}]
    assert MessageReaction.objects.filter(message_id=uuid.UUID(m2["id"])).count() == 1

    rx_toggle_off = api_client.post(
        f"/api/v1/messages/{m2['id']}/reactions/",
        {"emoji": "❤️"},
        format="json",
        HTTP_AUTHORIZATION=f"Bearer {tok_a}",
    )
    assert rx_toggle_off.status_code == 200
    assert rx_toggle_off.json()["reactions"] == []

    # 6. Forward eligible message to authorized A-C thread (zero source metadata leak)
    fwd_ok = api_client.post(
        f"/api/v1/messages/{m2['id']}/forward/",
        {"target_conversation_id": str(conv_ac.id)},
        format="json",
        HTTP_AUTHORIZATION=f"Bearer {tok_a}",
    )
    assert fwd_ok.status_code == 201
    fwd_body = fwd_ok.json()
    assert fwd_body["is_forwarded"] is True
    assert fwd_body["content"] == "Got it, replying here"
    assert str(conv_ab.id) not in json.dumps(fwd_body)
    assert str(uid_b) not in json.dumps(fwd_body)

    # C cannot forward B's message from A-B (unauthorized on source conversation)
    assert (
        api_client.post(
            f"/api/v1/messages/{m2['id']}/forward/",
            {"target_conversation_id": str(conv_ac.id)},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {tok_c}",
        ).status_code
        == 403
    )

    # 7. Delete for me hides ONLY for caller; peer still sees original
    del_me = api_client.post(
        f"/api/v1/messages/{m2['id']}/delete/",
        {"scope": "me"},
        format="json",
        HTTP_AUTHORIZATION=f"Bearer {tok_a}",
    )
    assert del_me.status_code == 200
    hist_a = api_client.get(
        f"/api/v1/conversations/{conv_ab.id}/messages/",
        HTTP_AUTHORIZATION=f"Bearer {tok_a}",
    ).json()
    hist_b = api_client.get(
        f"/api/v1/conversations/{conv_ab.id}/messages/",
        HTTP_AUTHORIZATION=f"Bearer {tok_b}",
    ).json()
    assert [m["id"] for m in hist_a["messages"]] == [m1["id"]]
    assert [m["id"] for m in hist_b["messages"]] == [m1["id"], m2["id"]]

    # 8. Delete for everyone: non-sender denied 403; sender scrubs content + reply quotes
    assert (
        api_client.post(
            f"/api/v1/messages/{m1['id']}/delete/",
            {"scope": "everyone"},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {tok_b}",
        ).status_code
        == 403
    )
    del_all = api_client.post(
        f"/api/v1/messages/{m1['id']}/delete/",
        {"scope": "everyone"},
        format="json",
        HTTP_AUTHORIZATION=f"Bearer {tok_a}",
    )
    assert del_all.status_code == 200
    db_m1 = DirectMessage.objects.get(id=uuid.UUID(m1["id"]))
    assert db_m1.content == ""
    assert db_m1.deleted_for_everyone_at is not None

    # Original deleted text must not leak via reply quote OR history API OR audit events
    hist_b_after = api_client.get(
        f"/api/v1/conversations/{conv_ab.id}/messages/",
        HTTP_AUTHORIZATION=f"Bearer {tok_b}",
    ).json()
    assert "Hello Meera (edited)" not in json.dumps(hist_b_after)
    assert hist_b_after["messages"][0]["is_deleted"] is True
    assert hist_b_after["messages"][1]["reply_to"]["is_deleted"] is True
    assert hist_b_after["messages"][1]["reply_to"]["excerpt"] == ""
    assert not AuditEvent.objects.filter(event_reference__icontains="Hello Meera").exists()

    # 9. Pagination with before_seq & after_seq + inbox archive/pin prefs
    for idx in range(6):
        api_client.post(
            f"/api/v1/conversations/{conv_ab.id}/messages/",
            {"content": f"Paginated note {idx}"},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {tok_a}",
        )
    page1 = api_client.get(
        f"/api/v1/conversations/{conv_ab.id}/messages/?limit=3",
        HTTP_AUTHORIZATION=f"Bearer {tok_b}",
    ).json()
    assert len(page1["messages"]) == 3
    assert page1["has_more"] is True
    oldest_seq = page1["messages"][0]["seq_num"]
    page2 = api_client.get(
        f"/api/v1/conversations/{conv_ab.id}/messages/?before_seq={oldest_seq}&limit=3",
        HTTP_AUTHORIZATION=f"Bearer {tok_b}",
    ).json()
    assert all(m["seq_num"] < oldest_seq for m in page2["messages"])

    # Pin & archive only updates caller's participant view cleanly
    pref_pin = api_client.patch(
        f"/api/v1/conversations/{conv_ab.id}/preferences/",
        {"is_pinned": True},
        format="json",
        HTTP_AUTHORIZATION=f"Bearer {tok_b}",
    )
    assert pref_pin.status_code == 200
    assert pref_pin.json()["is_pinned"] is True
    list_a = api_client.get(
        "/api/v1/conversations/?filter=pinned",
        HTTP_AUTHORIZATION=f"Bearer {tok_a}",
    ).json()
    assert list_a["count"] == 0

    # Delivery & Read REST receipts + privacy boundary check
    deliv = api_client.post(
        f"/api/v1/conversations/{conv_ab.id}/delivered/",
        {"up_to_seq": 8},
        format="json",
        HTTP_AUTHORIZATION=f"Bearer {tok_b}",
    )
    assert deliv.status_code == 200
    assert MessageReceipt.objects.filter(
        conversation=conv_ab,
        recipient_auth_user_id=uid_b,
        delivered_at__isnull=False,
    ).exists()

    # Suspended user cannot send
    UserProfile.objects.filter(auth_user_id=uid_b).update(
        account_status=UserProfile.AccountStatus.SUSPENDED
    )
    assert (
        api_client.post(
            f"/api/v1/conversations/{conv_ab.id}/messages/",
            {"content": "Blocked user attempt"},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {tok_b}",
        ).status_code
        == 403
    )
