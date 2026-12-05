"""Native browser review, target fencing and disposable Compose acceptance."""

from __future__ import annotations

import asyncio
import io
import os
import re
from dataclasses import dataclass, field

import httpx
import pytest
from fastmcp import FastMCP
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from PIL import Image
from test_api import api
from test_browser_observation import browser_action, screenshot_url
from test_browser_observation import settings as settings
from test_mcp_integration import native_results, receipts
from test_runtime import Call, Driver
from test_tool_lifecycle import decisions

from axiom import mcp
from axiom.browser import (
    CLICK,
    FILL,
    NAVIGATE,
    PRESS,
    PREVIEW_URL,
    RESIZE,
    SCREENSHOT,
    SELECT,
    SNAPSHOT,
    SUBMIT_LABEL,
    SUBMIT_PREVIEW,
    submission_count,
)
from axiom.runtime import Runtime

DEMO = {"name": "AXIOM Demo", "email": "qa@example.test"}
COMPOSE = pytest.mark.skipif(
    os.getenv("AXIOM_TEST_BROWSER") != "1", reason="Requires the Compose browser preview services."
)


@dataclass
class PreviewDriver(Driver):
    plans: dict = field(default_factory=dict)

    def answer(self, call: Call) -> AIMessage:
        user = next(
            message for message in reversed(call.messages) if isinstance(message, HumanMessage)
        )
        prefix = f"preview:{user.id}:"
        results = {
            message.tool_call_id: message
            for message in call.messages
            if isinstance(message, ToolMessage) and message.tool_call_id.startswith(prefix)
        }
        for index, step in enumerate(self.plans[call.text]):
            identity = prefix + str(index)
            if identity in results:
                continue
            snapshot = next(
                (
                    message.content
                    for message in reversed(list(results.values()))
                    if message.name.endswith(SNAPSHOT)
                ),
                "",
            )
            action = step(snapshot) if callable(step) else step
            return AIMessage(content="", tool_calls=[{**action, "id": identity}])
        return AIMessage(content="The preview fixture finished.")


def ref(snapshot, role, label):
    match = re.search(
        rf'^\s*- {role} "{re.escape(label)}"[^\n]*?\[ref=(e\d+)\]', snapshot, re.MULTILINE
    )
    assert match, snapshot
    return match[1]


def control(tool, role, label, **args):
    return lambda snapshot: browser_action(
        tool, target=ref(snapshot, role, label), element=label, **args
    )


def fill(snapshot):
    return browser_action(
        FILL,
        fields=[
            {
                "name": label,
                "type": "textbox",
                "target": ref(snapshot, "textbox", label),
                "value": DEMO[key],
            }
            for key, label in (("name", "Demo name"), ("email", "Demo email"))
        ],
    )


def verify(role, name, *, visible=True):
    return {
        "name": "assert_preview_element",
        "args": {"role": role, "accessible_name": name, "visible": visible},
    }


def form_plan():
    return [
        browser_action(NAVIGATE, url=PREVIEW_URL),
        browser_action(SNAPSHOT),
        fill,
        {"name": SUBMIT_PREVIEW, "args": DEMO},
        browser_action(SNAPSHOT),
    ]


async def settle(runtime, run):
    await asyncio.wait_for(asyncio.shield(runtime._workers[run.chat_id]), timeout=55)
    return await runtime.store.get_run(run.id)


async def turn(runtime, chat, text):
    return await settle(runtime, await runtime.submit(chat.id, text, "pro", text))


def fixture_form(monkeypatch):
    server = FastMCP("Preview form fixture")
    state = {
        "url": "about:blank",
        "document": "1111111111111111",
        "name": "empty",
        "email": "empty",
        "count": 0,
        "clicks": [],
    }

    @server.tool
    def browser_navigate(url: str) -> str:
        state["url"] = url
        return f"- Page URL: {url}"

    @server.tool
    def browser_snapshot() -> str:
        return (
            f"- Page URL: {state['url']}\n### Snapshot\n"
            '- textbox "Demo name" [ref=e19]\n- textbox "Demo email" [ref=e21]\n'
            f'- button "{SUBMIT_LABEL}" [ref=e24]\n'
            f'- paragraph: "Demo draft: {state["name"]} | {state["email"]}"\n'
            f'- paragraph: "Demo submissions: {state["count"]}"\n'
            f'- paragraph: "Preview document: {state["document"]}"\n'
            + ("- status: Demo request recorded\n" if state["count"] else "")
        )

    @server.tool
    def browser_fill_form(fields: list[dict]) -> str:
        for item in fields:
            key = "name" if item["target"] == "e19" else "email"
            state[key] = item["value"]
        return "Filled the demo fields."

    @server.tool
    def browser_click(target: str, element: str | None = None) -> str:
        state["clicks"].append(target)
        assert target == "e24" and element == SUBMIT_LABEL
        state["count"] += 1
        return "Clicked the demo submit button."

    monkeypatch.setattr(mcp, "_transport", lambda config, stack: (server, ()))
    return state


