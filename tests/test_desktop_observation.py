"""Desktop acceptance through AXIOM's native graph using a simulated Windows desktop."""

from __future__ import annotations

import asyncio
import base64
import hashlib
from dataclasses import replace

import aiosqlite
import pytest
from fastmcp import FastMCP
from test_api import api
from test_browser_observation import PNG, screenshot_url
from test_mcp_integration import action, native_results, receipts
from test_runtime import idle
from test_tool_lifecycle import DocumentDriver
from test_windows_mcp import CONFIG, OPT_IN

from axiom import mcp
from axiom.config import load_settings
from axiom.desktop import (
    INSERT_NOTEPAD,
    INSPECT_NOTEPAD,
    OBSERVE_WINDOWS,
    OPEN_NOTEPAD,
    TYPE_NOTEPAD,
    WINDOW_SCREENSHOT,
    DesktopError,
    DesktopGuard,
    Editor,
    Window,
)
from axiom.runtime import Runtime
from axiom.storage import ConflictError, Store
from axiom.windows_desktop_host import register_desktop_tools

LINE = "AXIOM desktop acceptance"
TITLE = "Untitled - Notepad"
IMAGE = base64.b64decode(PNG)
POEM = """At dawn the rain releases every stone
From darkness, and the garden takes a breath.
The snail, who carries all it has, moves on
Across the gate still beaded with the night.

A heron stands where river water slows.
Below its feet the little silver fish
Find shade among the reeds. The willow lets
Its narrow leaves describe the passing wind.

By noon the clouds have pulled apart, and light
Makes rivers of the paths we used to know.
The air smells faintly of the broken stems
Where someone left the garden gate ajar.

And when the hill grows quiet once again,
The moths unfold and lift into the blue."""


class DesktopFixture:
    def __init__(self):
        self.target = Window(100, 200, 300, r"C:\Windows\System32\notepad.exe", TITLE, "Notepad")
        self.control = Editor(400, "RichEditD2DPT", (7, 8))
        self.active = self.target.handle
        self.focus = self.control.handle
        self.text = ""
        self.writes = []
        self.change_during_capture = False
        self.visible = True
        self.epoch = 0
        self.takeover = False
        self.launches = 0

    def session_stamp(self):
        return self.epoch

    def window(self, handle):
        return self.target if self.visible and handle == self.target.handle else None

    def windows(self, foreground):
        return [self.target] if self.visible else []

    def foreground(self):
        return self.active

    def is_notepad(self, window):
        return window.app == "notepad.exe"

    def editor(self, window):
        return self.control

    def focused(self, window, editor):
        return not self.takeover and window == self.active and editor == self.focus

    focus_editor = focused

    def handoff_ready(self, window, editor):
        return self.focused(window, editor)

    def read(self, handle):
        assert handle == self.control.handle
        return self.text

    def insert(self, window, editor, text, epoch, expires_at):
        assert self.focused(window, editor) and self.epoch == epoch
        self.writes.append((editor, text))
        self.text = text.replace("\n", "\r\n")

    def launch_notepad(self):
        self.launches += 1
        self.visible = True

    def capture(self, handle):
        assert handle == self.target.handle
        if self.change_during_capture:
            self.active = 0
        return IMAGE


def test_open_notepad_creates_an_untitled_tab_beside_a_named_document(monkeypatch):
    desktop = DesktopFixture()
    desktop.target = replace(desktop.target, title="*requirements.txt - Notepad")
    guard = DesktopGuard(desktop)
    reference = guard.observe()["windows"][0]["window_id"]
    with pytest.raises(DesktopError, match="untitled scratch"):
        guard.review(reference, LINE)

    def new_tab(window):
        assert desktop.target == window
        desktop.target = replace(window, title=TITLE)
        desktop.control = replace(desktop.control, tab=(7, 9))
        return True

    monkeypatch.setattr(desktop, "new_notepad_tab", new_tab, raising=False)
    opened = guard.open_notepad()
    assert opened["status"] == "verified" and opened["window_id"] != reference
    assert desktop.launches == 0 and desktop.writes == []


