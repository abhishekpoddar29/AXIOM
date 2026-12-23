"""Exercise the full Windows connector through AXIOM and an in-process MCP host."""

from __future__ import annotations

import asyncio
import io
from dataclasses import replace
from types import SimpleNamespace
from typing import Literal

import pytest
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.middleware import Middleware
from fastmcp.tools import ToolResult
from fastmcp.utilities.types import Image
from langchain_core.messages import AIMessage, ToolMessage
from mcp.types import TextContent
from PIL import Image as PillowImage
from test_api import api
from test_desktop_observation import IMAGE, DesktopFixture, request_review
from test_mcp_integration import action, native_results, receipts
from test_runtime import Driver, idle
from test_tool_lifecycle import DocumentDriver
from test_windows_mcp import CONFIG, OPT_IN

from axiom import mcp
from axiom.config import load_settings
from axiom.desktop import OBSERVE_WINDOWS, OPEN_NOTEPAD, TYPE_NOTEPAD, DesktopGuard, Window
from axiom.runtime import Runtime
from axiom.windows_action_host import InputTarget, WindowsActionHost
from axiom.windows_desktop_host import WindowsDesktop, register_desktop_tools
from axiom.windows_tools import (
    APPLY_WINDOWS,
    PREPARE_WINDOWS,
    UPSTREAM_WINDOWS_TOOLS,
    windows_effect,
    windows_review,
)


class FullDesktop(DesktopFixture):
    def __init__(self):
        super().__init__()
        self.signature = 0
        self.ready = True
        self.actions = []
        self.owned = False
        self.context_text = "Fixture context"
        self.handoff_started = asyncio.Event()
        self.physical_input = 0
        self.pointer = (0, 0)

    def physical_input_stamp(self):
        return self.physical_input

    def browser_address(self, window):
        return None

    def cursor(self):
        return self.pointer

    def input_target(self, point, *, include_text=False):
        text = (self.context_text,) if include_text else ()
        return InputTarget(
            self.target.handle, (self.signature, point), "Notepad · Text editor", text
        )

    def control_state(self):
        self.handoff_started.set()
        return "ready" if self.ready else "user"

    def action_resource(self, stock, operation, args, window):
        if operation == "FileSystem":
            return ((args["path"], None),)
        return None

    def checkpoint(self):
        assert self.owned

    def activate(self, stock, handle):
        self.checkpoint()
        self.active = handle


