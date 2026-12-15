"""Host-side file operations for directories chosen by the Windows user."""

from __future__ import annotations

import asyncio
import base64
import binascii
import ctypes
import json
import os
import sqlite3
import stat
import threading
import time
from collections.abc import Iterator
from contextlib import ExitStack, closing, contextmanager
from ctypes import wintypes as wt
from dataclasses import asdict
from pathlib import Path
from uuid import uuid4

from deepagents.backends.protocol import GlobResult, GrepResult, LsResult, ReadResult
from deepagents.backends.utils import (
    InvalidGlobPatternError,
    _get_backend_read_file_type,
    check_empty_content,
    compile_grep_include_glob,
    slice_read_response,
)

from axiom.config import _default_data_dir
from axiom.workspace import (
    Workspace,
    WorkspaceError,
    _drain,
    _hash,
    _identity,
    _relative,
    _safe_info,
)

_MAX_FILE_BYTES = 4 * 1024 * 1024
_MAX_VISITED = 4096
_MAX_RESULTS = 256
_SEARCH_SECONDS = 3
_MAX_SEARCH_BYTES = 16 * 1024 * 1024
_MAX_RELATIVE = 1024

_FILE_ATTRIBUTE_DIRECTORY = 0x10
_FILE_ATTRIBUTE_OFFLINE = 0x1000
_FILE_ATTRIBUTE_REPARSE_POINT = 0x400
_FILE_ATTRIBUTE_DEVICE = 0x40
_FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
_FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
_FILE_SHARE_READ = 1
_GENERIC_READ = 0x80000000
_GENERIC_WRITE = 0x40000000
_DELETE = 0x00010000
_CREATE_NEW = 1
_OPEN_EXISTING = 3
_FILE_DISPOSITION_INFO = 4
_FILE_ID_INFO = 18
_INVALID_HANDLE = ctypes.c_void_p(-1).value


class _HandleInfo(ctypes.Structure):
    _fields_ = [
        ("attributes", wt.DWORD),
        ("created", wt.FILETIME),
        ("accessed", wt.FILETIME),
        ("written", wt.FILETIME),
        ("volume", wt.DWORD),
        ("size_high", wt.DWORD),
        ("size_low", wt.DWORD),
        ("links", wt.DWORD),
        ("index_high", wt.DWORD),
        ("index_low", wt.DWORD),
    ]


class _FileId(ctypes.Structure):
    _fields_ = [("volume", ctypes.c_uint64), ("identifier", ctypes.c_ubyte * 16)]