def desktop_settings(tmp_path, monkeypatch, guard, run_on_host=None):
    async def run(operation, *args):
        return operation(*args)

    server = FastMCP("Windows desktop fixture")
    register_desktop_tools(server, guard, run_on_host or run)
    monkeypatch.setattr(mcp, "_transport", lambda config, stack: (server, ()))
    return replace(load_settings(CONFIG, environ=OPT_IN), data_dir=tmp_path / "data")


def type_text(reference, text=LINE):
    return {"name": TYPE_NOTEPAD, "args": {"window_id": reference, "text": text}}


async def request_review(runtime, chat_id, prompt):
    run = await runtime.submit(chat_id, prompt, "pro", prompt)
    await idle(runtime)
    review = (await runtime.view(chat_id))["pending_review"]
    assert review and review["can_decide"], review
    return run.id, review["review_token"]


@pytest.mark.parametrize(
    "change", ["process", "tab", "nonempty", "control", "text", "restart", "unlock", "takeover"]
)
def test_guard_refuses_changed_review_target(change):
    desktop = DesktopFixture()
    guard = DesktopGuard(desktop)
    reference = guard.observe()["windows"][0]["window_id"]
    token = guard.review(reference, LINE)["target_token"]
    assert guard.handoff(reference, LINE, token)["status"] == "ready"
    text = LINE
    if change == "process":
        desktop.target = replace(desktop.target, started=301)
    elif change == "tab":
        desktop.control = replace(desktop.control, tab=(7, 9))
    elif change == "nonempty":
        desktop.text = "User's new text"
    elif change == "control":
        desktop.focus = 500
    elif change == "text":
        text = "Different text"
    elif change == "restart":
        guard = DesktopGuard(desktop)
    elif change == "unlock":
        desktop.epoch = None
        with pytest.raises(DesktopError, match="locked"):
            guard.observe()
        desktop.epoch = 1
        assert guard.observe()["windows"][0]["window_id"] != reference
    elif change == "takeover":
        desktop.takeover = True
    assert guard.insert(reference, text, token)["status"] == "unavailable"
    assert desktop.writes == []


def test_host_handoff_is_exclusive_short_lived_and_single_use(monkeypatch):
    desktop = DesktopFixture()
    guard = DesktopGuard(desktop)
    reference = guard.observe()["windows"][0]["window_id"]
    first = guard.review(reference, LINE)["target_token"]
    second = guard.review(reference, LINE)["target_token"]
    assert first != second
    assert guard.insert(reference, LINE, first)["status"] == "unavailable"
    assert guard.handoff(reference, LINE, first)["status"] == "ready"
    assert guard.handoff(reference, LINE, second)["status"] == "waiting"
    monkeypatch.setattr("axiom.desktop.DISPATCH_SECONDS", 0)
    guard.cancel(first)
    assert guard.handoff(reference, LINE, second)["status"] == "ready"
    assert guard.insert(reference, LINE, second)["status"] == "unavailable"
    assert guard.insert(reference, LINE, first)["status"] == "unavailable"
    assert desktop.writes == []


def test_guard_discards_capture_when_foreground_changes():
    desktop = DesktopFixture()
    guard = DesktopGuard(desktop)
    reference = guard.observe()["windows"][0]["window_id"]
    desktop.change_during_capture = True
    with pytest.raises(DesktopError, match="changed during capture"):
        guard.capture(reference)


