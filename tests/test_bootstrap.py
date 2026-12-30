"""Configuration, native model construction and the real diagnostic application."""

from __future__ import annotations

import json
import os
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from axiom.config import ConfigError, load_settings
from axiom.models import MissingCredentialError, build_model

ROOT = Path(__file__).resolve().parents[1]


def settings_for(tmp_path: Path):
    return load_settings(ROOT / "config.toml", environ={"AXIOM_DATA_DIR": str(tmp_path / "data")})


def test_settings_are_immutable_and_loading_has_no_filesystem_effect(tmp_path):
    settings = settings_for(tmp_path)
    assert settings.default_model == "flash"
    assert settings.models["flash"].supports_vision
    assert not settings.models["pro"].supports_vision
    assert not settings.data_dir.exists()
    assert all(not item.enabled for item in settings.mcp_servers)
    with pytest.raises(TypeError):
        settings.models["other"] = settings.models["flash"]


@pytest.mark.parametrize("port", ["invalid", "0", "65536", "-1"])
def test_invalid_port_is_a_configuration_error(tmp_path, port):
    with pytest.raises(ConfigError):
        load_settings(ROOT / "config.toml", environ={"AXIOM_PORT": port})


@pytest.mark.parametrize(
    ("environ", "expected_port", "expected_connector"),
    [
        ({}, 7860, None),
        (
            {
                "AXIOM_PORT": "7860",
                "AXIOM_WINDOWS_URL": "http://host.docker.internal:8788",
                "AXIOM_WINDOWS_TOKEN": "fixture-token-" * 3,
            },
            7860,
            "http://host.docker.internal:8788",
        ),
    ],
)
def test_windows_connector_port_does_not_change_app_listener(
    environ, expected_port, expected_connector
):
    settings = load_settings(ROOT / "config.toml", environ=environ)
    assert settings.port == expected_port
    assert (settings.windows_connector.url if settings.windows_connector else None) == expected_connector


def test_missing_config_has_a_useful_non_secret_error(tmp_path):
    with pytest.raises(ConfigError, match="Cannot load configuration"):
        load_settings(tmp_path / "missing.toml", environ={})


def test_missing_key_does_not_construct_or_call_a_provider(tmp_path, monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    with pytest.raises(MissingCredentialError, match="DEEPSEEK_API_KEY"):
        build_model(settings_for(tmp_path))


def test_model_choices_construct_native_models_without_mutating_selection(tmp_path):
    settings = settings_for(tmp_path)
    flash = build_model(settings, "flash", api_key="offline-test-key")
    pro = build_model(settings, "pro", api_key="offline-test-key")
    assert flash.model == "deepseek/deepseek-flash"
    assert pro.model == "deepseek/deepseek-v4-pro"
    assert settings.default_model == "flash"
    assert flash.model_kwargs["thinking"] == {"type": "enabled"}


def test_health_and_diagnostics_never_expose_secret_values(tmp_path, monkeypatch):
    from axiom.app import create_app

    monkeypatch.setenv("DEEPSEEK_API_KEY", "phase0-private-test-value")
    app = create_app(settings_for(tmp_path))
    with TestClient(app, base_url="http://127.0.0.1:7860") as client:
        assert client.get("/healthz").status_code == 200
        assert client.get("/healthz").json()["phase"] == 7
        report = client.get("/diagnostics").json()
        assert report["status"] == "ok"
        assert report["credential"]["present"] is True
        assert report["live_provider_acceptance"] == "not_checked_by_diagnostics"
        assert "phase0-private-test-value" not in json.dumps(report)
        assert client.get("/").status_code == 200


def test_unwritable_data_path_makes_readiness_fail(tmp_path):
    from axiom.app import create_app

    file_path = tmp_path / "not-a-directory"
    file_path.write_text("fixture", encoding="utf-8")
    app = create_app(replace(settings_for(tmp_path), data_dir=file_path))
    with TestClient(app, base_url="http://127.0.0.1:7860") as client:
        assert client.get("/healthz").status_code == 503
        assert client.get("/diagnostics").json()["checks"]["data_directory"]["status"] == "failed"


def test_explicit_container_fixture_mount_is_readable_and_read_only():
    mount = os.environ.get("AXIOM_TEST_PROJECT")
    if not mount:
        pytest.skip("Real mount acceptance runs in the isolated Compose test service.")
    root = Path(mount)
    assert (root / "mounted-project.txt").read_text(encoding="utf-8").startswith("AXIOM Phase 0")
    with pytest.raises(OSError):
        (root / "must-not-be-created.txt").write_text("forbidden", encoding="utf-8")
