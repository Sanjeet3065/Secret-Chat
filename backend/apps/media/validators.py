"""Strict media validation, filename cleanup, magic bytes, EXIF strip & thumbnails."""

from __future__ import annotations

import hashlib
import io
import os
import re
import zipfile
from dataclasses import dataclass
from typing import Any

from django.conf import settings
from django.core.exceptions import ValidationError
from PIL import Image, ImageOps, ImageSequence, UnidentifiedImageError

from apps.media.models import MediaAttachment

_DISALLOWED_EXTENSIONS = frozenset(
    {
        "svg",
        "svgz",
        "html",
        "htm",
        "xhtml",
        "js",
        "mjs",
        "cjs",
        "ts",
        "jsx",
        "tsx",
        "exe",
        "dll",
        "msi",
        "bat",
        "cmd",
        "ps1",
        "sh",
        "vbs",
        "jar",
        "apk",
        "zip",
        "rar",
        "7z",
        "tar",
        "gz",
        "php",
        "py",
    }
)

_ALLOWED_MATRIX: dict[str, dict[str, dict[str, Any]]] = {
    MediaAttachment.Category.IMAGE: {
        "jpg": {
            "mimes": {"image/jpeg", "image/jpg"},
            "pil_formats": {"JPEG"},
            "canonical": "image/jpeg",
        },
        "jpeg": {
            "mimes": {"image/jpeg", "image/jpg"},
            "pil_formats": {"JPEG"},
            "canonical": "image/jpeg",
        },
        "png": {"mimes": {"image/png"}, "pil_formats": {"PNG"}, "canonical": "image/png"},
        "webp": {"mimes": {"image/webp"}, "pil_formats": {"WEBP"}, "canonical": "image/webp"},
        "gif": {"mimes": {"image/gif"}, "pil_formats": {"GIF"}, "canonical": "image/gif"},
    },
    MediaAttachment.Category.GROUP_PHOTO: {
        "jpg": {
            "mimes": {"image/jpeg", "image/jpg"},
            "pil_formats": {"JPEG"},
            "canonical": "image/jpeg",
        },
        "jpeg": {
            "mimes": {"image/jpeg", "image/jpg"},
            "pil_formats": {"JPEG"},
            "canonical": "image/jpeg",
        },
        "png": {"mimes": {"image/png"}, "pil_formats": {"PNG"}, "canonical": "image/png"},
        "webp": {"mimes": {"image/webp"}, "pil_formats": {"WEBP"}, "canonical": "image/webp"},
    },
    MediaAttachment.Category.VIDEO_ATTACHMENT: {
        "mp4": {"mimes": {"video/mp4"}, "canonical": "video/mp4"},
        "webm": {"mimes": {"video/webm"}, "canonical": "video/webm"},
        "mov": {"mimes": {"video/quicktime", "video/mp4"}, "canonical": "video/quicktime"},
    },
    MediaAttachment.Category.PDF: {
        "pdf": {"mimes": {"application/pdf"}, "canonical": "application/pdf"},
    },
    MediaAttachment.Category.DOCUMENT: {
        "doc": {"mimes": {"application/msword"}, "canonical": "application/msword"},
        "docx": {
            "mimes": {"application/vnd.openxmlformats-officedocument.wordprocessingml.document"},
            "canonical": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "ooxml_root": "word/",
        },
        "xls": {"mimes": {"application/vnd.ms-excel"}, "canonical": "application/vnd.ms-excel"},
        "xlsx": {
            "mimes": {"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"},
            "canonical": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "ooxml_root": "xl/",
        },
        "ppt": {
            "mimes": {"application/vnd.ms-powerpoint"},
            "canonical": "application/vnd.ms-powerpoint",
        },
        "pptx": {
            "mimes": {"application/vnd.openxmlformats-officedocument.presentationml.presentation"},
            "canonical": (
                "application/vnd.openxmlformats-officedocument."
                "presentationml.presentation"
            ),
            "ooxml_root": "ppt/",
        },
        "txt": {"mimes": {"text/plain"}, "canonical": "text/plain"},
        "csv": {
            "mimes": {"text/csv", "application/csv", "text/plain"},
            "canonical": "text/csv",
        },
    },
    MediaAttachment.Category.AUDIO: {
        "mp3": {"mimes": {"audio/mpeg", "audio/mp3"}, "canonical": "audio/mpeg"},
        "wav": {"mimes": {"audio/wav", "audio/x-wav", "audio/wave"}, "canonical": "audio/wav"},
        "m4a": {"mimes": {"audio/mp4", "audio/x-m4a"}, "canonical": "audio/mp4"},
        "ogg": {"mimes": {"audio/ogg", "application/ogg"}, "canonical": "audio/ogg"},
        "webm": {"mimes": {"audio/webm", "video/webm"}, "canonical": "audio/webm"},
    },
    MediaAttachment.Category.VOICE: {
        "webm": {"mimes": {"audio/webm", "video/webm"}, "canonical": "audio/webm"},
        "ogg": {"mimes": {"audio/ogg", "application/ogg"}, "canonical": "audio/ogg"},
        "m4a": {"mimes": {"audio/mp4", "audio/x-m4a"}, "canonical": "audio/mp4"},
        "wav": {"mimes": {"audio/wav", "audio/x-wav", "audio/wave"}, "canonical": "audio/wav"},
        "mp3": {"mimes": {"audio/mpeg", "audio/mp3"}, "canonical": "audio/mpeg"},
    },
}

