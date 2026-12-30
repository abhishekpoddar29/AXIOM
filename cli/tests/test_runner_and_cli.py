"""Tests for hardened Docker invocation, project bindings, and CLI commands."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from axiom_cli import main as cli_main
from axiom_cli import runner
from axiom_cli.store import LocalStore


def test_docker_run_command_hardened_and_hides_secrets_from_argv(tmp_path: Path) -> None:
    proj = tmp_path / "demo-app"
    proj.mkdir()
    store = LocalStore(home=tmp_path / "home", use_keyring=False)
    bindings = runner.resolve_project_bindings([str(proj)])
    cfg_path = runner.write_runtime_config(store, bindings, address_name="tester")

    secret_api_key = "axm_live_super_secret_key_value"
    secret_sandbox = "s" * 64
    secret_windows = "w" * 64

    argv, env = runner.build_docker_run_command(
        docker_bin="docker",
        image_ref="ghcr.io/abhishekpoddar29/axiom:v0.1.0-beta.1",
        port=7860,
        config_path=cfg_path,
        bindings=bindings,
        auth_mode="hosted",
        gateway_url="https://axiom-gateway.fly.dev/",
        api_key=secret_api_key,
        sandbox_token=secret_sandbox,
        windows_token=secret_windows,
        base_env={"PATH": "/usr/bin"},
    )

    joined_argv = " ".join(argv)
    # Secrets MUST NEVER appear in docker CLI arguments (ps / Task Manager safe).
    assert secret_api_key not in joined_argv
    assert secret_sandbox not in joined_argv
    assert secret_windows not in joined_argv

    # Secrets MUST be passed in subprocess env and referenced by name only in argv.
    assert env["AXIOM_API_KEY"] == secret_api_key
    assert env["AXIOM_SANDBOX_TOKEN"] == secret_sandbox
    assert env["AXIOM_WINDOWS_TOKEN"] == secret_windows
    assert "AXIOM_API_KEY" in argv
    assert "AXIOM_SANDBOX_TOKEN" in argv
    assert "AXIOM_WINDOWS_TOKEN" in argv

    # Container hardening invariants.
    assert "--read-only" in argv
    assert "--cap-drop" in argv and "ALL" in argv
    assert "no-new-privileges:true" in argv
    assert "127.0.0.1:7860:7860" in argv
    assert "axiom_cli_data:/data" in argv
    assert f"{proj.resolve()}:/projects/demo-app:rw" in argv


def test_runtime_config_is_valid_toml_and_has_no_personal_name_leak(tmp_path: Path) -> None:
    proj_a = tmp_path / "My App!"
    proj_b = tmp_path / "sub" / "My App!"
    proj_a.mkdir(parents=True)
    proj_b.mkdir(parents=True)

    store = LocalStore(home=tmp_path / "home", use_keyring=False)
    bindings = runner.resolve_project_bindings([str(proj_a), str(proj_b)])
    assert [b.id for b in bindings] == ["my-app", "my-app-2"]

    cfg_path = runner.write_runtime_config(store, bindings, enable_public_web=True)
    parsed = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
    assert "address_name" not in parsed["personality"]
    assert parsed["sandbox"]["python_image"] == "axiom-check-python"
    assert parsed["mcp"]["public-web"]["enabled"] is True
    assert len(parsed["projects"]) == 2
    assert parsed["projects"][0]["container_path"] == "/projects/my-app"
    assert parsed["projects"][1]["container_path"] == "/projects/my-app-2"


def test_ensure_images_pulls_and_tags_sandbox_images(monkeypatch: pytest.MonkeyPatch) -> None:
    pulled: list[str] = []
    tagged: list[tuple[str, str]] = []

    monkeypatch.setattr(runner, "_docker_image_exists", lambda _bin, _ref: False)
    monkeypatch.setattr(runner, "_docker_pull", lambda _bin, ref: pulled.append(ref))
    monkeypatch.setattr(runner, "_docker_tag", lambda _bin, src, dst: tagged.append((src, dst)))

    res = runner.ensure_images("docker", "v0.1.0-beta.1", with_web_sandbox=True)
    assert res["runtime"] == "ghcr.io/abhishekpoddar29/axiom:v0.1.0-beta.1"
    assert len(pulled) == 3
    assert ("ghcr.io/abhishekpoddar29/axiom-check-python:v0.1.0-beta.1", "axiom-check-python") in tagged
    assert ("ghcr.io/abhishekpoddar29/axiom-check-web:v0.1.0-beta.1", "axiom-check-web") in tagged


def test_cli_config_byok_and_logout_flow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = LocalStore(home=tmp_path, use_keyring=False)

    # Save BYOK key
    rc = cli_main.main(["config", "--byok", "sk-deepseek-test-123456"], store=store)
    assert rc == 0
    assert store.load_config()["auth_mode"] == "byok"
    assert store.get_byok_key() == "sk-deepseek-test-123456"

    # Switching back to hosted fails until logged in
    rc = cli_main.main(["config", "--hosted"], store=store)
    assert rc == 1

    # Simulate hosted key + logout revocation
    revoked: list[tuple[str, str]] = []
    monkeypatch.setattr(cli_main, "revoke_key", lambda gw, key: revoked.append((gw, key)))
    store.set_hosted_key("axm_live_demo_999")
    rc = cli_main.main(["config", "--hosted"], store=store)
    assert rc == 0
    assert store.load_config()["auth_mode"] == "hosted"

    rc = cli_main.main(["logout"], store=store)
    assert rc == 0
    assert revoked and revoked[0][1] == "axm_live_demo_999"
    assert store.get_hosted_key() is None


def test_cli_login_accepts_gateway_api_key_field(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = LocalStore(home=tmp_path, use_keyring=False)
    monkeypatch.setattr(
        cli_main,
        "login_pkce",
        lambda *_a, **_kw: {
            "api_key": "axm_live_from_gateway_123",
            "handle": "abhishekpoddar29",
            "email": "abhi@example.com",
            "plan": "free",
        },
    )
    rc = cli_main.main(["login", "--no-browser"], store=store)
    assert rc == 0
    assert store.get_hosted_key() == "axm_live_from_gateway_123"
    assert store.load_config()["handle"] == "abhishekpoddar29"


def test_stop_runtime_runs_graceful_stop_orphan_sweep_then_sidecars(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = LocalStore(home=tmp_path, use_keyring=False)
    events: list[str] = []

    monkeypatch.setattr(runner.shutil, "which", lambda _name: "docker")
    monkeypatch.setattr(runner, "_container_state", lambda _bin: "running")

    def fake_run(cmd, **_kwargs):
        events.append(" ".join(cmd[:4]))
        return None

    monkeypatch.setattr(runner.subprocess, "run", fake_run)
    monkeypatch.setattr(runner, "_remove_container_if_exists", lambda _bin: events.append("rm_runtime"))
    monkeypatch.setattr(runner, "_cleanup_managed_sandboxes", lambda _bin: events.append("sweep_sandboxes"))
    monkeypatch.setattr(runner, "stop_sidecars", lambda _store: events.append("stop_sidecars"))

    assert runner.stop_runtime(store) is True
    assert events == [
        "docker stop -t 15",
        "rm_runtime",
        "sweep_sandboxes",
        "stop_sidecars",
    ]
