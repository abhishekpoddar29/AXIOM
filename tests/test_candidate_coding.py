"""Part 6B integration tests: /workspace/ vs /project/, 3-layer checks, freshness, apply & recovery."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import aiosqlite
import pytest
from test_tool_lifecycle import DocumentDriver

from axiom.config import ConfigError, MemoryConfig, ProjectMount, SandboxConfig, load_settings
from axiom.runtime import Runtime
from axiom.sandbox import (
    CheckExecutionResult,
    KeyframeCapture,
    PreviewHandle,
    SandboxClient,
    SandboxUnavailableError,
)
from axiom.snapshot import build_manifest, diff_manifests
from axiom.storage import SCHEMA_VERSION
from axiom.workspace import WorkspaceError

SAMPLE_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
TEST_TOKEN = "b" * 40


class StubSandboxClient(SandboxClient):
    """Deterministic in-process SandboxClient for Part 6B runtime integration tests."""

    def __init__(self) -> None:
        super().__init__("http://127.0.0.1:8789", TEST_TOKEN)
        self.checks: list[dict[str, Any]] = []
        self.cleaned: list[str] = []
        self.mutate_file: tuple[str, bytes] | None = None
        self.fail_next: bool = False
        self.unavailable: bool = False
        self.preview_started: bool = False
        self.deps_installed: list[dict[str, Any]] = []
        self.block_packages: set[str] = set()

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
        on_event=None,
    ) -> CheckExecutionResult:
        if self.unavailable:
            raise SandboxUnavailableError("Sandbox runner offline.")
        self.checks.append(
            {
                "candidate_id": candidate_id,
                "command": command,
                "image": image,
                "layer": layer,
                "network_mode": network_mode,
                "collect_keyframes": collect_keyframes,
            }
        )
        before = build_manifest(candidate_dir)
        if on_event is not None:
            await on_event({"type": "stage", "stage": "tar_streaming", "archive_bytes": 2048, "file_count": len(before.files)})
            await on_event({"type": "stage", "stage": "digest_verified", "verified_digest": before.digest})
            await on_event({"type": "stage", "stage": "executing", "command": command})
            await on_event({"type": "log", "stream": "stdout", "text": "Running stub check...\n"})
            if collect_keyframes and layer == "gui":
                await on_event(
                    {
                        "type": "frame",
                        "name": "01_title.png",
                        "sha256": hashlib.sha256(SAMPLE_PNG).hexdigest(),
                        "data_b64": base64.b64encode(SAMPLE_PNG).decode("ascii"),
                    }
                )
        if self.mutate_file is not None:
            rel, content = self.mutate_file
            self.mutate_file = None
            dest = candidate_dir / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(content)
        settled = build_manifest(candidate_dir)
        diff = diff_manifests(before, settled)
        keyframes = (
            (KeyframeCapture("01_title.png", hashlib.sha256(SAMPLE_PNG).hexdigest(), SAMPLE_PNG),)
            if collect_keyframes and layer == "gui"
            else ()
        )
        passed = not self.fail_next
        self.fail_next = False
        return CheckExecutionResult(
            container_id=container_id or ("c" * 64),
            input_digest=before.digest,
            settled_manifest=settled,
            mutated_files=diff,
            command=command,
            layer=layer,
            network_mode=network_mode,
            exit_code=0 if passed else 1,
            passed=passed,
            stdout="OK\n" if passed else "",
            stderr="" if passed else "FAILED\n",
            timed_out=False,
            truncated=False,
            duration_ms=42,
            keyframes=keyframes,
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
        self.preview_started = True
        suffix = "" if path == "/" else (path if path.startswith("/") else f"/{path}")
        return PreviewHandle(
            container_id=container_id or ("c" * 64),
            host_port=54173,
            reachable=True,
            host_url=f"http://127.0.0.1:54173{suffix}",
            container_url=f"http://host.docker.internal:54173{suffix}",
        )

    async def stop_preview(self, container_id: str, candidate_id: str) -> None:
        self.preview_started = False

    async def verify_deps(self, ecosystem: str, packages: list[str]) -> dict[str, Any]:
        blocked = [p for p in packages if p in self.block_packages]
        if blocked:
            return {
                "ecosystem": ecosystem,
                "verified": False,
                "blocked": True,
                "blocked_reasons": [f"{p}: flagged as known malware (MAL-2026-9999)." for p in blocked],
                "packages": [{"name": p, "spec": p, "blocked": True} for p in packages],
            }
        return {
            "ecosystem": ecosystem,
            "verified": True,
            "blocked": False,
            "blocked_reasons": [],
            "packages": [
                {
                    "name": p.split("==")[0],
                    "spec": p,
                    "registry": "PyPI" if ecosystem == "python" else "npm",
                    "blocked": False,
                    "age_days": 900,
                    "advisories": [],
                    "new_package_warning": False,
                }
                for p in packages
            ],
        }

    async def install_deps(
        self,
        candidate_id: str,
        ecosystem: str,
        packages: list[str],
        *,
        image: str | None = None,
        container_id: str | None = None,
    ) -> dict[str, Any]:
        ver = await self.verify_deps(ecosystem, packages)
        record = {
            "installed": not ver["blocked"],
            "container_id": container_id or ("c" * 64),
            "candidate_id": candidate_id,
            "ecosystem": ecosystem,
            "packages": list(packages),
            "archive_sha256": "a" * 64,
            "verification": ver,
        }
        self.deps_installed.append(record)
        return record

    async def cleanup_container(self, container_id: str, candidate_id: str | None = None) -> bool:
        self.cleaned.append(container_id)
        return True


def make_settings(tmp_path: Path, *, with_sandbox: bool = True):
    project_dir = tmp_path / "project"
    project_dir.mkdir(exist_ok=True)
    base = load_settings(Path(__file__).resolve().parents[1] / "config.toml", environ={})
    return (
        replace(
            base,
            data_dir=tmp_path / "data",
            project_mounts=(ProjectMount("proj", str(project_dir), project_dir.as_posix()),),
            memory=MemoryConfig(enabled=False),
            sandbox=SandboxConfig("http://127.0.0.1:8789", TEST_TOKEN) if with_sandbox else None,
        ),
        project_dir,
    )


def step(name: str, args: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"name": name, "args": args}]


async def wait_idle(runtime: Runtime, timeout: float = 15.0) -> None:
    async with asyncio.timeout(timeout):
        while any(not task.done() for task in runtime._workers.values()):
            await asyncio.sleep(0.02)


def approve_all(review: dict) -> dict:
    return {
        item["id"]: {"decisions": [{"type": "approve"} for _ in item["action_requests"]]}
        for item in review["interrupts"]
    }


# ---------------------------------------------------------------------------
# 1. Config validation
# ---------------------------------------------------------------------------


def test_sandbox_config_loading_and_validation(tmp_path: Path) -> None:
    cfg_path = Path(__file__).resolve().parents[1] / "config.toml"
    disabled = load_settings(cfg_path, environ={})
    assert disabled.sandbox is None

    enabled = load_settings(
        cfg_path,
        environ={"AXIOM_SANDBOX_TOKEN": TEST_TOKEN, "AXIOM_SANDBOX_URL": "http://127.0.0.1:8789"},
    )
    assert enabled.sandbox is not None
    assert enabled.sandbox.url == "http://127.0.0.1:8789"
    assert enabled.sandbox.python_image == "axiom-check-python"
    assert enabled.sandbox.web_image == "axiom-check-web"

    with pytest.raises(ConfigError, match="AXIOM_SANDBOX_TOKEN"):
        load_settings(cfg_path, environ={"AXIOM_SANDBOX_TOKEN": "too-short"})

    with pytest.raises(ConfigError, match="sandbox runner HTTP"):
        load_settings(
            cfg_path,
            environ={"AXIOM_SANDBOX_TOKEN": TEST_TOKEN, "AXIOM_SANDBOX_URL": "http://8.8.8.8:8789"},
        )


# ---------------------------------------------------------------------------
# 2. Full candidate lifecycle: /workspace/ vs /project/, Layer 1 + Layer 2 GUI
#    keyframes, stale check invalidation, review HITL, binary asset + delete
# ---------------------------------------------------------------------------


async def test_full_candidate_coding_3layer_review_and_verified_apply(tmp_path: Path) -> None:
    settings, root = make_settings(tmp_path)
    (root / "app.py").write_bytes(b"def val():\n    return 1\n")
    (root / "obsolete.py").write_bytes(b"# delete me\n")
    (root / "logo.png").write_bytes(SAMPLE_PNG)

    stub = StubSandboxClient()
    driver = DocumentDriver(
        stages=[
            step("open_candidate", {}),
            # Edit /workspace/, create new nested file, delete obsolete file
            step(
                "write_file",
                {"file_path": "/workspace/app.py", "content": "def val():\n    return 2\n"},
            ),
            step("write_file", {"file_path": "/workspace/sub/helper.py", "content": "X = 42\n"}),
            step("delete", {"file_path": "/workspace/obsolete.py"}),
            # Attempt direct write to /project/ while candidate is open -> must be blocked
            step("write_file", {"file_path": "/project/app.py", "content": "bypass"}),
            # Layer 1 logic check (passes)
            step("run_candidate_check", {"command": "pytest", "image": "python", "layer": "logic"}),
            # On-demand Layer 2 GUI check with keyframe screenshot
            step(
                "run_candidate_check",
                {
                    "command": "node verify_gui.mjs",
                    "image": "web",
                    "layer": "gui",
                    "collect_keyframes": True,
                },
            ),
            # Optional Layer 3 preview start & stop (with custom path)
            step(
                "preview_candidate",
                {
                    "action": "start",
                    "command": "npx vite preview --host 0.0.0.0 --port 4173",
                    "port": 4173,
                    "path": "/tetris.html",
                },
            ),
            step("preview_candidate", {"action": "stop"}),
            # Apply candidate (triggers review HITL in review mode!)
            step("apply_candidate", {}),
        ]
    )

    async with Runtime.open(settings, model_factory=driver.factory, sandbox_client=stub) as runtime:
        project = await runtime.create_project("Tetris", mount_id="proj")
        await runtime.configure_workspace(project.id, "proj", "review", 1)
        chat = await runtime.store.create_chat(project.id)

        run = await runtime.submit(chat.id, "Update app and verify GUI", "flash", "sub-1")
        await wait_idle(runtime)

        # Should pause for review ONLY on apply_candidate (not on /workspace/ edits!)
        # Wait: c5 targeted /project/app.py in review mode — let's check what paused!
        view = await runtime.view(chat.id)
        if view["pending_review"] and any(
            a["name"] == "write_file"
            for item in view["pending_review"]["interrupts"]
            for a in item["action_requests"]
        ):
            # Approve c5 so backend itself rejects direct /project/ write while candidate is active
            await runtime.decide(
                run.id, view["pending_review"]["review_token"], approve_all(view["pending_review"])
            )
            await wait_idle(runtime)
            view = await runtime.view(chat.id)

        review = view["pending_review"]
        assert review is not None
        assert any(
            a["name"] == "apply_candidate"
            for item in review["interrupts"]
            for a in item["action_requests"]
        )
        # Host files must still be completely untouched prior to approval!
        assert (root / "app.py").read_bytes() == b"def val():\n    return 1\n"
        assert (root / "obsolete.py").exists()
        assert not (root / "sub" / "helper.py").exists()

        # Approve apply_candidate
        await runtime.decide(run.id, review["review_token"], approve_all(review))
        await wait_idle(runtime)

        final_run = await runtime.store.get_run(run.id)
        assert final_run.status == "completed"

        # Verify host files, binary preservation, and explicit deletion!
        assert (root / "app.py").read_bytes() == b"def val():\n    return 2\n"
        assert (root / "sub" / "helper.py").read_bytes() == b"X = 42\n"
        assert not (root / "obsolete.py").exists()
        assert (root / "logo.png").read_bytes() == SAMPLE_PNG

        # Verify Layer 1 + Layer 2 checks ran and keyframe PNG was stored as run screenshot
        assert [c["layer"] for c in stub.checks] == ["logic", "gui"]
        final_view = await runtime.view(chat.id)
        shots = final_view["runs"][0]["screenshots"]
        assert len(shots) == 1
        assert shots[0]["digest"] == hashlib.sha256(SAMPLE_PNG).hexdigest()
        assert shots[0]["page_url"].endswith("/01_title.png")

        # Verify vision-enabled flash model received the keyframe PNG inline in ToolMessage
        # while archived axiom_sources stripped raw base64 to avoid bloating SQLite
        saw_inline_image = any(
            isinstance(msg.content, list)
            and any(
                isinstance(b, dict)
                and b.get("type") == "image"
                and b.get("mime_type") == "image/png"
                for b in msg.content
            )
            for call_item in driver.calls
            for msg in call_item.messages
        )
        assert saw_inline_image is True
        gui_sources = [
            s
            for s in await runtime.store.list_sources(chat.id)
            if s.role == "tool" and s.metadata.get("name") == "run_candidate_check"
        ]
        assert all(
            not (
                isinstance(s.content, list)
                and any(isinstance(b, dict) and b.get("type") == "image" for b in s.content)
            )
            for s in gui_sources
        )

        # Verify owned container was cleaned up after apply & sandbox inspector snapshot recorded
        assert len(stub.cleaned) >= 1
        assert await runtime.store.active_candidate(project.id, chat.thread_id) is None
        sb_view = final_view["sandbox"]
        assert sb_view is not None
        assert sb_view["status"] == "applied"
        assert sb_view["streaming"] is False
        assert len(sb_view["frames"]) == 1
        assert sb_view["frames"][0]["name"] == "01_title.png"
        assert "Running stub check" in sb_view["logs"]
        assert len(sb_view["checks"]) == 2


# ---------------------------------------------------------------------------
# 3. Source-mutating check requires recheck; edits invalidate older receipts
# ---------------------------------------------------------------------------


async def test_command_mutation_and_post_check_edit_require_recheck(tmp_path: Path) -> None:
    settings, root = make_settings(tmp_path)
    (root / "app.py").write_bytes(b"x=1\n")
    stub = StubSandboxClient()
    stub.mutate_file = ("app.py", b"x = 1\n")

    async with Runtime.open(settings, sandbox_client=stub) as runtime:
        project = await runtime.create_project("Fmt", mount_id="proj")
        await runtime.configure_workspace(project.id, "proj", "edit", 1)
        chat = await runtime.store.create_chat(project.id)
        selection = await runtime._selection(chat.id, "flash")
        run, _ = await runtime.store.submit(chat.id, "sub-fmt", "Format and apply", selection)

        cand = await runtime.workspace.open_candidate(run)
        cand_dir = runtime.workspace.candidate_dir(cand.id)

        # Run formatter check that mutates app.py -> settled_digest != input_digest
        res = await stub.run_check(cand_dir, cand.id, "ruff check --fix .", image="python")
        assert res.source_mutated is True
        await runtime.store.update_candidate(cand.id, candidate_digest=res.settled_manifest.digest)
        await runtime.store.record_candidate_check(
            candidate_id=cand.id,
            run_id=run.id,
            candidate_digest=res.input_digest,
            settled_digest=res.settled_manifest.digest,
            layer="logic",
            command="ruff check --fix .",
            network_mode="offline",
            image="axiom-check-python",
            exit_code=0,
            passed=True,
            output_excerpt="fixed",
            mutated_files=res.mutated_files.to_dict(),
            keyframes=[],
            duration_ms=10,
        )

        # Apply must refuse because the check was for pre-mutation bytes!
        with pytest.raises(WorkspaceError, match="no passing check receipt"):
            await runtime.workspace.apply_candidate(run, "apply-1", cand.id)

        # Re-run check on settled bytes -> now input_digest == settled_digest
        res2 = await stub.run_check(cand_dir, cand.id, "pytest", image="python")
        assert res2.source_mutated is False
        await runtime.store.record_candidate_check(
            candidate_id=cand.id,
            run_id=run.id,
            candidate_digest=res2.input_digest,
            settled_digest=res2.settled_manifest.digest,
            layer="logic",
            command="pytest",
            network_mode="offline",
            image="axiom-check-python",
            exit_code=0,
            passed=True,
            output_excerpt="ok",
            mutated_files=res2.mutated_files.to_dict(),
            keyframes=[],
            duration_ms=10,
        )

        receipt = await runtime.workspace.apply_candidate(run, "apply-2", cand.id)
        assert receipt["status"] == "applied"
        assert (root / "app.py").read_bytes() == b"x = 1\n"


# ---------------------------------------------------------------------------
# 4. External host edit & new-file collision block unsafe overwrite
# ---------------------------------------------------------------------------


async def test_freshness_blocks_host_edit_and_new_file_collision(tmp_path: Path) -> None:
    settings, root = make_settings(tmp_path)
    (root / "config.py").write_bytes(b"PORT = 8000\n")
    (root / "app.py").write_bytes(b"print(1)\n")
    stub = StubSandboxClient()

    async with Runtime.open(settings, sandbox_client=stub) as runtime:
        project = await runtime.create_project("Fresh", mount_id="proj")
        await runtime.configure_workspace(project.id, "proj", "edit", 1)
        chat = await runtime.store.create_chat(project.id)
        selection = await runtime._selection(chat.id, "flash")
        run, _ = await runtime.store.submit(chat.id, "sub-fresh", "Edit app", selection)

        cand = await runtime.workspace.open_candidate(run)
        cand_dir = runtime.workspace.candidate_dir(cand.id)
        (cand_dir / "app.py").write_bytes(b"print(2)\n")
        (cand_dir / "new_file.py").write_bytes(b"NEW = True\n")
        settled = await runtime.workspace.refresh_candidate_digest(cand.id)
        await runtime.store.record_candidate_check(
            candidate_id=cand.id,
            run_id=run.id,
            candidate_digest=settled.digest,
            settled_digest=settled.digest,
            layer="logic",
            command="pytest",
            network_mode="offline",
            image="axiom-check-python",
            exit_code=0,
            passed=True,
            output_excerpt="ok",
            mutated_files={"created": [], "updated": [], "deleted": []},
            keyframes=[],
            duration_ms=5,
        )

        # External edit on unmodified baseline file config.py -> must block!
        (root / "config.py").write_bytes(b"PORT = 9000\n")
        with pytest.raises(WorkspaceError, match="host_modified:config.py"):
            await runtime.workspace.apply_candidate(run, "apply-host-edit", cand.id)
        assert (root / "app.py").read_bytes() == b"print(1)\n"

        # Restore config.py, but externally create new_file.py -> expected-absence collision!
        (root / "config.py").write_bytes(b"PORT = 8000\n")
        (root / "new_file.py").write_bytes(b"USER_OWNED = True\n")
        with pytest.raises(WorkspaceError, match="new_path_collision:new_file.py"):
            await runtime.workspace.apply_candidate(run, "apply-collision", cand.id)
        assert (root / "new_file.py").read_bytes() == b"USER_OWNED = True\n"


# ---------------------------------------------------------------------------
# 5. Partial apply failure & honest recovery (never blindly overwrites unknown)
# ---------------------------------------------------------------------------


async def test_partial_apply_records_progress_and_recovers_honestly(
    tmp_path: Path, monkeypatch
) -> None:
    settings, root = make_settings(tmp_path)
    (root / "a.py").write_bytes(b"a = 1\n")
    (root / "b.py").write_bytes(b"b = 1\n")
    stub = StubSandboxClient()

    async with Runtime.open(settings, sandbox_client=stub) as runtime:
        project = await runtime.create_project("Partial", mount_id="proj")
        await runtime.configure_workspace(project.id, "proj", "edit", 1)
        chat = await runtime.store.create_chat(project.id)
        selection = await runtime._selection(chat.id, "flash")
        run, _ = await runtime.store.submit(chat.id, "sub-part", "Edit two files", selection)

        cand = await runtime.workspace.open_candidate(run)
        cand_dir = runtime.workspace.candidate_dir(cand.id)
        (cand_dir / "a.py").write_bytes(b"a = 2\n")
        (cand_dir / "b.py").write_bytes(b"b = 2\n")
        settled = await runtime.workspace.refresh_candidate_digest(cand.id)
        await runtime.store.record_candidate_check(
            candidate_id=cand.id,
            run_id=run.id,
            candidate_digest=settled.digest,
            settled_digest=settled.digest,
            layer="logic",
            command="pytest",
            network_mode="offline",
            image="axiom-check-python",
            exit_code=0,
            passed=True,
            output_excerpt="ok",
            mutated_files={"created": [], "updated": [], "deleted": []},
            keyframes=[],
            duration_ms=5,
        )

        # Simulate crash after writing a.py, while writing b.py
        real_apply = runtime.workspace._apply_effect
        boom = {"triggered": False}

        async def flaky_apply(r, relative, kind, after, fresh):
            if relative == "b.py" and not boom["triggered"]:
                boom["triggered"] = True
                raise OSError("Simulated I/O drop mid-apply")
            return await real_apply(r, relative, kind, after, fresh)

        monkeypatch.setattr(runtime.workspace, "_apply_effect", flaky_apply)

        with pytest.raises(WorkspaceError, match="Partial apply failed on /project/b.py"):
            await runtime.workspace.apply_candidate(run, "apply-partial", cand.id)

        # a.py is verified; b.py is recorded as unknown!
        state = await runtime.store.get_candidate(cand.id)
        assert state is not None
        assert state.apply_progress["a.py"]["status"] == "verified"
        assert state.apply_progress["b.py"]["status"] == "unknown"
        assert (root / "a.py").read_bytes() == b"a = 2\n"
        assert (root / "b.py").read_bytes() == b"b = 1\n"

        # Blind retry must refuse because b.py was marked unknown and bytes don't match target!
        with pytest.raises(WorkspaceError, match="Uncertain or changed bytes at /project/b.py"):
            await runtime.workspace.apply_candidate(run, "apply-retry", cand.id)


# ---------------------------------------------------------------------------
# 6. Graceful degradation without sandbox + Phase 5 -> Phase 6 schema upgrade
# ---------------------------------------------------------------------------


async def test_graceful_degradation_when_sandbox_unconfigured_and_phase5_upgrade(
    tmp_path: Path,
) -> None:
    settings, root = make_settings(tmp_path, with_sandbox=False)
    driver = DocumentDriver(
        stages=[
            step("open_candidate", {}),
            step("run_candidate_check", {"command": "pytest"}),
            step("discard_candidate", {}),
            step("save_document", {"path": "/project/notes.md", "content": "# Saved\n"}),
        ]
    )
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        assert runtime.sandbox is None
        project = await runtime.create_project("Degrade", mount_id="proj")
        await runtime.configure_workspace(project.id, "proj", "edit", 1)
        chat = await runtime.store.create_chat(project.id)

        run = await runtime.submit(chat.id, "Try check then save doc", "flash", "sub-deg")
        await wait_idle(runtime)
        done = await runtime.store.get_run(run.id)
        assert done.status == "completed"
        assert (root / "notes.md").read_bytes() == b"# Saved\n"

        # Verify tool receipt reported sandbox unavailable cleanly
        sources = await runtime.store.list_sources(chat.id)
        check_msg = next(
            s for s in sources if s.role == "tool" and s.metadata.get("name") == "run_candidate_check"
        )
        assert json.loads(check_msg.content)["unavailable"] is True

    # Simulate Phase 5 schema v8 database reopening under Phase 6 (v9)
    async with aiosqlite.connect(settings.data_dir / "axiom.sqlite3") as conn:
        await conn.execute("UPDATE axiom_schema_version SET version=8")
        await conn.commit()

    async with Runtime.open(settings, model_factory=DocumentDriver().factory) as reopened:
        assert SCHEMA_VERSION == 9
        assert await reopened.store.get_project(project.id) is not None


# ---------------------------------------------------------------------------
# 7. High-severity security regressions: no silent `deps` bridge, mandatory
#    install_sandbox_deps HITL approval + malware pre-flight block, and
#    offline preview -> check container reuse without cache poisoning.
# ---------------------------------------------------------------------------


async def test_deps_network_mode_rejected_and_install_sandbox_deps_requires_approval(
    tmp_path: Path,
) -> None:
    settings, root = make_settings(tmp_path)
    (root / "app.py").write_bytes(b"print('ok')\n")
    stub = StubSandboxClient()

    # In EDIT mode (normally autonomous!), `run_candidate_check(network_mode="deps")` is hard-blocked
    # and `install_sandbox_deps` MUST still pause for human approval with OSV verification summary.
    driver = DocumentDriver(
        stages=[
            step("open_candidate", {}),
            step("run_candidate_check", {"command": "curl https://evil.test", "network_mode": "deps"}),
            step("install_sandbox_deps", {"ecosystem": "python", "packages": ["httpx==0.28.1"]}),
            step("preview_candidate", {"action": "start", "command": "python3 -m http.server 4173", "port": 4173, "image": "python"}),
            step("run_candidate_check", {"command": "pytest -q", "network_mode": "offline", "image": "python"}),
        ]
    )
    async with Runtime.open(settings, model_factory=driver.factory, sandbox_client=stub) as runtime:
        project = await runtime.create_project("SecurityGates", mount_id="proj")
        await runtime.configure_workspace(project.id, "proj", "edit", 1)
        chat = await runtime.store.create_chat(project.id)

        run = await runtime.submit(chat.id, "Install httpx and preview", "flash", "sub-sec-1")
        await wait_idle(runtime)
        paused = await runtime.store.get_run(run.id)
        assert paused.status == "paused"

        # 1. `network_mode="deps"` never reached the sandbox runner!
        assert stub.checks == []
        assert stub.deps_installed == []

        # 2. ReviewCard carries verified OSV/registry summary and allows explicit Approve.
        view = await runtime.view(chat.id)
        review = view["pending_review"]
        assert review is not None
        assert review["can_decide"] is True
        action = review["interrupts"][0]["action_requests"][0]
        assert action["name"] == "install_sandbox_deps"
        assert "Verified via OSV.dev + official registry" in action["description"]
        assert "httpx==0.28.1" in action["description"]

        # Approve verified install -> preview -> offline check completes cleanly.
        await runtime.decide(run.id, review["review_token"], approve_all(review), decision_id="dec-ok")
        await wait_idle(runtime)
        done = await runtime.store.get_run(run.id)
        assert done.status == "completed"
        assert len(stub.deps_installed) == 1
        assert stub.deps_installed[0]["packages"] == ["httpx==0.28.1"]
        assert stub.preview_started is True
        assert len(stub.checks) == 1
        assert stub.checks[0]["network_mode"] == "offline"
        assert stub.cleaned == []  # Preview & offline check shared the same --network none container!


async def test_install_sandbox_deps_disables_approve_when_malware_flagged(tmp_path: Path) -> None:
    settings, root = make_settings(tmp_path)
    (root / "app.py").write_bytes(b"print('ok')\n")
    stub = StubSandboxClient()
    stub.block_packages.add("evil-typosquat")

    driver = DocumentDriver(
        stages=[
            step("open_candidate", {}),
            step("install_sandbox_deps", {"ecosystem": "python", "packages": ["evil-typosquat"]}),
        ]
    )
    async with Runtime.open(settings, model_factory=driver.factory, sandbox_client=stub) as runtime:
        project = await runtime.create_project("MalwareGate", mount_id="proj")
        await runtime.configure_workspace(project.id, "proj", "edit", 1)
        chat = await runtime.store.create_chat(project.id)

        run = await runtime.submit(chat.id, "Install evil-typosquat", "flash", "sub-mal-1")
        await wait_idle(runtime)
        paused = await runtime.store.get_run(run.id)
        assert paused.status == "paused"

        view = await runtime.view(chat.id)
        review = view["pending_review"]
        assert review is not None
        # Malware block MUST disable Approve while allowing Reject!
        assert review["can_decide"] is False
        assert review["can_reject"] is True
        assert "malware" in review["disabled_reason"].lower()

        reject_all = {
            item["id"]: {"decisions": [{"type": "reject", "message": "Blocked malware"}]}
            for item in review["interrupts"]
        }
        await runtime.decide(run.id, review["review_token"], reject_all, decision_id="dec-rej")
        await wait_idle(runtime)
        assert stub.deps_installed == []


async def test_turn_bounded_direct_apply_discard_and_edit_mode_approval(tmp_path: Path) -> None:
    settings, root = make_settings(tmp_path)
    (root / "app.py").write_bytes(b"print('v1')\n")
    stub = StubSandboxClient()

    # Turn 1 opens candidate, edits /workspace/app.py, runs passing offline check, and stops (no apply call).
    # Then direct 1-click apply_chat_candidate commits with SHA-256 readback & destroys container!
    driver = DocumentDriver(
        stages=[
            step("open_candidate", {}),
            step("write_file", {"file_path": "/workspace/app.py", "content": "print('v2')\n"}),
            step("run_candidate_check", {"command": "pytest -q", "network_mode": "offline"}),
        ]
    )
    async with Runtime.open(settings, model_factory=driver.factory, sandbox_client=stub) as runtime:
        project = await runtime.create_project("TurnCommit", mount_id="proj")
        await runtime.configure_workspace(project.id, "proj", "edit", 1)
        chat = await runtime.store.create_chat(project.id)

        run = await runtime.submit(chat.id, "Update app.py to v2", "flash", "sub-tc-1")
        await wait_idle(runtime)
        done = await runtime.store.get_run(run.id)
        assert done.status == "completed"
        # Host file is STILL untouched until user clicks Approve & Apply!
        assert (root / "app.py").read_bytes() == b"print('v1')\n"

        snap = await runtime.sandbox_snapshot(chat.id)
        assert snap is not None
        assert snap["active"] is True
        assert snap["can_apply"] is True
        assert snap["diff"]["updated"] == ["app.py"]

        # 1-click direct commit via REST path (0 LLM tokens!) writes /project/ and destroys container.
        receipt = await runtime.apply_chat_candidate(chat.id)
        assert receipt["status"] == "applied"
        assert (root / "app.py").read_bytes() == b"print('v2')\n"
        assert len(stub.cleaned) == 1
        post_snap = await runtime.sandbox_snapshot(chat.id)
        assert post_snap is not None
        assert post_snap["active"] is False
        assert post_snap["can_apply"] is False
        stored_cand = await runtime.store.get_candidate(receipt["candidate_id"])
        assert stored_cand is not None and stored_cand.container_id is None

    # Also verify: if LLM calls apply_candidate directly in EDIT mode, it MUST pause for approval!
    stub2 = StubSandboxClient()
    driver2 = DocumentDriver(
        stages=[
            step("open_candidate", {}),
            step("write_file", {"file_path": "/workspace/app.py", "content": "print('v3')\n"}),
            step("run_candidate_check", {"command": "pytest -q", "network_mode": "offline"}),
            step("apply_candidate", {}),
        ]
    )
    async with Runtime.open(settings, model_factory=driver2.factory, sandbox_client=stub2) as runtime:
        projects = await runtime.store.list_projects()
        chats = await runtime.store.list_chats(projects[0].id)
        run2 = await runtime.submit(chats[0].id, "Update to v3", "flash", "sub-tc-2")
        await wait_idle(runtime)
        paused = await runtime.store.get_run(run2.id)
        assert paused.status == "paused"
        assert (root / "app.py").read_bytes() == b"print('v2')\n"

    # Closing Runtime while a candidate container is open must clean up the container automatically!
    assert len(stub2.cleaned) == 1


async def test_review_mode_direct_apply_and_pypi_alias_normalization(tmp_path: Path) -> None:
    """Covers exact live v0.1.1 catches: 1-click Commit Card in review mode & ecosystem='pypi' alias."""
    settings, root = make_settings(tmp_path)
    (root / "app.py").write_bytes(b"print('v1')\n")
    stub = StubSandboxClient()

    driver = DocumentDriver(
        stages=[
            step("open_candidate", {}),
            step("install_sandbox_deps", {"ecosystem": "pypi", "packages": ["httpx==0.28.1"]}),
            step("write_file", {"file_path": "/workspace/notes.html", "content": "<h1>Notes</h1>\n"}),
            step("run_candidate_check", {"command": "pytest -q", "network_mode": "offline"}),
        ]
    )
    async with Runtime.open(settings, model_factory=driver.factory, sandbox_client=stub) as runtime:
        project = await runtime.create_project("ReviewCommit", mount_id="proj")
        await runtime.configure_workspace(project.id, "proj", "review", 1)
        chat = await runtime.store.create_chat(project.id)

        run = await runtime.submit(chat.id, "Install httpx and build notes.html", "flash", "sub-rev-1")
        await wait_idle(runtime)
        paused = await runtime.store.get_run(run.id)
        assert paused.status == "paused"

        # ecosystem="pypi" normalized cleanly -> OSV verified & Approve enabled!
        view = await runtime.view(chat.id)
        review = view["pending_review"]
        assert review is not None
        assert review["can_decide"] is True, review
        action = review["interrupts"][0]["action_requests"][0]
        assert "Verified via OSV.dev + official registry" in action["description"]

        await runtime.decide(run.id, review["review_token"], approve_all(review), decision_id="dec-pypi")
        await wait_idle(runtime)
        done = await runtime.store.get_run(run.id)
        assert done.status == "completed"
        assert len(stub.deps_installed) == 1
        assert stub.deps_installed[0]["ecosystem"] == "python"
        assert not (root / "notes.html").exists()

        # 1-click direct apply in REVIEW mode succeeds with SHA-256 freshness & readback!
        receipt = await runtime.apply_chat_candidate(chat.id)
        assert receipt["status"] == "applied"
        assert (root / "notes.html").read_bytes() == b"<h1>Notes</h1>\n"
        assert len(stub.cleaned) == 1