@pytest.mark.parametrize("outcome", ["approve", "reject", "focus changed", "unknown"])
async def test_desktop_review_and_chat_screenshot(tmp_path, monkeypatch, outcome):
    desktop = DesktopFixture()
    guard = DesktopGuard(desktop)
    reference = guard.observe()["windows"][0]["window_id"]

    async def run(operation, *args):
        result = operation(*args)
        if outcome == "unknown" and operation == guard.insert:
            raise ConnectionError("Fixture lost the MCP reply after input.")
        return result

    monkeypatch.setattr(mcp, "HANDOFF_SECONDS", 0)
    settings = desktop_settings(tmp_path, monkeypatch, guard, run)
    driver = DocumentDriver(
        stages=[
            [action("windows", OBSERVE_WINDOWS)],
            [{"name": WINDOW_SCREENSHOT, "args": {"window_id": reference}}],
            [
                action(
                    "windows", INSERT_NOTEPAD, window_id=reference, text=LINE, target_token="a" * 64
                )
            ],
            [type_text(reference)],
        ]
    )
    if outcome == "unknown":
        driver.stages.append(
            [action("windows", INSPECT_NOTEPAD, window_id=reference, expected_text=LINE)]
        )
    async with (
        Runtime.open(settings, model_factory=driver.factory) as runtime,
        api(runtime, settings) as client,
    ):
        chat = await runtime.store.create_chat()
        sibling = await runtime.store.create_chat()
        run = await runtime.submit(chat.id, "Use the fixture Notepad.", "pro", "desktop")
        await idle(runtime)
        paused = await runtime.store.get_run(run.id)
        assert paused.status == "paused", paused.outcome
        assert desktop.writes == []
        entry = next(row for row in receipts(paused) if row["name"] == "mcp-windows_InsertNotepad")
        assert entry["status"] == "unavailable" and not entry["mcp"]["dispatched"]

        snapshot = (await client.get(f"/api/v1/chats/{chat.id}")).json()
        review = snapshot["pending_review"]
        assert review["can_decide"] and review["can_reject"], review.get("disabled_reason")
        assert review["desktop_target"] == {
            "app": "Notepad",
            "window_title": TITLE,
            "control": "RichEditD2DPT",
            "handoff_seconds": 0,
        }
        (request,) = review["interrupts"][0]["action_requests"]
        assert request["args"] == {"window_id": reference, "text": LINE}
        assert review["interrupts"][0]["review_configs"][0]["allowed_decisions"] == [
            "approve",
            "reject",
        ]
        assert "target_token" not in str(review)
        (artifact,) = snapshot["runs"][0]["screenshots"]
        assert artifact["window_title"] == TITLE and "page_url" not in artifact
        assert artifact["digest"] == hashlib.sha256(IMAGE).hexdigest()
        response = await client.get(screenshot_url(chat.id, run.id, artifact["id"]))
        assert response.status_code == 200 and response.content == IMAGE
        assert (
            await client.get(screenshot_url(sibling.id, run.id, artifact["id"]))
        ).status_code == 404

        if outcome == "focus changed":
            desktop.active = 500
        decision = [{"type": "reject" if outcome == "reject" else "approve"}]
        await runtime.decide(run.id, review["review_token"], decision)
        await idle(runtime)
        saved = await runtime.store.get_run(run.id)
        assert saved.status == "completed", saved.outcome
        expected = [(desktop.control.handle, LINE)] if outcome in {"approve", "unknown"} else []
        assert desktop.writes == expected
        if outcome != "reject":
            entry = next(row for row in receipts(saved) if row["name"] == TYPE_NOTEPAD)
            assert (
                entry["status"]
                == {
                    "approve": "verified",
                    "unknown": "unknown",
                    "focus changed": "unavailable",
                }[outcome]
            )
        if outcome == "approve":
            observed = next(
                msg for msg in await native_results(runtime, saved) if msg.name == TYPE_NOTEPAD
            )
            assert observed.artifact["structured_content"]["observed_text"] == LINE
        if outcome == "unknown":
            observed = next(
                msg
                for msg in await native_results(runtime, saved)
                if msg.name.endswith(INSPECT_NOTEPAD)
            )
            assert observed.artifact["structured_content"]["content_state"] == "matches"
            with pytest.raises(DesktopError, match="must be blank"):
                guard.review(reference, LINE)
            await runtime.decide(run.id, review["review_token"], decision)
            assert desktop.writes == expected