class _WindowsHandles:
    """Hold no-write/no-delete sharing on checked paths during each effect."""

    def __init__(self) -> None:
        self.api = ctypes.WinDLL("kernel32", use_last_error=True)
        signatures = {
            "CreateFileW": (
                [wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID, wt.DWORD, wt.DWORD, wt.HANDLE],
                wt.HANDLE,
            ),
            "CloseHandle": ([wt.HANDLE], wt.BOOL),
            "GetFileInformationByHandle": ([wt.HANDLE, ctypes.POINTER(_HandleInfo)], wt.BOOL),
            "GetFileInformationByHandleEx": (
                [wt.HANDLE, ctypes.c_int, wt.LPVOID, wt.DWORD],
                wt.BOOL,
            ),
            "GetFinalPathNameByHandleW": ([wt.HANDLE, wt.LPWSTR, wt.DWORD, wt.DWORD], wt.DWORD),
            "ReadFile": (
                [wt.HANDLE, wt.LPVOID, wt.DWORD, ctypes.POINTER(wt.DWORD), wt.LPVOID],
                wt.BOOL,
            ),
            "WriteFile": (
                [wt.HANDLE, wt.LPVOID, wt.DWORD, ctypes.POINTER(wt.DWORD), wt.LPVOID],
                wt.BOOL,
            ),
            "SetFilePointerEx": ([wt.HANDLE, ctypes.c_int64, wt.LPVOID, wt.DWORD], wt.BOOL),
            "SetEndOfFile": ([wt.HANDLE], wt.BOOL),
            "FlushFileBuffers": ([wt.HANDLE], wt.BOOL),
            "SetFileInformationByHandle": (
                [wt.HANDLE, ctypes.c_int, wt.LPVOID, wt.DWORD],
                wt.BOOL,
            ),
        }
        for name, (arguments, result) in signatures.items():
            function = getattr(self.api, name)
            function.argtypes, function.restype = arguments, result

    @staticmethod
    def _require(ok: object) -> None:
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())

    @contextmanager
    def opened(
        self, path: Path, *, directory=False, write=False, create=False, delete=False
    ) -> Iterator[int]:
        flags = _FILE_FLAG_OPEN_REPARSE_POINT
        if directory:
            flags |= _FILE_FLAG_BACKUP_SEMANTICS
        access = _GENERIC_READ | (_GENERIC_WRITE if write else 0) | (_DELETE if delete else 0)
        extended = "\\\\?\\" + str(path)
        handle = self.api.CreateFileW(
            extended, access, _FILE_SHARE_READ, None, _CREATE_NEW if create else _OPEN_EXISTING,
            flags, None,
        )
        self._require(handle != _INVALID_HANDLE and handle is not None)
        try:
            info = self.info(handle)
            if (
                info.attributes & (
                    _FILE_ATTRIBUTE_REPARSE_POINT | _FILE_ATTRIBUTE_OFFLINE | _FILE_ATTRIBUTE_DEVICE
                )
                or bool(info.attributes & _FILE_ATTRIBUTE_DIRECTORY) != directory
                or (not directory and info.links != 1)
            ):
                raise WorkspaceError("Redirected, linked or special workspace paths are unavailable.")
            final = ctypes.create_unicode_buffer(32_768)
            length = self.api.GetFinalPathNameByHandleW(handle, final, len(final), 0)
            self._require(0 < length < len(final))
            if os.path.normcase(final.value) != os.path.normcase(extended):
                raise WorkspaceError("The opened Windows path differs from the authorized path.")
            yield handle
        finally:
            self.api.CloseHandle(handle)

    def info(self, handle: int) -> _HandleInfo:
        info = _HandleInfo()
        self._require(self.api.GetFileInformationByHandle(handle, ctypes.byref(info)))
        return info

    def identity(self, handle: int) -> dict:
        info = _FileId()
        self._require(
            self.api.GetFileInformationByHandleEx(
                handle, _FILE_ID_INFO, ctypes.byref(info), ctypes.sizeof(info)
            )
        )
        if not any(info.identifier):
            raise WorkspaceError("This filesystem does not expose stable Windows file identities.")
        return {"platform": "nt", "device": f"{info.volume:x}", "inode": bytes(info.identifier).hex()}

    def read(self, handle: int) -> bytes:
        info = self.info(handle)
        if info.size_high or info.size_low > _MAX_FILE_BYTES:
            raise WorkspaceError("The Windows file exceeds the 4 MiB limit.")
        buffer = ctypes.create_string_buffer(info.size_low + 1)
        count = wt.DWORD()
        self._require(self.api.ReadFile(handle, buffer, len(buffer), ctypes.byref(count), None))
        if count.value != info.size_low:
            raise WorkspaceError("The Windows file changed while it was being read.")
        return buffer.raw[: count.value]

    def write(self, handle: int, data: bytes) -> None:
        self._require(self.api.SetFilePointerEx(handle, 0, None, 0))
        count = wt.DWORD()
        buffer = ctypes.create_string_buffer(data)
        self._require(self.api.WriteFile(handle, buffer, len(data), ctypes.byref(count), None))
        if count.value != len(data):
            raise WorkspaceError("Windows did not finish writing the file.")
        self._require(self.api.SetEndOfFile(handle))
        self._require(self.api.FlushFileBuffers(handle))

    def delete(self, handle: int) -> None:
        disposition = ctypes.c_ubyte(1)
        self._require(
            self.api.SetFileInformationByHandle(
                handle, _FILE_DISPOSITION_INFO, ctypes.byref(disposition), ctypes.sizeof(disposition)
            )
        )


