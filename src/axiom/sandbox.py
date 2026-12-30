"""Async client inside AXIOM calling the narrow host sandbox runner over HTTP."""

from __future__ import annotations

import base64
import hashlib
import inspect
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiohttp

from axiom.snapshot import (
    ManifestDiff,
    SnapshotError,
    SnapshotManifest,
    pack_directory,
    read_tar_files,
    reconcile_directory,
)


class SandboxError(RuntimeError):
    """Base error for sandbox execution or protocol failures."""


class SandboxUnavailableError(SandboxError):
    """Raised when the sandbox runner or Docker engine is offline or unreachable."""


@dataclass(frozen=True, slots=True)
class SandboxPreflight:
    available: bool
    reason: str
    images: dict[str, str | None]


@dataclass(frozen=True, slots=True)
class KeyframeCapture:
    name: str
    sha256: str
    data: bytes


@dataclass(frozen=True, slots=True)
class CheckExecutionResult:
    container_id: str
    input_digest: str
    settled_manifest: SnapshotManifest
    mutated_files: ManifestDiff
    command: str
    layer: str
    network_mode: str
    exit_code: int | None
    passed: bool
    stdout: str
    stderr: str
    timed_out: bool
    truncated: bool
    duration_ms: int
    keyframes: tuple[KeyframeCapture, ...] = ()

    @property
    def source_mutated(self) -> bool:
        return not self.mutated_files.is_empty


@dataclass(frozen=True, slots=True)
class PreviewHandle:
    container_id: str
    host_port: int
    reachable: bool
    host_url: str
    container_url: str
    hint: str | None = None