def windows_fixture(*, lost=False, desktop=None, screenshot_png=IMAGE):
    desktop = desktop or FullDesktop()
    guard = DesktopGuard(desktop)
    tree = SimpleNamespace(
        interactive_nodes=[
            SimpleNamespace(
                center=SimpleNamespace(x=10, y=20),
                name="Text editor",
                control_type="Edit",
                window_name=desktop.target.title,
            )
        ],
        scrollable_nodes=[],
    )
    stock = SimpleNamespace()

    def get_state(**kwargs):
        stock.desktop_state = SimpleNamespace(tree_state=tree, active_window=desktop.window(desktop.active))
        return stock.desktop_state

    stock.get_state = get_state
    get_state()
    if hasattr(desktop, "stock"):
        stock = desktop.stock(stock, tree)
    server = FastMCP("Full Windows fixture")

    async def run(operation, *args):
        return operation(*args)

    host = WindowsActionHost(server, guard, lambda: stock, run)
    host.register()
    register_desktop_tools(server, guard, run)

    class Gate(Middleware):
        async def on_call_tool(self, context, call_next):
            async def owned(ctx, call):
                assert not desktop.owned
                desktop.owned = True
                try:
                    return await call(ctx)
                finally:
                    desktop.owned = False

            return await host.route_tool(context, call_next, owned)

    server.add_middleware(Gate())

    @server.tool(name="Type")
    def type_text(
        text: str, loc: list[int] | None = None, label: int | None = None,
        clear: bool = False, press_enter: bool = False,
    ) -> str:
        desktop.checkpoint()
        desktop.actions.append(("type", text, loc, label))
        if lost:
            raise ConnectionError("The fixture lost the reply after the input.")
        if press_enter:
            assert clear
            desktop.submit_search()
        return "Entered the requested text."

    @server.tool(name="FileSystem")
    def files(mode: Literal["list", "write"], path: str, content: str = "") -> str:
        if mode == "write":
            desktop.checkpoint()
            desktop.actions.append(("file", path, content))
        return "Fixture file result."

    @server.tool(name="Snapshot")
    def snapshot(use_vision: bool = False, use_ui_tree: bool = True, use_dom: bool = False) -> ToolResult:
        assert not desktop.owned
        get_state()
        content = [TextContent(type="text", text="Fixture controls. " * 900)]
        if use_vision:
            content.append(Image(data=IMAGE, format="png").to_image_content())
        return ToolResult(content=content)

    @server.tool(name="Screenshot")
    def screenshot(display: list[int] | None = None) -> ToolResult:
        assert display == [1]
        return ToolResult(content=[Image(data=screenshot_png, format="png").to_image_content()])

    @server.tool(name="ControlStatus")
    def control_status() -> dict:
        return {"state": desktop.control_state()}

    @server.tool(name="App")
    def app(
        mode: Literal["launch", "launch_executable", "switch", "resize"] = "launch",
        name: str | None = None,
        window_loc: list[int] | None = None,
        window_size: list[int] | None = None,
    ) -> str:
        pytest.fail(f"Placement and activation must never use the upstream App lookup ({mode}).")

    @server.tool(name="Scrape")
    def scrape(url: str, use_dom: bool = False, window_id: str | None = None) -> str:
        pytest.fail("The DOM path must read the observed foreground browser.")

    @server.tool(name="Shortcut")
    def shortcut(shortcut: str) -> str:
        desktop.checkpoint()
        desktop.actions.append(("shortcut", desktop.foreground(), shortcut))
        return "Shortcut dispatched."

    @server.tool(name="Move")
    def move(loc: list[int] | None = None, label: int | None = None, drag: bool = False) -> str:
        desktop.checkpoint()
        desktop.pointer = tuple(loc)
        return "Moved the cursor."

    @server.tool(name="PowerShell")
    def shell(command: str) -> str:
        desktop.checkpoint()
        desktop.actions.append(("shell", command))
        return "Response: fixture command output\nStatus Code: 1"

    return desktop, guard, tree, server


class ChromeDesktop(FullDesktop):
    change_window = WindowsDesktop.change_window
    activate = WindowsDesktop.activate
    browser_address = WindowsDesktop.browser_address
    SEARCH_URL = "www.example.com/search?q=bangalore+weather+update"

    def __init__(self):
        super().__init__()
        self.target = Window(
            100, 200, 300, r"C:\Apps\chrome.exe", "Google Chrome", "Chrome_WidgetWin_1",
            (-32000, -32000, -31700, -31800), True,
        )
        self.other = replace(self.target, handle=101, minimized=False, bounds=(0, 0, 900, 600))
        self.active = self.other.handle
        self.address = ""
        self.placements = []
        self.gui = SimpleNamespace(
            error=OSError,
            IsIconic=lambda hwnd: self.window(hwnd).minimized,
            GetWindowPlacement=lambda hwnd: (0, 1),
            ShowWindow=self.restore,
            SetWindowPos=self.set_position,
        )
        self.con = SimpleNamespace(SW_RESTORE=9, SW_SHOWNORMAL=1, SW_SHOWMAXIMIZED=3,
                                   SWP_NOACTIVATE=0x10, SWP_NOZORDER=4,
                                   SWP_ASYNCWINDOWPOS=0x4000)
        self.uia = SimpleNamespace(ControlFromHandle=lambda hwnd: self)

    def EditControl(self, **_):
        return self

    def Exists(self, **_):
        return True

    def GetValuePattern(self):
        return SimpleNamespace(Value=self.address)

    def windows(self, foreground):
        return [self.target, self.other]

    def window(self, handle):
        if handle == self.other.handle:
            return self.other
        return super().window(handle)

    def restore(self, handle, flag):
        assert self.owned and handle == self.target.handle
        assert flag in (self.con.SW_RESTORE, self.con.SW_SHOWNORMAL)
        self.target = replace(self.target, minimized=False, bounds=(30, 40, 1200, 900))

    def bring_to_top(self, handle):
        assert self.owned and handle == self.target.handle
        self.actions.append(("focus", handle))
        if self.target.minimized:
            self.restore(handle, self.con.SW_RESTORE)
        self.active = handle

    def set_position(self, handle, order, x, y, width, height, flags):
        assert self.owned and handle == self.target.handle and order == 0
        assert flags & self.con.SWP_NOACTIVATE and flags & self.con.SWP_NOZORDER
        self.placements.append((handle, (x, y, width, height)))
        self.target = replace(self.target, bounds=(x, y, x + width, y + height))

    def input_target(self, point, *, include_text=False):
        return replace(super().input_target(point, include_text=include_text), root=self.active)

    def stock(self, stock, tree):
        stock.bring_window_to_top = self.bring_to_top
        node = tree.interactive_nodes[0]
        node.name = "Address and search bar"
        node.control_type = "EditControl"
        tree.interactive_nodes = [
            replace_window_node(node, "Tab strip item", 50 + index) for index in range(40)
        ] + [node]

        def read_dom(hwnd, others, *, use_dom):
            assert hwnd == self.target.handle and hwnd == self.active and others == [] and use_dom
            return SimpleNamespace(
                dom_node=object(), dom_informative_nodes=[
                    SimpleNamespace(text="Bengaluru weather: fixture 24 °C, cloudy."),
                ],
            )

        stock.tree = SimpleNamespace(get_state=read_dom)
        return stock

    def submit_search(self):
        assert self.active == self.target.handle
        self.address = self.SEARCH_URL
        self.target = replace(self.target, title="Bangalore weather - Google Search")


