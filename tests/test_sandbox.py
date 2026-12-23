"""Tests for Part 6A: deterministic snapshots, hardened sandbox runner, and async client."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import shutil
import tarfile
from pathlib import Path
from typing import Any

import httpx
import pytest
from aiohttp import web

from axiom.sandbox import SandboxClient, SandboxUnavailableError
from axiom.sandbox_runner import (
    CANDIDATE_LABEL,
    MANAGED_LABEL,
    DockerCLI,
    ProcessResult,
    SandboxRunner,
    create_app,
)
from axiom.snapshot import (
    SnapshotError,
    SnapshotManifest,
    build_manifest,
    diff_manifests,
    normalize_relpath,
    pack_directory,
    pack_file_map,
    read_tar_files,
    reconcile_directory,
    verify_exact_tar,
)

FIXTURE_PROJECT = Path(__file__).parent / "fixtures" / "coding_project"
TEST_TOKEN = "a" * 40
SAMPLE_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


# ---------------------------------------------------------------------------
# 1. Snapshot manifest, exclusions, binary safety, tar verification & reconcile
# ---------------------------------------------------------------------------


def test_snapshot_excludes_secrets_and_caches_and_preserves_binary(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_bytes(b"print('hi')\n")
    (tmp_path / "logo.png").write_bytes(SAMPLE_PNG)

    # Excluded directories & secrets
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("[core]\n", encoding="utf-8")
    (tmp_path / "node_modules" / "pkg").mkdir(parents=True)
    (tmp_path / "node_modules" / "pkg" / "index.js").write_text("x", encoding="utf-8")
    (tmp_path / ".venv").mkdir()
    (tmp_path / ".venv" / "pyvenv.cfg").write_text("home", encoding="utf-8")
    (tmp_path / "dist").mkdir()
    (tmp_path / "dist" / "out.js").write_text("bundle", encoding="utf-8")
    (tmp_path / ".env").write_text("DEEPSEEK_API_KEY=secret\n", encoding="utf-8")
    (tmp_path / ".env.local").write_text("TOKEN=secret\n", encoding="utf-8")
    (tmp_path / "private.pem").write_text("-----BEGIN KEY-----", encoding="utf-8")
    (tmp_path / "id_rsa").write_text("ssh", encoding="utf-8")

    bundle = pack_directory(tmp_path)
    assert sorted(bundle.manifest.files) == ["logo.png", "src/main.py"]
    verify_exact_tar(bundle.archive, bundle.manifest)

    extracted = read_tar_files(bundle.archive)
    assert extracted["logo.png"] == SAMPLE_PNG
    assert extracted["src/main.py"] == b"print('hi')\n"

    # Manifest round-trip through JSON dict preserves exact digest.
    restored = SnapshotManifest.from_dict(bundle.manifest.to_dict())
    assert restored.digest == bundle.manifest.digest
    assert restored.files == bundle.manifest.files


def test_snapshot_rejects_unsafe_paths_and_tampered_tar(tmp_path: Path) -> None:
    for bad in ("", "../outside.txt", "/etc/passwd", r"C:\Windows\win.ini", "a/\x00b"):
        with pytest.raises(SnapshotError):
            normalize_relpath(bad)

    bundle = pack_file_map({"a.txt": b"hello", "dir/b.bin": SAMPLE_PNG})
    verify_exact_tar(bundle.archive, bundle.manifest)

    # Tampered file byte must fail exact verification.
    tampered = pack_file_map({"a.txt": b"HELLO", "dir/b.bin": SAMPLE_PNG})
    with pytest.raises(SnapshotError, match="verification failed"):
        verify_exact_tar(tampered.archive, bundle.manifest)

    # Tar with symlink must be rejected.
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        info = tarfile.TarInfo("link")
        info.type = tarfile.SYMTYPE
        info.linkname = "/etc/passwd"
        tf.addfile(info)
    with pytest.raises(SnapshotError, match="Unsafe"):
        read_tar_files(buf.getvalue())

    # Case-insensitive collision must be rejected.
    with pytest.raises(SnapshotError, match="collision"):
        pack_file_map({"Readme.md": b"1", "readme.md": b"2"})


def test_reconcile_directory_applies_mutations_and_deletions(tmp_path: Path) -> None:
    (tmp_path / "keep.py").write_bytes(b"x = 1\n")
    (tmp_path / "format_me.py").write_bytes(b"x=1\n")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "remove_me.py").write_bytes(b"old\n")
    before = build_manifest(tmp_path)

    exported = {
        "keep.py": b"x = 1\n",
        "format_me.py": b"x = 1\n",
        "generated/new.py": b"y = 2\n",
        "node_modules/ignored.js": b"ignored",
    }
    settled, diff = reconcile_directory(tmp_path, exported, tracked_before=before)

    assert diff.created == ("generated/new.py",)
    assert diff.updated == ("format_me.py",)
    assert diff.deleted == ("sub/remove_me.py",)
    assert settled.digest != before.digest
    assert (tmp_path / "format_me.py").read_text(encoding="utf-8") == "x = 1\n"
    assert (tmp_path / "generated" / "new.py").read_text(encoding="utf-8") == "y = 2\n"
    assert not (tmp_path / "sub" / "remove_me.py").exists()
    assert not (tmp_path / "node_modules").exists()
    assert diff_manifests(before, settled) == diff


# ---------------------------------------------------------------------------
# 2. SandboxRunner hardening, ownership verification, and HTTP security
# ---------------------------------------------------------------------------


class FakeDockerCLI(DockerCLI):
    """In-memory mock of DockerCLI verifying exact argument arrays and container labels."""

    def __init__(self) -> None:
        super().__init__(binary="docker")
        self.calls: list[tuple[str, ...]] = []
        self.containers: dict[str, dict[str, Any]] = {}
        self.post_export_tar: bytes = b""
        self.keyframes_tar: bytes = b""
        self.exec_exit_code: int = 0
        self.exec_stdout: bytes = b"ALL_TESTS_PASSED\n"
        self.exec_stderr: bytes = b""

    async def run(
        self,
        *arguments: str,
        input_data: bytes | None = None,
        timeout: float = 30.0,
        output_limit: int = 4 * 1024 * 1024,
        check: bool = True,
        on_chunk=None,
    ) -> ProcessResult:
        self.calls.append(arguments)
        cmd = arguments[:2]

        if arguments[0] == "version":
            return ProcessResult(0, json.dumps({"Os": "linux"}).encode(), b"")
        if arguments[0] == "info":
            return ProcessResult(0, json.dumps({"OSType": "linux"}).encode(), b"")
        if cmd == ("image", "inspect"):
            img = arguments[2]
            if img in {"axiom-check-python", "axiom-check-web"}:
                return ProcessResult(0, json.dumps([{"Id": f"sha256:{'1' * 64}"}]).encode(), b"")
            return ProcessResult(1, b"", b"No such image")

        if cmd == ("container", "create"):
            cid = hashlib.sha256(f"cid-{len(self.containers)}".encode()).hexdigest()
            labels: dict[str, str] = {}
            for i, arg in enumerate(arguments):
                if arg == "--label" and i + 1 < len(arguments):
                    k, v = arguments[i + 1].split("=", 1)
                    labels[k] = v
            self.containers[cid] = {"labels": labels, "tar": b""}
            return ProcessResult(0, f"{cid}\n".encode(), b"")

        if cmd == ("container", "start"):
            return ProcessResult(0, b"", b"")

        if cmd == ("container", "inspect"):
            cid = arguments[2]
            if cid not in self.containers:
                return ProcessResult(1, b"", b"No such container")
            payload = [{"Config": {"Labels": self.containers[cid]["labels"]}}]
            return ProcessResult(0, json.dumps(payload).encode(), b"")

        if cmd == ("container", "rm"):
            cid = arguments[-1]
            self.containers.pop(cid, None)
            return ProcessResult(0, cid.encode(), b"")

        if cmd == ("container", "exec"):
            # Identify which container & step is running.
            if "-i" in arguments and "tar" in arguments and "-xf" in arguments:
                cid = arguments[arguments.index("/workspace") + 1]
                self.containers[cid]["tar"] = input_data or b""
                self.containers[cid]["ran_exec"] = False
                return ProcessResult(0, b"", b"")
            if "tar" in arguments and "-cf" in arguments and "/tmp/axiom-keyframes" not in " ".join(arguments):
                cid = arguments[arguments.index("/workspace") + 1]
                # Pre-exec export returns stored tar; post-exec returns post_export_tar if set.
                if self.post_export_tar and self.containers[cid].get("ran_exec"):
                    return ProcessResult(0, self.post_export_tar, b"")
                return ProcessResult(0, self.containers[cid]["tar"], b"")
            if "/bin/sh" in arguments and "-lc" in arguments:
                cid = arguments[arguments.index("/workspace") + 1]
                self.containers[cid]["ran_exec"] = True
                if on_chunk is not None and self.exec_stdout:
                    await on_chunk("stdout", self.exec_stdout)
                return ProcessResult(self.exec_exit_code, self.exec_stdout, self.exec_stderr)
            if "/tmp/axiom-keyframes" in " ".join(arguments):
                return ProcessResult(0, self.keyframes_tar, b"")
            return ProcessResult(0, b"", b"")

        return ProcessResult(0, b"", b"")


def test_runner_create_args_enforce_hardening_and_network_modes() -> None:
    runner = SandboxRunner(FakeDockerCLI())
    offline_args = runner.build_create_args(
        candidate_id="cand-1", image="axiom-check-python", network_mode="offline"
    )
    assert "--pull" in offline_args and offline_args[offline_args.index("--pull") + 1] == "never"
    assert "--network" in offline_args and offline_args[offline_args.index("--network") + 1] == "none"
    assert "--read-only" in offline_args
    assert "--cap-drop" in offline_args and offline_args[offline_args.index("--cap-drop") + 1] == "ALL"
    assert "no-new-privileges=true" in offline_args
    assert any(a.startswith("/workspace:rw,exec,nosuid,nodev") for a in offline_args)
    assert any(a.startswith("/tmp:rw,nosuid,nodev,noexec") for a in offline_args)
    assert f"{MANAGED_LABEL}=true" in offline_args
    assert f"{CANDIDATE_LABEL}=cand-1" in offline_args
    assert "-v" not in offline_args and "--volume" not in offline_args and "--mount" not in offline_args
    assert not any("DEEPSEEK" in a or "TOKEN" in a for a in offline_args)

    deps_args = runner.build_create_args(
        candidate_id="cand-2", image="axiom-check-web", network_mode="deps"
    )
    assert deps_args[deps_args.index("--network") + 1] == "bridge"

    preview_args = runner.build_create_args(
        candidate_id="cand-3", image="axiom-check-web", network_mode="offline", preview_port=4173
    )
    assert "127.0.0.1:0:4173" in preview_args


async def test_runner_http_auth_ownership_and_sync_exec() -> None:
    fake = FakeDockerCLI()
    foreign_id = "f" * 64
    fake.containers[foreign_id] = {"labels": {"com.example": "foreign"}, "tar": b""}

    runner = SandboxRunner(fake)
    app = create_app(runner, TEST_TOKEN)
    headers = {"Authorization": f"Bearer {TEST_TOKEN}", "Content-Type": "application/json"}

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Auth & origin protections
        assert (await client.post("/v1/health", json={})).status_code == 401
        assert (
            await client.post("/v1/health", json={}, headers={**headers, "Origin": "https://evil"})
        ).status_code == 403
        assert (await client.post("/v1/health", json={}, headers=headers)).status_code == 200

        # Non-allowlisted image rejected
        bad_img = await client.post(
            "/v1/create",
            json={"candidate_id": "cand-1", "image": "alpine:latest"},
            headers=headers,
        )
        assert bad_img.status_code == 403

        # Cleanup on foreign container refused
        foreign_rm = await client.post(
            "/v1/cleanup", json={"container_id": foreign_id}, headers=headers
        )
        assert foreign_rm.status_code == 403
        assert foreign_id in fake.containers

        # Create owned container
        created = await client.post(
            "/v1/create",
            json={"candidate_id": "cand-1", "image": "axiom-check-web"},
            headers=headers,
        )
        assert created.status_code == 200
        cid = created.json()["container_id"]

        # Prepare initial snapshot + post-exec mutation + keyframe tar
        bundle = pack_file_map({"app.py": b"x=1\n"})
        fake.post_export_tar = pack_file_map({"app.py": b"x = 1\n"}).archive
        kf_buf = io.BytesIO()
        with tarfile.open(fileobj=kf_buf, mode="w") as tf:
            info = tarfile.TarInfo("01_title.png")
            info.size = len(SAMPLE_PNG)
            tf.addfile(info, io.BytesIO(SAMPLE_PNG))
        fake.keyframes_tar = kf_buf.getvalue()

        exec_res = await client.post(
            "/v1/sync_and_exec",
            json={
                "container_id": cid,
                "candidate_id": "cand-1",
                "command": "node verify_gui.mjs",
                "tar_b64": base64.b64encode(bundle.archive).decode("ascii"),
                "manifest": bundle.manifest.to_dict(),
                "collect_keyframes": True,
            },
            headers=headers,
        )
        assert exec_res.status_code == 200
        data = exec_res.json()
        assert data["passed"] is True
        assert data["verified_digest"] == bundle.manifest.digest
        assert len(data["keyframes"]) == 1
        assert data["keyframes"][0]["name"] == "01_title.png"
        assert data["keyframes"][0]["sha256"] == hashlib.sha256(SAMPLE_PNG).hexdigest()

        # Streaming NDJSON endpoint emits stages, keyframes, and final result
        stream_res = await client.post(
            "/v1/sync_and_exec_stream",
            json={
                "container_id": cid,
                "candidate_id": "cand-1",
                "command": "node verify_gui.mjs",
                "tar_b64": base64.b64encode(bundle.archive).decode("ascii"),
                "manifest": bundle.manifest.to_dict(),
                "collect_keyframes": True,
            },
            headers=headers,
        )
        assert stream_res.status_code == 200
        events = [json.loads(line) for line in stream_res.text.splitlines() if line.strip()]
        stages = [ev["stage"] for ev in events if ev.get("type") == "stage"]
        assert "tar_streaming" in stages
        assert "digest_verified" in stages
        assert "executing" in stages
        assert any(ev.get("type") == "frame" and ev.get("name") == "01_title.png" for ev in events)
        assert any(ev.get("type") == "result" and ev["data"]["passed"] is True for ev in events)

        # Cleanup removes owned container cleanly
        rm_res = await client.post(
            "/v1/cleanup", json={"container_id": cid, "candidate_id": "cand-1"}, headers=headers
        )
        assert rm_res.status_code == 200
        assert rm_res.json()["removed"] is True
        assert cid not in fake.containers


# ---------------------------------------------------------------------------
# 3. SandboxClient end-to-end over HTTP + graceful offline degradation
# ---------------------------------------------------------------------------


async def test_sandbox_client_reconciles_mutations_and_degrades_gracefully(tmp_path: Path) -> None:
    # 1. Offline runner degrades gracefully without crashing.
    offline = SandboxClient("http://127.0.0.1:1", TEST_TOKEN)
    pf = await offline.preflight()
    assert pf.available is False
    with pytest.raises(SandboxUnavailableError):
        await offline.run_check(tmp_path, "cand-off", "pytest")

    # 2. Live HTTP test server backed by FakeDockerCLI exercises full SandboxClient flow.
    candidate_dir = tmp_path / "cand"
    candidate_dir.mkdir()
    (candidate_dir / "main.py").write_text("x=1\n", encoding="utf-8")
    (candidate_dir / "logo.png").write_bytes(SAMPLE_PNG)

    fake = FakeDockerCLI()
    fake.post_export_tar = pack_file_map(
        {"main.py": b"x = 1\n", "logo.png": SAMPLE_PNG}
    ).archive
    runner = SandboxRunner(fake)

    async def handle(request: web.Request) -> web.Response:
        action = request.match_info["action"]
        body = await request.json()
        if action == "health":
            payload: dict[str, Any] = {"status": "ok"}
        elif action == "create":
            payload = await runner.create(body)
        elif action == "sync_and_exec":
            payload = await runner.sync_and_exec(body)
        elif action == "cleanup":
            payload = await runner.cleanup(body)
        else:
            return web.json_response({"detail": "not found"}, status=404)
        return web.json_response(payload)

    app = web.Application()
    app.router.add_post("/v1/{action}", handle)
    server = web.AppRunner(app)
    await server.setup()
    site = web.TCPSite(server, "127.0.0.1", 0)
    await site.start()
    try:
        port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
        client = SandboxClient(f"http://127.0.0.1:{port}", TEST_TOKEN)
        result = await client.run_check(
            candidate_dir, "cand-live", "ruff check --fix .", image="python", layer="logic"
        )
        assert result.passed is True
        assert result.source_mutated is True
        assert result.mutated_files.updated == ("main.py",)
        assert (candidate_dir / "main.py").read_text(encoding="utf-8") == "x = 1\n"
        assert (candidate_dir / "logo.png").read_bytes() == SAMPLE_PNG
        assert await client.cleanup_container(result.container_id, "cand-live") is True
    finally:
        await server.cleanup()


# ---------------------------------------------------------------------------
# 4. Opt-in real Docker acceptance tests (AXIOM_DOCKER_TESTS=1)
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    os.environ.get("AXIOM_DOCKER_TESTS") != "1",
    reason="Set AXIOM_DOCKER_TESTS=1 with pre-built local check images to run live Docker tests.",
)
async def test_live_docker_layer1_python_and_layer2_playwright_gui(tmp_path: Path) -> None:
    runner = SandboxRunner()
    pf = await runner.preflight(["axiom-check-python", "axiom-check-web"])
    assert pf["available"] is True, f"Docker preflight failed: {pf}"

    work = tmp_path / "project"
    shutil.copytree(FIXTURE_PROJECT, work)
    bundle = pack_directory(work)

    # Layer 1: Python pytest inside --network none container
    py_cid = (
        await runner.create(
            {"candidate_id": "live-py", "image": "axiom-check-python", "network_mode": "offline"}
        )
    )["container_id"]
    try:
        py_res = await runner.sync_and_exec(
            {
                "container_id": py_cid,
                "candidate_id": "live-py",
                "command": "pytest -q",
                "tar_b64": base64.b64encode(bundle.archive).decode("ascii"),
                "manifest": bundle.manifest.to_dict(),
            }
        )
        assert py_res["passed"] is True, py_res
        assert "1 passed" in py_res["stdout"]
    finally:
        await runner.cleanup({"container_id": py_cid, "candidate_id": "live-py"})

    # Layer 2 (on-demand): Playwright virtual-clock <canvas> GUI verification + keyframes + exec on /workspace
    web_cid = (
        await runner.create(
            {"candidate_id": "live-web", "image": "axiom-check-web", "network_mode": "offline"}
        )
    )["container_id"]
    try:
        web_res = await runner.sync_and_exec(
            {
                "container_id": web_cid,
                "candidate_id": "live-web",
                "command": (
                    "printf '#!/bin/sh\\necho WORKSPACE_EXEC_OK\\n' > /workspace/.exec_probe.sh "
                    "&& chmod +x /workspace/.exec_probe.sh && /workspace/.exec_probe.sh "
                    "&& rm -f /workspace/.exec_probe.sh && node verify_gui.mjs"
                ),
                "tar_b64": base64.b64encode(bundle.archive).decode("ascii"),
                "manifest": bundle.manifest.to_dict(),
                "collect_keyframes": True,
            }
        )
        assert web_res["passed"] is True, web_res
        assert "WORKSPACE_EXEC_OK" in web_res["stdout"]
        assert "LAYER2_GUI_OK" in web_res["stdout"]
        names = [kf["name"] for kf in web_res["keyframes"]]
        assert names == ["01_title.png", "02_playing.png", "03_paused.png"]
    finally:
        await runner.cleanup({"container_id": web_cid, "candidate_id": "live-web"})
