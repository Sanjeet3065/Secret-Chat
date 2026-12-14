"""Database security, transaction-local RLS context, role isolation, and admin tests."""

from __future__ import annotations

import importlib
import uuid
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from django.contrib import admin as django_admin
from django.contrib.auth.models import User as DjangoStaffUser
from django.db import DatabaseError, InterfaceError
from django.http import HttpResponse
from django.test import RequestFactory

from apps.accounts.admin import AuditEventAdmin, PrivateIdentityMappingAdmin
from apps.accounts.models import AuditEvent, PrivateIdentityMapping
from apps.common.db_context import (
    TransactionRlsContextCleanupMiddleware,
    clear_rls_context,
    rls_user_atomic,
)
from apps.devices.models import UserDevice
from apps.privacy.models import PrivacySettings
from apps.profiles.models import UserProfile
from apps.sessions.models import UserSession

rls_migration = importlib.import_module("apps.accounts.migrations.0002_enable_postgresql_rls")
audit_append_only_migration = importlib.import_module(
    "apps.accounts.migrations.0003_append_only_audit_events_rls"
)


def test_rls_migration_sql_covers_all_phase04_tables_and_postgrest_revokes() -> None:
    sql = rls_migration.POSTGRES_RLS_FORWARD_SQL
    for table in (
        "user_profiles",
        "private_identity_mappings",
        "privacy_settings",
        "user_devices",
        "user_sessions",
        "audit_events",
    ):
        assert table in sql

    assert "ENABLE ROW LEVEL SECURITY" in sql
    assert "FORCE ROW LEVEL SECURITY" in sql
    assert "REVOKE ALL ON TABLE public.%I FROM anon" in sql
    assert "REVOKE ALL ON TABLE public.%I FROM authenticated" in sql
    assert "app.current_auth_user_id" in sql
    assert "app.allow_identity_mapping" in sql


def test_least_privilege_role_sql_forbids_bypassrls_and_auth_schema() -> None:
    role_sql_path = (
        Path(__file__).resolve().parent.parent / "scripts" / "postgres_least_privilege_role.sql"
    )
    role_sql = role_sql_path.read_text(encoding="utf-8")
    assert "NOBYPASSRLS" in role_sql
    assert "NOSUPERUSER" in role_sql
    assert "REVOKE ALL ON SCHEMA auth FROM pmp_app_runtime" in role_sql
    assert "GRANT SELECT, INSERT ON TABLE\n    public.audit_events\nTO pmp_app_runtime;" in role_sql


def test_audit_events_rls_migration_enforces_append_only_policies() -> None:
    sql = audit_append_only_migration.AUDIT_EVENTS_APPEND_ONLY_FORWARD_SQL
    assert "DROP POLICY IF EXISTS rls_audit_events_actor ON public.audit_events;" in sql
    assert "CREATE POLICY rls_audit_events_actor_select ON public.audit_events" in sql
    assert "FOR SELECT" in sql
    assert "CREATE POLICY rls_audit_events_actor_insert ON public.audit_events" in sql
    assert "FOR INSERT" in sql
    assert "FOR ALL" not in sql
    assert "FOR UPDATE" not in sql
    assert "FOR DELETE" not in sql
    assert "REVOKE UPDATE, DELETE ON TABLE public.audit_events FROM pmp_app_runtime;" in sql


@pytest.mark.django_db
def test_transaction_local_rls_context_sets_and_clears_even_on_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executed: list[tuple[str, list | None]] = []
    mock_cursor = MagicMock()
    mock_cursor.execute.side_effect = lambda sql, params=None: executed.append((sql, params))

    @contextmanager
    def fake_cursor():
        yield mock_cursor

    uid = uuid.uuid4()
    with monkeypatch.context() as mp:
        mp.setattr("apps.common.db_context.connection.vendor", "postgresql")
        mp.setattr("apps.common.db_context.connection.cursor", fake_cursor)
        with pytest.raises(RuntimeError, match="simulated failure"):
            with rls_user_atomic(uid, allow_identity_mapping=False):
                raise RuntimeError("simulated failure")

    config_calls = [(sql, params) for sql, params in executed if "set_config" in sql]
    assert len(config_calls) == 2
    set_sql, set_params = config_calls[0]
    clear_sql, _clear_params = config_calls[1]
    assert "set_config('app.current_auth_user_id', %s, true)" in set_sql
    assert set_params == [str(uid), "off"]
    assert "set_config('app.current_auth_user_id', '', true)" in clear_sql


@pytest.mark.django_db
def test_cross_user_database_isolation_across_user_models() -> None:
    u1 = uuid.uuid4()
    u2 = uuid.uuid4()

    UserProfile.objects.create(auth_user_id=u1, display_name="User One")
    UserProfile.objects.create(auth_user_id=u2, display_name="User Two")
    PrivacySettings.objects.create(auth_user_id=u1, read_receipts_enabled=True)
    PrivacySettings.objects.create(auth_user_id=u2, read_receipts_enabled=False)
    UserDevice.objects.create(auth_user_id=u1, device_label="Device One", platform="web")
    UserDevice.objects.create(auth_user_id=u2, device_label="Device Two", platform="ios")
    UserSession.objects.create(auth_user_id=u1, session_reference="hash_one")
    UserSession.objects.create(auth_user_id=u2, session_reference="hash_two")

    assert UserProfile.objects.filter(auth_user_id=u1).count() == 1
    assert UserProfile.objects.filter(auth_user_id=u1).get().display_name == "User One"
    assert PrivacySettings.objects.filter(auth_user_id=u2).get().read_receipts_enabled is False
    assert UserDevice.objects.filter(auth_user_id=u1).count() == 1
    assert UserSession.objects.filter(auth_user_id=u2).get().session_reference == "hash_two"


