"""Phase 7 daily-use acceptance: parallel chats, restart recovery, sidecar loss, backup/restore, tray."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import struct
import tarfile
import zlib
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_runtime import Driver

from axiom.__main__ import main as cli_main
from axiom.app import create_app
from axiom.backup import BackupError, create_backup, restore_backup, verify_backup
from axiom.config import SandboxConfig, WindowsConnectorConfig, load_settings
from axiom.desktop_host import AxiomSupervisor
from axiom.runtime import Runtime
from axiom.storage import DataDirectoryInUseError

ROOT = Path(__file__).resolve().parents[1]


def _tiny_png() -> bytes:
    sig = b"\x89PNG\r\n\x1a\n"

    def chunk(kind: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(kind + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    idat = zlib.compress(b"\x00\x00\x00\x00")
    return sig + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


async def _wait_settled(runtime: Runtime, chat_id: str, run_id: str, timeout: float = 15.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        run = await runtime.store.get_run(run_id)
        if run is not None and run.status in {"completed", "failed", "cancelled"}:
            return run
        await asyncio.sleep(0.03)
    raise AssertionError(f"Run {run_id} did not settle in time.")


@pytest.fixture
def settings(tmp_path: Path):
    return replace(
        load_settings(ROOT / "config.toml", environ={"AXIOM_DATA_DIR": str(tmp_path / "data")}),
        project_mounts=(),
    )


@pytest.mark.asyncio
async def test_parallel_chats_in_same_project_run_cleanly_without_crosstalk(settings):
    driver = Driver()
    driver.block("Alpha task")
    driver.block("Beta task")

    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        project = await runtime.create_project("Daily Ops")
        chat_a = await runtime.store.create_chat(project.id, "Alpha")
        chat_b = await runtime.store.create_chat(project.id, "Beta")

        run_a = await runtime.submit(chat_a.id, "Alpha task", "flash", str(uuid4()))
        run_b = await runtime.submit(chat_b.id, "Beta task", "flash", str(uuid4()))

        await asyncio.gather(driver.wait_started("Alpha task"), driver.wait_started("Beta task"))
        assert driver.peak_active >= 2

        driver.releases["Alpha task"].set()
        driver.releases["Beta task"].set()

        settled_a, settled_b = await asyncio.gather(
            _wait_settled(runtime, chat_a.id, run_a.id),
            _wait_settled(runtime, chat_b.id, run_b.id),
        )
        assert settled_a.status == "completed"
        assert settled_b.status == "completed"

        view_a = await runtime.view(chat_a.id)
        view_b = await runtime.view(chat_b.id)
        assert any("Alpha task" in m["content"] for m in view_a["messages"])
        assert all("Beta task" not in m["content"] for m in view_a["messages"])
        assert any("Beta task" in m["content"] for m in view_b["messages"])
        assert all("Alpha task" not in m["content"] for m in view_b["messages"])


@pytest.mark.asyncio
async def test_stop_restart_and_followup_preserves_fts_history_and_attachments(settings):
    driver = Driver()
    driver.block("Long running analysis")

    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        project = await runtime.create_project("Recovery Project")
        chat = await runtime.store.create_chat(project.id, "Restart Chat")
        first = await runtime.submit(
            chat.id,
            "Remember architecture note",
            "flash",
            str(uuid4()),
            attachments=[
                {
                    "name": "notes.md",
                    "kind": "text",
                    "mime_type": "text/markdown",
                    "content": "Decision: keep SQLite WAL backups verified.\n",
                }
            ],
        )
        first_settled = await _wait_settled(runtime, chat.id, first.id)
        assert first_settled.status == "completed"
        att_id = first_settled.selection["attachments"][0]["id"]

        run = await runtime.submit(chat.id, "Long running analysis", "flash", str(uuid4()))
        await driver.wait_started("Long running analysis")
        stopped = await runtime.stop(run.id)
        assert stopped.status == "interrupted"
        assert stopped.outcome["reason"] == "cancelled"
        chat_id = chat.id
        stopped_run_id = run.id

    # Reopen a fresh Runtime over the same data_dir (simulating full process restart).
    driver2 = Driver()
    async with Runtime.open(settings, model_factory=driver2.factory) as runtime2:
        found = await runtime2.read_attachment(chat_id, att_id)
        assert found is not None
        assert b"keep SQLite WAL backups verified" in found[0]

        scope = await runtime2.store.history_scope(chat_id)
        hits = await runtime2.history.search(scope, "Long running analysis")
        assert hits["items"]

        # Resume the interrupted run after restart and then run a fresh follow-up.
        await runtime2.resume(stopped_run_id)
        resumed = await _wait_settled(runtime2, chat_id, stopped_run_id)
        assert resumed.status == "completed"

        follow = await runtime2.submit(chat_id, "Continue cleanly", "flash", str(uuid4()))
        settled = await _wait_settled(runtime2, chat_id, follow.id)
        assert settled.status == "completed"


def test_unreachable_sidecars_degrade_gracefully_without_breaking_chat(tmp_path: Path):
    base = load_settings(ROOT / "config.toml", environ={"AXIOM_DATA_DIR": str(tmp_path / "data")})
    degraded = replace(
        base,
        project_mounts=(),
        sandbox=SandboxConfig(url="http://127.0.0.1:1", token="unreachable-token"),
        windows_connector=WindowsConnectorConfig(url="http://127.0.0.1:2", token="unreachable-win"),
    )
    driver = Driver()
    app = create_app(degraded, model_factory=driver.factory)
    headers = {"Origin": "http://127.0.0.1:7860", "Content-Type": "application/json"}

    with TestClient(app, base_url="http://127.0.0.1:7860") as client:
        status_res = client.get("/api/v1/system/status")
        assert status_res.status_code == 200
        body = status_res.json()
        assert body["sandbox"]["configured"] is True
        assert body["sandbox"]["available"] is False
        assert body["windows_connector"]["configured"] is True

        chat = client.post("/api/v1/chats", json={"title": "Offline Sidecars"}, headers=headers).json()
        ok = client.post(
            f"/api/v1/chats/{chat['id']}/messages",
            json={"text": "Hello without sidecars", "model_key": "flash", "submission_id": str(uuid4())},
            headers=headers,
        )
        assert ok.status_code == 202


@pytest.mark.asyncio
async def test_backup_tamper_detection_lease_guard_and_verified_restore(settings, tmp_path: Path):
    driver = Driver()
    png_bytes = _tiny_png()
    png_b64 = base64.b64encode(png_bytes).decode("ascii")
    archive = tmp_path / "backups" / "axiom-snap.tar.gz"

    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        project = await runtime.create_project("Backup Project")
        chat = await runtime.store.create_chat(project.id, "Important Decisions")
        run = await runtime.submit(
            chat.id,
            "Lock architecture decision: SQLite WAL online backup",
            "flash",
            str(uuid4()),
            attachments=[
                {"name": "diagram.png", "kind": "image", "mime_type": "image/png", "data_b64": png_b64}
            ],
        )
        settled = await _wait_settled(runtime, chat.id, run.id)
        assert settled.status == "completed"
        att_id = settled.selection["attachments"][0]["id"]
        chat_id = chat.id

        # Simulate local Google credentials that must NOT leak into default backups.
        cred = settings.data_dir / "google" / "credentials.json"
        cred.parent.mkdir(parents=True, exist_ok=True)
        cred.write_text('{"secret":"do-not-export"}', encoding="utf-8")

        # Online backup succeeds cleanly even while Runtime holds the live SQLite WAL connection.
        receipt = create_backup(settings.data_dir, archive)
        assert receipt.file_count == 2  # axiom.sqlite3 + diagram.png (google excluded!)
        assert receipt.includes_credentials is False

        manifest = verify_backup(archive)
        assert "axiom.sqlite3" in manifest["files"]
        assert not any(k.startswith("google/") for k in manifest["files"])

        # Restore into the live data_dir MUST fail closed while Runtime holds DataDirectoryLease.
        with pytest.raises(DataDirectoryInUseError):
            restore_backup(archive, settings.data_dir, force=True)

    # Restore without --force refuses to overwrite an existing database.
    with pytest.raises(BackupError, match="--force"):
        restore_backup(archive, settings.data_dir, force=False)

    # Tampering with an archived file must fail SHA-256 verification cleanly.
    tampered = tmp_path / "backups" / "tampered.tar.gz"
    with tarfile.open(archive, "r:gz") as src_tar, tarfile.open(tampered, "w:gz") as dst_tar:
        for member in src_tar.getmembers():
            data = src_tar.extractfile(member).read()
            if member.name.startswith("attachments/"):
                data = b"corrupted-bytes" + data[15:]
            info = tarfile.TarInfo(name=member.name)
            info.size = len(data)
            dst_tar.addfile(info, io.BytesIO(data))
    with pytest.raises(BackupError, match="Integrity verification failed"):
        verify_backup(tampered)

    # Restore into a brand-new empty data_dir and verify full Runtime recovery.
    restored_dir = tmp_path / "restored-data"
    restored_receipt = restore_backup(archive, restored_dir)
    assert restored_receipt.file_count == 2

    restored_settings = replace(settings, data_dir=restored_dir)
    async with Runtime.open(restored_settings, model_factory=Driver().factory) as restored_rt:
        projects = await restored_rt.store.list_projects()
        assert any(p.id == project.id and p.name == "Backup Project" for p in projects)
        chats = await restored_rt.store.list_chats(project.id)
        assert any(c.id == chat_id and c.title == "Important Decisions" for c in chats)
        att = await restored_rt.read_attachment(chat_id, att_id)
        assert att is not None
        assert att[0] == png_bytes
        scope = await restored_rt.store.history_scope(chat_id)
        hits = await restored_rt.history.search(scope, "SQLite WAL online backup")
        assert hits["items"]


def test_cli_backup_restore_and_desktop_supervisor_lifecycle(tmp_path: Path, monkeypatch, capsys):
    data_dir = tmp_path / "cli-data"
    monkeypatch.setenv("AXIOM_DATA_DIR", str(data_dir))
    cfg = ROOT / "config.toml"
    settings = replace(load_settings(cfg, environ={"AXIOM_DATA_DIR": str(data_dir)}), project_mounts=())

    # Initialize an empty AXIOM database via a quick TestClient lifespan.
    with TestClient(create_app(settings, model_factory=Driver().factory)):
        pass

    archive = tmp_path / "cli-backup.tar.gz"
    assert cli_main(["backup", str(archive), "--config", str(cfg), "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["file_count"] == 1

    target_dir = tmp_path / "cli-restored"
    monkeypatch.setenv("AXIOM_DATA_DIR", str(target_dir))
    assert cli_main(["restore", str(archive), "--config", str(cfg), "--json"]) == 0
    restored = json.loads(capsys.readouterr().out)
    assert restored["file_count"] == 1
    assert (target_dir / "axiom.sqlite3").is_file()

    # Desktop supervisor unit lifecycle (startup folder + health + duplicate-start guard).
    startup_dir = tmp_path / "Startup"
    sup = AxiomSupervisor(replace(settings, host="0.0.0.0", port=1), startup_dir=startup_dir)
    assert sup.url == "http://127.0.0.1:1"
    assert sup.health(timeout=0.2) == "stopped"
    assert sup.is_startup_enabled() is False

    script = sup.install_startup()
    assert script.is_file()
    assert sup.is_startup_enabled() is True
    assert "-m axiom tray" in script.read_text(encoding="utf-8")
    assert sup.remove_startup() is True
    assert sup.is_startup_enabled() is False

    # If loopback health is already healthy, start() must not spawn a duplicate process.
    monkeypatch.setattr(sup, "health", lambda timeout=1.5: "healthy")
    assert sup.start() is False
