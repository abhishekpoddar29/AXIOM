"""Validated local storage and model content formatting for user file and image attachments."""

from __future__ import annotations

import base64
import binascii
import hashlib
import re
import shutil
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

MAX_ATTACHMENTS = 6
MAX_IMAGE_BYTES = 4 * 1024 * 1024  # 4 MiB per image
MAX_TEXT_FILE_BYTES = 128 * 1024  # 128 KiB per text/code file
MAX_TOTAL_TEXT_BYTES = 256 * 1024  # 256 KiB total text across attachments

_IMAGE_EXT: dict[str, str] = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
}
_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._ -]+")


def _clean_name(name: str) -> str:
    base = Path(name.replace("\\", "/")).name.strip()
    cleaned = _SAFE_NAME_RE.sub("_", base).strip(". ")
    if not cleaned:
        raise ValueError("Attachment name must not be empty.")
    return cleaned[:120]


def _detect_image_mime(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    return None


def _chat_dir(data_dir: Path, chat_id: str) -> Path:
    try:
        canonical = str(UUID(chat_id))
    except (TypeError, ValueError) as exc:
        raise ValueError("Invalid chat identifier.") from exc
    return data_dir / "attachments" / canonical


def _attachment_path(data_dir: Path, chat_id: str, attachment_id: str, ext: str) -> Path:
    try:
        canonical = str(UUID(attachment_id))
    except (TypeError, ValueError) as exc:
        raise ValueError("Invalid attachment identifier.") from exc
    if ext not in {".png", ".jpg", ".webp", ".gif", ".txt"}:
        raise ValueError("Unsupported attachment extension.")
    return _chat_dir(data_dir, chat_id) / f"{canonical}{ext}"


def save_attachments(
    data_dir: Path,
    chat_id: str,
    raw_items: list[dict[str, Any]],
    *,
    supports_vision: bool,
) -> list[dict[str, Any]]:
    """Validate and persist incoming attachments, returning compact JSON metadata."""
    if not raw_items:
        return []
    if len(raw_items) > MAX_ATTACHMENTS:
        raise ValueError(f"Attach at most {MAX_ATTACHMENTS} files per message.")

    records: list[dict[str, Any]] = []
    staged: list[tuple[Path, bytes]] = []
    total_text = 0

    for item in raw_items:
        kind = item.get("kind")
        name = _clean_name(str(item.get("name") or ""))
        if kind == "image":
            if not supports_vision:
                raise ValueError(
                    "The selected model does not support images. Switch to a vision-capable model."
                )
            raw_b64 = item.get("data_b64")
            if not isinstance(raw_b64, str) or not raw_b64.strip():
                raise ValueError(f"Image attachment '{name}' is empty.")
            try:
                data = base64.b64decode(raw_b64, validate=True)
            except (binascii.Error, ValueError) as exc:
                raise ValueError(f"Image attachment '{name}' is not valid base64.") from exc
            if not data or len(data) > MAX_IMAGE_BYTES:
                raise ValueError(
                    f"Image attachment '{name}' exceeds the {MAX_IMAGE_BYTES // (1024 * 1024)} MiB limit."
                )
            detected = _detect_image_mime(data)
            if detected is None:
                raise ValueError(
                    f"Image attachment '{name}' must be a valid PNG, JPEG, WEBP, or GIF image."
                )
            ext = _IMAGE_EXT[detected]
            att_id = str(uuid4())
            path = _attachment_path(data_dir, chat_id, att_id, ext)
            staged.append((path, data))
            records.append(
                {
                    "id": att_id,
                    "name": name,
                    "kind": "image",
                    "mime_type": detected,
                    "ext": ext,
                    "bytes": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                }
            )
        elif kind == "text":
            content = item.get("content")
            if not isinstance(content, str):
                raise ValueError(f"File attachment '{name}' must contain UTF-8 text.")
            encoded = content.encode("utf-8")
            if len(encoded) > MAX_TEXT_FILE_BYTES:
                raise ValueError(
                    f"File attachment '{name}' exceeds the {MAX_TEXT_FILE_BYTES // 1024} KiB text limit."
                )
            total_text += len(encoded)
            if total_text > MAX_TOTAL_TEXT_BYTES:
                raise ValueError(
                    f"Combined attached text files exceed {MAX_TOTAL_TEXT_BYTES // 1024} KiB."
                )
            # Never trust client-supplied MIME types for text attachments; always serve as plain text
            # to prevent stored same-origin XSS (e.g., text/html or image/svg+xml on 127.0.0.1).
            mime = "text/plain"
            att_id = str(uuid4())
            path = _attachment_path(data_dir, chat_id, att_id, ".txt")
            staged.append((path, encoded))
            records.append(
                {
                    "id": att_id,
                    "name": name,
                    "kind": "text",
                    "mime_type": mime,
                    "ext": ".txt",
                    "bytes": len(encoded),
                    "sha256": hashlib.sha256(encoded).hexdigest(),
                }
            )
        else:
            raise ValueError("Attachment kind must be 'image' or 'text'.")

    directory = _chat_dir(data_dir, chat_id)
    directory.mkdir(parents=True, exist_ok=True)
    for path, payload in staged:
        path.write_bytes(payload)
    return records


def read_attachment_bytes(
    data_dir: Path, chat_id: str, attachment: dict[str, Any]
) -> bytes | None:
    try:
        path = _attachment_path(
            data_dir, chat_id, str(attachment["id"]), str(attachment.get("ext", ""))
        )
    except (KeyError, ValueError):
        return None
    if not path.is_file():
        return None
    data = path.read_bytes()
    expected = attachment.get("sha256")
    if expected and hashlib.sha256(data).hexdigest() != expected:
        return None
    return data


def build_human_content(
    data_dir: Path,
    chat_id: str,
    text: str,
    attachments: list[dict[str, Any]],
    *,
    supports_vision: bool,
) -> str | list[dict[str, Any]]:
    """Build plain string or multimodal HumanMessage content from saved attachments."""
    if not attachments:
        return text

    text_blocks: list[str] = []
    image_blocks: list[dict[str, Any]] = []

    if text.strip():
        text_blocks.append(text)

    for att in attachments:
        raw = read_attachment_bytes(data_dir, chat_id, att)
        if raw is None:
            text_blocks.append(f"[Attached file '{att.get('name', 'unknown')}' is unavailable.]")
            continue
        if att.get("kind") == "text":
            decoded = raw.decode("utf-8", errors="replace")
            name = att.get("name", "file.txt")
            digest = str(att.get("sha256", ""))[:12]
            text_blocks.append(
                f'<attached_file name="{name}" sha256="{digest}">\n{decoded}\n</attached_file>'
            )
        elif att.get("kind") == "image":
            if not supports_vision:
                text_blocks.append(
                    f"[Attached image '{att.get('name', 'image')}' omitted: current model lacks vision.]"
                )
                continue
            mime = att.get("mime_type") or "image/png"
            b64 = base64.b64encode(raw).decode("ascii")
            image_blocks.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}})

    combined_text = "\n\n".join(text_blocks) if text_blocks else "Inspect the attached content."
    if not image_blocks:
        return combined_text
    return [{"type": "text", "text": combined_text}, *image_blocks]


def delete_chat_attachments(data_dir: Path, chat_id: str) -> None:
    try:
        directory = _chat_dir(data_dir, chat_id)
    except ValueError:
        return
    if directory.exists():
        shutil.rmtree(directory, ignore_errors=True)
