"""Configurable malware-scanning policy hook (honest when no external scanner is configured)."""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from django.conf import settings

from apps.media.models import MediaAttachment

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ScanVerdict:
    attachment_status: str
    scan_status: str
    detail: str = ""


def _post_scan_webhook(webhook_url: str, payload: dict[str, object]) -> dict[str, object]:
    req = urllib.request.Request(  # noqa: S310
        webhook_url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "privacy-messaging-media-scanner/1.0",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=5.0) as resp:  # noqa: S310
        if resp.status not in (200, 202):
            raise RuntimeError(f"Scanner returned HTTP {resp.status}")
        decoded = json.loads(resp.read().decode("utf-8") or "{}")
        if not isinstance(decoded, dict):
            raise RuntimeError("Invalid scanner JSON response")
        return decoded


def evaluate_media_scan(attachment: MediaAttachment) -> ScanVerdict:
    """
    Evaluate uploaded media through configured scanner policy.
    Never emits `CLEAN` unless an active scanner verified the artifact.
    """
    backend = (getattr(settings, "MEDIA_SCANNER_BACKEND", "disabled") or "disabled").strip().lower()
    require_scan = bool(getattr(settings, "MEDIA_REQUIRE_MALWARE_SCAN", False))

    if backend == "disabled":
        if require_scan:
            return ScanVerdict(
                attachment_status=MediaAttachment.Status.FAILED,
                scan_status=MediaAttachment.ScanStatus.FAILED,
                detail="Malware scanning is required by policy, but no scanner is configured.",
            )
        return ScanVerdict(
            attachment_status=MediaAttachment.Status.READY,
            scan_status=MediaAttachment.ScanStatus.SKIPPED_NO_SCANNER,
            detail="No external malware scanner configured.",
        )

    if backend == "webhook":
        webhook_url = (getattr(settings, "MEDIA_SCANNER_WEBHOOK_URL", "") or "").strip()
        if not webhook_url:
            return ScanVerdict(
                attachment_status=MediaAttachment.Status.FAILED,
                scan_status=MediaAttachment.ScanStatus.FAILED,
                detail="Scanner webhook URL missing.",
            )
        try:
            result = _post_scan_webhook(
                webhook_url,
                {
                    "attachment_id": str(attachment.id),
                    "sha256": attachment.sha256_hex,
                    "mime_type": attachment.detected_mime_type or attachment.declared_mime_type,
                    "size_bytes": attachment.actual_size_bytes or attachment.declared_size_bytes,
                    "media_category": attachment.media_category,
                },
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Media scan webhook unavailable (%s).", type(exc).__name__)
            if require_scan:
                return ScanVerdict(
                    attachment_status=MediaAttachment.Status.PENDING_SCAN,
                    scan_status=MediaAttachment.ScanStatus.PENDING,
                    detail="Security scan pending; file cannot be downloaded until scan completes.",
                )
            return ScanVerdict(
                attachment_status=MediaAttachment.Status.FAILED,
                scan_status=MediaAttachment.ScanStatus.FAILED,
                detail="Security scan failed.",
            )

        verdict = str(result.get("verdict") or "").strip().lower()
        if verdict == "clean":
            return ScanVerdict(
                attachment_status=MediaAttachment.Status.READY,
                scan_status=MediaAttachment.ScanStatus.CLEAN,
            )
        if verdict == "pending":
            return ScanVerdict(
                attachment_status=MediaAttachment.Status.PENDING_SCAN,
                scan_status=MediaAttachment.ScanStatus.PENDING,
                detail="Security scan in progress.",
            )
        if verdict in {"infected", "malicious", "rejected"}:
            return ScanVerdict(
                attachment_status=MediaAttachment.Status.REJECTED,
                scan_status=MediaAttachment.ScanStatus.INFECTED,
                detail="File rejected by security scanner.",
            )
        return ScanVerdict(
            attachment_status=MediaAttachment.Status.FAILED,
            scan_status=MediaAttachment.ScanStatus.FAILED,
            detail="Unrecognized security scan verdict.",
        )

    return ScanVerdict(
        attachment_status=MediaAttachment.Status.FAILED,
        scan_status=MediaAttachment.ScanStatus.FAILED,
        detail="Unsupported scanner backend configuration.",
    )
