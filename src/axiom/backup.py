"""WAL-safe SQLite online backup, manifest verification, and lease-guarded restore."""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import sqlite3
import tarfile
import tempfile
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from axiom.storage import SCHEMA_VERSION, DataDirectoryLease

BACKUP_FORMAT_VERSION = 1
_ARTIFACT_DIRS = ("attachments", "candidates")
_CREDENTIAL_DIRS = ("google", "credentials")
_MAX_MANIFEST_BYTES = 4 * 1024 * 1024


class BackupError(RuntimeError):
    """Raised when a backup cannot be created, verified, or restored safely."""


@dataclass(frozen=True, slots=True)
class BackupReceipt:
    archive: str
    schema_version: int
    file_count: int
    total_bytes: int
    archive_sha256: str
    includes_credentials: bool
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "archive": self.archive,
            "schema_version": self.schema_version,
            "file_count": self.file_count,
            "total_bytes": self.total_bytes,
            "archive_sha256": self.archive_sha256,
            "includes_credentials": self.includes_credentials,
            "created_at": self.created_at,
        }


@dataclass(frozen=True, slots=True)
class RestoreReceipt:
    archive: str
    data_dir: str
    schema_version: int
    file_count: int
    total_bytes: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "archive": self.archive,
            "data_dir": self.data_dir,
            "schema_version": self.schema_version,
            "file_count": self.file_count,
            "total_bytes": self.total_bytes,
        }


def _sha256_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    total = 0
    with path.open("rb") as handle:
        while chunk := handle.read(65_536):
            digest.update(chunk)
            total += len(chunk)
    return digest.hexdigest(), total


def _safe_rel(name: str) -> str:
    if not name or name.startswith("/") or "\\" in name or "\0" in name:
        raise BackupError(f"Unsafe archive entry path: {name!r}")
    parts = PurePosixPath(name).parts
    if not parts or any(part in {"", ".", ".."} for part in parts):
        raise BackupError(f"Unsafe archive entry path: {name!r}")
    return "/".join(parts)


def _sqlite_snapshot(source_db: Path, target_db: Path) -> int:
    """Copy a live SQLite database using the official online backup API (WAL-safe)."""
    if not source_db.is_file():
        raise BackupError(f"AXIOM database not found at {source_db}.")
    try:
        with closing(sqlite3.connect(f"file:{source_db}?mode=ro", uri=True, timeout=10.0)) as src:
            with closing(sqlite3.connect(str(target_db))) as dst:
                src.backup(dst)
                dst.commit()
    except sqlite3.Error as exc:
        raise BackupError(f"SQLite online backup failed: {exc}") from exc

    return _verify_sqlite_integrity(target_db)


def _verify_sqlite_integrity(db_path: Path) -> int:
    try:
        with closing(sqlite3.connect(str(db_path))) as conn:
            check = conn.execute("PRAGMA integrity_check").fetchone()
            if not check or check[0] != "ok":
                raise BackupError(f"SQLite integrity check failed: {check}")
            row = conn.execute(
                "SELECT version FROM axiom_schema_version WHERE singleton = 1"
            ).fetchone()
            return int(row[0]) if row else 0
    except sqlite3.Error as exc:
        raise BackupError(f"SQLite verification failed: {exc}") from exc


def _collect_tree(root: Path, base: Path) -> list[tuple[str, Path]]:
    if not root.is_dir():
        return []
    found: list[tuple[str, Path]] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames.sort()
        filenames.sort()
        current = Path(dirpath)
        dirnames[:] = [d for d in dirnames if not (current / d).is_symlink()]
        for fname in filenames:
            full = current / fname
            if full.is_symlink() or not full.is_file():
                continue
            rel = full.relative_to(base).as_posix()
            found.append((_safe_rel(rel), full))
    return found


def create_backup(
    data_dir: Path,
    destination: Path,
    *,
    include_credentials: bool = False,
) -> BackupReceipt:
    """Create a verified, WAL-safe .tar.gz backup of AXIOM state and managed artifacts."""
    root = Path(data_dir).expanduser().resolve()
    dest = Path(destination).expanduser().resolve()
    dest.parent.mkdir(parents=True, exist_ok=True)
    created_at = datetime.now(UTC).isoformat(timespec="seconds")

    with tempfile.TemporaryDirectory(prefix="axiom-backup-") as tmp:
        stage = Path(tmp)
        snapshot_db = stage / "axiom.sqlite3"
        schema_version = _sqlite_snapshot(root / "axiom.sqlite3", snapshot_db)

        entries: list[tuple[str, Path]] = [("axiom.sqlite3", snapshot_db)]
        dirs = [*_ARTIFACT_DIRS, *(_CREDENTIAL_DIRS if include_credentials else ())]
        for folder in dirs:
            entries.extend(_collect_tree(root / folder, root))

        files_meta: dict[str, dict[str, Any]] = {}
        total_bytes = 0
        for rel, path in entries:
            sha, size = _sha256_file(path)
            files_meta[rel] = {"sha256": sha, "bytes": size}
            total_bytes += size

        manifest = {
            "format_version": BACKUP_FORMAT_VERSION,
            "schema_version": schema_version,
            "created_at": created_at,
            "includes_credentials": include_credentials,
            "files": files_meta,
        }
        manifest_bytes = json.dumps(manifest, indent=2, sort_keys=True).encode("utf-8")

        tmp_archive = dest.parent / f".{dest.name}.{os.getpid()}.tmp"
        try:
            with tarfile.open(tmp_archive, mode="w:gz", format=tarfile.PAX_FORMAT) as tar:
                m_info = tarfile.TarInfo(name="manifest.json")
                m_info.size = len(manifest_bytes)
                m_info.mode = 0o600
                tar.addfile(m_info, io.BytesIO(manifest_bytes))

                for rel, path in entries:
                    info = tarfile.TarInfo(name=rel)
                    info.size = files_meta[rel]["bytes"]
                    info.mode = 0o600
                    with path.open("rb") as handle:
                        tar.addfile(info, handle)
            tmp_archive.replace(dest)
        finally:
            tmp_archive.unlink(missing_ok=True)

    archive_sha, _ = _sha256_file(dest)
    return BackupReceipt(
        archive=str(dest),
        schema_version=schema_version,
        file_count=len(entries),
        total_bytes=total_bytes,
        archive_sha256=archive_sha,
        includes_credentials=include_credentials,
        created_at=created_at,
    )