@pytest.mark.parametrize("decision", ["approve", "reject", "document changed", "session ended"])
async def test_submit_review_requires_exact_live_target(settings, monkeypatch, decision):
    state = fixture_form(monkeypatch)
    plan = form_plan()
    plan.insert(3, control(CLICK, "button", SUBMIT_LABEL))
    driver = PreviewDriver(plans={"review demo": plan})
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        chat = await runtime.store.create_chat()
        paused = await turn(runtime, chat, "review demo")
        assert paused.status == "paused", paused.outcome
        assert state["clicks"] == []
        assert any(
            entry["name"].endswith(CLICK) and not entry["mcp"]["dispatched"]
            for entry in receipts(paused)
        )
        async with api(runtime, settings) as client:
            review = (await client.get(f"/api/v1/chats/{chat.id}")).json()["pending_review"]
        assert review["can_decide"] and review["can_reject"]
        assert review["browser_target"] == {"page_url": state["url"], "before_count": 0}
        if decision == "document changed":
            state["document"] = "2222222222222222"
        if decision == "session ended":
            await runtime._close_browser_session(chat.thread_id)
        choice = "reject" if decision == "reject" else "approve"
        await runtime.decide(paused.id, review["review_token"], decisions(review, choice))
        saved = await settle(runtime, paused)
        assert saved.status == "completed", saved.outcome
        assert state["count"] == int(decision == "approve")
        assert state["clicks"] == (["e24"] if decision == "approve" else [])
        if choice == "approve":
            result = next(entry for entry in receipts(saved) if entry["name"] == SUBMIT_PREVIEW)
            assert result["status"] == ("verified" if decision == "approve" else "unavailable")
        if decision == "approve":
            session = runtime._browser_sessions[chat.thread_id]
            await runtime.delete_chat(chat.id)
            assert session.connection is None and chat.thread_id not in runtime._browser_sessions


@COMPOSE
async def test_compose_browser_controls_assertions_and_chat_ownership(settings):
    plans = {
        "interact": [
            browser_action(NAVIGATE, url=PREVIEW_URL),
            browser_action(SNAPSHOT),
            control(SELECT, "combobox", "Filter by age", values=["puppy"]),
            verify("heading", "Maple", visible=False),
            verify("heading", "Pippin"),
            verify("heading", "Maple"),
            browser_action(SNAPSHOT),
            control(CLICK, "button", "Pippin details"),
            verify("dialog", "Pippin details"),
            browser_action(PRESS, key="Escape"),
            verify("dialog", "Pippin details", visible=False),
            browser_action(RESIZE, width=390, height=844),
            browser_action(SCREENSHOT),
            browser_action(RESIZE, width=1280, height=800),
            browser_action(SCREENSHOT),
            browser_action(SNAPSHOT),
        ],
        "same chat": [browser_action(SNAPSHOT)],
        "second chat": [browser_action(NAVIGATE, url=PREVIEW_URL), browser_action(SNAPSHOT)],
    }
    driver = PreviewDriver(plans=plans)
    async with (
        Runtime.open(settings, model_factory=driver.factory) as runtime,
        api(runtime, settings) as client,
    ):
        project = await runtime.store.create_project("Preview project")
        chat_a = await runtime.store.create_chat(project.id)
        chat_b = await runtime.store.create_chat(project.id)
        first = await turn(runtime, chat_a, "interact")
        assert first.status == "completed", first.outcome
        assertions = [
            entry["status"]
            for entry in receipts(first)
            if entry["name"] == "assert_preview_element"
        ]
        assert assertions == ["verified", "verified", "failed", "verified", "verified"]
        artifacts = (await client.get(f"/api/v1/chats/{chat_a.id}")).json()["runs"][0][
            "screenshots"
        ]
        assert len(artifacts) == 2
        sizes = []
        for artifact in artifacts:
            image = await client.get(screenshot_url(chat_a.id, first.id, artifact["id"]))
            with Image.open(io.BytesIO(image.content)) as screenshot:
                sizes.append(screenshot.size)
        assert sizes == [(390, 844), (1280, 800)]
        first_snapshot = (await native_results(runtime, first))[-1].content

        later = await turn(runtime, chat_a, "same chat")
        other = await turn(runtime, chat_b, "second chat")
        assert later.status == other.status == "completed"
        later_snapshot = (await native_results(runtime, later))[-1].content
        other_snapshot = (await native_results(runtime, other))[-1].content
        assert 'heading "Maple"' not in later_snapshot and 'heading "Pippin"' in later_snapshot
        assert 'heading "Maple"' in other_snapshot and 'heading "Pippin"' in other_snapshot
        markers = [
            re.search(r"Browser session marker: (\w+)", snapshot)[1]
            for snapshot in (first_snapshot, later_snapshot, other_snapshot)
        ]
        assert markers[0] == markers[1] != markers[2]
        driver.plans["wrong owner"] = [
            browser_action(NAVIGATE, url=f"{PREVIEW_URL}session/{chat_a.thread_id}/")
        ]
        blocked = await turn(runtime, chat_b, "wrong owner")
        assert receipts(blocked)[0]["status"] == "unavailable"