def _path_key(value: object, *, root_allowed=False) -> str:
    if root_allowed and value == "":
        return ""
    if (
        not isinstance(value, str)
        or not value
        or len(value) > _MAX_RELATIVE
        or value.startswith("/")
        or "\\" in value
    ):
        raise WorkspaceError("Use an exact path relative to the selected Windows folder.")
    return _relative(value)


def _encoded(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _decoded(value: object) -> bytes:
    if not isinstance(value, str) or len(value) > ((_MAX_FILE_BYTES + 2) // 3) * 4:
        raise WorkspaceError("The proposed Windows file exceeds the 4 MiB limit.")
    try:
        data = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise WorkspaceError("The proposed Windows file bytes are invalid.") from exc
    if len(data) > _MAX_FILE_BYTES:
        raise WorkspaceError("The proposed Windows file exceeds the 4 MiB limit.")
    return data


def _stamp(data: bytes, identity: dict) -> dict:
    return {"digest": _hash(data), "identity": identity}


def _fs_error(exc: OSError) -> WorkspaceError:
    if isinstance(exc, FileExistsError):
        return WorkspaceError("The destination already exists.")
    if isinstance(exc, FileNotFoundError):
        return WorkspaceError("The selected Windows folder or file does not exist.")
    if getattr(exc, "winerror", None) in (32, 33):
        return WorkspaceError("Another process is using the selected Windows path.")
    if isinstance(exc, PermissionError):
        return WorkspaceError("Access to the selected Windows path was denied.")
    return WorkspaceError("The selected Windows path is unavailable.")


class WindowsFiles:
    """Durable picker grants and a narrow file protocol for the host connector."""

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = state_dir.resolve()
        self.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.database = self.state_dir / "windows-grants.sqlite3"
        self._protected = {self.state_dir, _default_data_dir(os.environ).resolve()}
        if data_dir := os.environ.get("AXIOM_DATA_DIR"):
            if Path(data_dir).is_absolute():
                self._protected.add(Path(data_dir).resolve())
        self._lock = threading.Lock()
        self._windows = _WindowsHandles() if os.name == "nt" else None
        with closing(sqlite3.connect(self.database)) as connection, connection:
            connection.execute(
                """CREATE TABLE IF NOT EXISTS grants (
                    id TEXT PRIMARY KEY NOT NULL, root TEXT NOT NULL, identity TEXT NOT NULL
                )"""
            )

    def _root(self, path: Path) -> Path:
        if not path.is_absolute() or path == Path(path.anchor):
            raise WorkspaceError("Choose a specific local project directory.")
        if os.name == "nt" and (
            len(path.drive) != 2 or path.drive[0].upper() not in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
        ):
            raise WorkspaceError("Choose a directory on a local Windows drive.")
        for component in path.parts[1:]:
            _path_key(component)
        if any(root == path or path in root.parents or root in path.parents for root in self._protected):
            raise WorkspaceError("AXIOM application data cannot be selected as a project folder.")
        return path

    @contextmanager
    def _directories(
        self, path: Path, *, under: Path | None = None, create: bool = False
    ) -> Iterator[int | None]:
        base = Path(path.anchor) if under is None else under
        handle = None
        with ExitStack() as stack:
            if under is None and self._windows is not None:
                handle = stack.enter_context(self._windows.opened(base, directory=True))
            current = base
            for part in path.relative_to(base).parts:
                current /= part
                if create and under is not None:
                    try:
                        os.mkdir(current)
                    except FileExistsError:
                        pass
                if self._windows is None:
                    _safe_info(current, directory=True)
                else:
                    handle = stack.enter_context(self._windows.opened(current, directory=True))
            yield handle

    def _directory_identity(self, root: Path, handle: int | None) -> dict:
        if self._windows is not None and handle is not None:
            return self._windows.identity(handle)
        return _identity(_safe_info(root, directory=True))

    def grant(self, path: Path) -> dict:
        """Register an explicitly selected directory. This is not an RPC action."""
        try:
            root = self._root(Path(path))
            with self._lock, self._directories(root) as handle:
                identity = self._directory_identity(root, handle)
                grant_id = str(uuid4())
                with closing(sqlite3.connect(self.database)) as connection, connection:
                    connection.execute(
                        "INSERT INTO grants VALUES (?, ?, ?)",
                        (grant_id, str(root), json.dumps(identity)),
                    )
            return {"grant_id": grant_id, "host_path": str(root), "root_identity": identity}
        except OSError as exc:
            raise _fs_error(exc) from exc
        except sqlite3.Error as exc:
            raise WorkspaceError("The Windows folder grant could not be saved.") from exc

    def _load(self, grant_id: object) -> tuple[Path, dict]:
        if not isinstance(grant_id, str) or len(grant_id) != 36:
            raise WorkspaceError("Choose a current Windows folder grant.")
        with closing(sqlite3.connect(self.database)) as connection:
            row = connection.execute("SELECT root, identity FROM grants WHERE id=?", (grant_id,)).fetchone()
        if row is None:
            raise WorkspaceError("The Windows folder grant is unavailable. Pick the folder again.")
        return self._root(Path(row[0])), json.loads(row[1])

    def _snapshot(self, root: Path, relative: str, *, missing: bool) -> tuple[bytes, dict] | None:
        path = root.joinpath(*relative.split("/"))
        try:
            with self._directories(path.parent, under=root):
                if self._windows is not None:
                    with self._windows.opened(path) as handle:
                        return self._windows.read(handle), self._windows.identity(handle)
                info = _safe_info(path)
                fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
                with os.fdopen(fd, "rb") as stream:
                    current = os.fstat(stream.fileno())
                    if _identity(current) != _identity(info) or current.st_nlink != 1:
                        raise WorkspaceError("The selected file changed while opening.")
                    data = stream.read(_MAX_FILE_BYTES + 1)
                    after = os.fstat(stream.fileno())
                if len(data) > _MAX_FILE_BYTES:
                    raise WorkspaceError("The Windows file exceeds the 4 MiB limit.")
                if current.st_mtime_ns != after.st_mtime_ns or current.st_size != after.st_size:
                    raise WorkspaceError("The selected file changed while reading.")
                if _identity(_safe_info(path)) != _identity(after):
                    raise WorkspaceError("The selected file was replaced while reading.")
                return data, _identity(current)
        except FileNotFoundError:
            if not missing:
                raise
            return None

    def _apply(self, root: Path, body: dict) -> dict:
        relative = _path_key(body.get("path"))
        path = root.joinpath(*relative.split("/"))
        kind, before = body.get("kind"), body.get("before")
        if "before" not in body or kind not in ("write", "delete"):
            raise WorkspaceError("A Windows effect requires its exact precondition and kind.")
        if before is not None and (
            not isinstance(before, dict)
            or set(before) != {"digest", "identity"}
            or not isinstance(before["digest"], str)
            or not isinstance(before["identity"], dict)
        ):
            raise WorkspaceError("The Windows effect precondition is invalid.")
        delete = kind == "delete"
        if delete and (before is None or body.get("data") is not None):
            raise WorkspaceError("File deletion requires a current file and no replacement data.")
        data = b"" if delete else _decoded(body.get("data"))
        with self._directories(path.parent, under=root, create=(not delete and before is None)):
            if self._windows is not None:
                with self._windows.opened(
                    path, write=not delete, create=before is None, delete=delete
                ) as handle:
                    identity = self._windows.identity(handle)
                    if before is not None and _stamp(self._windows.read(handle), identity) != before:
                        raise WorkspaceError("The Windows file changed before the effect.")
                    if delete:
                        self._windows.delete(handle)
                    else:
                        self._windows.write(handle, data)
            else:
                # The connector entry point requires Windows. Local fixtures
                # exercise the wire contract without a native folder dialog.
                snapshot = self._snapshot(root, relative, missing=True)
                actual = _stamp(*snapshot) if snapshot is not None else None
                if actual != before:
                    raise WorkspaceError("The Windows file changed before the effect.")
                if delete:
                    path.unlink()
                    identity = None
                else:
                    identity = Workspace._write_bytes(path, data, before)
        return {"identity": None if delete else identity}

    @staticmethod
    def _file_info(relative: str, info: os.stat_result) -> dict:
        return {
            "path": "/" + relative,
            "is_dir": stat.S_ISDIR(info.st_mode),
            "size": info.st_size,
        }

    def _walk(self, root: Path, relative: str, *, recurse: bool):
        queue = [relative]
        visited = 0
        deadline = time.monotonic() + _SEARCH_SECONDS
        while queue:
            prefix = queue.pop()
            directory = root / prefix
            with self._directories(directory, under=root), os.scandir(directory) as entries:
                for entry in entries:
                    visited += 1
                    if visited > _MAX_VISITED or time.monotonic() > deadline:
                        yield None
                        return
                    key = f"{prefix}/{entry.name}" if prefix else entry.name
                    try:
                        _path_key(key)
                        is_dir = entry.is_dir(follow_symlinks=False)
                        info = _safe_info(Path(entry.path), directory=is_dir)
                    except (WorkspaceError, OSError):
                        continue
                    yield key, info
                    if recurse and is_dir:
                        queue.append(key)

    def _read(self, root: Path, relative: str, body: dict) -> dict:
        if not relative:
            raise WorkspaceError("Choose a file inside the Windows workspace.")
        offset, limit = body.get("offset", 0), body.get("limit", 2000)
        if type(offset) is not int or type(limit) is not int:
            raise WorkspaceError("The file read window is invalid.")
        data, identity = self._snapshot(root, relative, missing=False)
        if _get_backend_read_file_type(relative) != "text":
            result = ReadResult(file_data={"content": _encoded(data), "encoding": "base64"})
        else:
            try:
                text = data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
            except UnicodeDecodeError as exc:
                raise WorkspaceError("This Windows file is not UTF-8 text.") from exc
            if "\0" in text:
                raise WorkspaceError("This Windows file is not UTF-8 text.")
            empty = check_empty_content(text)
            result = (
                ReadResult(file_data={"content": empty, "encoding": "utf-8"})
                if empty
                else slice_read_response({"content": text, "encoding": "utf-8"}, offset, limit)
            )
        return {"result": asdict(result), "observed": _stamp(data, identity)}

    def _search(self, root: Path, relative: str, method: str, body: dict):
        pattern = body.get("pattern")
        if not isinstance(pattern, str) or not pattern or len(pattern) > _MAX_RELATIVE:
            raise WorkspaceError("Choose a bounded Windows file search pattern.")
        include = pattern if method == "glob" else body.get("glob")
        if include is not None and (not isinstance(include, str) or len(include) > _MAX_RELATIVE):
            raise WorkspaceError("The Windows file search filter is invalid.")
        try:
            matches_pattern = compile_grep_include_glob(include) if include else None
        except InvalidGlobPatternError as exc:
            raise WorkspaceError("The Windows file search filter is invalid.") from exc
        max_count = body.get("max_count")
        if max_count is not None and (type(max_count) is not int or max_count < 1):
            raise WorkspaceError("The Windows file search result limit is invalid.")
        cap = min(max_count or _MAX_RESULTS, _MAX_RESULTS)
        base = root / relative
        with self._directories(base.parent, under=root) if relative else ExitStack():
            base_is_dir = stat.S_ISDIR(base.lstat().st_mode)
            base_info = _safe_info(base, directory=base_is_dir)
        candidates = self._walk(root, relative, recurse=True) if base_is_dir else [(relative, base_info)]
        results = []
        truncated = False
        remaining = _MAX_SEARCH_BYTES
        deadline = time.monotonic() + _SEARCH_SECONDS
        for candidate in candidates:
            if candidate is None or time.monotonic() > deadline:
                truncated = True
                break
            key, info = candidate
            name = key.removeprefix(relative + "/") if base_is_dir and relative else key
            if stat.S_ISDIR(info.st_mode) or (matches_pattern is not None and not matches_pattern(name)):
                continue
            if method == "glob":
                results.append(self._file_info(key, info))
            elif info.st_size <= _MAX_FILE_BYTES:
                if info.st_size > remaining:
                    truncated = True
                    break
                try:
                    data, _identity_info = self._snapshot(root, key, missing=False)
                    remaining -= len(data)
                    text = data.decode("utf-8")
                except (WorkspaceError, OSError, UnicodeDecodeError):
                    continue
                if "\0" not in text:
                    for line, value in enumerate(text.splitlines(), start=1):
                        if pattern in value:
                            results.append({"path": "/" + key, "line": line, "text": value[:500]})
                            if len(results) >= cap:
                                break
            if len(results) >= cap:
                truncated = True
                break
        if method == "glob":
            return GlobResult(matches=results, truncated=truncated, truncation_reason="budget" if truncated else None)
        return GrepResult(matches=results, truncated=truncated)

    def _files(self, root: Path, body: dict) -> dict:
        relative = _path_key(body.get("path", ""), root_allowed=True)
        method = body.get("method")
        if method == "read":
            return self._read(root, relative, body)
        if method in ("grep", "glob"):
            return {"result": asdict(self._search(root, relative, method, body))}
        if method == "ls":
            entries = []
            for row in self._walk(root, relative, recurse=False):
                if row is None or len(entries) >= _MAX_RESULTS:
                    return {"result": asdict(LsResult(error="Narrow the Windows directory listing."))}
                entries.append(self._file_info(*row))
            entries.sort(key=lambda row: (row["path"].casefold(), row["path"]))
            return {"result": asdict(LsResult(entries=entries))}
        raise WorkspaceError("The Windows connector does not support that file action.")

    def _dispatch(self, action: str, body: dict) -> dict | None:
        fields = {
            "inspect": {"grant_id"},
            "snapshot": {"grant_id", "path", "missing"},
            "apply": {"grant_id", "path", "kind", "before", "data"},
            "files": {"grant_id", "method", "path", "offset", "limit", "pattern", "glob", "max_count"},
        }
        if action not in fields or not isinstance(body, dict) or set(body) - fields[action]:
            raise WorkspaceError("The Windows connector request is invalid.")
        try:
            with self._lock:
                root, expected = self._load(body.get("grant_id"))
                with self._directories(root) as handle:
                    identity = self._directory_identity(root, handle)
                    if identity != expected:
                        raise WorkspaceError("The selected Windows folder was replaced. Pick it again.")
                    if action == "inspect":
                        return {"grant_id": body["grant_id"], "host_path": str(root), "root_identity": identity}
                    if action == "snapshot":
                        missing = body.get("missing", False)
                        if type(missing) is not bool:
                            raise WorkspaceError("The Windows file snapshot request is invalid.")
                        snapshot = self._snapshot(root, _path_key(body.get("path")), missing=missing)
                        if snapshot is None:
                            return None
                        data, file_identity = snapshot
                        return {"data": _encoded(data), **_stamp(data, file_identity)}
                    if action == "apply":
                        return self._apply(root, body)
                    return self._files(root, body)
        except OSError as exc:
            raise _fs_error(exc) from exc
        except sqlite3.Error as exc:
            raise WorkspaceError("The Windows folder grant could not be loaded.") from exc

    async def dispatch(self, action: str, body: dict) -> dict | None:
        return await _drain(asyncio.to_thread(self._dispatch, action, body))