def replace_window_node(node, name, y):
    return SimpleNamespace(
        center=SimpleNamespace(x=node.center.x, y=y),
        window_name=node.window_name, control_type="TabItemControl", name=name,
    )


class ChromeWorkflow(Driver):
    def answer(self, call):
        previous = {
            message.tool_call_id: message for message in call.messages
            if isinstance(message, ToolMessage)
        }
        if "windows" not in previous:
            return self.call("windows", OBSERVE_WINDOWS)
        windows = previous["windows"].artifact["structured_content"]["windows"]
        chrome = next(window for window in windows if window["minimized"])
        if "restore" not in previous:
            return self.call("restore", "App", mode="switch", window_id=chrome["window_id"])
        if "controls" not in previous:
            return self.call("controls", "Snapshot", use_ui_tree=True)
        controls = previous["controls"].artifact["structured_content"]
        if "type" not in previous:
            field = next(item for item in controls["controls"] if item["name"] == "Address and search bar")
            return self.call(
                "type", "Type", text="bangalore weather update", window_id=controls["window_id"],
                label=field["label"], snapshot_id=controls["snapshot_id"], clear=True, press_enter=True,
            )
        if "results" not in previous:
            return self.call("results", "Snapshot", use_dom=True)
        page = previous["results"].artifact["structured_content"]
        if "weather" not in previous:
            return self.call(
                "weather", "Scrape", use_dom=True, url=page["page_url"], window_id=page["window_id"],
            )
        assert "fixture 24 °C, cloudy" in previous["weather"].content, previous["weather"].content
        return AIMessage(content="Fixture observation: 24 °C and cloudy.")

    @staticmethod
    def call(call_id, tool, **args):
        return AIMessage(content="", tool_calls=[{**action("windows", tool, **args), "id": call_id}])


def test_all_upstream_tools_have_mode_aware_policy():
    settings = load_settings(CONFIG, environ=OPT_IN)
    server = next(server for server in settings.mcp_servers if server.key == "windows")
    assert len(UPSTREAM_WINDOWS_TOOLS) == 21 and UPSTREAM_WINDOWS_TOOLS <= set(server.tools)
    for tool, mode in (
        ("FileSystem", "read"),
        ("Process", "list"),
        ("Clipboard", "get"),
        ("Registry", "list"),
    ):
        assert not windows_effect(tool, {"mode": mode})
        assert windows_effect(tool, {"mode": "unexpected"})
    for tool in ("Scroll", "Move"):
        assert windows_effect(tool, {}) and not windows_review(tool, {})
    assert windows_review("Move", {"drag": True})
    assert windows_review("PowerShell", {"command": "Get-Location"})