@COMPOSE
@pytest.mark.parametrize("lost_response", [False, True])
async def test_compose_browser_submission_readback(settings, monkeypatch, lost_response):
    original = mcp.MCPRun._browser_rpc
    if lost_response:

        async def drop_response(self, operation, args, call_id):
            message = await original(self, operation, args, call_id)
            if operation == CLICK and args.get("element") == SUBMIT_LABEL:
                raise TimeoutError
            return message

        monkeypatch.setattr(mcp.MCPRun, "_browser_rpc", drop_response)
    plans = {
        "submit once": form_plan(),
        "read after reconnect": [
            browser_action(NAVIGATE, url=PREVIEW_URL),
            browser_action(SNAPSHOT),
        ],
    }
    if lost_response:
        plans["submit once"].append({"name": SUBMIT_PREVIEW, "args": DEMO})
    driver = PreviewDriver(plans=plans)
    async with (
        Runtime.open(settings, model_factory=driver.factory) as runtime,
        httpx.AsyncClient() as client,
    ):
        chat = await runtime.store.create_chat()
        paused = await turn(runtime, chat, "submit once")
        assert paused.status == "paused", paused.outcome
        review = (await runtime.view(chat.id))["pending_review"]
        assert review["can_decide"], review
        endpoint = review["browser_target"]["page_url"] + "submissions"
        assert (await client.get(endpoint)).json()["count"] == 0
        if not lost_response:
            await asyncio.sleep(6)  # Keep the approved target alive through a review delay.
        await runtime.decide(paused.id, review["review_token"], decisions(review))
        saved = await settle(runtime, paused)
        assert saved.status == ("paused" if lost_response else "completed"), saved.outcome
        entry = next(entry for entry in receipts(saved) if entry["name"] == SUBMIT_PREVIEW)
        assert entry["status"] == ("unknown" if lost_response else "verified"), [
            (message.name, message.content)
            for message in await native_results(runtime, saved)
            if message.name == SUBMIT_PREVIEW or message.name.endswith(SNAPSHOT)
        ]
        assert (await client.get(endpoint)).json()["count"] == 1
        if lost_response:
            retry = (await runtime.view(chat.id))["pending_review"]
            assert retry["can_reject"] and not retry["can_decide"]
            assert "already dispatched" in retry["disabled_reason"]
            await runtime.decide(saved.id, retry["review_token"], decisions(retry, "reject"))
            assert (await settle(runtime, saved)).status == "completed"
        await runtime._close_browser_session(chat.thread_id)
        readback = await turn(runtime, chat, "read after reconnect")
        snapshot = (await native_results(runtime, readback))[-1].content
        assert submission_count(snapshot) == 1
        assert (await client.get(endpoint)).json()["count"] == 1