def verify_backup(archive: Path) -> dict[str, Any]:
    """Validate archive safety, manifest structure, and SHA-256 digests of every entry."""
    src = Path(archive).expanduser().resolve()
    if not src.is_file():
        raise BackupError(f"Backup archive not found: {src}")

    try:
        tar = tarfile.open(src, mode="r:gz")
    except (tarfile.TarError, OSError) as exc:
        raise BackupError(f"Cannot open backup archive: {exc}") from exc

    with tar:
        members = tar.getmembers()
        by_name: dict[str, tarfile.TarInfo] = {}
        for member in members:
            if not member.isfile() or member.issym() or member.islnk():
                raise BackupError(f"Archive contains unsupported non-file entry: {member.name!r}")
            safe = _safe_rel(member.name)
            if safe in by_name:
                raise BackupError(f"Archive contains duplicate entry: {safe}")
            by_name[safe] = member

        m_info = by_name.get("manifest.json")
        if m_info is None or m_info.size > _MAX_MANIFEST_BYTES:
            raise BackupError("Backup archive is missing a valid manifest.json.")
        m_stream = tar.extractfile(m_info)
        if m_stream is None:
            raise BackupError("Could not read manifest.json from backup archive.")
        try:
            manifest = json.loads(m_stream.read().decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise BackupError(f"Invalid manifest.json: {exc}") from exc

        if not isinstance(manifest, dict) or manifest.get("format_version") != BACKUP_FORMAT_VERSION:
            raise BackupError("Unsupported backup format_version.")
        files_meta = manifest.get("files")
        if not isinstance(files_meta, dict) or "axiom.sqlite3" not in files_meta:
            raise BackupError("Backup manifest is missing axiom.sqlite3.")

        expected_names = set(files_meta.keys())
        actual_names = set(by_name.keys()) - {"manifest.json"}
        if expected_names != actual_names:
            raise BackupError("Archive entries do not match manifest file list.")

        for rel, spec in files_meta.items():
            safe = _safe_rel(rel)
            member = by_name[safe]
            stream = tar.extractfile(member)
            if stream is None:
                raise BackupError(f"Cannot read {safe} from archive.")
            digest = hashlib.sha256()
            size = 0
            while chunk := stream.read(65_536):
                digest.update(chunk)
                size += len(chunk)
            if size != int(spec.get("bytes", -1)) or digest.hexdigest() != spec.get("sha256"):
                raise BackupError(f"Integrity verification failed for {safe}.")

    return manifest


def restore_backup(
    archive: Path,
    data_dir: Path,
    *,
    force: bool = False,
) -> RestoreReceipt:
    """Restore a verified backup into data_dir while holding the exclusive DataDirectoryLease."""
    src = Path(archive).expanduser().resolve()
    root = Path(data_dir).expanduser().resolve()
    manifest = verify_backup(src)

    schema_version = int(manifest.get("schema_version", 0))
    if schema_version > SCHEMA_VERSION:
        raise BackupError(
            f"Backup schema version {schema_version} is newer than supported version {SCHEMA_VERSION}."
        )

    with DataDirectoryLease(root):
        target_db = root / "axiom.sqlite3"
        if target_db.exists() and not force:
            raise BackupError(
                f"{target_db} already exists. Stop AXIOM and re-run with --force to replace it."
            )

        with tempfile.TemporaryDirectory(dir=root, prefix=".restore-stage-") as tmp:
            stage = Path(tmp)
            with tarfile.open(src, mode="r:gz") as tar:
                for member in tar.getmembers():
                    rel = _safe_rel(member.name)
                    if rel == "manifest.json":
                        continue
                    out = stage / rel
                    out.parent.mkdir(parents=True, exist_ok=True)
                    stream = tar.extractfile(member)
                    if stream is None:
                        raise BackupError(f"Cannot extract {rel}.")
                    with out.open("wb") as handle:
                        shutil.copyfileobj(stream, handle)

            restored_db = stage / "axiom.sqlite3"
            _verify_sqlite_integrity(restored_db)

            # Remove stale WAL/SHM sidecars before swapping the SQLite file.
            for sidecar in (root / "axiom.sqlite3-wal", root / "axiom.sqlite3-shm"):
                sidecar.unlink(missing_ok=True)

            restored_db.replace(target_db)

            managed_dirs = [*_ARTIFACT_DIRS]
            if manifest.get("includes_credentials"):
                managed_dirs.extend(_CREDENTIAL_DIRS)

            for folder in managed_dirs:
                dst_dir = root / folder
                src_dir = stage / folder
                if dst_dir.exists():
                    shutil.rmtree(dst_dir)
                if src_dir.is_dir():
                    shutil.move(str(src_dir), str(dst_dir))

    files_meta = manifest["files"]
    total_bytes = sum(int(spec["bytes"]) for spec in files_meta.values())
    return RestoreReceipt(
        archive=str(src),
        data_dir=str(root),
        schema_version=schema_version,
        file_count=len(files_meta),
        total_bytes=total_bytes,
    )