_ACTIVE_HTML_PREFIXES = (
    b"<!doctype",
    b"<html",
    b"<script",
    b"<svg",
    b"<iframe",
    b"<object",
    b"<embed",
    b"<?xml",
    b"<body",
)


@dataclass(frozen=True)
class ValidatedUploadSpec:
    media_category: str
    normalized_filename: str
    extension: str
    canonical_mime_type: str
    max_size_bytes: int


@dataclass
class ProcessedBinaryResult:
    detected_mime_type: str
    sha256_hex: str
    actual_size_bytes: int
    sanitized_bytes: bytes | None = None
    thumbnail_bytes: bytes | None = None
    width: int | None = None
    height: int | None = None
    exif_stripped: bool = False


def normalize_filename(raw_name: str) -> tuple[str, str]:
    """Strip paths, control chars, traversal tricks, and return `(safe_name, extension)`."""
    if not isinstance(raw_name, str):
        raise ValidationError("Filename must be a string.")
    if "\x00" in raw_name:
        raise ValidationError("Filename contains invalid null byte.")

    base = os.path.basename(raw_name.replace("\\", "/")).strip()
    cleaned = re.sub(r"[\x00-\x1f\x7f<>:\"|?*]+", "_", base)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if not cleaned or cleaned in {".", ".."}:
        raise ValidationError("Filename cannot be empty.")

    stem, dot, ext = cleaned.rpartition(".")
    if not dot or not ext or not stem:
        raise ValidationError("Filename must include a valid supported file extension.")

    ext_lower = ext.lower()
    if ext_lower in _DISALLOWED_EXTENSIONS:
        raise ValidationError(f"File extension '.{ext_lower}' is prohibited for security reasons.")
    if not re.fullmatch(r"[a-z0-9]{1,10}", ext_lower):
        raise ValidationError("Unsupported file extension format.")

    max_stem = 100
    safe_name = f"{stem[:max_stem]}.{ext_lower}"
    return safe_name, ext_lower


def get_category_max_size_bytes(category: str) -> int:
    global_cap = int(getattr(settings, "MEDIA_MAX_FILE_SIZE_BYTES", 25 * 1024 * 1024))
    if category == MediaAttachment.Category.GROUP_PHOTO:
        return min(
            global_cap,
            int(getattr(settings, "MEDIA_MAX_GROUP_PHOTO_SIZE_BYTES", 5 * 1024 * 1024)),
        )
    if category == MediaAttachment.Category.IMAGE:
        return min(
            global_cap,
            int(getattr(settings, "MEDIA_MAX_IMAGE_SIZE_BYTES", 15 * 1024 * 1024)),
        )
    return global_cap


