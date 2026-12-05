"""React API checks with local fixtures and a real native review checkpoint."""

from __future__ import annotations

import asyncio
import json
from contextlib import aclosing, contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from langchain_core.messages import AIMessage, ToolMessage
from test_runtime import Driver, idle

from axiom.api import _events, register_api
from axiom.app import create_app
from axiom.config import ProjectMount, load_settings
from axiom.runtime import Runtime
from axiom.windows_files import WindowsFiles

ORIGIN = "http://127.0.0.1:7860"
API = "/api/v1"


@pytest.fixture
def settings(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    return replace(
        load_settings(Path(__file__).resolve().parents[1] / "config.toml", environ={}),
        data_dir=tmp_path / "data",
        project_mounts=(ProjectMount("fixture", str(root), root.as_posix()),),
    )


def api(runtime, settings) -> AsyncClient:
    app = FastAPI()
    app.state.runtime = runtime
    register_api(app, settings)
    return AsyncClient(transport=ASGITransport(app=app), base_url=ORIGIN)


async def test_react_bundle_and_json_api_share_the_app_lifespan(settings, tmp_path):
    bundle = tmp_path / "dist"
    assets = bundle / "assets"
    assets.mkdir(parents=True)
    (bundle / "index.html").write_text("<main>AXIOM React</main>", encoding="utf-8")
    (assets / "fixture.js").write_text("export {};", encoding="utf-8")
    app = create_app(settings, frontend_dir=bundle)
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url=ORIGIN) as client,
    ):
        index = await client.get("/?chat=durable-id")
        assert index.status_code == 200 and "AXIOM React" in index.text
        assert index.headers["cache-control"] == "no-store"
        assert (await client.get("/assets/fixture.js")).text == "export {};"
        assert (await client.get(f"{API}/workspace")).json()["projects"] == []
        assert (await client.get("/healthz")).status_code == 200


class ReviewDriver(Driver):
    def answer(self, call):
        if any(
            isinstance(message, ToolMessage) and message.tool_call_id == "http-save"
            for message in call.messages
        ):
            return AIMessage(content="The review result is recorded.")
        return AIMessage(
            content="",
            tool_calls=[
                {
                    "name": "save_document",
                    "id": "http-save",
                    "args": {"path": "note.md", "content": "Original draft", "bind_reference": True},
                }
            ],
        )


async def test_review_api_uses_the_exact_sdk_interrupt_and_hides_internal_records(settings):
    driver = ReviewDriver()
    async with (
        Runtime.open(settings, model_factory=driver.factory) as runtime,
        api(runtime, settings) as client,
    ):
        project = (await client.post(f"{API}/projects", json={"name": "Review"})).json()
        binding = await client.patch(
            f"{API}/projects/{project['id']}/workspace",
            json={"mount_id": "fixture", "mode": "review", "expected_revision": 0},
        )
        assert binding.status_code == 200 and binding.json()["revision"] == 1
        chat = (
            await client.post(f"{API}/chats", json={"project_id": project["id"], "title": "Save"})
        ).json()
        other = (await client.post(f"{API}/chats", json={"title": "Other"})).json()
        route = f"{API}/chats/{chat['id']}"
        command = {"text": "Save a note", "model_key": "flash", "submission_id": "http-submit"}
        accepted = await client.post(f"{route}/messages", json=command)
        assert accepted.status_code == 202
        run_id = accepted.json()["run_id"]
        await idle(runtime)

        snapshot = (await client.get(route)).json()
        assert snapshot["chat"] == chat
        assert snapshot["active_run_id"] is None
        review = snapshot["pending_review"]
        assert review["run_id"] == run_id and review["can_decide"]
        assert {"thread_id", "checkpoint_id"}.isdisjoint(review)
        interrupt = review["interrupts"][0]
        action = interrupt["action_requests"][0]
        assert action["args"]["content"] == "Original draft"
        root = Path(settings.project_mounts[0].host_path)
        assert not (root / "note.md").exists()
        decision = {
            "review_token": review["review_token"],
            "decision_id": "http-review",
            "decisions": {
                interrupt["id"]: {
                    "decisions": [
                        {
                            "type": "edit",
                            "edited_action": {
                                "name": action["name"],
                                "args": {**action["args"], "content": "Edited draft"},
                            },
                        }
                    ]
                }
            },
        }
        wrong_chat = await client.post(
            f"{API}/chats/{other['id']}/runs/{run_id}/decisions", json=decision
        )
        assert wrong_chat.status_code == 404
        endpoint = f"{route}/runs/{run_id}/decisions"
        stale = await client.post(endpoint, json={**decision, "review_token": "stale"})
        assert stale.status_code == 409
        assert not (root / "note.md").exists()
        assert (await client.post(endpoint, json=decision)).status_code == 200
        await idle(runtime)
        assert (root / "note.md").read_text(encoding="utf-8") == "Edited draft"
        assert (await client.post(endpoint, json=decision)).json() == {
            "run_id": run_id,
            "status": "completed",
        }
        outcome = (await client.get(route)).json()["runs"][0]["outcome"]
        assert "review_decision" not in outcome
        assert outcome["workspace_effects"][0]["status"] == "bound"
        receipt = outcome["workspace_effects"][0]["receipt"]
        assert receipt["reference_revision"] == 1
        assert "identity" not in receipt


