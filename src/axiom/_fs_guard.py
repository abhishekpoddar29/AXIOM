"""Pure-stdlib filesystem safety guards and protocol fallbacks shared by workspace and host runners.

Keeping this module strictly dependency-free lets lightweight CLI host runners
(`windows_connector`, `windows_files`, `sandbox_runner`) bundle cleanly without
pulling in LLM or agent runtime packages (`deepagents`, `langchain`, `litellm`).
"""

from __future__ import annotations

import asyncio
import fnmatch
import hashlib
import os
import stat
import sys
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath

_PROTECTED = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".ssh",
        ".aws",
        ".azure",
        ".gnupg",
        ".codex",
        ".kube",
        ".docker",
        "kubeconfig",
        "credentials",
        "id_rsa",
        "id_ed25519",
        ".npmrc",
        ".netrc",
        ".pypirc",
        "secrets.yaml",
        "secrets.yml",
        "secrets.json",
    }
)
_PROTECTED_SUFFIXES = (".pem", ".key", ".pfx", ".p12", ".kdbx", ".jks", ".keystore", ".ppk", ".tfstate", ".tfvars")

_BINARY_EXTENSIONS = frozenset(
    {
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".bmp",
        ".ico",
        ".tif",
        ".tiff",
        ".pdf",
        ".mp3",
        ".wav",
        ".ogg",
        ".flac",
        ".m4a",
        ".mp4",
        ".webm",
        ".mov",
        ".avi",
        ".mkv",
        ".wmv",
        ".flv",
        ".m4v",
        ".zip",
        ".gz",
        ".tar",
        ".7z",
        ".rar",
        ".woff",
        ".woff2",
        ".ttf",
        ".otf",
        ".eot",
        ".exe",
        ".dll",
        ".so",
        ".dylib",
        ".pyc",
        ".class",
        ".wasm",
        ".sqlite",
        ".sqlite3",
        ".db",
    }
)

_EMPTY_CONTENT_WARNING = "System reminder: File exists but has empty contents"


class WorkspaceError(ValueError):
    """An effect cannot be established under the selected workspace authority."""


def default_data_dir(env: Mapping[str, str] | None = None) -> Path:
    source = os.environ if env is None else env
    if sys.platform == "win32":
        return Path(source.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))) / "AXIOM"
    return Path(source.get("XDG_DATA_HOME", str(Path.home() / ".local" / "share"))) / "axiom"


def _hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _identity(info: os.stat_result) -> dict:
    return {"device": info.st_dev, "inode": info.st_ino, "platform": os.name}


def is_reparse_or_symlink(info: os.stat_result) -> bool:
    """Return True if lstat metadata describes a POSIX symlink or Windows junction/reparse point."""
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def is_protected_name(name: str) -> bool:
    """Canonical secret/VCS filename policy shared across workspace guards and candidate snapshots."""
    lowered = name.casefold()
    return (
        lowered in _PROTECTED
        or lowered.startswith(".env")
        or lowered.endswith(_PROTECTED_SUFFIXES)
    )


def _safe_info(path: Path, *, directory: bool = False) -> os.stat_result:
    info = path.lstat()
    if is_reparse_or_symlink(info):
        raise WorkspaceError("Symlinks, junctions and reparse points are not project targets.")
    if directory and not stat.S_ISDIR(info.st_mode):
        raise WorkspaceError("The configured project root or parent is not a directory.")
    if not directory and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
        raise WorkspaceError("Only ordinary files with one link are supported.")
    return info


def _relative(path: str, *, routed: bool = False) -> str:
    if not isinstance(path, str) or not path or unicodedata.normalize("NFC", path) != path:
        raise WorkspaceError("Choose a specific project-relative file path.")
    if PureWindowsPath(path).drive or path.startswith("//"):
        raise WorkspaceError("Use /project/ paths, not host or network paths.")
    value = path.replace("\\", "/")
    if value.startswith("/project/"):
        value = value[len("/project/") :]
    elif value.startswith("/"):
        if not routed:
            raise WorkspaceError("The path must be inside /project/.")
        value = value[1:]
    parts = value.split("/")
    for part in parts:
        if (
            part in {"", ".", ".."}
            or part.endswith((".", " "))
            or PureWindowsPath(part).is_reserved()
            or is_protected_name(part)
            or any(unicodedata.category(c).startswith("C") or c in ':*?<>|"~' for c in part)
        ):
            raise WorkspaceError("This project path is protected or ambiguous.")
    return "/".join(parts)