def validate_upload_declaration(
    *,
    media_category: str,
    filename: str,
    declared_mime_type: str,
    size_bytes: int,
) -> ValidatedUploadSpec:
    """Validate upload metadata against category rules before minting a signed upload URL."""
    cat = (media_category or "").strip().lower()
    if cat not in _ALLOWED_MATRIX:
        raise ValidationError("Unsupported media category.")

    safe_name, ext = normalize_filename(filename)
    allowed_exts = _ALLOWED_MATRIX[cat]
    if ext not in allowed_exts:
        raise ValidationError(f"Extension '.{ext}' is not supported for '{cat}' uploads.")

    mime_clean = (declared_mime_type or "").split(";", 1)[0].strip().lower()
    if not mime_clean or "/" not in mime_clean:
        raise ValidationError("Valid MIME type is required.")
    if "svg" in mime_clean or "html" in mime_clean or "javascript" in mime_clean:
        raise ValidationError("Executable or active web content types are not allowed.")

    ext_spec = allowed_exts[ext]
    if mime_clean not in ext_spec["mimes"]:
        raise ValidationError(
            f"Declared MIME type '{mime_clean}' does not match extension '.{ext}'."
        )

    max_bytes = get_category_max_size_bytes(cat)
    if size_bytes <= 0:
        raise ValidationError("Empty files are not allowed.")
    if size_bytes > max_bytes:
        raise ValidationError(
            f"File size exceeds allowed maximum of {max_bytes // (1024 * 1024)} MB for '{cat}'."
        )

    return ValidatedUploadSpec(
        media_category=cat,
        normalized_filename=safe_name,
        extension=ext,
        canonical_mime_type=ext_spec["canonical"],
        max_size_bytes=max_bytes,
    )


