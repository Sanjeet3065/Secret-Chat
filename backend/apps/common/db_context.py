"""Transaction-scoped PostgreSQL Row Level Security (RLS) user context management."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from django.db import DatabaseError, InterfaceError, connection, transaction
from django.http import HttpRequest, HttpResponse

logger = logging.getLogger(__name__)


def _normalize_uuid(raw_id: uuid.UUID | str) -> str:
    return str(uuid.UUID(str(raw_id)))


def set_rls_user_context(
    auth_user_id: uuid.UUID | str,
    *,
    allow_identity_mapping: bool = False,
) -> None:
    """Bind verified auth_user_id strictly to the active PostgreSQL transaction via SET LOCAL."""
    if connection.vendor != "postgresql":
        return

    validated_user_id = _normalize_uuid(auth_user_id)
    identity_flag = "on" if allow_identity_mapping else "off"
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT set_config('app.current_auth_user_id', %s, true), "
            "set_config('app.allow_identity_mapping', %s, true)",
            [validated_user_id, identity_flag],
        )


def _is_connection_unusable_or_aborted() -> bool:
    if getattr(connection, "needs_rollback", False):
        return True
    if getattr(connection, "closed_in_transaction", False):
        return True
    raw_conn = getattr(connection, "connection", None)
    if raw_conn is not None and getattr(raw_conn, "closed", False):
        return True
    return False


def clear_rls_context() -> None:
    """Explicitly clear transaction-local RLS GUC variables without masking failures."""
    if connection.vendor != "postgresql":
        return
    if _is_connection_unusable_or_aborted():
        return

    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT set_config('app.current_auth_user_id', '', true), "
                "set_config('app.allow_identity_mapping', 'off', true)"
            )
    except (DatabaseError, InterfaceError) as exc:
        logger.warning(
            "Skipped PostgreSQL RLS cleanup on unusable or aborted connection (%s).",
            type(exc).__name__,
        )


@contextmanager
def rls_user_atomic(
    auth_user_id: uuid.UUID | str,
    *,
    allow_identity_mapping: bool = False,
) -> Iterator[None]:
    """
    Execute DB work inside transaction.atomic() with transaction-local PostgreSQL RLS context.
    Prevent pooled connection leakage across Supavisor transactions by always using
    `set_config(..., is_local=true)` and clearing context cleanly on exit.
    """
    with transaction.atomic():
        set_rls_user_context(
            auth_user_id,
            allow_identity_mapping=allow_identity_mapping,
        )
        try:
            yield
        finally:
            clear_rls_context()


_ALLOWED_RLS_SCOPE_FLAGS = frozenset(
    {
        "app.allow_invite_lookup",
        "app.allow_privacy_eval",
        "app.allow_discovery_search",
        "app.allow_block_check",
        "app.allow_contact_sync",
        "app.allow_group_invite_lookup",
        "app.allow_media_cleanup",
        "app.allow_call_cleanup",
        "app.allow_call_webhook",
        "app.allow_e2ee_lookup",
    }
)


@contextmanager
def rls_elevated_scope(*flag_names: str) -> Iterator[None]:
    """
    Temporarily set transaction-local RLS gate GUCs (`on` -> `off`) inside an open
    atomic block without mutating `app.current_auth_user_id`.
    """
    validated = [f for f in flag_names if f in _ALLOWED_RLS_SCOPE_FLAGS]
    if len(validated) != len(flag_names):
        raise ValueError("Unsupported RLS scope flag requested.")
    if connection.vendor != "postgresql" or not validated:
        yield
        return

    with connection.cursor() as cursor:
        for flag in validated:
            cursor.execute("SELECT set_config(%s, 'on', true)", [flag])
    try:
        yield
    finally:
        if not _is_connection_unusable_or_aborted():
            try:
                with connection.cursor() as cursor:
                    for flag in validated:
                        cursor.execute("SELECT set_config(%s, 'off', true)", [flag])
            except (DatabaseError, InterfaceError) as exc:
                logger.warning(
                    "Skipped elevated RLS scope cleanup (%s).",
                    type(exc).__name__,
                )


class TransactionRlsContextCleanupMiddleware:
    """Defense-in-depth cleanup middleware ensuring no RLS session context leaks across pools."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        try:
            return self.get_response(request)
        finally:
            if getattr(connection, "connection", None) is not None or getattr(
                connection, "in_atomic_block", False
            ):
                clear_rls_context()