@pytest.mark.django_db
def test_admin_restricts_private_identity_mapping_and_audit_events() -> None:
    rf = RequestFactory()
    staff_user = DjangoStaffUser(username="staff_mod", is_staff=True, is_superuser=False)
    superuser = DjangoStaffUser(username="root_owner", is_staff=True, is_superuser=True)

    mapping_admin = PrivateIdentityMappingAdmin(PrivateIdentityMapping, django_admin.site)
    audit_admin = AuditEventAdmin(AuditEvent, django_admin.site)
    req_staff = rf.get("/admin/")
    req_staff.user = staff_user
    req_super = rf.get("/admin/")
    req_super.user = superuser

    assert mapping_admin.has_module_permission(req_staff) is False
    assert mapping_admin.has_view_permission(req_staff) is False
    assert audit_admin.has_module_permission(req_staff) is False

    assert "phone_hmac" in mapping_admin.exclude
    assert "auth_user_id" in mapping_admin.exclude
    assert mapping_admin.has_add_permission(req_super) is False
    assert mapping_admin.has_change_permission(req_super) is False


@pytest.mark.django_db
def test_clear_rls_context_skips_aborted_transactions_and_never_masks_exceptions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    class _FakeAtomic:
        def __enter__(self) -> None:
            return None

        def __exit__(self, _exc_type: object, _exc: object, _tb: object) -> bool:
            return False

    class _FakePgConnection:
        vendor = "postgresql"
        needs_rollback = False
        closed_in_transaction = False
        connection = object()
        in_atomic_block = True

        @contextmanager
        def cursor(self):
            class _Cur:
                def execute(self, sql: str, _params: object = None) -> None:
                    calls.append(sql)
                    if "set_config('app.current_auth_user_id', '', true)" in sql:
                        raise InterfaceError("connection already closed")

            yield _Cur()

    uid = uuid.uuid4()
    fake_pg = _FakePgConnection()
    # 1. Cleanup DatabaseError/InterfaceError must not mask caller's original exception.
    with monkeypatch.context() as mp:
        mp.setattr("apps.common.db_context.connection", fake_pg)
        mp.setattr("apps.common.db_context.transaction.atomic", lambda: _FakeAtomic())
        with pytest.raises(ValueError, match="original business exception"):
            with rls_user_atomic(uid):
                raise ValueError("original business exception")
    assert any("set_config('app.current_auth_user_id', '', true)" in sql for sql in calls)

    # 2. Aborted transaction (needs_rollback=True) skips SQL cleanup rather than throwing.
    executed_when_aborted: list[str] = []
    fake_aborted = _FakePgConnection()
    fake_aborted.needs_rollback = True

    @contextmanager
    def spy_cursor():
        class _Cur:
            def execute(self, sql: str, _params: object = None) -> None:
                executed_when_aborted.append(sql)

        yield _Cur()

    fake_aborted.cursor = spy_cursor  # type: ignore[method-assign]
    with monkeypatch.context() as mp:
        mp.setattr("apps.common.db_context.connection", fake_aborted)
        clear_rls_context()

    assert executed_when_aborted == []


def test_rls_cleanup_middleware_handles_no_connection_and_cleanup_error_safely(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rf = RequestFactory()
    cleanup_calls = {"count": 0}

    def fake_clear() -> None:
        cleanup_calls["count"] += 1

    class _IdleConn:
        vendor = "postgresql"
        connection = None
        in_atomic_block = False

    # Idle request with no open DB connection skips unnecessary cleanup query
    mw_ok = TransactionRlsContextCleanupMiddleware(lambda _req: HttpResponse("ok"))
    with monkeypatch.context() as mp:
        mp.setattr("apps.common.db_context.connection", _IdleConn())
        mp.setattr("apps.common.db_context.clear_rls_context", fake_clear)
        resp = mw_ok(rf.get("/api/v1/me/"))
    assert resp.status_code == 200
    assert cleanup_calls["count"] == 0

    # When DB connection is open and cleanup raises DatabaseError inside clear_rls_context,
    # original view exception is preserved.
    class _DroppingConn:
        vendor = "postgresql"
        connection = object()
        needs_rollback = False
        closed_in_transaction = False
        in_atomic_block = False

        def cursor(self) -> object:
            raise DatabaseError("connection dropped mid-request")

    mw_fail = TransactionRlsContextCleanupMiddleware(
        lambda _req: (_ for _ in ()).throw(RuntimeError("view failed"))
    )
    with monkeypatch.context() as mp:
        mp.setattr("apps.common.db_context.connection", _DroppingConn())
        with pytest.raises(RuntimeError, match="view failed"):
            mw_fail(rf.get("/api/v1/me/"))