def _strip_image_and_build_thumbnail(
    raw_bytes: bytes,
    *,
    ext: str,
    is_group_photo: bool,
) -> ProcessedBinaryResult:
    """Decode image safely, guard decompression bombs, strip EXIF/GPS & emit WebP thumbnail."""
    max_pixels = int(getattr(settings, "MEDIA_MAX_IMAGE_PIXELS", 25_000_000))
    max_dim = 4096 if is_group_photo else 8192
    min_dim = 32 if is_group_photo else 1

    prev_max = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = max_pixels
    try:
        try:
            with Image.open(io.BytesIO(raw_bytes)) as probe:
                probe.verify()
        except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError) as exc:
            raise ValidationError("Uploaded file is not a valid or safe image.") from exc

        try:
            with Image.open(io.BytesIO(raw_bytes)) as img:
                pil_fmt = (img.format or "").upper()
                allowed_fmts = _ALLOWED_MATRIX[
                    MediaAttachment.Category.GROUP_PHOTO
                    if is_group_photo
                    else MediaAttachment.Category.IMAGE
                ][ext]["pil_formats"]
                if pil_fmt not in allowed_fmts:
                    raise ValidationError(
                        "Uploaded image binary signature does not match declared format."
                    )

                img.load()
                width, height = img.size
                if width * height > max_pixels:
                    raise ValidationError("Image pixel dimensions exceed safety limit.")
                if width > max_dim or height > max_dim or width < min_dim or height < min_dim:
                    raise ValidationError(
                        f"Image dimensions ({width}x{height}) are outside allowed bounds."
                    )

                sanitized_buf = io.BytesIO()
                is_animated_gif = pil_fmt == "GIF" and getattr(img, "is_animated", False)

                if is_animated_gif:
                    frames = [frame.copy().convert("RGBA") for frame in ImageSequence.Iterator(img)]
                    if len(frames) > 300:
                        raise ValidationError("Animated GIF frame count exceeds limit.")
                    durations = [
                        int(f.info.get("duration", 100)) for f in ImageSequence.Iterator(img)
                    ]
                    frames[0].save(
                        sanitized_buf,
                        format="GIF",
                        save_all=True,
                        append_images=frames[1:],
                        duration=durations,
                        loop=int(img.info.get("loop", 0)),
                    )
                    thumb_base = frames[0].copy()
                else:
                    transposed = ImageOps.exif_transpose(img)
                    width, height = transposed.size
                    if pil_fmt == "JPEG":
                        clean_img = transposed.convert("RGB")
                        clean_img.save(sanitized_buf, format="JPEG", quality=88, optimize=True)
                    elif pil_fmt == "PNG":
                        mode = "RGBA" if transposed.mode in {"RGBA", "LA", "PA"} else "RGB"
                        clean_img = transposed.convert(mode)
                        clean_img.save(sanitized_buf, format="PNG", optimize=True)
                    elif pil_fmt == "WEBP":
                        mode = "RGBA" if "A" in transposed.getbands() else "RGB"
                        clean_img = transposed.convert(mode)
                        clean_img.save(sanitized_buf, format="WEBP", quality=88)
                    else:
                        clean_img = transposed.convert("RGBA")
                        clean_img.save(sanitized_buf, format="GIF")
                    thumb_base = clean_img.copy()

                sanitized_bytes = sanitized_buf.getvalue()

                thumb_size = (256, 256) if is_group_photo else (320, 320)
                thumb_base.thumbnail(thumb_size, Image.Resampling.LANCZOS)
                if thumb_base.mode not in {"RGB", "RGBA"}:
                    thumb_base = thumb_base.convert("RGB")
                thumb_buf = io.BytesIO()
                thumb_base.save(thumb_buf, format="WEBP", quality=80)
                thumbnail_bytes = thumb_buf.getvalue()
        except (
            UnidentifiedImageError,
            Image.DecompressionBombError,
            OSError,
            ValueError,
            SyntaxError,
        ) as exc:
            if isinstance(exc, ValidationError):
                raise
            raise ValidationError("Uploaded image could not be decoded safely.") from exc
    finally:
        Image.MAX_IMAGE_PIXELS = prev_max

    canonical_mime = _ALLOWED_MATRIX[
        MediaAttachment.Category.GROUP_PHOTO if is_group_photo else MediaAttachment.Category.IMAGE
    ][ext]["canonical"]

    return ProcessedBinaryResult(
        detected_mime_type=canonical_mime,
        sha256_hex=hashlib.sha256(sanitized_bytes).hexdigest(),
        actual_size_bytes=len(sanitized_bytes),
        sanitized_bytes=sanitized_bytes,
        thumbnail_bytes=thumbnail_bytes,
        width=width,
        height=height,
        exif_stripped=True,
    )


def _validate_ooxml_zip(raw_bytes: bytes, expected_root: str) -> None:
    if not raw_bytes.startswith(b"PK\x03\x04"):
        raise ValidationError("Document signature does not match Office Open XML format.")
    try:
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            infos = zf.infolist()
            if len(infos) > 2000:
                raise ValidationError("Document archive entry count exceeds limit.")
            total_uncompressed = sum(info.file_size for info in infos)
            if total_uncompressed > 100 * 1024 * 1024:
                raise ValidationError("Document archive expansion exceeds safety limit.")
            names = {info.filename for info in infos}
            if "[Content_Types].xml" not in names or not any(
                n.startswith(expected_root) for n in names
            ):
                raise ValidationError(
                    "Uploaded Office file does not contain expected document structure."
                )
    except (zipfile.BadZipFile, OSError, ValueError) as exc:
        if isinstance(exc, ValidationError):
            raise
        raise ValidationError("Malformed Office document container.") from exc


def _validate_text_or_csv(raw_bytes: bytes) -> None:
    if b"\x00" in raw_bytes:
        raise ValidationError("Binary null bytes are not allowed in text/CSV documents.")
    try:
        raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValidationError("Text/CSV document must be valid UTF-8.") from exc

    stripped = raw_bytes[:512].lstrip(b" \t\r\n\xef\xbb\xbf").lower()
    if any(stripped.startswith(prefix) for prefix in _ACTIVE_HTML_PREFIXES):
        raise ValidationError("HTML, XML, or script markup cannot be uploaded as text/CSV.")