class SandboxClient:
    """Thin async client talking to axiom.sandbox_runner with graceful degradation."""

    def __init__(
        self,
        url: str,
        token: str,
        *,
        python_image: str = "axiom-check-python",
        web_image: str = "axiom-check-web",
        request_timeout: float = 180.0,
    ) -> None:
        self._base_url = url.rstrip("/")
        self._token = token
        self.python_image = python_image
        self.web_image = web_image
        self._request_timeout = request_timeout

    def resolve_image(self, profile: str) -> str:
        """Map short profile names ('python', 'web') or explicit image names."""
        normalized = profile.strip().lower()
        if normalized in {"python", "py"}:
            return self.python_image
        if normalized in {"web", "node", "playwright", "ts", "js"}:
            return self.web_image
        return profile.strip()

    async def _post(
        self, action: str, payload: dict[str, Any], *, timeout: float | None = None
    ) -> dict[str, Any]:
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
        }
        client_timeout = aiohttp.ClientTimeout(total=timeout or self._request_timeout)
        try:
            async with aiohttp.ClientSession(timeout=client_timeout) as session:
                async with session.post(
                    f"{self._base_url}/v1/{action}", json=payload, headers=headers
                ) as response:
                    data = await response.json(content_type=None)
                    if response.status == 503:
                        detail = data.get("detail") if isinstance(data, dict) else str(data)
                        raise SandboxUnavailableError(str(detail or "Sandbox runner unavailable."))
                    if response.status >= 400:
                        detail = data.get("detail") if isinstance(data, dict) else str(data)
                        raise SandboxError(
                            f"Sandbox runner {action} failed ({response.status}): {detail}"
                        )
                    if not isinstance(data, dict):
                        raise SandboxError(f"Sandbox runner {action} returned unexpected payload.")
                    return data
        except SandboxError:
            raise
        except (aiohttp.ClientError, TimeoutError, OSError) as exc:
            raise SandboxUnavailableError(
                f"Cannot reach sandbox runner at {self._base_url}: {type(exc).__name__}."
            ) from exc

    async def _post_stream(
        self,
        action: str,
        payload: dict[str, Any],
        *,
        on_event: Callable[[dict[str, Any]], Awaitable[None] | None],
        timeout: float | None = None,
    ) -> dict[str, Any] | None:
        """Stream NDJSON events from the runner; returns None on 404 to allow non-stream fallback."""
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
        }
        client_timeout = aiohttp.ClientTimeout(total=timeout or self._request_timeout)

        async def _notify(ev: dict[str, Any]) -> None:
            res = on_event(ev)
            if inspect.isawaitable(res):
                await res

        try:
            async with aiohttp.ClientSession(timeout=client_timeout) as session:
                async with session.post(
                    f"{self._base_url}/v1/{action}", json=payload, headers=headers
                ) as response:
                    if response.status == 404:
                        return None
                    if response.status == 503:
                        data = await response.json(content_type=None)
                        detail = data.get("detail") if isinstance(data, dict) else str(data)
                        raise SandboxUnavailableError(str(detail or "Sandbox runner unavailable."))
                    if response.status >= 400:
                        data = await response.json(content_type=None)
                        detail = data.get("detail") if isinstance(data, dict) else str(data)
                        raise SandboxError(
                            f"Sandbox runner {action} failed ({response.status}): {detail}"
                        )
                    final_result: dict[str, Any] | None = None
                    buf = bytearray()
                    async for chunk in response.content.iter_any():
                        buf.extend(chunk)
                        while (nl := buf.find(b"\n")) != -1:
                            line = bytes(buf[:nl]).strip()
                            del buf[: nl + 1]
                            if not line:
                                continue
                            event = json.loads(line.decode("utf-8"))
                            kind = event.get("type")
                            if kind == "result":
                                final_result = event.get("data")
                            elif kind == "error":
                                status_code = int(event.get("status_code", 500))
                                detail = str(event.get("detail", "Sandbox execution failed."))
                                if status_code == 503:
                                    raise SandboxUnavailableError(detail)
                                raise SandboxError(detail)
                            else:
                                await _notify(event)
                    if buf.strip():
                        event = json.loads(buf.decode("utf-8"))
                        if event.get("type") == "result":
                            final_result = event.get("data")
                        elif event.get("type") == "error":
                            raise SandboxError(str(event.get("detail", "Sandbox execution failed.")))
                    if not isinstance(final_result, dict):
                        raise SandboxError("Sandbox runner stream ended without a final result.")
                    return final_result
        except SandboxError:
            raise
        except (aiohttp.ClientError, TimeoutError, OSError) as exc:
            raise SandboxUnavailableError(
                f"Cannot reach sandbox runner at {self._base_url}: {type(exc).__name__}."
            ) from exc

    async def health(self) -> bool:
        try:
            res = await self._post("health", {}, timeout=5.0)
            return res.get("status") == "ok"
        except SandboxError:
            return False

    async def preflight(self, images: list[str] | None = None) -> SandboxPreflight:
        wanted = images or [self.python_image, self.web_image]
        try:
            res = await self._post("preflight", {"images": wanted}, timeout=15.0)
        except SandboxUnavailableError as exc:
            return SandboxPreflight(available=False, reason=str(exc), images={})
        raw_images = res.get("images") or {}
        mapped = {
            name: (info.get("image_id") if isinstance(info, dict) else None)
            for name, info in raw_images.items()
        }
        return SandboxPreflight(
            available=bool(res.get("available")),
            reason=str(res.get("reason", "unknown")),
            images=mapped,
        )

    async def create_container(
        self,
        candidate_id: str,
        *,
        image: str,
        network_mode: str = "offline",
        preview_port: int | None = None,
    ) -> str:
        if network_mode != "offline":
            raise SandboxError(
                "Candidate containers are strictly offline (--network none). "
                "Use install_sandbox_deps for verified 2-phase dependency installation."
            )
        resolved = self.resolve_image(image)
        res = await self._post(
            "create",
            {
                "candidate_id": candidate_id,
                "image": resolved,
                "network_mode": "offline",
                "preview_port": preview_port,
            },
            timeout=30.0,
        )
        container_id = res.get("container_id")
        if not isinstance(container_id, str) or not container_id:
            raise SandboxError("Sandbox runner did not return a container_id.")
        return container_id

    async def verify_deps(self, ecosystem: str, packages: list[str]) -> dict[str, Any]:
        """Run host-side OSV.dev malware/CVE + official registry verification before approval."""
        return await self._post(
            "verify_deps",
            {"ecosystem": ecosystem, "packages": list(packages)},
            timeout=20.0,
        )

    @staticmethod
    def _is_missing_container(exc: SandboxError) -> bool:
        msg = str(exc).lower()
        return "(404)" in msg or "not found" in msg or "no such container" in msg

    async def install_deps(
        self,
        candidate_id: str,
        ecosystem: str,
        packages: list[str],
        *,
        image: str | None = None,
        container_id: str | None = None,
    ) -> dict[str, Any]:
        """Fetch verified packages in a no-source container, then install offline in --network none."""
        resolved_img = self.resolve_image(image or ("python" if ecosystem == "python" else "web"))
        cid = container_id or await self.create_container(
            candidate_id, image=resolved_img, network_mode="offline"
        )
        payload = {
            "container_id": cid,
            "candidate_id": candidate_id,
            "ecosystem": ecosystem,
            "packages": list(packages),
        }
        try:
            return await self._post("install_deps", payload, timeout=240.0)
        except SandboxError as exc:
            if container_id and self._is_missing_container(exc):
                cid = await self.create_container(
                    candidate_id, image=resolved_img, network_mode="offline"
                )
                return await self._post(
                    "install_deps", {**payload, "container_id": cid}, timeout=240.0
                )
            raise

    async def run_check(
        self,
        candidate_dir: Path,
        candidate_id: str,
        command: str,
        *,
        image: str = "python",
        layer: str = "logic",
        network_mode: str = "offline",
        timeout_seconds: float = 120.0,
        collect_keyframes: bool = False,
        preserve_caches: bool = True,
        container_id: str | None = None,
        on_event: Callable[[dict[str, Any]], Awaitable[None] | None] | None = None,
    ) -> CheckExecutionResult:
        """Pack candidate_dir, verify SHA-256 in container, execute check, reconcile mutations."""
        if layer not in {"logic", "gui"}:
            raise SandboxError("Check layer must be 'logic' or 'gui'.")
        if network_mode != "offline":
            raise SandboxError(
                "run_candidate_check is strictly offline (--network none). "
                "Use install_sandbox_deps for verified dependency installation."
            )

        async def _emit(ev: dict[str, Any]) -> None:
            if on_event is not None:
                res = on_event(ev)
                if inspect.isawaitable(res):
                    await res

        resolved_img = self.resolve_image(image)
        await _emit(
            {
                "type": "stage",
                "stage": "packing",
                "candidate_id": candidate_id,
                "image": resolved_img,
                "layer": layer,
                "network_mode": network_mode,
                "command": command,
            }
        )
        bundle = pack_directory(candidate_dir)
        await _emit(
            {
                "type": "stage",
                "stage": "packed",
                "digest": bundle.manifest.digest,
                "file_count": len(bundle.manifest.files),
                "archive_bytes": len(bundle.archive),
            }
        )
        cid = container_id
        if not cid:
            await _emit({"type": "stage", "stage": "creating_container", "image": resolved_img})
            cid = await self.create_container(
                candidate_id, image=resolved_img, network_mode=network_mode
            )

        async def _exec_in_container(target_cid: str) -> dict[str, Any]:
            req_payload = {
                "container_id": target_cid,
                "candidate_id": candidate_id,
                "command": command,
                "tar_b64": base64.b64encode(bundle.archive).decode("ascii"),
                "manifest": bundle.manifest.to_dict(),
                "timeout_seconds": timeout_seconds,
                "preserve_caches": preserve_caches,
                "collect_keyframes": collect_keyframes,
            }
            streamed: dict[str, Any] | None = None
            if on_event is not None:
                streamed = await self._post_stream(
                    "sync_and_exec_stream",
                    req_payload,
                    on_event=on_event,
                    timeout=timeout_seconds + 60.0,
                )
            if streamed is None:
                return await self._post(
                    "sync_and_exec",
                    req_payload,
                    timeout=timeout_seconds + 60.0,
                )
            return streamed

        try:
            res = await _exec_in_container(cid)
        except SandboxError as exc:
            if container_id and self._is_missing_container(exc):
                await _emit({"type": "stage", "stage": "creating_container", "image": resolved_img})
                cid = await self.create_container(
                    candidate_id, image=resolved_img, network_mode="offline"
                )
                res = await _exec_in_container(cid)
            else:
                raise
        if res.get("verified_digest") != bundle.manifest.digest:
            raise SandboxError("Verified container digest did not match packed candidate digest.")

        # Reconcile any source mutations performed by the command back into candidate_dir.
        exported_b64 = res.get("exported_tar_b64") or ""
        if isinstance(exported_b64, str) and exported_b64:
            try:
                exported_bytes = base64.b64decode(exported_b64.encode("ascii"), validate=True)
                exported_files = read_tar_files(exported_bytes, skip_excluded=True)
                settled, diff = reconcile_directory(
                    candidate_dir, exported_files, tracked_before=bundle.manifest
                )
            except (SnapshotError, ValueError) as exc:
                raise SandboxError(f"Failed to reconcile post-command source changes: {exc}") from exc
        else:
            settled = bundle.manifest
            diff = ManifestDiff(created=(), updated=(), deleted=())

        # Decode and SHA-256 verify any collected GUI keyframes.
        keyframes: list[KeyframeCapture] = []
        for item in res.get("keyframes") or []:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name", ""))
            expected_sha = str(item.get("sha256", ""))
            raw_b64 = str(item.get("data_b64", ""))
            if not name or not raw_b64:
                continue
            png_bytes = base64.b64decode(raw_b64.encode("ascii"), validate=True)
            actual_sha = hashlib.sha256(png_bytes).hexdigest()
            if expected_sha and actual_sha != expected_sha:
                raise SandboxError(f"Keyframe {name} SHA-256 verification failed.")
            keyframes.append(KeyframeCapture(name=name, sha256=actual_sha, data=png_bytes))

        return CheckExecutionResult(
            container_id=cid,
            input_digest=bundle.manifest.digest,
            settled_manifest=settled,
            mutated_files=diff,
            command=command,
            layer=layer,
            network_mode=network_mode,
            exit_code=res.get("exit_code"),
            passed=bool(res.get("passed")),
            stdout=str(res.get("stdout", "")),
            stderr=str(res.get("stderr", "")),
            timed_out=bool(res.get("timed_out", False)),
            truncated=bool(res.get("truncated", False)),
            duration_ms=int(res.get("duration_ms", 0)),
            keyframes=tuple(keyframes),
        )

    async def start_preview(
        self,
        candidate_dir: Path,
        candidate_id: str,
        command: str,
        *,
        port: int = 4173,
        path: str = "/",
        image: str = "web",
        container_id: str | None = None,
        ready_timeout_seconds: float = 15.0,
    ) -> PreviewHandle:
        """Ensure a preview-capable container has the latest snapshot and start preview server."""
        bundle = pack_directory(candidate_dir)
        cid = container_id or await self.create_container(
            candidate_id, image=image, network_mode="offline", preview_port=port
        )

        async def _sync_and_launch(target_cid: str) -> dict[str, Any]:
            # Sync snapshot via a fast no-op command to guarantee preview serves exact candidate_digest.
            await self._post(
                "sync_and_exec",
                {
                    "container_id": target_cid,
                    "candidate_id": candidate_id,
                    "command": "true",
                    "tar_b64": base64.b64encode(bundle.archive).decode("ascii"),
                    "manifest": bundle.manifest.to_dict(),
                    "timeout_seconds": 15.0,
                    "preserve_caches": True,
                    "collect_keyframes": False,
                },
                timeout=45.0,
            )
            return await self._post(
                "preview_start",
                {
                    "container_id": target_cid,
                    "candidate_id": candidate_id,
                    "command": command,
                    "port": port,
                    "path": path,
                    "ready_timeout_seconds": ready_timeout_seconds,
                },
                timeout=ready_timeout_seconds + 25.0,
            )

        try:
            res = await _sync_and_launch(cid)
        except SandboxError as exc:
            if container_id and self._is_missing_container(exc):
                cid = await self.create_container(
                    candidate_id, image=image, network_mode="offline", preview_port=port
                )
                res = await _sync_and_launch(cid)
            else:
                raise
        return PreviewHandle(
            container_id=cid,
            host_port=int(res["host_port"]),
            reachable=bool(res.get("reachable", False)),
            host_url=str(res["host_url"]),
            container_url=str(res["container_url"]),
            hint=res.get("hint") if isinstance(res.get("hint"), str) else None,
        )

    async def stop_preview(self, container_id: str, candidate_id: str) -> None:
        await self._post(
            "preview_stop",
            {"container_id": container_id, "candidate_id": candidate_id},
            timeout=15.0,
        )

    async def cleanup_container(self, container_id: str, candidate_id: str | None = None) -> bool:
        payload: dict[str, Any] = {"container_id": container_id}
        if candidate_id is not None:
            payload["candidate_id"] = candidate_id
        res = await self._post("cleanup", payload, timeout=20.0)
        return bool(res.get("removed", False))
