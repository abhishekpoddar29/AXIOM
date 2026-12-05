"""Phase 4B.1 configuration, loopback transport, and native Windows observation."""

from __future__ import annotations

import os
from contextlib import AsyncExitStack
from dataclasses import replace

import httpx2
import pytest
from fastmcp import Client
from test_mcp_integration import ROOT, action, native_results, receipts, saved_turn
from test_tool_lifecycle import DocumentDriver

from axiom import mcp
from axiom.config import ConfigError, load_settings
from axiom.desktop import OBSERVE_WINDOWS, WINDOWS_TOOLS
from axiom.runtime import Runtime

OPT_IN = {"AXIOM_WINDOWS_MCP_ENABLED": "true"}
TOKEN = "AXIOM_WINDOWS_MCP_TOKEN"
CONFIG = ROOT / "config.toml"


def windows(settings):
    return next(server for server in settings.mcp_servers if server.key == "windows")


def test_windows_profile_is_opt_in_and_routes_to_the_loopback_host(monkeypatch):
    assert not windows(load_settings(CONFIG, environ={})).enabled
    server = windows(load_settings(CONFIG, environ=OPT_IN))
    assert server.enabled and server.transport == "streamable_http"
    assert set(server.tools) == WINDOWS_TOOLS
    assert server.bearer_token_env == TOKEN
    monkeypatch.setenv(TOKEN, "fixture-windows-mcp-token")
    transport, _ = mcp._transport(server, AsyncExitStack())
    assert str(transport.url).rstrip("/") == "http://host.docker.internal:8000/mcp"
    assert transport.headers["Host"] == "127.0.0.1:8000"
    assert transport.headers["Authorization"] == "Bearer fixture-windows-mcp-token"
    other, _ = mcp._transport(replace(server, key="another"), AsyncExitStack())
    assert "Host" not in other.headers


@pytest.mark.parametrize(
    ("original", "replacement", "error"),
    [
        ('bearer_token_env = "AXIOM_WINDOWS_MCP_TOKEN"', "", TOKEN),
        ('"ReviewNotepad", "InsertNotepad"', '"ReviewNotepad", "UnknownTool"', "limited"),
    ],
)
def test_windows_profile_rejects_missing_auth_and_input_tools(
    tmp_path, original, replacement, error
):
    config = tmp_path / "config.toml"
    config.write_text(
        CONFIG.read_text(encoding="utf-8").replace(original, replacement), encoding="utf-8"
    )
    with pytest.raises(ConfigError, match=error):
        load_settings(config, environ=OPT_IN)


@pytest.mark.skipif(
    os.getenv("AXIOM_TEST_WINDOWS_MCP") != "1",
    reason="Requires the scoped Windows MCP host and the Compose Windows profile.",
)
async def test_compose_windows_host_auth_catalog_and_runtime_observation(tmp_path):
    settings = replace(load_settings(CONFIG, environ=OPT_IN), data_dir=tmp_path / "data")
    server = windows(settings)
    transport, _ = mcp._transport(server, AsyncExitStack())
    async with httpx2.AsyncClient(timeout=5, trust_env=False) as http:
        wrong_host = await http.post(
            server.url, headers={"Authorization": transport.headers["Authorization"]}
        )
        assert wrong_host.status_code == 400
        for headers in ({}, {"Authorization": "Bearer intentionally-invalid"}):
            denied = await http.post(
                server.url, headers={"Host": transport.headers["Host"], **headers}
            )
            assert denied.status_code == 401
    async with Client(transport, timeout=10) as client:
        assert {tool.name for tool in await client.list_tools()} == set(server.tools)

    driver = DocumentDriver(
        stages=[
            [action("windows", "ControlStatus")],
            [action("windows", "DisplayInventory")],
            [action("windows", OBSERVE_WINDOWS)],
            [action("windows", "Screenshot", display=[0])],
        ]
    )
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        chat = await runtime.store.create_chat()
        saved = await saved_turn(runtime, chat)
        control, inventory, observed, capture = await native_results(runtime, saved)
        assert (
            control.status == inventory.status == observed.status == capture.status == "success"
        ), capture.content
        displays = inventory.artifact["structured_content"]["result"]
        assert any(display["primary"] and display["resolution"] for display in displays)
        assert any(
            window["foreground"] for window in observed.artifact["structured_content"]["windows"]
        )
        (screenshot,) = await runtime.store.list_screenshots(chat.id)
        assert screenshot["window_title"] == "Windows display 0"
        assert [entry["status"] for entry in receipts(saved)] == ["success"] * 4
