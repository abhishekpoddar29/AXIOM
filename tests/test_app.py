"""Tests for the FastAPI application shell, React SPA serving, and setup diagnostics."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_runtime import Driver

from axiom.app import _fallback_html, create_app
from axiom.config import load_settings

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def settings(tmp_path: Path):
    return replace(
        load_settings(ROOT / "config.toml", environ={"AXIOM_DATA_DIR": str(tmp_path / "data")}),
        project_mounts=(),
    )


def test_app_lifespan_owns_runtime_and_serves_react_bundle(settings, tmp_path: Path):
    dist = tmp_path / "dist"
    assets = dist / "assets"
    assets.mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><div id='root'>AXIOM UI</div>", encoding="utf-8")
    (assets / "app.js").write_text("console.log('axiom');", encoding="utf-8")

    driver = Driver()
    app = create_app(settings, model_factory=driver.factory, frontend_dir=dist)
    assert app.state.runtime is None
    with TestClient(app, base_url="http://127.0.0.1:7860") as client:
        health = client.get("/healthz")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"
        assert health.json()["phase"] == 7
        assert app.state.runtime is not None

        page = client.get("/")
        assert page.status_code == 200
        assert "AXIOM UI" in page.text
        assert page.headers["cache-control"] == "no-store"
        assert page.headers["x-frame-options"] == "SAMEORIGIN"

        asset = client.get("/assets/app.js")
        assert asset.status_code == 200
        assert "axiom" in asset.text

        workspace = client.get("/api/v1/workspace")
        assert workspace.status_code == 200
        assert "models" in workspace.json()
    assert app.state.runtime is None


def test_app_without_built_bundle_serves_clean_html_fallback(settings):
    driver = Driver()
    app = create_app(settings, model_factory=driver.factory, frontend_dir=None)
    with TestClient(app, base_url="http://127.0.0.1:7860") as client:
        assert client.get("/healthz").status_code == 200
        page = client.get("/")
        assert page.status_code == 200
        assert "Frontend Bundle Not Built" in page.text
        assert "npm --prefix ui run build" in page.text
        assert "#0b1114" in page.text


def test_unhealthy_setup_skips_runtime_and_serves_diagnostics_fallback(settings, monkeypatch):
    monkeypatch.setattr(
        "axiom.app.build_report",
        lambda _: {"status": "failed", "checks": {"data_directory": {"status": "failed"}}},
    )
    failed = create_app(settings)
    with TestClient(failed, base_url="http://127.0.0.1:7860") as client:
        assert client.get("/healthz").status_code == 503
        assert failed.state.runtime is None
        assert client.get("/diagnostics").json()["status"] == "failed"
        page = client.get("/")
        assert page.status_code == 503
        assert "Setup Diagnostics" in page.text
        assert "data_directory" in page.text


def test_fallback_html_escapes_untrusted_strings():
    rendered = _fallback_html("<script>x</script>", "Sub & text", {"note": "<img src=x>"})
    assert "<script>x</script>" not in rendered
    assert "&lt;script&gt;x&lt;/script&gt;" in rendered
    assert "&lt;img src=x&gt;" in rendered