async def test_host_binds_snapshot_labels_and_rejects_direct_effects():
    desktop, _, tree, server = windows_fixture()
    async with Client(server) as client:
        with pytest.raises(ToolError, match="approved AXIOM dispatch"):
            await client.call_tool("Type", {"text": "example", "loc": [10, 20]})
        snapshot = (await client.call_tool("Snapshot", {})).structured_content
        args = {
            "text": "example",
            "label": 0,
            "snapshot_id": snapshot["snapshot_id"],
            "window_id": snapshot["window_id"],
        }
        tree.interactive_nodes[0].name = "Different control"
        blocked = (
            await client.call_tool(PREPARE_WINDOWS, {"operation": "Type", "arguments": args})
        ).structured_content
        assert blocked["status"] == "unavailable"
        fresh = (await client.call_tool("Snapshot", {})).structured_content
        prepared = (
            await client.call_tool(
                PREPARE_WINDOWS,
                {
                    "operation": "Type",
                    "arguments": {**args, "snapshot_id": fresh["snapshot_id"]},
                },
            )
        ).structured_content
        assert prepared["status"] == "prepared", prepared
        assert prepared["args"] == {"text": "example", "loc": [10, 20]}
        token = {"target_token": prepared["target_token"]}
        assert (await client.call_tool(PREPARE_WINDOWS, token)).structured_content[
            "status"
        ] == "ready"
        assert (await client.call_tool(APPLY_WINDOWS, token)).structured_content[
            "windows_status"
        ] == "executed"
        assert (await client.call_tool(APPLY_WINDOWS, token)).structured_content[
            "windows_status"
        ] == "unavailable"
        assert desktop.actions == [("type", "example", [10, 20], None)]


@pytest.mark.parametrize(
    "outcome", ["approve", "reject", "target changed", "context changed", "lost"]
)
async def test_windows_graph_keeps_review_modes_screenshots_and_receipts(
    tmp_path, monkeypatch, outcome
):
    desktop, guard, _, server = windows_fixture(lost=outcome == "lost")
    reference = guard.observe()["windows"][0]["window_id"]
    monkeypatch.setattr(mcp, "_transport", lambda config, stack: (server, ()))
    settings = replace(load_settings(CONFIG, environ=OPT_IN), data_dir=tmp_path / "data")
    driver = DocumentDriver(
        stages=[
            [action("windows", "FileSystem", mode="list", path="fixture")],
            [action("windows", "Screenshot", display=[1])],
            [action("windows", "Snapshot", use_vision=True)],
            [
                action(
                    "windows",
                    "Type",
                    text="Example",
                    loc=[10, 20],
                    window_id=reference,
                    context=[{"loc": [5, 6], "text": "Fixture context"}],
                )
            ],
        ]
    )
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        chat = await runtime.store.create_chat()
        run_id, token = await request_review(runtime, chat.id, "Type into the fixture editor.")
        review = (await runtime.view(chat.id))["pending_review"]
        (target,) = review["windows_targets"].values()
        assert target["target"] == "Notepad · Text editor" and "target_token" not in str(review)
        assert desktop.actions == [] and not runtime._desktop_lock.locked()
        images = await runtime.store.list_screenshots(chat.id)
        assert {image["window_title"] for image in images} == {
            "Windows display 1",
            "Windows desktop",
        }
        for image in images:
            assert await runtime.store.read_screenshot(chat.id, run_id, image["id"]) == IMAGE
        desktop.active = 700  # Clicking the approval card changes the foreground.
        if outcome == "target changed":
            desktop.signature += 1
        if outcome == "context changed":
            desktop.context_text = "Another conversation"
        decisions = [{"type": "reject" if outcome == "reject" else "approve"}]
        await runtime.decide(run_id, token, decisions)
        await idle(runtime)
        run = await runtime.store.get_run(run_id)
        assert run.status == "completed", run.outcome
        actual = {row["name"]: row["status"] for row in receipts(run)}
        assert actual["mcp-windows_FileSystem"] == actual["mcp-windows_Screenshot"] == "success"
        assert actual["mcp-windows_Snapshot"] == "success"
        if outcome == "reject":
            assert "mcp-windows_Type" not in actual
        else:
            assert (
                actual["mcp-windows_Type"]
                == {
                    "approve": "success",
                    "target changed": "unavailable",
                    "context changed": "unavailable",
                    "lost": "unknown",
                }[outcome]
            )
        if outcome in {"approve", "lost"}:
            assert desktop.actions == [("type", "Example", [10, 20], None)]
            await runtime.decide(run_id, token, decisions)
            assert len(desktop.actions) == 1
        else:
            assert desktop.actions == []