async def test_open_notepad_and_verify_a_multiline_poem(tmp_path, monkeypatch):
    desktop = DesktopFixture()
    guard = DesktopGuard(desktop)
    reference = guard.observe()["windows"][0]["window_id"]
    desktop.visible = False
    settings = desktop_settings(tmp_path, monkeypatch, guard)

    def restore_editor(window, control):
        desktop.active = window
        desktop.focus = control
        return desktop.focused(window, control)

    monkeypatch.setattr(desktop, "focus_editor", restore_editor)
    monkeypatch.setattr(desktop, "handoff_ready", lambda window, control: True)
    driver = DocumentDriver(
        stages=[[{"name": OPEN_NOTEPAD, "args": {}}], [type_text(reference, POEM)]]
    )
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        chat = await runtime.store.create_chat()
        run_id, token = await request_review(
            runtime, chat.id, "Open Notepad and write a nature poem."
        )
        assert desktop.launches == 1 and not desktop.writes
        assert not runtime._desktop_lock.locked()
        paused = await runtime.store.get_run(run_id)
        (opened,) = await native_results(runtime, paused)
        assert opened.artifact["structured_content"]["window_id"] == reference
        desktop.active = 500
        await runtime.decide(run_id, token, [{"type": "approve"}])
        await idle(runtime)
        saved = await runtime.store.get_run(run_id)
        assert saved.status == "completed", saved.outcome
        typed = next(
            msg for msg in await native_results(runtime, saved) if msg.name == TYPE_NOTEPAD
        )
        assert typed.artifact["structured_content"]["observed_text"] == POEM
        assert typed.artifact["structured_content"]["word_count"] == len(POEM.split()) >= 100
        assert desktop.writes == [(desktop.control.handle, POEM)]


async def test_pending_reviews_release_the_desktop_and_chats_cannot_share_a_handoff(
    tmp_path, monkeypatch
):
    desktop = DesktopFixture()
    guard = DesktopGuard(desktop)
    reference = guard.observe()["windows"][0]["window_id"]
    entered, release = asyncio.Event(), asyncio.Event()

    async def run(operation, *args):
        if operation == guard.handoff:
            entered.set()
            await release.wait()
        return operation(*args)

    settings = desktop_settings(tmp_path, monkeypatch, guard, run)
    driver = DocumentDriver(stages=[[type_text(reference)]])
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        first = await runtime.store.create_chat()
        second = await runtime.store.create_chat()
        first_id, first_token = await request_review(runtime, first.id, "Review the first input.")
        assert not runtime._desktop_lock.locked()
        second_id, second_token = await request_review(
            runtime, second.id, "Review the second input."
        )
        await runtime.decide(first_id, first_token, [{"type": "approve"}])
        try:
            await asyncio.wait_for(entered.wait(), timeout=10)
            assert runtime._desktop_lock.locked() and desktop.writes == []
            await runtime.decide(second_id, second_token, [{"type": "approve"}])
            await asyncio.wait_for(asyncio.shield(runtime._workers[second.id]), timeout=10)
            (blocked,) = receipts(await runtime.store.get_run(second_id))
            assert blocked["status"] == "unavailable" and not blocked["mcp"]["dispatched"]
        finally:
            release.set()
        await idle(runtime)
        assert desktop.writes == [(desktop.control.handle, LINE)]
        assert not runtime._desktop_lock.locked()


@pytest.mark.parametrize("after_dispatch", [False, True])
async def test_stop_revokes_input_releases_handoff_and_does_not_replay(
    tmp_path, monkeypatch, after_dispatch
):
    desktop = DesktopFixture()
    guard = DesktopGuard(desktop)
    reference = guard.observe()["windows"][0]["window_id"]
    entered, release = asyncio.Event(), asyncio.Event()
    delayed = guard.insert if after_dispatch else guard.handoff
    waiting = []

    async def run(operation, *args):
        if operation == delayed:
            waiting.append(args)
            entered.set()
            await release.wait()
        return operation(*args)

    settings = desktop_settings(tmp_path, monkeypatch, guard, run)
    driver = DocumentDriver(stages=[[type_text(reference)]])
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        chat = await runtime.store.create_chat()
        run_id, token = await request_review(runtime, chat.id, "Review the interrupted input.")
        await runtime.decide(run_id, token, [{"type": "approve"}])
        try:
            await asyncio.wait_for(entered.wait(), timeout=10)
            stopped = await asyncio.wait_for(runtime.stop(run_id), timeout=10)
            assert stopped.status == "interrupted"
            if after_dispatch:
                (entry,) = receipts(stopped)
                assert entry["status"] == "unknown" and entry["mcp"]["dispatched"]
            else:
                assert not receipts(stopped)
            with pytest.raises(DesktopError, match="was stopped"):
                guard.handoff(*waiting[0])
            assert guard.insert(*waiting[0])["status"] == "unavailable"
            assert not runtime._desktop_lock.locked()
        finally:
            release.set()
        await runtime.resume(run_id)
        await idle(runtime)
        saved = await runtime.store.get_run(run_id)
        assert saved.status == "completed", saved.outcome
        assert desktop.writes == [] and len(waiting) == 1


