"""Deterministic byte manifests, exclusions, tar packing, and reconciliation for candidate snapshots."""

from __future__ import annotations

import hashlib
import io
import os
import stat
import tarfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from axiom._fs_guard import is_protected_name, is_reparse_or_symlink

MANIFEST_VERSION = 1
DEFAULT_MAX_FILES = 2000
DEFAULT_MAX_BYTES = 25 * 1024 * 1024

EXCLUDED_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".cache",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".tox",
        ".venv",
        "__pycache__",
        "build",
        "coverage",
        "dist",
        "node_modules",
        "target",
        "venv",
    }
)
EXCLUDED_SECRET_DIRS = frozenset({".aws", ".azure", ".ssh"})
SECRET_NAMES = frozenset({".npmrc", ".netrc", ".pypirc", "credentials", "id_ed25519", "id_rsa"})
SECRET_SUFFIXES = (".key", ".kdbx", ".p12", ".pem", ".pfx")


class SnapshotError(ValueError):
    """Raised when a workspace snapshot violates path, safety, size, or digest invariants."""


@dataclass(frozen=True, slots=True)
class SnapshotFile:
    path: str
    digest: str
    size: int


@dataclass(frozen=True, slots=True)
class SnapshotManifest:
    version: int
    digest: str
    files: dict[str, SnapshotFile]
    total_bytes: int

    def to_dict(self) -> dict[str, object]:
        return {
            "version": self.version,
            "digest": self.digest,
            "total_bytes": self.total_bytes,
            "files": {
                rel: {"digest": item.digest, "size": item.size}
                for rel, item in sorted(self.files.items())
            },
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> SnapshotManifest:
        version = int(data.get("version", MANIFEST_VERSION))
        raw_files = data.get("files")
        if not isinstance(raw_files, Mapping):
            raise SnapshotError("Manifest files payload must be a mapping.")
        files: dict[str, SnapshotFile] = {}
        total = 0
        for raw_path, entry in raw_files.items():
            if not isinstance(raw_path, str) or not isinstance(entry, Mapping):
                raise SnapshotError("Manifest entry is malformed.")
            rel = normalize_relpath(raw_path)
            digest = entry.get("digest")
            size = entry.get("size")
            if not isinstance(digest, str) or not isinstance(size, int) or size < 0:
                raise SnapshotError(f"Manifest entry for {rel} has invalid digest or size.")
            files[rel] = SnapshotFile(rel, digest, size)
            total += size
        expected_digest = compute_manifest_digest(files, version=version)
        provided_digest = data.get("digest")
        if provided_digest is not None and provided_digest != expected_digest:
            raise SnapshotError("Manifest digest does not match its file entries.")
        return cls(version=version, digest=expected_digest, files=files, total_bytes=total)


@dataclass(frozen=True, slots=True)
class SnapshotBundle:
    archive: bytes
    manifest: SnapshotManifest


@dataclass(frozen=True, slots=True)
class ManifestDiff:
    created: tuple[str, ...]
    updated: tuple[str, ...]
    deleted: tuple[str, ...]

    @property
    def is_empty(self) -> bool:
        return not (self.created or self.updated or self.deleted)

    def to_dict(self) -> dict[str, list[str]]:
        return {
            "created": list(self.created),
            "updated": list(self.updated),
            "deleted": list(self.deleted),
        }


def normalize_relpath(raw: str) -> str:
    """Normalize and validate a relative POSIX path inside a project or candidate root."""
    if not isinstance(raw, str) or not raw or "\0" in raw:
        raise SnapshotError("Snapshot path must be a non-empty string without null bytes.")
    cleaned = raw.replace("\\", "/")
    if cleaned.startswith("/") or (len(cleaned) >= 2 and cleaned[1] == ":" and cleaned[0].isalpha()):
        raise SnapshotError(f"Absolute path is not allowed in snapshots: {raw!r}")
    parts = [part for part in PurePosixPath(cleaned).parts if part not in {"", "."}]
    if not parts or any(part in {"..", "/"} for part in parts):
        raise SnapshotError(f"Unsafe relative path in snapshot: {raw!r}")
    if any(any(ord(ch) < 32 for ch in part) for part in parts):
        raise SnapshotError(f"Control characters are not allowed in snapshot path: {raw!r}")
    return "/".join(parts)


def is_excluded(relpath: str, *, is_dir: bool = False) -> bool:
    """Return True if a normalized relative path belongs to excluded caches, builds, or secrets."""
    parts = tuple(part.casefold() for part in relpath.split("/") if part)
    if not parts:
        return True
    if any(is_protected_name(part) for part in parts):
        return True
    name = parts[-1]
    if any(part in EXCLUDED_DIRS or part in EXCLUDED_SECRET_DIRS for part in parts[:-1]):
        return True
    if is_dir:
        return name in EXCLUDED_DIRS or name in EXCLUDED_SECRET_DIRS
    return name in SECRET_NAMES or name.endswith(SECRET_SUFFIXES)


def compute_manifest_digest(
    files: Mapping[str, SnapshotFile], *, version: int = MANIFEST_VERSION
) -> str:
    """Compute a deterministic SHA-256 digest over manifest version, sorted paths, digests, and sizes."""
    hasher = hashlib.sha256()
    hasher.update(f"AXIOM-MANIFEST-V{version}\n".encode("ascii"))
    for rel in sorted(files):
        item = files[rel]
        encoded = rel.encode("utf-8")
        hasher.update(len(encoded).to_bytes(4, "big"))
        hasher.update(encoded)
        hasher.update(item.digest.encode("ascii"))
        hasher.update(item.size.to_bytes(8, "big"))
    return hasher.hexdigest()


def _register_namespace(
    path: str, *, is_dir: bool, namespace: dict[str, tuple[str, bool]]
) -> None:
    parts = path.split("/")
    for length in range(1, len(parts) + 1):
        prefix = "/".join(parts[:length])
        entry = (prefix, is_dir or length < len(parts))
        previous = namespace.setdefault(prefix.casefold(), entry)
        if previous != entry:
            raise SnapshotError(f"Case or file/directory collision in snapshot: {path!r}")


def _scan_directory(
    root: Path,
    *,
    max_files: int,
    max_bytes: int,
    collect_bytes: bool,
) -> tuple[dict[str, SnapshotFile], dict[str, tuple[bytes, int]], int]:
    root = root.resolve()
    if not root.is_dir():
        raise SnapshotError(f"Snapshot root is not a directory: {root}")

    files: dict[str, SnapshotFile] = {}
    payloads: dict[str, tuple[bytes, int]] = {}
    namespace: dict[str, tuple[str, bool]] = {}
    total_bytes = 0

    def walk(directory: Path, prefix: tuple[str, ...]) -> None:
        nonlocal total_bytes
        try:
            with os.scandir(directory) as iterator:
                entries = sorted(iterator, key=lambda item: item.name.casefold())
        except OSError as exc:
            raise SnapshotError(f"Could not list directory {directory}: {exc}") from exc

        for entry in entries:
            rel = "/".join((*prefix, entry.name))
            try:
                entry_stat = entry.stat(follow_symlinks=False)
            except OSError as exc:
                raise SnapshotError(f"Could not inspect entry {rel}: {exc}") from exc
            is_symlink = entry.is_symlink() or is_reparse_or_symlink(entry_stat)
            is_dir = False if is_symlink else stat.S_ISDIR(entry_stat.st_mode)
            if is_excluded(rel, is_dir=is_dir):
                continue
            rel = normalize_relpath(rel)
            if is_symlink:
                raise SnapshotError(
                    f"Symlinks and junctions are not allowed in tracked snapshots: {rel}"
                )
            _register_namespace(rel, is_dir=is_dir, namespace=namespace)
            path = directory / entry.name
            if is_dir:
                walk(path, (*prefix, entry.name))
                continue
            if not stat.S_ISREG(entry_stat.st_mode):
                raise SnapshotError(f"Special file is not allowed in tracked snapshots: {rel}")
            try:
                st = entry_stat
                data = path.read_bytes()
            except OSError as exc:
                raise SnapshotError(f"Could not read file {rel}: {exc}") from exc
            if len(files) >= max_files or total_bytes + len(data) > max_bytes:
                raise SnapshotError("Snapshot exceeds configured file count or byte limits.")
            digest = hashlib.sha256(data).hexdigest()
            files[rel] = SnapshotFile(rel, digest, len(data))
            total_bytes += len(data)
            if collect_bytes:
                mode = 0o755 if (st.st_mode & stat.S_IXUSR) else 0o644
                payloads[rel] = (data, mode)

    walk(root, ())
    return files, payloads, total_bytes


def build_manifest(
    root: Path,
    *,
    max_files: int = DEFAULT_MAX_FILES,
    max_bytes: int = DEFAULT_MAX_BYTES,
) -> SnapshotManifest:
    """Build a deterministic SHA-256 manifest of tracked files under root."""
    files, _, total_bytes = _scan_directory(
        root, max_files=max_files, max_bytes=max_bytes, collect_bytes=False
    )
    return SnapshotManifest(
        version=MANIFEST_VERSION,
        digest=compute_manifest_digest(files),
        files=files,
        total_bytes=total_bytes,
    )


def _pack_payloads(
    payloads: Mapping[str, tuple[bytes, int]],
    *,
    owner: tuple[int, int] = (1000, 1000),
) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as archive:
        for rel in sorted(payloads):
            data, mode = payloads[rel]
            info = tarfile.TarInfo(rel)
            info.size = len(data)
            info.mode = mode
            info.uid, info.gid = owner
            info.uname = info.gname = ""
            info.mtime = 0
            archive.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def pack_directory(
    root: Path,
    *,
    max_files: int = DEFAULT_MAX_FILES,
    max_bytes: int = DEFAULT_MAX_BYTES,
    owner: tuple[int, int] = (1000, 1000),
) -> SnapshotBundle:
    """Pack all tracked files in root into a deterministic tar archive with SHA-256 manifest."""
    files, payloads, total_bytes = _scan_directory(
        root, max_files=max_files, max_bytes=max_bytes, collect_bytes=True
    )
    manifest = SnapshotManifest(
        version=MANIFEST_VERSION,
        digest=compute_manifest_digest(files),
        files=files,
        total_bytes=total_bytes,
    )
    return SnapshotBundle(archive=_pack_payloads(payloads, owner=owner), manifest=manifest)


def pack_file_map(
    file_map: Mapping[str, bytes],
    *,
    max_files: int = DEFAULT_MAX_FILES,
    max_bytes: int = DEFAULT_MAX_BYTES,
    owner: tuple[int, int] = (1000, 1000),
) -> SnapshotBundle:
    """Pack an in-memory mapping of relative POSIX paths to raw bytes."""
    files: dict[str, SnapshotFile] = {}
    payloads: dict[str, tuple[bytes, int]] = {}
    namespace: dict[str, tuple[str, bool]] = {}
    total_bytes = 0
    for raw_path, data in sorted(file_map.items()):
        rel = normalize_relpath(raw_path)
        if is_excluded(rel, is_dir=False):
            raise SnapshotError(f"Excluded path cannot be packed into snapshot: {rel}")
        if not isinstance(data, bytes):
            raise SnapshotError(f"Snapshot content for {rel} must be bytes.")
        _register_namespace(rel, is_dir=False, namespace=namespace)
        if len(files) >= max_files or total_bytes + len(data) > max_bytes:
            raise SnapshotError("Snapshot exceeds configured file count or byte limits.")
        files[rel] = SnapshotFile(rel, hashlib.sha256(data).hexdigest(), len(data))
        payloads[rel] = (data, 0o644)
        total_bytes += len(data)
    manifest = SnapshotManifest(
        version=MANIFEST_VERSION,
        digest=compute_manifest_digest(files),
        files=files,
        total_bytes=total_bytes,
    )
    return SnapshotBundle(archive=_pack_payloads(payloads, owner=owner), manifest=manifest)


def read_tar_files(
    archive: bytes,
    *,
    max_files: int = DEFAULT_MAX_FILES,
    max_bytes: int = DEFAULT_MAX_BYTES,
    skip_excluded: bool = False,
) -> dict[str, bytes]:
    """Safely extract tracked file bytes from a tar stream, rejecting unsafe entries."""
    extracted: dict[str, bytes] = {}
    namespace: dict[str, tuple[str, bool]] = {}
    total_bytes = 0
    try:
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:*") as source:
            for member in source:
                raw = member.name.replace("\\", "/")
                if raw in {"", ".", "./"}:
                    continue
                if raw.startswith("./"):
                    raw = raw[2:]
                if not raw:
                    continue
                if member.isdir():
                    rel_dir = normalize_relpath(raw)
                    if skip_excluded and is_excluded(rel_dir, is_dir=True):
                        continue
                    continue
                if member.issym() or member.islnk() or not member.isfile():
                    if skip_excluded:
                        rel_guess = raw.strip("/")
                        if rel_guess and is_excluded(rel_guess, is_dir=False):
                            continue
                    raise SnapshotError(f"Unsafe non-regular tar entry: {member.name!r}")
                rel = normalize_relpath(raw)
                if skip_excluded and is_excluded(rel, is_dir=False):
                    continue
                if rel in extracted:
                    raise SnapshotError(f"Duplicate tar entry: {rel}")
                _register_namespace(rel, is_dir=False, namespace=namespace)
                if len(extracted) >= max_files or total_bytes + member.size > max_bytes:
                    raise SnapshotError("Tar archive exceeds snapshot file count or byte limits.")
                stream = source.extractfile(member)
                if stream is None:
                    raise SnapshotError(f"Could not read tar member: {rel}")
                data = stream.read(max_bytes - total_bytes + 1)
                if total_bytes + len(data) > max_bytes:
                    raise SnapshotError("Tar archive exceeds snapshot byte limit.")
                extracted[rel] = data
                total_bytes += len(data)
    except SnapshotError:
        raise
    except (tarfile.TarError, OSError) as exc:
        raise SnapshotError(f"Invalid snapshot tar archive: {exc}") from exc
    return extracted


def verify_exact_tar(
    archive: bytes,
    expected: SnapshotManifest,
    *,
    max_files: int = DEFAULT_MAX_FILES,
    max_bytes: int = DEFAULT_MAX_BYTES,
) -> None:
    """Verify that a tar archive matches expected manifest membership, sizes, and SHA-256 digests."""
    files = read_tar_files(
        archive,
        max_files=max(max_files, len(expected.files) + 1),
        max_bytes=max(max_bytes, expected.total_bytes + 1),
        skip_excluded=True,
    )
    observed = {
        rel: SnapshotFile(rel, hashlib.sha256(data).hexdigest(), len(data))
        for rel, data in files.items()
    }
    if observed != expected.files:
        missing = sorted(set(expected.files) - set(observed))
        extra = sorted(set(observed) - set(expected.files))
        changed = sorted(
            rel
            for rel in set(expected.files) & set(observed)
            if expected.files[rel] != observed[rel]
        )
        raise SnapshotError(
            "Container snapshot verification failed "
            f"(missing={len(missing)}, extra={len(extra)}, changed={len(changed)})."
        )


def diff_manifests(before: SnapshotManifest, after: SnapshotManifest) -> ManifestDiff:
    """Compute sorted created, updated, and deleted paths between two manifests."""
    before_keys = set(before.files)
    after_keys = set(after.files)
    created = tuple(sorted(after_keys - before_keys))
    deleted = tuple(sorted(before_keys - after_keys))
    updated = tuple(
        sorted(
            rel
            for rel in before_keys & after_keys
            if before.files[rel].digest != after.files[rel].digest
        )
    )
    return ManifestDiff(created=created, updated=updated, deleted=deleted)


def reconcile_directory(
    target_root: Path,
    exported_files: Mapping[str, bytes],
    *,
    tracked_before: SnapshotManifest,
) -> tuple[SnapshotManifest, ManifestDiff]:
    """Reconcile post-command exported tracked files back into a candidate directory."""
    target_root = target_root.resolve()
    normalized_export: dict[str, bytes] = {}
    for raw_path, data in exported_files.items():
        rel = normalize_relpath(raw_path)
        if is_excluded(rel, is_dir=False):
            continue
        normalized_export[rel] = data

    # Write created or modified tracked files.
    for rel, data in sorted(normalized_export.items()):
        dest = target_root / rel
        prior = tracked_before.files.get(rel)
        new_digest = hashlib.sha256(data).hexdigest()
        if prior is not None and prior.digest == new_digest and dest.is_file():
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)

    # Remove tracked files that the command explicitly removed.
    for rel in sorted(set(tracked_before.files) - set(normalized_export)):
        dest = target_root / rel
        if dest.is_file():
            dest.unlink()
            # Prune empty parent directories inside target_root.
            parent = dest.parent
            while parent != target_root:
                try:
                    parent.rmdir()
                except OSError:
                    break
                parent = parent.parent

    settled = build_manifest(target_root)
    return settled, diff_manifests(tracked_before, settled)
