"""Narrow loopback host runner executing hardened Docker checks for AXIOM Phase 6.

Security model (mirrors windows_connector.py):
- Runs on the host loopback (127.0.0.1:8789) with bearer token AXIOM_SANDBOX_TOKEN.
- The main AXIOM container never mounts /var/run/docker.sock.
- Calls `docker` strictly via argument arrays (never a host shell) with a stripped environment.
- Operates only on pre-approved local images (--pull never) and containers carrying
  verified ownership labels (io.axiom.managed=true, io.axiom.candidate=<id>).
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import hmac
import ipaddress
import json
import os
import re
import time
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request, Response

from axiom.snapshot import SnapshotError, SnapshotManifest, read_tar_files, verify_exact_tar

PORT = 8789
DEFAULT_ALLOWED_IMAGES = frozenset({"axiom-check-python", "axiom-check-web"})
MANAGED_LABEL = "io.axiom.managed"
CANDIDATE_LABEL = "io.axiom.candidate"
IMAGE_LABEL = "io.axiom.image"
KEYFRAMES_DIR = "/tmp/axiom-keyframes"
MAX_KEYFRAMES = 12
MAX_KEYFRAME_BYTES = 2 * 1024 * 1024

_BODY_TIMEOUT = 30.0
_REQUEST_LIMIT = 36 * 1024 * 1024
_RESPONSE_LIMIT = 36 * 1024 * 1024
_CONTAINER_ID_RE = re.compile(r"^[a-f0-9]{12,64}$")
_CANDIDATE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_CONTROL_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|[^\x09\x0a\x0d\x20-\x7e\u00a0-\uffff]")
_SAFE_ENV_KEYS = frozenset(
    {
        "DOCKER_CONFIG",
        "DOCKER_CONTEXT",
        "DOCKER_HOST",
        "HOME",
        "PATH",
        "SYSTEMROOT",
        "TEMP",
        "TMP",
        "USERPROFILE",
        "WINDIR",
    }
)
_PRIVATE_NETWORKS = tuple(
    ipaddress.ip_network(addr) for addr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)
_TAR_EXPORT_EXCLUDES = (
    "--exclude=./.git",
    "--exclude=./.hg",
    "--exclude=./.svn",
    "--exclude=./.cache",
    "--exclude=./.mypy_cache",
    "--exclude=./.pytest_cache",
    "--exclude=./.ruff_cache",
    "--exclude=./.tox",
    "--exclude=./.venv",
    "--exclude=./__pycache__",
    "--exclude=./build",
    "--exclude=./coverage",
    "--exclude=./dist",
    "--exclude=./node_modules",
    "--exclude=./target",
    "--exclude=./venv",
)


class RunnerError(RuntimeError):
    """Structured error raised by the host sandbox runner."""

    def __init__(self, message: str, *, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True, slots=True)
class ProcessResult:
    returncode: int | None
    stdout: bytes
    stderr: bytes
    timed_out: bool = False
    truncated: bool = False


def _bearer(token: str) -> bytes:
    if not (
        32 <= len(token) <= 256
        and token.isascii()
        and token.isprintable()
        and not any(ch.isspace() for ch in token)
    ):
        raise ValueError(
            "Set AXIOM_SANDBOX_TOKEN to a secret of 32-256 printable ASCII characters without spaces."
        )
    return f"Bearer {token}".encode("ascii")


def _clean_text(raw: bytes, limit: int = 64_000) -> str:
    text = raw[:limit].decode("utf-8", errors="replace")
    return _CONTROL_RE.sub("?", text)


class DockerCLI:
    """Bounded async Docker CLI transport; never invokes a host shell or leaks secrets."""

    def __init__(self, binary: str = "docker") -> None:
        self._binary = binary

    async def run(
        self,
        *arguments: str,
        input_data: bytes | None = None,
        timeout: float = 30.0,
        output_limit: int = 4 * 1024 * 1024,
        check: bool = True,
    ) -> ProcessResult:
        environment = {
            key: value for key, value in os.environ.items() if key.upper() in _SAFE_ENV_KEYS
        }
        try:
            process = await asyncio.create_subprocess_exec(
                self._binary,
                *arguments,
                stdin=(
                    asyncio.subprocess.PIPE
                    if input_data is not None
                    else asyncio.subprocess.DEVNULL
                ),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=environment,
                creationflags=0x08000000 if os.name == "nt" else 0,
            )
        except OSError as exc:
            raise RunnerError(
                f"Docker CLI unavailable: {type(exc).__name__}.", status_code=503
            ) from exc

        chunks = [bytearray(), bytearray()]
        seen = 0
        lock = asyncio.Lock()
        exceeded = asyncio.Event()

        async def drain(stream: asyncio.StreamReader | None, idx: int) -> None:
            nonlocal seen
            if stream is None:
                return
            while block := await stream.read(16_384):
                async with lock:
                    remaining = max(0, output_limit - seen)
                    if remaining:
                        chunks[idx].extend(block[:remaining])
                    seen += len(block)
                    if seen > output_limit:
                        exceeded.set()
                        return

        async def feed() -> None:
            if process.stdin is None or input_data is None:
                return
            with suppress(BrokenPipeError, ConnectionResetError):
                process.stdin.write(input_data)
                await process.stdin.drain()
                process.stdin.close()
                await process.stdin.wait_closed()

        tasks = [
            asyncio.create_task(drain(process.stdout, 0)),
            asyncio.create_task(drain(process.stderr, 1)),
            asyncio.create_task(feed()),
        ]
        timed_out = False
        truncated = False
        try:
            async with asyncio.timeout(timeout):
                await asyncio.gather(*tasks)
                if exceeded.is_set():
                    truncated = True
                    if process.returncode is None:
                        process.kill()
                await process.wait()
        except TimeoutError:
            timed_out = True
        except asyncio.CancelledError:
            if process.returncode is None:
                with suppress(ProcessLookupError):
                    process.kill()
                await process.wait()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        finally:
            if (timed_out or truncated) and process.returncode is None:
                with suppress(ProcessLookupError):
                    process.kill()
                await process.wait()
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

        result = ProcessResult(
            returncode=process.returncode,
            stdout=bytes(chunks[0]),
            stderr=bytes(chunks[1]),
            timed_out=timed_out,
            truncated=truncated,
        )
        if check and (timed_out or truncated or process.returncode != 0):
            detail = _clean_text(result.stderr, 400).strip() or f"exit={result.returncode}"
            stage = arguments[0] if arguments else "docker"
            raise RunnerError(
                f"Docker {stage} failed ({detail}).",
                status_code=504 if timed_out else 503,
            )
        return result


class SandboxRunner:
    """Narrow Docker lifecycle & check service operating only on AXIOM-labeled containers."""

    def __init__(
        self,
        cli: DockerCLI | None = None,
        *,
        allowed_images: frozenset[str] = DEFAULT_ALLOWED_IMAGES,
        memory_limit: str = "1024m",
        cpus_limit: str = "2",
        pids_limit: int = 256,
        user: str = "1000:1000",
    ) -> None:
        self._cli = cli or DockerCLI()
        self._allowed_images = frozenset(allowed_images)
        self._memory_limit = memory_limit
        self._cpus_limit = cpus_limit
        self._pids_limit = pids_limit
        self._user = user

    def _validate_image(self, image: str) -> str:
        if not isinstance(image, str) or image not in self._allowed_images:
            allowed = ", ".join(sorted(self._allowed_images))
            raise RunnerError(
                f"Image {image!r} is not in the runner allowlist ({allowed}).", status_code=403
            )
        return image

    @staticmethod
    def _validate_candidate_id(candidate_id: str) -> str:
        if not isinstance(candidate_id, str) or not _CANDIDATE_ID_RE.fullmatch(candidate_id):
            raise RunnerError("Invalid candidate_id.", status_code=422)
        return candidate_id

    @staticmethod
    def _validate_container_id(container_id: str) -> str:
        if not isinstance(container_id, str) or not _CONTAINER_ID_RE.fullmatch(container_id):
            raise RunnerError("Invalid container_id.", status_code=422)
        return container_id

    async def _verify_owned(self, container_id: str, candidate_id: str | None = None) -> dict[str, Any]:
        cid = self._validate_container_id(container_id)
        res = await self._cli.run("container", "inspect", cid, timeout=10.0, check=False)
        if res.returncode != 0:
            raise RunnerError(f"Container {cid[:12]} was not found.", status_code=404)
        try:
            payload = json.loads(res.stdout.decode("utf-8"))
        except ValueError as exc:
            raise RunnerError("Could not parse container inspect output.", status_code=503) from exc
        if not isinstance(payload, list) or not payload or not isinstance(payload[0], dict):
            raise RunnerError(f"Container {cid[:12]} metadata missing.", status_code=404)
        info = payload[0]
        labels = (info.get("Config") or {}).get("Labels") or {}
        if labels.get(MANAGED_LABEL) != "true":
            raise RunnerError(
                "Refused: container does not carry AXIOM ownership label.", status_code=403
            )
        if candidate_id is not None and labels.get(CANDIDATE_LABEL) != candidate_id:
            raise RunnerError(
                "Refused: container belongs to a different candidate.", status_code=403
            )
        return info

    async def preflight(self, images: list[str] | None = None) -> dict[str, Any]:
        requested = list(images) if images else sorted(self._allowed_images)
        for img in requested:
            self._validate_image(img)
        try:
            ver_res = await self._cli.run("version", "--format", "{{json .Server}}", timeout=10.0)
            info_res = await self._cli.run("info", "--format", "{{json .}}", timeout=10.0)
            server = json.loads(ver_res.stdout.decode("utf-8"))
            info = json.loads(info_res.stdout.decode("utf-8"))
        except (RunnerError, ValueError):
            return {"available": False, "reason": "docker_unavailable", "images": {}}

        if server.get("Os") != "linux" or info.get("OSType") != "linux":
            return {"available": False, "reason": "unsupported_engine", "images": {}}

        inspected: dict[str, dict[str, Any]] = {}
        for img in requested:
            res = await self._cli.run("image", "inspect", img, timeout=10.0, check=False)
            if res.returncode != 0:
                inspected[img] = {"available": False, "image_id": None}
                continue
            try:
                arr = json.loads(res.stdout.decode("utf-8"))
                image_id = arr[0].get("Id") if isinstance(arr, list) and arr else None
            except ValueError:
                image_id = None
            inspected[img] = {"available": bool(image_id), "image_id": image_id}

        any_ready = any(item["available"] for item in inspected.values())
        return {
            "available": any_ready,
            "reason": "ready" if any_ready else "image_unavailable",
            "images": inspected,
        }

    def build_create_args(
        self,
        *,
        candidate_id: str,
        image: str,
        network_mode: str = "offline",
        preview_port: int | None = None,
    ) -> list[str]:
        cid = self._validate_candidate_id(candidate_id)
        img = self._validate_image(image)
        if network_mode not in {"offline", "deps"}:
            raise RunnerError("network_mode must be 'offline' or 'deps'.", status_code=422)
        if preview_port is not None and not (1024 <= preview_port <= 65535):
            raise RunnerError("preview_port must be between 1024 and 65535.", status_code=422)

        uid, gid = self._user.split(":", 1)
        # Preview requires bridge networking so 127.0.0.1:0:<port> can publish to host loopback.
        docker_net = "bridge" if (network_mode == "deps" or preview_port is not None) else "none"
        args = [
            "container",
            "create",
            "--pull",
            "never",
            "--network",
            docker_net,
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges=true",
            "--user",
            self._user,
            "--memory",
            self._memory_limit,
            "--memory-swap",
            self._memory_limit,
            "--cpus",
            self._cpus_limit,
            "--pids-limit",
            str(self._pids_limit),
            "--ipc",
            "private",
            "--init",
            "--restart",
            "no",
            "--tmpfs",
            f"/workspace:rw,exec,nosuid,nodev,size=512m,uid={uid},gid={gid},mode=0700",
            "--tmpfs",
            f"/tmp:rw,nosuid,nodev,noexec,size=256m,uid={uid},gid={gid},mode=0700",
            "--tmpfs",
            f"/dev/shm:rw,nosuid,nodev,size=256m,uid={uid},gid={gid}",
            "--workdir",
            "/workspace",
            "--env",
            "HOME=/tmp",
            "--env",
            "CI=1",
            "--env",
            "NO_COLOR=1",
            "--env",
            "AXIOM_PLAYWRIGHT_ARGS=--no-sandbox",
            "--env",
            f"AXIOM_KEYFRAMES_DIR={KEYFRAMES_DIR}",
            "--label",
            f"{MANAGED_LABEL}=true",
            "--label",
            f"{CANDIDATE_LABEL}={cid}",
            "--label",
            f"{IMAGE_LABEL}={img}",
        ]
        if preview_port is not None:
            args.extend(("--publish", f"127.0.0.1:0:{preview_port}"))
        args.extend(("--entrypoint", "sleep", img, "infinity"))
        return args

    async def create(self, body: dict[str, Any]) -> dict[str, Any]:
        candidate_id = self._validate_candidate_id(str(body.get("candidate_id", "")))
        image = self._validate_image(str(body.get("image", "")))
        network_mode = str(body.get("network_mode", "offline"))
        preview_port = body.get("preview_port")
        if preview_port is not None and not isinstance(preview_port, int):
            raise RunnerError("preview_port must be an integer.", status_code=422)

        args = self.build_create_args(
            candidate_id=candidate_id,
            image=image,
            network_mode=network_mode,
            preview_port=preview_port,
        )
        res = await self._cli.run(*args, timeout=20.0)
        container_id = res.stdout.decode("ascii", "replace").strip()
        if not _CONTAINER_ID_RE.fullmatch(container_id):
            raise RunnerError("Docker returned an invalid container ID.", status_code=503)
        try:
            await self._cli.run("container", "start", container_id, timeout=20.0)
            await self._verify_owned(container_id, candidate_id)
        except Exception:
            with suppress(Exception):
                await self._cli.run("container", "rm", "-f", container_id, timeout=15.0, check=False)
            raise
        return {
            "container_id": container_id,
            "candidate_id": candidate_id,
            "image": image,
            "network_mode": network_mode,
        }

    async def sync_and_exec(self, body: dict[str, Any]) -> dict[str, Any]:
        container_id = self._validate_container_id(str(body.get("container_id", "")))
        candidate_id = self._validate_candidate_id(str(body.get("candidate_id", "")))
        command = body.get("command")
        if not isinstance(command, str) or not command.strip() or len(command) > 16_000:
            raise RunnerError("command must be a non-empty string under 16 KiB.", status_code=422)

        tar_b64 = body.get("tar_b64")
        raw_manifest = body.get("manifest")
        if not isinstance(tar_b64, str) or not isinstance(raw_manifest, dict):
            raise RunnerError("tar_b64 and manifest are required.", status_code=422)
        try:
            expected_manifest = SnapshotManifest.from_dict(raw_manifest)
            tar_bytes = base64.b64decode(tar_b64.encode("ascii"), validate=True)
        except (SnapshotError, ValueError) as exc:
            raise RunnerError(f"Invalid snapshot payload: {exc}", status_code=422) from exc

        timeout = float(body.get("timeout_seconds", 120.0))
        if not 1.0 <= timeout <= 600.0:
            raise RunnerError("timeout_seconds must be between 1 and 600.", status_code=422)
        preserve_caches = bool(body.get("preserve_caches", True))
        collect_keyframes = bool(body.get("collect_keyframes", False))

        await self._verify_owned(container_id, candidate_id)

        # 1. Clear previous tracked files in /workspace (optionally preserving dependency caches)
        #    and prepare clean keyframes directory if requested.
        if preserve_caches:
            clear_cmd = (
                "find /workspace -mindepth 1 -maxdepth 1 "
                "! -name node_modules ! -name .venv -exec rm -rf -- {} +"
            )
        else:
            clear_cmd = "find /workspace -mindepth 1 -maxdepth 1 -exec rm -rf -- {} +"
        if collect_keyframes:
            clear_cmd = f"{clear_cmd} && rm -rf -- {KEYFRAMES_DIR} && mkdir -p {KEYFRAMES_DIR}"
        await self._cli.run(
            "container", "exec", "--workdir", "/workspace", container_id, "/bin/sh", "-c", clear_cmd,
            timeout=20.0,
        )

        # 2. Stream snapshot tar into /workspace.
        await self._cli.run(
            "container", "exec", "-i", "--workdir", "/workspace", container_id,
            "tar", "-xf", "-", "-C", "/workspace",
            input_data=tar_bytes,
            timeout=30.0,
        )

        # 3. Export back and verify SHA-256 manifest before running the command.
        pre_export = await self._cli.run(
            "container", "exec", "--workdir", "/workspace", container_id,
            "tar", *_TAR_EXPORT_EXCLUDES, "-cf", "-", ".",
            timeout=30.0,
            output_limit=28 * 1024 * 1024,
        )
        try:
            verify_exact_tar(pre_export.stdout, expected_manifest)
        except SnapshotError as exc:
            raise RunnerError(str(exc), status_code=409) from exc

        # 4. Execute the check command inside the hardened container.
        started = time.monotonic()
        exec_res = await self._cli.run(
            "container", "exec", "--workdir", "/workspace", container_id,
            "/bin/sh", "-lc", command,
            timeout=timeout,
            output_limit=256 * 1024,
            check=False,
        )
        duration_ms = int((time.monotonic() - started) * 1000)

        # 5. Export post-command tracked source so caller can reconcile mutations.
        post_export = await self._cli.run(
            "container", "exec", "--workdir", "/workspace", container_id,
            "tar", *_TAR_EXPORT_EXCLUDES, "-cf", "-", ".",
            timeout=30.0,
            output_limit=28 * 1024 * 1024,
            check=False,
        )
        exported_tar_b64 = (
            base64.b64encode(post_export.stdout).decode("ascii")
            if post_export.returncode == 0
            else ""
        )

        # 6. Collect bounded PNG keyframes when Layer 2 GUI verification requested them.
        keyframes: list[dict[str, str]] = []
        if collect_keyframes:
            kf_res = await self._cli.run(
                "container", "exec", container_id,
                "/bin/sh", "-c",
                f"test -d {KEYFRAMES_DIR} && tar -C {KEYFRAMES_DIR} -cf - . || true",
                timeout=15.0,
                output_limit=(MAX_KEYFRAMES + 1) * MAX_KEYFRAME_BYTES,
                check=False,
            )
            if kf_res.returncode == 0 and kf_res.stdout:
                with suppress(SnapshotError):
                    extracted = read_tar_files(
                        kf_res.stdout,
                        max_files=MAX_KEYFRAMES * 2,
                        max_bytes=MAX_KEYFRAMES * MAX_KEYFRAME_BYTES,
                    )
                    for rel, data in sorted(extracted.items()):
                        if not rel.lower().endswith(".png") or len(data) > MAX_KEYFRAME_BYTES:
                            continue
                        if len(keyframes) >= MAX_KEYFRAMES:
                            break
                        keyframes.append(
                            {
                                "name": Path(rel).name,
                                "sha256": hashlib.sha256(data).hexdigest(),
                                "data_b64": base64.b64encode(data).decode("ascii"),
                            }
                        )

        return {
            "container_id": container_id,
            "verified_digest": expected_manifest.digest,
            "exit_code": exec_res.returncode,
            "passed": (
                exec_res.returncode == 0 and not exec_res.timed_out and not exec_res.truncated
            ),
            "stdout": _clean_text(exec_res.stdout),
            "stderr": _clean_text(exec_res.stderr),
            "timed_out": exec_res.timed_out,
            "truncated": exec_res.truncated,
            "duration_ms": duration_ms,
            "exported_tar_b64": exported_tar_b64,
            "keyframes": keyframes,
        }

    async def preview_start(self, body: dict[str, Any]) -> dict[str, Any]:
        container_id = self._validate_container_id(str(body.get("container_id", "")))
        candidate_id = self._validate_candidate_id(str(body.get("candidate_id", "")))
        command = body.get("command")
        port = body.get("port")
        if not isinstance(command, str) or not command.strip():
            raise RunnerError("Preview command must be a non-empty string.", status_code=422)
        if not isinstance(port, int) or not (1024 <= port <= 65535):
            raise RunnerError("Preview port must be between 1024 and 65535.", status_code=422)

        await self._verify_owned(container_id, candidate_id)
        port_res = await self._cli.run("container", "port", container_id, f"{port}/tcp", timeout=10.0)
        mapping = port_res.stdout.decode("ascii", "replace").strip().splitlines()
        host_port = None
        for line in mapping:
            match = re.search(r"127\.0\.0\.1:(\d+)$", line.strip())
            if match:
                host_port = int(match.group(1))
                break
        if host_port is None:
            raise RunnerError(
                f"Container does not expose loopback preview port {port}.", status_code=409
            )

        # Stop any earlier preview process, then launch detached with PID file.
        await self.preview_stop({"container_id": container_id, "candidate_id": candidate_id})
        await self._cli.run(
            "container", "exec", "-d", "--workdir", "/workspace", container_id,
            "/bin/sh", "-c",
            'echo $$ > /tmp/axiom-preview.pid; exec /bin/sh -lc "$1" >/tmp/axiom-preview.log 2>&1',
            "_",
            command,
            timeout=10.0,
        )

        # Briefly wait until loopback port accepts TCP connections.
        ready_timeout = float(body.get("ready_timeout_seconds", 8.0))
        deadline = time.monotonic() + min(max(ready_timeout, 0.5), 30.0)
        reachable = False
        while time.monotonic() < deadline:
            try:
                reader, writer = await asyncio.wait_for(
                    asyncio.open_connection("127.0.0.1", host_port), timeout=0.5
                )
                writer.close()
                with suppress(Exception):
                    await writer.wait_closed()
                del reader
                reachable = True
                break
            except OSError:
                await asyncio.sleep(0.25)

        return {
            "container_id": container_id,
            "host_port": host_port,
            "reachable": reachable,
            "host_url": f"http://127.0.0.1:{host_port}",
            "container_url": f"http://host.docker.internal:{host_port}",
        }

    async def preview_stop(self, body: dict[str, Any]) -> dict[str, Any]:
        container_id = self._validate_container_id(str(body.get("container_id", "")))
        candidate_id = body.get("candidate_id")
        if candidate_id is not None:
            candidate_id = self._validate_candidate_id(str(candidate_id))
        await self._verify_owned(container_id, candidate_id)
        await self._cli.run(
            "container", "exec", container_id, "/bin/sh", "-c",
            "if [ -f /tmp/axiom-preview.pid ]; then kill $(cat /tmp/axiom-preview.pid) 2>/dev/null || true; rm -f /tmp/axiom-preview.pid; fi",
            timeout=10.0,
            check=False,
        )
        return {"stopped": True, "container_id": container_id}

    async def cleanup(self, body: dict[str, Any]) -> dict[str, Any]:
        container_id = self._validate_container_id(str(body.get("container_id", "")))
        candidate_id = body.get("candidate_id")
        if candidate_id is not None:
            candidate_id = self._validate_candidate_id(str(candidate_id))
        try:
            await self._verify_owned(container_id, candidate_id)
        except RunnerError as exc:
            if exc.status_code == 404:
                return {"removed": False, "container_id": container_id, "reason": "not_found"}
            raise
        await self._cli.run("container", "rm", "-f", container_id, timeout=15.0)
        return {"removed": True, "container_id": container_id}


def _check_request(request: Request, expected: bytes) -> None:
    if "origin" in request.headers or "sec-fetch-site" in request.headers:
        raise HTTPException(403, "The sandbox runner accepts calls only from the AXIOM server.")
    auth = request.headers.getlist("authorization")
    if len(auth) != 1 or not hmac.compare_digest(auth[0].encode("latin-1"), expected):
        raise HTTPException(
            401, "Sandbox runner authentication failed.", headers={"WWW-Authenticate": "Bearer"}
        )
    media = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media != "application/json":
        raise HTTPException(415, "Send a JSON request to the sandbox runner.")


async def _read_json(request: Request) -> dict[str, Any]:
    raw = bytearray()
    try:
        async with asyncio.timeout(_BODY_TIMEOUT):
            async for chunk in request.stream():
                if len(raw) + len(chunk) > _REQUEST_LIMIT:
                    raise HTTPException(413, "Sandbox runner request exceeds limit.")
                raw.extend(chunk)
    except TimeoutError:
        raise HTTPException(408, "Sandbox runner request timed out.") from None
    try:
        body = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        raise HTTPException(422, "Send a valid UTF-8 JSON object.") from None
    if not isinstance(body, dict):
        raise HTTPException(422, "Send a JSON object.")
    return body


def create_app(runner: SandboxRunner, token: str) -> FastAPI:
    """Create the loopback FastAPI app for the narrow AXIOM sandbox runner."""
    expected = _bearer(token)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.post("/v1/{action}")
    async def dispatch(request: Request, action: str) -> Response:
        _check_request(request, expected)
        body = await _read_json(request)
        try:
            if action == "health":
                result: dict[str, Any] = {"status": "ok"}
            elif action == "preflight":
                images = body.get("images")
                if images is not None and (
                    not isinstance(images, list) or not all(isinstance(x, str) for x in images)
                ):
                    raise RunnerError("images must be a list of strings.", status_code=422)
                result = await runner.preflight(images)
            elif action == "create":
                result = await runner.create(body)
            elif action == "sync_and_exec":
                result = await runner.sync_and_exec(body)
            elif action == "preview_start":
                result = await runner.preview_start(body)
            elif action == "preview_stop":
                result = await runner.preview_stop(body)
            elif action == "cleanup":
                result = await runner.cleanup(body)
            else:
                raise HTTPException(404, f"Unknown sandbox runner action: {action}.")
        except RunnerError as exc:
            raise HTTPException(exc.status_code, str(exc)) from None

        payload = json.dumps(result, ensure_ascii=True, separators=(",", ":")).encode("ascii")
        if len(payload) > _RESPONSE_LIMIT:
            raise HTTPException(413, "Sandbox runner response exceeds limit.")
        return Response(payload, media_type="application/json", headers={"Cache-Control": "no-store"})

    return app


def _bind_address(value: str) -> str:
    try:
        addr = ipaddress.ip_address(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Enter an explicit IPv4 loopback or private address.") from exc
    if not isinstance(addr, ipaddress.IPv4Address) or not (
        addr.is_loopback or any(addr in net for net in _PRIVATE_NETWORKS)
    ):
        raise argparse.ArgumentTypeError("Enter an explicit IPv4 loopback or private address.")
    return str(addr)


def main() -> None:
    parser = argparse.ArgumentParser(description="Start the AXIOM Phase 6 host sandbox runner.")
    parser.add_argument("--host", type=_bind_address, default="127.0.0.1")
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument(
        "--allow-image",
        action="append",
        dest="images",
        help="Local Docker image name allowed for --pull never execution (repeatable).",
    )
    options = parser.parse_args()
    if not 1 <= options.port <= 65535:
        parser.error("Choose a port from 1 through 65535.")
    load_dotenv(Path.cwd() / ".env", override=False)
    token = os.environ.get("AXIOM_SANDBOX_TOKEN", "")
    try:
        _bearer(token)
    except ValueError as exc:
        parser.error(str(exc))

    extra_env = [
        item.strip()
        for item in os.environ.get("AXIOM_SANDBOX_IMAGES", "").split(",")
        if item.strip()
    ]
    allowed = set(DEFAULT_ALLOWED_IMAGES) | set(extra_env) | set(options.images or ())

    import uvicorn

    runner = SandboxRunner(allowed_images=frozenset(allowed))
    uvicorn.run(
        create_app(runner, token),
        host=options.host,
        port=options.port,
        workers=1,
        access_log=False,
        proxy_headers=False,
        timeout_graceful_shutdown=5,
    )


if __name__ == "__main__":
    main()
