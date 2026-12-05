"""Exercise browser evidence with a deterministic model and disposable targets."""

from __future__ import annotations

import base64
import hashlib
import io
import os
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import aiosqlite
import pytest
from fastmcp import FastMCP
from fastmcp.utilities.types import Image
from PIL import Image as PillowImage
from test_api import api
from test_mcp_integration import action, native_results, receipts, saved_turn
from test_tool_lifecycle import DocumentDriver

from axiom import mcp
from axiom.browser import NAVIGATE, PREVIEW_URL, SCREENSHOT
from axiom.config import load_settings
from axiom.runtime import Runtime

CONFIG = Path(__file__).resolve().parents[1] / "config.toml"
PNG = "iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAE0lEQVR4nGNkaGBgYGBgAhEMDAAGKgCE2O/yUgAAAABJRU5ErkJggg=="
CONSOLE_ERROR = "AXIOM_PREVIEW_FIXTURE: adoption calendar unavailable"


@pytest.fixture
def settings(tmp_path):
    config = load_settings(CONFIG, environ={"AXIOM_BROWSER_ENABLED": "true"})
    return replace(config, data_dir=tmp_path / "data")


def browser_action(tool, **args):
    return action("browser", tool, **args)


def fixture_browser(monkeypatch, png: bytes):
    server = FastMCP("Playwright observation fixture")
    calls = []
    page_url = "about:blank"

    @server.tool
    def browser_navigate(url: str) -> str:
        nonlocal page_url
        page_url = url
        calls.append((NAVIGATE, url))
        return f"### Page\n- Page URL: {url}\n- Page Title: HeavenPaw Adoption Preview"

    @server.tool
    def browser_snapshot(filename: str | None = None) -> str:
        calls.append(("browser_snapshot", filename))
        return (
            f'- Page URL: {page_url}\n### Snapshot\n- combobox "Filter by age"\n- heading "Maple"'
        )

    @server.tool
    def browser_console_messages(level: str = "info") -> str:
        calls.append(("browser_console_messages", level))
        return f"[ERROR] {CONSOLE_ERROR}"

    @server.tool
    def browser_take_screenshot(type: str, scale: str, filename: str | None = None) -> Image:
        calls.append((SCREENSHOT, type, scale, filename))
        return Image(data=png, format="png")

    @server.tool
    def browser_evaluate() -> str:
        calls.append(("browser_evaluate",))
        return "Unexpected action"

    monkeypatch.setattr(mcp, "_transport", lambda server_config, stack: (server, ()))
    return calls


def screenshot_url(chat_id, run_id, artifact_id):
    return f"/api/v1/chats/{chat_id}/runs/{run_id}/screenshots/{artifact_id}"


