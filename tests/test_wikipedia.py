"""Verify the scoped Wikipedia workflow and its native screenshot evidence."""

from __future__ import annotations

import asyncio
import hashlib
import io
import os
from dataclasses import replace
from pathlib import Path

import pytest
from langchain_core.messages import ToolMessage
from PIL import Image
from test_api import api
from test_browser_observation import screenshot_url
from test_mcp_integration import native_results, receipts
from test_tool_lifecycle import DocumentDriver

from axiom.browser import FILL, NAVIGATE, SNAPSHOT, BrowserObservationError
from axiom.config import ConfigError, load_settings
from axiom.runtime import Runtime
from axiom.wikipedia import SEARCH_URL, SEARCH_WIKIPEDIA, observe_search

CONFIG = Path(__file__).resolve().parents[1] / "config.toml"


def test_wikipedia_is_opt_in():
    for env, enabled in (({}, False), ({"AXIOM_WIKIPEDIA_ENABLED": "true"}, True)):
        settings = load_settings(CONFIG, environ=env)
        assert (
            next(server.enabled for server in settings.mcp_servers if server.key == "wikipedia")
            is enabled
        )
    with pytest.raises(ConfigError, match="AXIOM_WIKIPEDIA_ENABLED"):
        load_settings(CONFIG, environ={"AXIOM_WIKIPEDIA_ENABLED": "yes"})


@pytest.mark.parametrize(
    "url,value",
    [(SEARCH_URL, "wrong term"), ("https://example.com/", "Chandrayaan-3")],
)
async def test_wikipedia_rechecks_page_and_field_before_search(url, value):
    observed = {
        NAVIGATE: (SEARCH_URL, ""),
        FILL: (SEARCH_URL, ""),
        SNAPSHOT: (url, f"- combobox [ref=e9]: {value}"),
    }
    calls = []

    async def rpc(operation, args):
        calls.append(operation)
        page, snapshot = observed[operation]
        return ToolMessage(
            tool_call_id="fixture",
            content=f"### Page\n- Page URL: {page}\n### Snapshot\n{snapshot}\n",
        )

    evidence = {}
    with pytest.raises(BrowserObservationError):
        await observe_search(rpc, "Chandrayaan-3", evidence)
    assert calls == [NAVIGATE, FILL, SNAPSHOT]
    assert evidence == {}


@pytest.mark.skipif(
    os.getenv("AXIOM_TEST_WIKIPEDIA") != "1",
    reason="Requires the opt-in Compose browser and live English Wikipedia.",
)
async def test_compose_wikipedia_search_and_screenshot(tmp_path):
    settings = replace(
        load_settings(CONFIG, environ={"AXIOM_WIKIPEDIA_ENABLED": "true"}),
        data_dir=tmp_path / "data",
    )
    driver = DocumentDriver(
        stages=[
            [
                {
                    "name": SEARCH_WIKIPEDIA,
                    "args": {"query": "Chandrayaan-3", "capture_screenshot": True},
                }
            ]
        ]
    )
    async with (
        Runtime.open(settings, model_factory=driver.factory) as runtime,
        api(runtime, settings) as client,
    ):
        chat = await runtime.store.create_chat()
        run = await runtime.submit(
            chat.id,
            "Open English Wikipedia’s search page. Type Chandrayaan-3 into the search box and "
            "read back the value. Run the search, open the matching article, and report its "
            "title and first two section headings. Attach a screenshot.",
            "pro",
            "wikipedia-search",
        )
        await asyncio.wait_for(asyncio.gather(*runtime._workers.values()), timeout=75)
        saved = await runtime.store.get_run(run.id)
        assert saved.status == "completed", saved.outcome
        (message,) = await native_results(runtime, saved)
        assert message.name == SEARCH_WIKIPEDIA and message.status == "success", message.content
        evidence = message.artifact["structured_content"]
        assert evidence["field_value"] == evidence["title"] == "Chandrayaan-3"
        assert evidence["headings"] == ["History", "Objectives"]
        assert evidence["page_url"] == "https://en.wikipedia.org/wiki/Chandrayaan-3"
        artifact = evidence["screenshot"]
        assert artifact["page_url"] == evidence["page_url"]
        assert receipts(saved)[-1]["mcp"]["status"] == "verified"
        assert "search_wikipedia" in str(driver.calls[0].messages[0].content)
        response = await client.get(f"/api/v1/chats/{chat.id}")
        assert response.json()["runs"][0]["screenshots"] == [artifact]
        response = await client.get(screenshot_url(chat.id, run.id, artifact["id"]))
        assert response.status_code == 200 and response.headers["content-type"] == "image/png"
        assert artifact["digest"] == hashlib.sha256(response.content).hexdigest()
        with Image.open(io.BytesIO(response.content)) as image:
            assert image.format == "PNG" and image.size == (1280, 800)
            image.verify()