async def test_windows_effects_share_handoff_and_stop_revokes_approval(tmp_path, monkeypatch):
    desktop, _, _, server = windows_fixture()
    desktop.ready = False
    monkeypatch.setattr(mcp, "_transport", lambda config, stack: (server, ()))
    settings = replace(load_settings(CONFIG, environ=OPT_IN), data_dir=tmp_path / "data")
    driver = DocumentDriver(
        stages=[[action("windows", "FileSystem", mode="write", path="scratch", content="fixture")]]
    )
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        first = await runtime.store.create_chat()
        second = await runtime.store.create_chat()
        first_id, first_token = await request_review(runtime, first.id, "Write in the first chat.")
        second_id, second_token = await request_review(
            runtime, second.id, "Write in the second chat."
        )
        assert not runtime._desktop_lock.locked()
        approve = [{"type": "approve"}]
        await runtime.decide(first_id, first_token, approve)
        await asyncio.wait_for(desktop.handoff_started.wait(), timeout=10)
        await runtime.decide(second_id, second_token, approve)
        await asyncio.wait_for(asyncio.shield(runtime._workers[second.id]), timeout=10)
        (blocked,) = receipts(await runtime.store.get_run(second_id))
        assert blocked["status"] == "unavailable" and not blocked["mcp"]["dispatched"]
        stopped = await runtime.stop(first_id)
        assert stopped.status == "interrupted" and not receipts(stopped)
        assert not runtime._desktop_lock.locked()
        desktop.ready = True
        await runtime.resume(first_id)
        await idle(runtime)
        assert (await runtime.store.get_run(first_id)).status == "completed"
        assert not desktop.actions


@pytest.fixture
def windows_settings(tmp_path, monkeypatch):
    def configure(server):
        monkeypatch.setattr(mcp, "_transport", lambda config, stack: (server, ()))
        return replace(load_settings(CONFIG, environ=OPT_IN), data_dir=tmp_path / "data")
    return configure


async def test_one_windows_task_restores_chrome_and_verifies_weather_page(windows_settings):
    desktop, _, _, server = windows_fixture(desktop=ChromeDesktop())
    driver = ChromeWorkflow()
    settings = windows_settings(server)
    async with Runtime.open(settings, model_factory=driver.factory) as runtime, api(runtime, settings) as client:
        assert (await client.get("/api/v1/workspace")).json()["windows_tasks"] is True
        chat = await runtime.store.create_chat()
        response = await client.post(
            f"/api/v1/chats/{chat.id}/messages",
            json={
                "text": "In Chrome, search for Bangalore weather and report it.",
                "model_key": "flash", "submission_id": "weather-task", "windows_task": True,
            },
        )
        assert response.status_code == 202, response.text
        await idle(runtime)
        (run,) = await runtime.store.list_runs(chat.id)
        assert run.status == "completed", run.outcome
        assert run.selection["windows_task"] is True and "pending_review" not in run.outcome
        assert not runtime._desktop_lock.locked()
        assert desktop.actions == [
            ("focus", desktop.target.handle),
            ("type", "bangalore weather update", [10, 20], None),
        ]
        results = {message.tool_call_id: message for message in await native_results(runtime, run)}
        assert results["restore"].artifact["axiom_mcp"]["status"] == "verified"
        assert results["controls"].artifact["axiom_mcp"]["truncated"]
        assert results["weather"].artifact["structured_content"]["page_url"] == desktop.SEARCH_URL
        assert any("Current Windows tools:" in str(message.content) for message in driver.calls[0].messages)
        assert "mcp-windows_Registry" not in str(driver.calls[0].messages[0].content)


async def test_dom_extraction_rejects_wrong_page_and_background_window():
    desktop, guard, _, server = windows_fixture(desktop=ChromeDesktop())
    desktop.active = desktop.target.handle
    desktop.submit_search()
    windows = guard.observe()["windows"]
    async with Client(server) as client:
        for reference, address in (
            (windows[0]["window_id"], "https://www.example.com/search?q=somewhere+else"),
            (windows[1]["window_id"], desktop.SEARCH_URL),
        ):
            result = await client.call_tool(
                "Scrape", {"url": address, "window_id": reference, "use_dom": True}
            )
            assert result.structured_content["windows_status"] == "unavailable"
            assert "page_url" not in result.structured_content