async def test_api_checks_local_origin_and_json_before_mutating(settings):
    async with Runtime.open(settings) as runtime, api(runtime, settings) as client:
        endpoint = f"{API}/chats"
        remote = await client.post(endpoint, json={}, headers={"Origin": "https://other.example"})
        assert remote.status_code == 403
        rebound = await client.get(f"{API}/workspace", headers={"Host": "other.example:7860"})
        assert rebound.status_code == 403
        form = await client.post(endpoint, data={"title": "Browser form"}, headers={"Origin": ORIGIN})
        assert form.status_code == 415
        assert (await client.get(endpoint)).json() == []
        created = await client.post(endpoint, json={"title": "Disposable"}, headers={"Origin": ORIGIN})
        assert created.status_code == 201
        chat_id = created.json()["id"]
        route = f"{endpoint}/{chat_id}"
        denied = await client.delete(route, headers={"Sec-Fetch-Site": "cross-site"})
        assert denied.status_code == 403
        assert (await client.get(route)).status_code == 200
        assert (await client.delete(route, headers={"Origin": ORIGIN})).status_code == 204
        assert (await client.get(route)).status_code == 404
        assert (await client.delete(route, headers={"Origin": ORIGIN})).status_code == 204


async def test_delete_project_cascades_chat_routes_and_retries_safely(settings):
    async with Runtime.open(settings) as runtime, api(runtime, settings) as client:
        project = await runtime.store.create_project("Disposable project")
        first = await runtime.store.create_chat(project.id, "First project chat")
        second = await runtime.store.create_chat(project.id, "Second project chat")
        personal = await runtime.store.create_chat(None, "Personal chat")
        route = f"{API}/projects/{project.id}"
        denied = await client.delete(route, headers={"Sec-Fetch-Site": "cross-site"})
        assert denied.status_code == 403
        assert (await client.delete(route, headers={"Origin": ORIGIN})).status_code == 204
        assert (await client.delete(route, headers={"Origin": ORIGIN})).status_code == 204
        assert (await client.get(f"{API}/workspace")).json()["projects"] == []
        assert (await client.get(f"{route}/workspace")).status_code == 404
        for chat in (first, second):
            assert (await client.get(f"{API}/chats/{chat.id}")).status_code == 404
        assert (await client.get(f"{API}/chats/{personal.id}")).status_code == 200


async def test_project_folder_browse_create_and_rebind(settings):
    root = Path(settings.project_mounts[0].host_path)
    child = root / "Heaven Paw"
    child.mkdir()
    (child / "docs").mkdir()
    (root / "ordinary.txt").touch()
    async with Runtime.open(settings) as runtime, api(runtime, settings) as client:
        folders = f"{API}/folders"
        params = {"mount_id": "fixture"}
        top = (await client.get(folders, params=params)).json()
        assert top["parent"] is None
        assert top["directories"] == [{"name": "Heaven Paw", "folder": "Heaven Paw"}]
        nested = (await client.get(folders, params={**params, "folder": child.name})).json()
        assert nested["parent"] == ""
        assert nested["directories"] == [{"name": "docs", "folder": "Heaven Paw/docs"}]

        projects = f"{API}/projects"
        rejected = await client.post(
            projects, json={"name": "Outside scope", **params, "folder": "../outside"}
        )
        assert rejected.status_code == 409
        assert (await client.get(f"{API}/workspace")).json()["projects"] == []

        created = await client.post(
            projects, json={"name": "Heaven Paw", **params, "folder": child.name}
        )
        assert created.status_code == 201
        project_id = created.json()["id"]
        workspace = f"{projects}/{project_id}/workspace"
        bound = (await client.get(workspace)).json()
        assert bound["folder"] == child.name and bound["mode"] == "discussion"
        assert Path(bound["host_path"]) == child
        # A mode-only update from the legacy client must preserve the chosen folder.
        reviewed = await client.patch(
            workspace, json={**params, "mode": "review", "expected_revision": 1}
        )
        assert reviewed.status_code == 200 and reviewed.json()["folder"] == child.name
        revoked = await client.patch(
            workspace, json={"mount_id": None, "mode": "discussion", "expected_revision": 2}
        )
        assert revoked.status_code == 200 and revoked.json()["revoked"]