def _validate_video_or_audio_signature(head: bytes, ext: str) -> None:
    if ext in {"mp4", "m4a", "mov"}:
        if len(head) < 12 or head[4:8] not in {b"ftyp", b"moov", b"wide", b"free", b"mdat"}:
            raise ValidationError("File content does not match ISO media container signature.")
        return
    if ext == "webm":
        if not head.startswith(b"\x1a\x45\xdf\xa3"):
            raise ValidationError("File content does not match WebM EBML signature.")
        return
    if ext == "ogg":
        if not head.startswith(b"OggS"):
            raise ValidationError("File content does not match OGG container signature.")
        return
    if ext == "wav":
        if len(head) < 12 or head[:4] != b"RIFF" or head[8:12] != b"WAVE":
            raise ValidationError("File content does not match WAV audio signature.")
        return
    if ext == "mp3":
        has_id3 = head.startswith(b"ID3")
        has_sync = len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0
        if not (has_id3 or has_sync):
            raise ValidationError("File content does not match MP3 audio signature.")
        return
    raise ValidationError("Unsupported media container signature.")


def validate_and_process_uploaded_bytes(
    *,
    category: str,
    extension: str,
    raw_bytes: bytes,
    reported_size: int | None = None,
    prefix_only: bool = False,
) -> ProcessedBinaryResult:
    """Inspect real uploaded object content, check signatures, and sanitize images."""
    if not raw_bytes:
        raise ValidationError("Uploaded file is empty.")

    max_bytes = get_category_max_size_bytes(category)
    actual_len = (
        int(reported_size) if (prefix_only and reported_size is not None) else len(raw_bytes)
    )
    if actual_len <= 0:
        raise ValidationError("Uploaded file is empty.")
    if actual_len > max_bytes or len(raw_bytes) > max_bytes:
        raise ValidationError("Uploaded object exceeds maximum allowed file size.")
    if not prefix_only and reported_size is not None and reported_size != actual_len:
        raise ValidationError("Uploaded object size does not match verified storage metadata.")

    ext_spec = _ALLOWED_MATRIX[category][extension]
    canonical_mime = ext_spec["canonical"]

    if category in {MediaAttachment.Category.IMAGE, MediaAttachment.Category.GROUP_PHOTO}:
        return _strip_image_and_build_thumbnail(
            raw_bytes,
            ext=extension,
            is_group_photo=(category == MediaAttachment.Category.GROUP_PHOTO),
        )

    sha256_hex = hashlib.sha256(raw_bytes).hexdigest()

    if category == MediaAttachment.Category.PDF:
        if not raw_bytes[:16].lstrip().startswith(b"%PDF-"):
            raise ValidationError("File content does not match valid PDF signature.")
    elif category == MediaAttachment.Category.DOCUMENT:
        if extension in {"doc", "xls", "ppt"}:
            if not raw_bytes.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
                raise ValidationError("File content does not match legacy Office OLE signature.")
        elif extension in {"docx", "xlsx", "pptx"}:
            _validate_ooxml_zip(raw_bytes, ext_spec["ooxml_root"])
        elif extension in {"txt", "csv"}:
            _validate_text_or_csv(raw_bytes)
    elif category in {
        MediaAttachment.Category.VIDEO_ATTACHMENT,
        MediaAttachment.Category.AUDIO,
        MediaAttachment.Category.VOICE,
    }:
        _validate_video_or_audio_signature(raw_bytes[:64], extension)
    else:
        raise ValidationError("Unsupported attachment category.")

    return ProcessedBinaryResult(
        detected_mime_type=canonical_mime,
        sha256_hex=sha256_hex,
        actual_size_bytes=actual_len,
    )


def get_download_disposition(category: str, *, force_download: bool = False) -> str:
    """Enforce attachment Content-Disposition on documents, PDFs, and video attachments."""
    if force_download or category in {
        MediaAttachment.Category.PDF,
        MediaAttachment.Category.DOCUMENT,
        MediaAttachment.Category.VIDEO_ATTACHMENT,
    }:
        return "attachment"
    return "inline"