@pytest.mark.parametrize("windows_task", [False, True])
async def test_missing_type_target_is_a_tool_error_before_review(windows_settings, windows_task):
    desktop, guard, _, server = windows_fixture()
    reference = guard.observe()["windows"][0]["window_id"]
    driver = DocumentDriver(stages=[
        [action("windows", "Type", text="Example", window_id=reference, press_enter=True)],
        [action("windows", "Type", text="Example", loc=[10, 20], window_id=reference)],
    ])
    async with Runtime.open(windows_settings(server), model_factory=driver.factory) as runtime:
        chat = await runtime.store.create_chat()
        run = await runtime.submit(chat.id, "Type Example.", "flash", "type-task", windows_task=windows_task)
        await idle(runtime)
        if not windows_task:
            review = (await runtime.view(chat.id))["pending_review"]
            assert review["can_decide"] and not review["disabled_reason"], review
            await runtime.decide(run.id, review["review_token"], [{"type": "approve"}])
            await idle(runtime)
        saved = await runtime.store.get_run(run.id)
        assert saved.status == "completed", saved.outcome
        rejected, entered = receipts(saved)
        assert rejected["mcp"]["stage"] == "preflight" and not rejected["mcp"]["dispatched"]
        assert "needs loc or a label" in rejected["text"] and entered["status"] == "success"
        assert desktop.actions == [("type", "Example", [10, 20], None)]


@pytest.mark.parametrize("decision", ["approve", "reject"])
async def test_windows_task_uses_reviewed_hwnd_and_leaves_shell_in_review(windows_settings, decision):
    desktop, guard, _, server = windows_fixture(desktop=ChromeDesktop())
    reference = guard.observe()["windows"][0]["window_id"]
    driver = DocumentDriver(stages=[
        [action("windows", "App", mode="resize", window_id=reference,
                window_loc=[-1280, 0], window_size=[640, 720])],
        [action("windows", "Shortcut", shortcut="Ctrl+l", window_id=reference)],
        [action("windows", "Move", loc=[-960, 400])],
        [action("windows", "PowerShell", command="Get-Location")],
        [action("windows", "Move", loc=[-920, 380])],
    ])
    async with Runtime.open(windows_settings(server), model_factory=driver.factory) as runtime:
        chat = await runtime.store.create_chat()
        run = await runtime.submit(chat.id, "Place Chrome and check the shell.", "flash", "place", windows_task=True)
        await idle(runtime)
        pending = (await runtime.view(chat.id))["pending_review"]
        (review,) = pending["interrupts"][0]["action_requests"]
        assert review["name"] == "mcp-windows_PowerShell" and not runtime._desktop_lock.locked()
        assert desktop.placements == [(desktop.target.handle, (-1280, 0, 640, 720))]
        assert desktop.actions == [("focus", desktop.target.handle),
                                   ("shortcut", desktop.target.handle, "Ctrl+l")]
        assert desktop.pointer == (-960, 400)
        await runtime.decide(run.id, pending["review_token"], [{"type": decision}])
        await idle(runtime)
        saved = await runtime.store.get_run(run.id)
        assert saved.status == "completed", saved.outcome
        place, _, move, *rest, second_move = receipts(saved)
        assert place["status"] == move["status"] == "verified"
        assert second_move["status"] == "verified" and desktop.pointer == (-920, 380)
        if decision == "approve":
            (shell,) = rest
            assert shell["status"] == "failed" and shell["mcp"]["stage"] == "effect"
            assert desktop.actions[-1] == ("shell", "Get-Location")
        else:
            assert not rest and all(entry[0] != "shell" for entry in desktop.actions)


async def test_windows_task_blocks_blind_retry_after_lost_reply(windows_settings):
    desktop, guard, _, server = windows_fixture(lost=True)
    reference = guard.observe()["windows"][0]["window_id"]
    enter = action("windows", "Type", text="One effect", loc=[10, 20], window_id=reference)
    driver = DocumentDriver(stages=[[enter], [enter], [action("windows", "Snapshot")]])
    async with Runtime.open(windows_settings(server), model_factory=driver.factory) as runtime:
        chat = await runtime.store.create_chat()
        run = await runtime.submit(chat.id, "Type once.", "flash", "lost", windows_task=True)
        await idle(runtime)
        saved = await runtime.store.get_run(run.id)
        assert saved.status == "completed", saved.outcome
        uncertain, blocked, observed = receipts(saved)
        assert uncertain["status"] == "unknown" and uncertain["mcp"]["dispatched"]
        assert blocked["mcp"]["stage"] == "observation" and not blocked["mcp"]["dispatched"]
        assert observed["status"] == "success"
        assert desktop.actions == [("type", "One effect", [10, 20], None)]


