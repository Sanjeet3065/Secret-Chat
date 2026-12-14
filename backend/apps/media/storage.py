"""Private Supabase Storage REST gateway (server-only service role; zero public buckets)."""

from __future__ import annotations

import contextvars
import hashlib
import hmac
import json
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Protocol

from django.conf import settings


class StorageError(Exception):
    """Base error raised for private object storage failures."""


class StorageUnavailableError(StorageError):
    """Raised when storage configuration is absent or upstream is unreachable."""


class StorageObjectNotFoundError(StorageError):
    """Raised when an expected object does not exist in private storage."""


@dataclass(frozen=True)
class SignedUploadTarget:
    url: str
    token: str
    method: str
    headers: dict[str, str]


@dataclass(frozen=True)
class StoredObjectInfo:
    bucket: str
    key: str
    size_bytes: int
    content_type: str


class StorageGateway(Protocol):
    def create_signed_upload_url(
        self, *, bucket: str, key: str, expires_in: int
    ) -> SignedUploadTarget: ...

    def head_object(self, *, bucket: str, key: str) -> StoredObjectInfo: ...

    def download_prefix_bytes(self, *, bucket: str, key: str, max_bytes: int) -> bytes: ...

    def download_bytes(self, *, bucket: str, key: str, max_bytes: int) -> bytes: ...

    def upload_bytes(self, *, bucket: str, key: str, data: bytes, content_type: str) -> None: ...

    def copy_object(self, *, bucket: str, source_key: str, destination_key: str) -> None: ...

    def create_signed_download_url(
        self,
        *,
        bucket: str,
        key: str,
        expires_in: int,
        download_filename: str | None = None,
    ) -> str: ...

    def delete_objects(self, *, bucket: str, keys: list[str]) -> None: ...


