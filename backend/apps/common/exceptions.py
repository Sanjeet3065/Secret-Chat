"""Centralized sanitized DRF exception handling."""

from __future__ import annotations

import logging
from typing import Any

from rest_framework import status
from rest_framework.exceptions import APIException
from rest_framework.response import Response
from rest_framework.views import exception_handler

from apps.common.logging import scrub_sensitive_text

logger = logging.getLogger(__name__)


def _sanitize_details(details: Any) -> Any:
    if isinstance(details, str):
        return scrub_sensitive_text(details)
    if isinstance(details, list):
        return [_sanitize_details(item) for item in details]
    if isinstance(details, dict):
        sanitized: dict[str, Any] = {}
        for key, val in details.items():
            lowered = str(key).lower()
            if any(
                sensitive in lowered
                for sensitive in ("phone", "password", "token", "secret", "hmac", "ticket")
            ):
                sanitized[str(key)] = ["Invalid value."]
            else:
                sanitized[str(key)] = _sanitize_details(val)
        return sanitized
    return details


def sanitized_exception_handler(exc: Exception, context: dict[str, Any]) -> Response:
    """Return consistent JSON error shapes without exposing internal traces or PII."""
    response = exception_handler(exc, context)
    if response is None:
        logger.exception("Unhandled API exception cleanly intercepted.")
        return Response(
            {
                "error": {
                    "code": "internal_server_error",
                    "message": "An internal error occurred. Please try again.",
                }
            },
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )

    code = "request_error"
    if isinstance(exc, APIException):
        code = str(getattr(exc, "default_code", "request_error"))

    data = response.data
    message = "Request could not be completed."
    details: Any = None

    if isinstance(data, dict):
        if "detail" in data:
            message = scrub_sensitive_text(str(data["detail"]))
        else:
            message = "Validation failed."
            details = _sanitize_details(data)
    elif isinstance(data, list) and data:
        message = scrub_sensitive_text(str(data[0]))

    body: dict[str, Any] = {
        "error": {
            "code": code,
            "message": message,
        }
    }
    if details is not None:
        body["error"]["details"] = details

    response.data = body
    return response