@pytest.mark.parametrize("restart", [False, True])
async def test_stopped_or_restarted_pending_approval_can_only_be_rejected(
    tmp_path, monkeypatch, restart
):
    desktop = DesktopFixture()
    guard = DesktopGuard(desktop)
    reference = guard.observe()["windows"][0]["window_id"]
    settings = desktop_settings(tmp_path, monkeypatch, guard)
    driver = DocumentDriver(stages=[[type_text(reference)]])

    async def reject_stale(runtime, chat_id, run_id, token, reason):
        review = (await runtime.view(chat_id))["pending_review"]
        assert review["can_reject"] and not review["can_decide"]
        assert reason in review["disabled_reason"]
        with pytest.raises(ConflictError, match=reason):
            await runtime.decide(run_id, token, [{"type": "approve"}])
        await runtime.decide(run_id, token, [{"type": "reject"}])
        await idle(runtime)
        assert (await runtime.store.get_run(run_id)).status == "completed"

    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        chat = await runtime.store.create_chat()
        run_id, token = await request_review(runtime, chat.id, "Review the pending input.")
        if not restart:
            await runtime.stop(run_id)
            await reject_stale(runtime, chat.id, run_id, token, "stopped")
    if restart:
        async with Runtime.open(settings, model_factory=driver.factory) as runtime:
            await reject_stale(runtime, chat.id, run_id, token, "restarted")
    assert desktop.writes == []


async def test_restart_keeps_an_unconfirmed_dispatch_unknown_without_repeating_it(
    tmp_path, monkeypatch
):
    desktop = DesktopFixture()
    guard = DesktopGuard(desktop)
    reference = guard.observe()["windows"][0]["window_id"]
    written, release = asyncio.Event(), asyncio.Event()

    async def run(operation, *args):
        result = operation(*args)
        if operation == guard.insert:
            written.set()
            await release.wait()
        return result

    settings = desktop_settings(tmp_path, monkeypatch, guard, run)
    driver = DocumentDriver(stages=[[type_text(reference)]])
    try:
        async with Runtime.open(settings, model_factory=driver.factory) as runtime:
            chat = await runtime.store.create_chat()
            run_id, token = await request_review(
                runtime, chat.id, "Review the input before restart."
            )
            await runtime.decide(run_id, token, [{"type": "approve"}])
            await asyncio.wait_for(written.wait(), timeout=10)
    finally:
        release.set()

    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        stopped = await runtime.store.get_run(run_id)
        assert stopped.status == "interrupted"
        (entry,) = receipts(stopped)
        assert entry["status"] == "unknown" and entry["mcp"]["dispatched"]
        await runtime.resume(run_id)
        await idle(runtime)
        saved = await runtime.store.get_run(run_id)
        assert saved.status == "completed", saved.outcome
        (entry,) = receipts(saved)
        assert entry["status"] == "unknown" and entry["mcp"]["replayed"]
    assert desktop.writes == [(desktop.control.handle, LINE)]


async def test_v6_screenshot_keeps_its_page_after_desktop_schema_migration(tmp_path):
    path = tmp_path / "axiom.sqlite3"
    store = await Store.open(path)
    try:
        chat = await store.create_chat()
        run, _ = await store.submit(chat.id, "screenshot", "fixture", {})
        run = await store.set_status(run.id, "running")
        artifact = await store.save_screenshot(
            run, "before", IMAGE, page_url="http://preview:8080/"
        )
    finally:
        await store.close()
    async with aiosqlite.connect(path) as connection:
        await connection.execute("ALTER TABLE axiom_browser_screenshots DROP COLUMN window_title")
        await connection.execute("UPDATE axiom_schema_version SET version=6")
        await connection.commit()
    store = await Store.open(path)
    try:
        assert await store.list_screenshots(chat.id) == [artifact]
        assert await store.read_screenshot(chat.id, run.id, artifact["id"]) == IMAGE
    finally:
        await store.close()