def _folder_key(folder: str) -> str:
    if folder == "":
        return ""
    if not isinstance(folder, str) or folder.startswith("/") or "\\" in folder:
        raise WorkspaceError("Choose a folder relative to the declared mount.")
    return _relative(folder)


async def _drain(awaitable):
    """Cancellation waits for actual file I/O and its durable receipt to settle."""
    task = asyncio.create_task(awaitable)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
        if not task.cancelled():
            task.exception()
        raise


def write_bytes_atomic(path: Path, content: bytes, before: dict | None) -> dict:
    """Write bytes only when file identity and digest still match the observed snapshot."""
    flags = os.O_RDWR | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    if before is None:
        flags |= os.O_CREAT | os.O_EXCL
    with os.fdopen(os.open(path, flags, 0o600), "r+b") as stream:
        identity = _identity(os.fstat(stream.fileno()))
        if before is not None and (
            identity != before["identity"] or _hash(stream.read()) != before["digest"]
        ):
            raise WorkspaceError("The destination changed before the write.")
        stream.seek(0)
        stream.write(content)
        stream.truncate()
    return identity


# ---------------------------------------------------------------------------
# Lightweight result/glob compatibility layer for host runners when deepagents
# is not installed (e.g. standalone axiom-cli host sidecar venvs).
# ---------------------------------------------------------------------------
try:
    from deepagents.backends.protocol import GlobResult, GrepResult, LsResult, ReadResult
    from deepagents.backends.utils import (
        InvalidGlobPatternError,
        _get_backend_read_file_type,
        check_empty_content,
        compile_grep_include_glob,
        slice_read_response,
    )
except ImportError:

    class InvalidGlobPatternError(ValueError):
        """Raised when an include glob pattern is invalid."""

    @dataclass
    class ReadResult:
        error: str | None = None
        file_data: dict | None = None
        total_lines: int | None = None
        start_line: int | None = None
        end_line: int | None = None
        next_offset: int | None = None
        no_lines_requested: bool = False

    @dataclass
    class LsResult:
        error: str | None = None
        entries: list[dict] | None = None

    @dataclass
    class GlobResult:
        error: str | None = None
        matches: list[dict] | None = None
        truncated: bool = False
        truncation_reason: str | None = None

    @dataclass
    class GrepResult:
        error: str | None = None
        matches: list[dict] | None = None
        truncated: bool = False

    def _get_backend_read_file_type(path: str) -> str:
        return "binary" if PurePosixPath(path).suffix.lower() in _BINARY_EXTENSIONS else "text"

    def check_empty_content(content: str) -> str | None:
        if not content or content.strip() == "":
            return _EMPTY_CONTENT_WARNING
        return None

    def slice_read_response(file_data: dict, offset: int, limit: int) -> ReadResult:
        content = str(file_data.get("content", ""))
        offset = max(0, offset)
        limit = max(0, limit)
        if not content or content.strip() == "":
            return ReadResult(file_data={**file_data, "content": content})
        if limit == 0:
            return ReadResult(file_data={**file_data, "content": ""}, no_lines_requested=True)
        lines = content.splitlines(keepends=True)
        total_lines = len(lines)
        if offset >= total_lines:
            return ReadResult(error=f"Line offset {offset} exceeds file length ({total_lines} lines)")
        end_idx = min(offset + limit, total_lines)
        sliced = "".join(lines[offset:end_idx]).replace("\r\n", "\n").replace("\r", "\n")
        next_offset = end_idx if end_idx < total_lines else None
        return ReadResult(
            file_data={**file_data, "content": sliced},
            total_lines=total_lines,
            start_line=offset + 1,
            end_line=end_idx,
            next_offset=next_offset,
        )

    def compile_grep_include_glob(pattern: str) -> Callable[[str], bool]:
        if not isinstance(pattern, str) or ".." in pattern.replace("\\", "/").split("/"):
            raise InvalidGlobPatternError(f"Path traversal not allowed in glob pattern {pattern!r}")
        anchored = "/" in pattern
        normalized = pattern.lstrip("/")

        def matcher(rel_path: str) -> bool:
            target = rel_path if anchored else PurePosixPath(rel_path).name
            return fnmatch.fnmatchcase(target, normalized)

        return matcher