@pytest.mark.parametrize("interrupt", ["takeover", "lock", "stop"])
async def test_windows_task_excludes_other_chats_and_stops_on_handoff(windows_settings, interrupt):
    desktop, guard, _, server = windows_fixture()
    reference = guard.observe()["windows"][0]["window_id"]
    first_sent, continue_first = asyncio.Event(), asyncio.Event()

    class PausedWorkflow(Driver):
        def answer(self, call):
            if not any(isinstance(message, ToolMessage) and message.tool_call_id == call.text
                       for message in call.messages):
                return ChromeWorkflow.call(call.text, "Type", text=call.text, loc=[10, 20], window_id=reference)
            if call.text == "first" and not any(
                isinstance(message, ToolMessage) and message.tool_call_id == "next"
                for message in call.messages
            ):
                return ChromeWorkflow.call("next", "Type", text="next", loc=[10, 20], window_id=reference)
            return AIMessage(content="Done.")

    original = mcp.MCPRun._windows_task_ready

    async def ready(self, call_id):
        if call_id == "next":
            first_sent.set()
            await continue_first.wait()
        await original(self, call_id)

    # Pause between effects while AXIOM owns the task reservation and Windows owns no lease.
    settings = windows_settings(server)
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(mcp.MCPRun, "_windows_task_ready", ready)
        async with Runtime.open(settings, model_factory=PausedWorkflow().factory) as runtime:
            first, second = await runtime.store.create_chat(), await runtime.store.create_chat()
            run = await runtime.submit(first.id, "first", "flash", "first", windows_task=True)
            try:
                await asyncio.wait_for(first_sent.wait(), timeout=15)
                assert runtime._desktop_lock.locked() and not desktop.owned
                sibling = await runtime.submit(second.id, "second", "flash", "second", windows_task=True)
                await asyncio.wait_for(asyncio.shield(runtime._workers[second.id]), timeout=15)
                (blocked,) = receipts(await runtime.store.get_run(sibling.id))
                assert blocked["mcp"]["stage"] == "ownership" and not blocked["mcp"]["dispatched"]
                if interrupt == "stop":
                    assert (await runtime.stop(run.id)).status == "interrupted"
                elif interrupt == "takeover":
                    desktop.physical_input += 1
                else:
                    desktop.epoch += 1
            finally:
                continue_first.set()
            await idle(runtime)
            if interrupt != "stop":
                _, blocked = receipts(await runtime.store.get_run(run.id))
                assert blocked["mcp"]["stage"] == "ownership" and not blocked["mcp"]["dispatched"]
            assert not runtime._desktop_lock.locked()
            assert desktop.actions == [("type", "first", [10, 20], None)]


async def test_windows_task_notepad_and_black_frame(windows_settings):
    with io.BytesIO() as output:
        PillowImage.new("RGB", (32, 32)).save(output, format="PNG")
        desktop, guard, _, server = windows_fixture(screenshot_png=output.getvalue())
    reference = guard.observe()["windows"][0]["window_id"]
    text = "The river keeps its own time."
    driver = DocumentDriver(stages=[
        [{"name": OPEN_NOTEPAD, "args": {}}],
        [{"name": TYPE_NOTEPAD, "args": {"window_id": reference, "text": text}}],
        [action("windows", "Screenshot", display=[1])],
    ])
    async with Runtime.open(windows_settings(server), model_factory=driver.factory) as runtime:
        chat = await runtime.store.create_chat()
        run = await runtime.submit(chat.id, "Write in Notepad.", "flash", "notepad", windows_task=True)
        await idle(runtime)
        saved = await runtime.store.get_run(run.id)
        assert saved.status == "completed", saved.outcome
        launch, write, screenshot = receipts(saved)
        assert launch["status"] == write["status"] == "verified"
        assert "all-black frame" in screenshot["text"]
        assert desktop.writes == [(desktop.control.handle, text)]
        assert not await runtime.store.list_screenshots(chat.id)