class SupabaseStorageGateway:
    """HTTP client talking directly to Supabase Storage REST endpoints via server service_role."""

    def __init__(
        self, *, supabase_url: str, service_role_key: str, timeout_seconds: float = 8.0
    ) -> None:
        self.base_url = supabase_url.rstrip("/")
        self.service_role_key = service_role_key.strip()
        self.timeout = timeout_seconds

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        if not self.base_url or not self.service_role_key:
            raise StorageUnavailableError("Supabase Storage server credentials are not configured.")
        headers = {
            "Authorization": f"Bearer {self.service_role_key}",
            "apikey": self.service_role_key,
            "Accept": "application/json",
        }
        if extra:
            headers.update(extra)
        return headers

    def _encode_path(self, bucket: str, key: str) -> str:
        safe_bucket = urllib.parse.quote(bucket, safe="")
        safe_key = "/".join(
            urllib.parse.quote(part, safe="") for part in key.lstrip("/").split("/")
        )
        return f"{safe_bucket}/{safe_key}"

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: bytes | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        url = f"{self.base_url}/storage/v1{path}"
        req = urllib.request.Request(  # noqa: S310
            url,
            data=body,
            headers=self._headers(extra_headers),
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:  # noqa: S310
                return (
                    int(resp.status),
                    {k.lower(): v for k, v in resp.headers.items()},
                    resp.read(),
                )
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise StorageObjectNotFoundError("Requested media object was not found.") from exc
            if exc.code == 400 and b"not found" in (exc.read() or b"").lower():
                raise StorageObjectNotFoundError("Requested media object was not found.") from exc
            raise StorageError(f"Storage upstream returned HTTP {exc.code}.") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise StorageUnavailableError("Supabase Storage endpoint unreachable.") from exc

    def create_signed_upload_url(
        self, *, bucket: str, key: str, expires_in: int
    ) -> SignedUploadTarget:
        encoded = self._encode_path(bucket, key)
        payload = json.dumps({"expiresIn": expires_in}).encode("utf-8")
        _status, _hdrs, raw = self._request(
            "POST",
            f"/object/upload/sign/{encoded}",
            body=payload,
            extra_headers={"Content-Type": "application/json"},
        )
        data = json.loads(raw.decode("utf-8"))
        signed_rel = str(data.get("url") or "")
        token = str(data.get("token") or "")
        if not signed_rel:
            raise StorageError("Storage service did not return a signed upload URL.")
        if signed_rel.startswith("http"):
            full_url = signed_rel
        else:
            suffix = signed_rel if signed_rel.startswith("/") else f"/{signed_rel}"
            full_url = f"{self.base_url}/storage/v1{suffix}"
        return SignedUploadTarget(
            url=full_url, token=token, method="PUT", headers={"x-upsert": "true"}
        )

    def head_object(self, *, bucket: str, key: str) -> StoredObjectInfo:
        encoded = self._encode_path(bucket, key)
        _status, hdrs, raw = self._request("GET", f"/object/info/authenticated/{encoded}")
        meta: dict[str, Any] = json.loads(raw.decode("utf-8") or "{}")
        inner = meta.get("metadata") if isinstance(meta.get("metadata"), dict) else meta
        size = int(inner.get("size") or meta.get("size") or hdrs.get("content-length") or 0)
        ctype = str(
            inner.get("mimetype")
            or meta.get("content_type")
            or hdrs.get("content-type")
            or "application/octet-stream"
        )
        return StoredObjectInfo(bucket=bucket, key=key, size_bytes=size, content_type=ctype)

    def download_prefix_bytes(self, *, bucket: str, key: str, max_bytes: int) -> bytes:
        encoded = self._encode_path(bucket, key)
        url = f"{self.base_url}/storage/v1/object/authenticated/{encoded}"
        req = urllib.request.Request(  # noqa: S310
            url,
            headers=self._headers({"Range": f"bytes=0-{max(1, max_bytes - 1)}"}),
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:  # noqa: S310
                return resp.read(max_bytes)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise StorageObjectNotFoundError("Stored media object not found.") from exc
            raise StorageError(f"Storage prefix inspection returned HTTP {exc.code}.") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise StorageUnavailableError("Supabase Storage prefix read failed.") from exc

    def download_bytes(self, *, bucket: str, key: str, max_bytes: int) -> bytes:
        encoded = self._encode_path(bucket, key)
        url = f"{self.base_url}/storage/v1/object/authenticated/{encoded}"
        req = urllib.request.Request(url, headers=self._headers(), method="GET")  # noqa: S310
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:  # noqa: S310
                chunk = resp.read(max_bytes + 1)
                if len(chunk) > max_bytes:
                    raise StorageError("Stored media object exceeds maximum inspection cap.")
                return chunk
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise StorageObjectNotFoundError("Stored media object not found.") from exc
            raise StorageError(f"Storage download returned HTTP {exc.code}.") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise StorageUnavailableError("Supabase Storage download failed.") from exc

    def upload_bytes(self, *, bucket: str, key: str, data: bytes, content_type: str) -> None:
        encoded = self._encode_path(bucket, key)
        self._request(
            "POST",
            f"/object/{encoded}",
            body=data,
            extra_headers={"Content-Type": content_type, "x-upsert": "true"},
        )

    def copy_object(self, *, bucket: str, source_key: str, destination_key: str) -> None:
        payload = json.dumps(
            {
                "bucketId": bucket,
                "sourceKey": source_key,
                "destinationKey": destination_key,
            }
        ).encode("utf-8")
        self._request(
            "POST",
            "/object/copy",
            body=payload,
            extra_headers={"Content-Type": "application/json"},
        )

    def create_signed_download_url(
        self,
        *,
        bucket: str,
        key: str,
        expires_in: int,
        download_filename: str | None = None,
    ) -> str:
        encoded = self._encode_path(bucket, key)
        payload = json.dumps({"expiresIn": expires_in}).encode("utf-8")
        _status, _hdrs, raw = self._request(
            "POST",
            f"/object/sign/{encoded}",
            body=payload,
            extra_headers={"Content-Type": "application/json"},
        )
        data = json.loads(raw.decode("utf-8"))
        signed_rel = str(data.get("signedURL") or data.get("signedUrl") or "")
        if not signed_rel:
            raise StorageError("Storage service did not return a signed download URL.")
        if signed_rel.startswith("http"):
            full_url = signed_rel
        else:
            suffix = signed_rel if signed_rel.startswith("/") else f"/{signed_rel}"
            full_url = f"{self.base_url}/storage/v1{suffix}"
        if download_filename:
            sep = "&" if "?" in full_url else "?"
            full_url = f"{full_url}{sep}download={urllib.parse.quote(download_filename)}"
        return full_url

    def delete_objects(self, *, bucket: str, keys: list[str]) -> None:
        clean_keys = [k for k in keys if k]
        if not clean_keys:
            return
        safe_bucket = urllib.parse.quote(bucket, safe="")
        payload = json.dumps({"prefixes": clean_keys}).encode("utf-8")
        try:
            self._request(
                "DELETE",
                f"/object/{safe_bucket}",
                body=payload,
                extra_headers={"Content-Type": "application/json"},
            )
        except StorageObjectNotFoundError:
            return


class InMemoryStorageGateway:
    """Deterministic private-bucket simulator used strictly inside automated pytest suites."""

    def __init__(self, *, base_url: str = "https://example-project.supabase.co") -> None:
        self.base_url = base_url.rstrip("/")
        self.objects: dict[tuple[str, str], tuple[bytes, str]] = {}
        self.signed_downloads: dict[str, dict[str, Any]] = {}
        self._hmac_secret = secrets.token_bytes(32)

    def create_signed_upload_url(
        self, *, bucket: str, key: str, expires_in: int
    ) -> SignedUploadTarget:
        exp = int(time.time()) + expires_in
        sig = hmac.new(
            self._hmac_secret,
            f"up:{bucket}:{key}:{exp}".encode(),
            hashlib.sha256,
        ).hexdigest()
        token = f"{exp}.{sig}"
        url = (
            f"{self.base_url}/storage/v1/object/upload/sign/{bucket}/{key}"
            f"?token={urllib.parse.quote(token)}"
        )
        return SignedUploadTarget(url=url, token=token, method="PUT", headers={"x-upsert": "true"})

    def put_via_signed_upload(self, bucket: str, key: str, data: bytes, content_type: str) -> None:
        self.objects[(bucket, key)] = (data, content_type)

    def head_object(self, *, bucket: str, key: str) -> StoredObjectInfo:
        entry = self.objects.get((bucket, key))
        if entry is None:
            raise StorageObjectNotFoundError("Uploaded object missing in storage.")
        data, ctype = entry
        return StoredObjectInfo(bucket=bucket, key=key, size_bytes=len(data), content_type=ctype)

    def download_prefix_bytes(self, *, bucket: str, key: str, max_bytes: int) -> bytes:
        entry = self.objects.get((bucket, key))
        if entry is None:
            raise StorageObjectNotFoundError("Object missing in storage.")
        return entry[0][:max_bytes]

    def download_bytes(self, *, bucket: str, key: str, max_bytes: int) -> bytes:
        entry = self.objects.get((bucket, key))
        if entry is None:
            raise StorageObjectNotFoundError("Object missing in storage.")
        if len(entry[0]) > max_bytes:
            raise StorageError("Object exceeds max inspection cap.")
        return entry[0]

    def upload_bytes(self, *, bucket: str, key: str, data: bytes, content_type: str) -> None:
        self.objects[(bucket, key)] = (data, content_type)

    def copy_object(self, *, bucket: str, source_key: str, destination_key: str) -> None:
        entry = self.objects.get((bucket, source_key))
        if entry is None:
            raise StorageObjectNotFoundError("Source object missing in storage.")
        self.objects[(bucket, destination_key)] = (entry[0], entry[1])

    def create_signed_download_url(
        self,
        *,
        bucket: str,
        key: str,
        expires_in: int,
        download_filename: str | None = None,
    ) -> str:
        exp = int(time.time()) + expires_in
        sig = hmac.new(
            self._hmac_secret,
            f"dl:{bucket}:{key}:{exp}".encode(),
            hashlib.sha256,
        ).hexdigest()
        token = f"{exp}.{sig}"
        self.signed_downloads[token] = {
            "bucket": bucket,
            "key": key,
            "exp": exp,
            "download_filename": download_filename,
        }
        base = (
            f"{self.base_url}/storage/v1/object/sign/{bucket}/{key}"
            f"?token={urllib.parse.quote(token)}"
        )
        if download_filename:
            base += f"&download={urllib.parse.quote(download_filename)}"
        return base

    def verify_signed_download(self, signed_url: str, *, now_ts: int | None = None) -> bytes:
        parsed = urllib.parse.urlparse(signed_url)
        token = (urllib.parse.parse_qs(parsed.query).get("token") or [""])[0]
        rec = self.signed_downloads.get(token)
        if rec is None:
            raise StorageObjectNotFoundError("Unknown or invalid signed URL token.")
        cur = int(time.time()) if now_ts is None else now_ts
        if cur > int(rec["exp"]):
            raise StorageError("Signed URL has expired.")
        entry = self.objects.get((rec["bucket"], rec["key"]))
        if entry is None:
            raise StorageObjectNotFoundError("Object deleted.")
        return entry[0]

    def delete_objects(self, *, bucket: str, keys: list[str]) -> None:
        for k in keys:
            self.objects.pop((bucket, k), None)


_storage_override: contextvars.ContextVar[StorageGateway | None] = contextvars.ContextVar(
    "media_storage_override", default=None
)


@contextmanager
def override_storage_gateway(gateway: StorageGateway | None) -> Iterator[None]:
    tok = _storage_override.set(gateway)
    try:
        yield
    finally:
        _storage_override.reset(tok)


def get_storage_gateway() -> StorageGateway:
    override = _storage_override.get()
    if override is not None:
        return override
    supabase_url = (getattr(settings, "SUPABASE_URL", "") or "").strip()
    service_key = (getattr(settings, "SUPABASE_SERVICE_ROLE_KEY", "") or "").strip()
    if not supabase_url or not service_key:
        raise StorageUnavailableError(
            "Private Supabase Storage is not configured "
            "(missing SUPABASE_URL or SUPABASE_SERVICE_ROLE_KEY)."
        )
    return SupabaseStorageGateway(supabase_url=supabase_url, service_role_key=service_key)
