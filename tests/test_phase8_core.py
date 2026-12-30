"""Phase 8.0 tests: pluggable provider/BYOK overrides, _fs_guard decoupling, account API, and 402/429 mapping."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from aiohttp import web
from fastapi.testclient import TestClient

from axiom import _fs_guard
from axiom.api import _run_view
from axiom.app import create_app
from axiom.config import ConfigError, load_settings, resolve_api_key
from axiom.diagnostics import build_report
from axiom.models import MissingCredentialError, build_model
from axiom.workspace import WorkspaceError


def _write_config(tmp_path: Path) -> Path:
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        """
[app]
name = "AXIOM"
host = "127.0.0.1"
port = 7860
default_model = "flash"

[provider]
api_base = "https://api.deepseek.com"
api_key_env = "DEEPSEEK_API_KEY"

[models.flash]
label = "DeepSeek Flash"
model = "deepseek/deepseek-flash"
supports_vision = true
thinking = "enabled"
reasoning_effort = "high"

[models.pro]
label = "DeepSeek Pro"
model = "deepseek/deepseek-v4-pro"
supports_vision = false
thinking = "enabled"
reasoning_effort = "high"
""".strip(),
        encoding="utf-8",
    )
    return cfg


def test_api_base_and_key_env_overrides(tmp_path: Path):
    cfg = _write_config(tmp_path)
    env = {
        "AXIOM_DATA_DIR": str(tmp_path / "data"),
        "AXIOM_API_BASE": "https://api.axiomapp.dev/",
        "AXIOM_API_KEY": "axm_live_test_virtual_key_1234567890",
        "DEEPSEEK_API_KEY": "sk-should-not-win",
    }
    settings = load_settings(cfg, environ=env)
    assert settings.api_base == "https://api.axiomapp.dev"
    assert settings.auth_mode == "hosted"
    assert settings.gateway_url == "https://api.axiomapp.dev"

    key, source = resolve_api_key(settings, environ=env)
    assert key == "axm_live_test_virtual_key_1234567890"
    assert source == "AXIOM_API_KEY"


def test_byok_mode_and_validation_rejects_bad_urls(tmp_path: Path):
    cfg = _write_config(tmp_path)
    byok = load_settings(
        cfg,
        environ={
            "AXIOM_DATA_DIR": str(tmp_path / "data"),
            "AXIOM_AUTH_MODE": "byok",
            "DEEPSEEK_API_KEY": "sk-user-byok",
        },
    )
    assert byok.auth_mode == "byok"
    assert byok.gateway_url is None
    assert resolve_api_key(byok, environ={"DEEPSEEK_API_KEY": "sk-user-byok"}) == (
        "sk-user-byok",
        "DEEPSEEK_API_KEY",
    )

    with pytest.raises(ConfigError):
        load_settings(
            cfg,
            environ={"AXIOM_API_BASE": "https://user:pass@api.axiomapp.dev"},
        )
    with pytest.raises(ConfigError):
        load_settings(cfg, environ={"AXIOM_AUTH_MODE": "invalid"})


def test_build_model_and_diagnostics_use_override_without_leaking_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    cfg = _write_config(tmp_path)
    env = {
        "AXIOM_DATA_DIR": str(tmp_path / "data"),
        "AXIOM_API_BASE": "https://api.axiomapp.dev",
        "AXIOM_API_KEY": "axm_live_super_secret_token",
    }
    monkeypatch.setenv("AXIOM_API_KEY", "axm_live_super_secret_token")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "")

    settings = load_settings(cfg, environ=env)
    report = build_report(settings)
    assert report["credential"] == {
        "environment_variable": "AXIOM_API_KEY",
        "present": True,
        "mode": "hosted",
    }
    assert "axm_live_super_secret_token" not in json.dumps(report)

    model = build_model(settings)
    assert model.api_base == "https://api.axiomapp.dev"

    monkeypatch.setenv("AXIOM_API_KEY", "")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "")
    with pytest.raises(MissingCredentialError):
        build_model(settings)


def test_fs_guard_decoupled_from_llm_packages():
    assert WorkspaceError is _fs_guard.WorkspaceError
    with pytest.raises(WorkspaceError):
        _fs_guard._relative(".env.local")
    with pytest.raises(WorkspaceError):
        _fs_guard._relative("../secret.txt")
    assert _fs_guard._relative("/project/src/main.py") == "src/main.py"

    # Verify windows_connector and _fs_guard import cleanly without deepagents/langchain/litellm.
    code = "\n".join(
        [
            "import sys",
            "for mod in ('deepagents', 'langchain', 'litellm'):",
            "    sys.modules[mod] = None",
            "import axiom._fs_guard, axiom.windows_connector, axiom.windows_files, axiom.sandbox_runner",
            "print('ok')",
        ]
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "ok"


def test_run_view_maps_402_and_429_messages():
    base_trace = {"id": "t1", "run_id": "r1", "status": "failed", "label": "Failed", "entries": []}
    view_402 = _run_view(
        {
            "id": "r1",
            "status": "failed",
            "model_key": "flash",
            "model_label": "DeepSeek Flash",
            "usage": {},
            "outcome": {"provider_status": 402, "error_type": "APIStatusError"},
        },
        base_trace,
    )
    assert view_402["outcome"]["provider_status"] == 402
    assert "credit limit reached" in view_402["outcome"]["message"].lower()
    assert "byok" in view_402["outcome"]["message"].lower()

    view_429 = _run_view(
        {
            "id": "r2",
            "status": "failed",
            "model_key": "flash",
            "model_label": "DeepSeek Flash",
            "usage": {},
            "outcome": {"provider_status": 429, "error_type": "RateLimitError"},
        },
        base_trace,
    )
    assert view_429["outcome"]["provider_status"] == 429
    assert "rate limit" in view_429["outcome"]["message"].lower()

    view_401 = _run_view(
        {
            "id": "r3",
            "status": "failed",
            "model_key": "flash",
            "model_label": "DeepSeek Flash",
            "usage": {},
            "outcome": {"provider_status": 401, "error_type": "AuthenticationError"},
        },
        base_trace,
    )
    assert view_401["outcome"]["provider_status"] == 401
    assert "axiom login" in view_401["outcome"]["message"].lower()


def test_account_endpoint_local_direct_mode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    cfg = _write_config(tmp_path)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-local-secret")
    monkeypatch.delenv("AXIOM_API_KEY", raising=False)

    settings = load_settings(cfg, environ={"AXIOM_DATA_DIR": str(tmp_path / "data")})
    app = create_app(settings)
    with TestClient(app, base_url="http://127.0.0.1:7860") as client:
        res = client.get("/api/v1/account")
    assert res.status_code == 200
    body = res.json()
    assert body["mode"] == "local"
    assert body["plan_label"] == "Local Direct"
    assert body["credential_present"] is True
    assert body["daily"] is None
    assert "sk-local-secret" not in res.text


async def test_account_endpoint_hosted_gateway_and_url_sanitization(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    seen_headers: dict[str, str] = {}

    async def usage_handler(request: web.Request) -> web.Response:
        seen_headers["auth"] = request.headers.get("Authorization", "")
        seen_headers["client"] = request.headers.get("X-Axiom-Client-Version", "")
        return web.json_response(
            {
                "plan": "free",
                "handle": "abhi",
                "email": "abhi@example.com",
                "models_allowed": ["flash"],
                "daily": {"used_usd": 0.04, "limit_usd": 0.10, "resets_at": "2026-12-24T00:00:00Z"},
                "monthly": {"used_usd": 0.75, "limit_usd": 1.50},
                "upgrade_url": "https://pay.dodopayments.com/checkout/axiom-pro",
                "billing_portal_url": "javascript:alert(1)",
                "update": {"available": True, "latest_tag": "v0.1.1"},
            }
        )

    gw = web.Application()
    gw.router.add_get("/v1/me/usage", usage_handler)
    runner = web.AppRunner(gw)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    try:
        port = site._server.sockets[0].getsockname()[1]
        gw_url = f"http://127.0.0.1:{port}"

        cfg = _write_config(tmp_path)
        monkeypatch.setenv("AXIOM_API_KEY", "axm_live_hosted_key_999")
        settings = load_settings(
            cfg,
            environ={
                "AXIOM_DATA_DIR": str(tmp_path / "data"),
                "AXIOM_API_BASE": gw_url,
                "AXIOM_API_KEY": "axm_live_hosted_key_999",
            },
        )
        from axiom.api import _fetch_account

        account = await _fetch_account(settings)
    finally:
        await runner.cleanup()

    assert seen_headers["auth"] == "Bearer axm_live_hosted_key_999"
    assert seen_headers["client"]
    assert account["gateway_reachable"] is True
    assert account["plan"] == "free"
    assert account["plan_label"] == "Free Starter"
    assert account["handle"] == "abhi"
    assert account["daily"]["used_credits"] == 4.0
    assert account["daily"]["limit_credits"] == 10.0
    assert account["daily"]["percent_used"] == 40.0
    assert account["monthly"]["percent_used"] == 50.0
    assert account["upgrade_url"] == "https://pay.dodopayments.com/checkout/axiom-pro"
    assert account["billing_portal_url"] is None  # javascript: URL stripped
    assert account["update"]["available"] is True
    assert "axm_live_hosted_key_999" not in json.dumps(account)


async def test_account_endpoint_hosted_unreachable_degrades_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    cfg = _write_config(tmp_path)
    monkeypatch.setenv("AXIOM_API_KEY", "axm_live_offline_key")
    settings = load_settings(
        cfg,
        environ={
            "AXIOM_DATA_DIR": str(tmp_path / "data"),
            "AXIOM_API_BASE": "http://127.0.0.1:9",
            "AXIOM_API_KEY": "axm_live_offline_key",
        },
    )
    from axiom.api import _fetch_account

    with patch("aiohttp.ClientSession.get", side_effect=OSError("connection refused")):
        account = await _fetch_account(settings)
    assert account["mode"] == "hosted"
    assert account["gateway_reachable"] is False
    assert account["error"]
    assert "axm_live_offline_key" not in json.dumps(account)


def test_ui_byok_save_routes_direct_and_clear_restores_hosted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    cfg = _write_config(tmp_path)
    monkeypatch.setenv("AXIOM_API_KEY", "axm_live_hosted_token_123456")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "")
    settings = load_settings(
        cfg,
        environ={
            "AXIOM_DATA_DIR": str(tmp_path / "data"),
            "AXIOM_API_BASE": "https://api.axiomapp.dev",
            "AXIOM_API_KEY": "axm_live_hosted_token_123456",
        },
    )
    app = create_app(settings)
    with TestClient(app, base_url="http://127.0.0.1:7860") as client:
        saved = client.put("/api/v1/account/byok", json={"api_key": "sk-user-personal-9876"})
        assert saved.status_code == 200
        body = saved.json()
        assert body["mode"] == "byok"
        assert body["plan_label"] == "BYOK"
        assert body["byok_configured"] is True
        assert body["byok_masked"] == "sk-••••9876"
        assert body["api_base"] == "https://api.deepseek.com"
        assert "sk-user-personal-9876" not in saved.text

        # Model built with local BYOK routes straight to direct_api_base, not the hosted gateway.
        model = build_model(settings)
        assert model.api_base == "https://api.deepseek.com"

        removed = client.delete("/api/v1/account/byok")
        assert removed.status_code == 200
        cleared = removed.json()
        assert cleared["byok_configured"] is False
        assert cleared["mode"] == "hosted"


def test_local_session_token_gates_api_and_diagnostics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    cfg = _write_config(tmp_path)
    secret = "local-session-secret-token-0123456789"
    monkeypatch.setenv("AXIOM_LOCAL_TOKEN", secret)
    settings = load_settings(
        cfg,
        environ={
            "AXIOM_DATA_DIR": str(tmp_path / "data"),
            "DEEPSEEK_API_KEY": "sk-test-local-token",
        },
    )
    app = create_app(settings)
    with TestClient(app, base_url="http://127.0.0.1:7860") as client:
        # Healthz stays open for Docker healthcheck; API & /diagnostics require local auth!
        assert client.get("/healthz").status_code == 200
        assert client.get("/api/v1/workspace").status_code == 401
        assert client.get("/diagnostics").status_code == 401

        # Token exchange on /?token=... redirects cleanly and sets HttpOnly SameSite=Strict cookie.
        exchange = client.get(f"/?token={secret}", follow_redirects=False)
        assert exchange.status_code == 303
        assert exchange.headers["location"] == "/"
        set_cookie = exchange.headers.get("set-cookie", "").lower()
        assert "axiom_session=" in set_cookie
        assert "httponly" in set_cookie
        assert "samesite=strict" in set_cookie

        # Subsequent requests using the cookie succeed cleanly.
        assert client.get("/api/v1/workspace").status_code == 200
        assert client.get("/diagnostics").status_code == 200

        # Non-local host header is still rejected on /diagnostics.
        assert client.get("/diagnostics", headers={"Host": "evil.example:7860"}).status_code == 403