async def test_native_windows_folder_binding_uses_existing_review_and_receipt(settings, tmp_path):
    folder = tmp_path / "chosen Windows workspace"
    folder.mkdir()
    files = WindowsFiles(tmp_path / "connector-state")
    chosen = files.grant(folder)

    class HostFixture:
        async def request(self, action, **body):
            if action == "pick":
                assert not body
                return chosen
            return await files.dispatch(action, body)

    async with (
        Runtime.open(settings, model_factory=ReviewDriver().factory) as runtime,
        api(runtime, settings) as client,
    ):
        runtime.workspace.windows = HostFixture()
        picker = f"{API}/windows/folder-picker"
        assert (await client.post(picker, json={"path": str(folder)})).status_code == 422
        picked = (await client.post(picker, json={})).json()
        assert picked["mount_id"] == "windows:" + chosen["grant_id"]
        assert Path(picked["host_path"]) == folder
        project = (
            await client.post(
                f"{API}/projects",
                json={"name": "Selected Windows folder", "mount_id": picked["mount_id"]},
            )
        ).json()
        binding = f"{API}/projects/{project['id']}/workspace"
        changed = await client.patch(
            binding,
            json={"mount_id": picked["mount_id"], "mode": "review", "expected_revision": 1},
        )
        assert changed.status_code == 200
        chat = await runtime.store.create_chat(project["id"])
        route = f"{API}/chats/{chat.id}"
        response = await client.post(
            f"{route}/messages",
            json={"text": "Save a note", "model_key": "flash", "submission_id": "windows-save"},
        )
        assert response.status_code == 202
        run_id = response.json()["run_id"]
        await idle(runtime)
        review = (await client.get(route)).json()["pending_review"]
        assert review["can_decide"]
        assert not (folder / "note.md").exists()
        decision = await client.post(
            f"{route}/runs/{run_id}/decisions",
            json={
                "review_token": review["review_token"],
                "decision_id": "windows-approval",
                "decisions": {
                    review["interrupts"][0]["id"]: {"decisions": [{"type": "approve"}]},
                },
            },
        )
        assert decision.status_code == 200
        await idle(runtime)
        assert (folder / "note.md").read_text(encoding="utf-8") == "Original draft"
        outcome = (await client.get(route)).json()["runs"][0]["outcome"]
        assert outcome["workspace_effects"][0]["status"] == "bound"
        assert outcome["workspace_effects"][0]["receipt"]["verified"]


async def test_event_stream_uses_one_snapshot_for_live_updates_and_closes_after_delete():
    class EventRuntime:
        def __init__(self):
            self.pending = asyncio.Queue(maxsize=1)
            self.store = self
            self.reads = 0
            self.visible = True
            self.live = None
            self.subscribed = False

        @contextmanager
        def subscribe(self, chat_id):
            assert chat_id == "chat"
            self.subscribed = True
            try:
                yield self.pending
            finally:
                self.subscribed = False

        async def get_chat(self, chat_id):
            if self.visible:
                return SimpleNamespace(id=chat_id, title="Chat", project_id=None)
            return None

        async def view(self, chat_id, *, include_live):
            assert self.subscribed and not include_live
            self.reads += 1
            return {"chat_id": chat_id, "runs": [], "messages": [], "active_run_id": "run"}

        def live_update(self, chat_id):
            assert chat_id == "chat"
            return self.live

    runtime = EventRuntime()
    async with aclosing(_events(runtime, "chat")) as stream:
        assert (await anext(stream)).startswith("event: snapshot\n")
        runtime.live = {"run_id": "run", "text": "A", "work_trace": {}}
        runtime.pending.put_nowait("live")
        assert (await anext(stream)).startswith("event: live\n")
        runtime.live["text"] = "AB"
        event = await anext(stream)
        assert json.loads(event.splitlines()[1].removeprefix("data: "))["text"] == "AB"
        assert runtime.reads == 1
        runtime.visible = False
        runtime.pending.put_nowait("snapshot")
        assert (await anext(stream)).startswith("event: deleted\n")
        with pytest.raises(StopAsyncIteration):
            await anext(stream)
    assert not runtime.subscribed