async def test_preview_scope_and_screenshot_round_trip(settings, monkeypatch):
    png = base64.b64decode(PNG)
    calls = fixture_browser(monkeypatch, png)
    # The browser policy also applies when an operator adds a tool to the MCP list.
    settings = replace(
        settings,
        mcp_servers=tuple(
            replace(item, tools=(*item.tools, "browser_evaluate"))
            if item.key == "browser"
            else item
            for item in settings.mcp_servers
        ),
    )
    driver = DocumentDriver(
        stages=[
            [browser_action(SCREENSHOT)],
            [browser_action(NAVIGATE, url="http://preview:8080/?outside=fixture")],
            [browser_action(NAVIGATE, url=PREVIEW_URL)],
            [browser_action("browser_snapshot", filename="unexpected.md")],
            [
                browser_action("browser_snapshot"),
                browser_action("browser_console_messages", level="error"),
            ],
            [browser_action("browser_evaluate"), browser_action(SCREENSHOT)],
        ]
    )
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        project = await runtime.store.create_project("Browser fixture")
        chat = await runtime.store.create_chat(project.id)
        sibling = await runtime.store.create_chat(project.id)
        saved = await saved_turn(runtime, chat)
        target_url = f"{PREVIEW_URL}session/{chat.thread_id}/"
        assert calls[0] == (NAVIGATE, target_url)
        assert calls[-1] == (SCREENSHOT, "png", "css", None)
        assert set(calls[1:-1]) == {
            ("browser_snapshot", None),
            ("browser_console_messages", "error"),
        }
        assert [entry["status"] for entry in receipts(saved)].count("unavailable") == 4
        assert "mcp-browser_browser_evaluate" not in saved.outcome["work_trace"]["mcp_catalog"]
        messages = await native_results(runtime, saved)
        assert any("Filter by age" in message.content for message in messages)
        assert any(CONSOLE_ERROR in message.content for message in messages)
        capture = next(
            message
            for message in messages
            if message.name.endswith(SCREENSHOT) and message.status == "success"
        )
        artifact = capture.artifact["structured_content"]["screenshot"]
        assert artifact["tool_call_id"] == capture.tool_call_id
        assert artifact["page_url"] == target_url and artifact["media_type"] == "image/png"
        assert artifact["byte_size"] == len(png)
        assert artifact["digest"] == hashlib.sha256(png).hexdigest()
        assert PNG not in str(capture.model_dump())

    async with (
        Runtime.open(settings, model_factory=driver.factory) as reopened,
        api(reopened, settings) as client,
    ):
        snapshot = await client.get(f"/api/v1/chats/{chat.id}")
        assert snapshot.json()["runs"][0]["screenshots"] == [artifact]
        url = screenshot_url(chat.id, saved.id, artifact["id"])
        response = await client.get(url)
        assert response.status_code == 200
        assert response.headers["content-type"] == "image/png"
        assert response.headers["cache-control"] == "no-store"
        assert response.content == png
        assert (
            await client.get(screenshot_url(sibling.id, saved.id, artifact["id"]))
        ).status_code == 404
        assert (
            await client.get(screenshot_url(chat.id, str(uuid4()), artifact["id"]))
        ).status_code == 404
        await reopened.delete_chat(chat.id)
        assert (await client.get(url)).status_code == 404
        async with (
            aiosqlite.connect(reopened.store.path) as db,
            db.execute("SELECT COUNT(*) FROM axiom_browser_screenshots") as cursor,
        ):
            assert (await cursor.fetchone())[0] == 0


async def test_browser_rejects_malformed_png(settings, monkeypatch):
    fixture_browser(monkeypatch, b"this is not a PNG")
    driver = DocumentDriver(
        stages=[[browser_action(NAVIGATE, url=PREVIEW_URL)], [browser_action(SCREENSHOT)]]
    )
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        chat = await runtime.store.create_chat()
        saved = await saved_turn(runtime, chat)
        assert not await runtime.store.list_screenshots(chat.id)
        assert receipts(saved)[-1]["status"] == "failed"


@pytest.mark.skipif(
    os.getenv("AXIOM_TEST_BROWSER") != "1", reason="Requires the Compose browser preview services."
)
async def test_compose_browser_observations_and_png_delivery(settings):
    driver = DocumentDriver(
        stages=[
            [browser_action(NAVIGATE, url=PREVIEW_URL)],
            [browser_action("browser_snapshot")],
            [browser_action("browser_console_messages", level="error")],
            [browser_action(SCREENSHOT)],
        ]
    )
    async with (
        Runtime.open(settings, model_factory=driver.factory) as runtime,
        api(runtime, settings) as client,
    ):
        chat = await runtime.store.create_chat()
        saved = await saved_turn(runtime, chat)
        messages = await native_results(runtime, saved)
        assert all(message.status == "success" for message in messages), [
            message.content for message in messages
        ]
        _, snapshot, console, screenshot = messages
        assert all(
            text in snapshot.content
            for text in ("HeavenPaw Adoption Preview", "Filter by age", "Maple", "Pippin")
        )
        assert CONSOLE_ERROR in console.content
        artifact = screenshot.artifact["structured_content"]["screenshot"]
        snapshot_response = await client.get(f"/api/v1/chats/{chat.id}")
        assert snapshot_response.json()["runs"][0]["screenshots"] == [artifact]
        response = await client.get(screenshot_url(chat.id, saved.id, artifact["id"]))
        assert response.status_code == 200 and response.headers["content-type"] == "image/png"
        assert artifact["digest"] == hashlib.sha256(response.content).hexdigest()
        with PillowImage.open(io.BytesIO(response.content)) as image:
            assert image.format == "PNG" and image.size == (1280, 800)
            image.verify()
