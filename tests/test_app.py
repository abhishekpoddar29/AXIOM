"""UI callbacks use durable runtime identities; browser projection rejects stale replies."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import gradio as gr
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, ToolMessage
from test_runtime import Driver, idle

from axiom.app import (
    _APPLY_VIEW_JS,
    _build_chat_ui,
    _conversation_messages,
    _review_decisions,
    _review_defaults,
    _theme,
    _trace_message,
    _usage_markdown,
    create_app,
)
from axiom.config import ProjectMount, load_settings
from axiom.runtime import Runtime
from axiom.storage import Store


@pytest.fixture
def settings(tmp_path):
    return replace(
        load_settings(Path(__file__).resolve().parents[1] / "config.toml", environ={}),
        data_dir=tmp_path / "data",
    )


def callback(ui, name):
    return next(fn.fn for fn in ui.fns.values() if fn.fn and fn.fn.__name__ == name)


def pending_review(run_id="run-b", token="review-one"):
    return {
        "run_id": run_id,
        "thread_id": "thread-b",
        "checkpoint_id": "checkpoint-b",
        "review_token": token,
        "captured_model_label": "Captured model",
        "mode": "review",
        "mount_id": "fixture",
        "binding_revision": 1,
        "can_decide": True,
        "interrupts": [
            {
                "id": "interrupt-one",
                "action_requests": [
                    {"name": "save_document", "args": {"path": "note.md", "content": "Draft"}}
                ],
                "review_configs": [
                    {
                        "action_name": "save_document",
                        "allowed_decisions": ["approve", "edit", "reject"],
                    }
                ],
            }
        ],
    }


class PresentationService:
    """Only the UI/service seam is replaced; use the real scoped application Store."""

    def __init__(self, store):
        self.store = store
        self.pending = None
        self.decisions = []

    async def workspace_binding(self, project_id):
        value = await self.store.get_workspace(project_id)
        return (
            {"project_id": value.project_id, "revision": value.revision, **value.payload}
            if value
            else None
        )

    async def configure_workspace(self, project_id, mount_id, mode, expected_revision):
        value = await self.store.set_workspace(
            project_id,
            {
                "mount_id": mount_id,
                "mode": mode,
                "host_path": "C:/fixture",
                "container_path": "/projects/fixture",
            },
            expected_revision=expected_revision,
        )
        return {"project_id": value.project_id, "revision": value.revision, **value.payload}

    async def view(self, chat_id):
        chat = await self.store.get_chat(chat_id)
        rows = await self.store.list_runs(chat_id)
        return {
            "messages": [],
            "runs": [
                {
                    "id": row.id,
                    "status": row.status,
                    "model_key": "flash",
                    "model_label": "Captured model",
                    "outcome": row.outcome,
                }
                for row in rows
            ],
            "status": "paused",
            "usage": {},
            "active_run_id": None,
            "resume_run_id": None,
            "pending_review": self.pending,
            "project_binding": await self.workspace_binding(chat.project_id)
            if chat.project_id
            else None,
        }

    async def decide(self, run_id, token, decisions, decision_id=None):
        self.decisions.append((run_id, token, decisions, decision_id))
        self.pending = None
        return await self.store.set_status(run_id, "queued")


@pytest.mark.asyncio
async def test_project_access_uses_declared_mount_and_current_revision_without_a_chat(
    settings, tmp_path
):
    settings = replace(
        settings, project_mounts=(ProjectMount("fixture", "C:/fixture", "/projects/fixture"),)
    )
    store = await Store.open(tmp_path / "ui.sqlite3")
    try:
        service = PresentationService(store)
        app = FastAPI()
        app.state.runtime = service
        ui = _build_chat_ui(app, settings)
        project = await store.create_project("Configured project")
        configure = callback(ui, "configure_workspace")
        loaded = await callback(ui, "select_project")(project.id, 1)
        assert loaded["binding_revision"] == 0
        bound = await configure(project.id, "", "fixture", "review", 0, 2)
        assert bound["binding_mount_id"] == "fixture"
        assert bound["binding_mode"] == "review"
        assert bound["binding_revision"] == 1
        with pytest.raises(gr.Error, match="configured project folder"):
            await configure(project.id, "", "C:/arbitrary-path", "edit", 1, 3)
        with pytest.raises(gr.Error, match="Select a project"):
            await configure("", "", "fixture", "review", 0, 4)
        with pytest.raises(gr.Error, match="could not be changed"):
            await configure(project.id, "", "fixture", "edit", 0, 5)
        assert (await store.get_workspace(project.id)).revision == 1
    finally:
        await store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["approve", "reject", "edit"])
async def test_review_callbacks_bind_native_decisions_to_shown_run_token_and_chat(
    settings, tmp_path, kind
):
    store = await Store.open(tmp_path / "ui.sqlite3")
    try:
        service = PresentationService(store)
        project = await store.create_project("Project")
        chat = await store.create_chat(project.id)
        other = await store.create_chat(project.id)
        run, _ = await store.submit(chat.id, "review-submission", "Save this", {})
        await store.set_status(run.id, "paused")
        await store.submit(chat.id, "later-submission", "Queued behind review", {})
        service.pending = pending_review(run.id)
        app = FastAPI()
        app.state.runtime = service
        ui = _build_chat_ui(app, settings)
        loaded = await callback(ui, "load_workspace")(chat.id, 1)
        assert loaded["pending_review"]["review_token"] == "review-one"
        assert loaded["selected_run_id"] == run.id
        assert "1 queued" in loaded["status"]
        assert loaded["review_requests"][0]["action_requests"][0]["name"] == "save_document"
        assert loaded["can_approve"] and loaded["can_reject"]
        with pytest.raises(gr.Error, match="does not belong"):
            await callback(ui, "approve_pending")(
                project.id, other.id, run.id, "review-one", "decision-one", 2
            )
        with pytest.raises(gr.Error, match="review changed"):
            await callback(ui, "approve_pending")(
                project.id, chat.id, run.id, "stale-review", "decision-one", 3
            )
        assert service.decisions == []
        service.pending["can_decide"] = False
        with pytest.raises(gr.Error, match="cannot be decided"):
            await callback(ui, "approve_pending")(
                project.id, chat.id, run.id, "review-one", "decision-one", 4
            )
        service.pending["can_decide"] = True
        handler = callback(ui, f"{kind}_pending")
        args = [project.id, chat.id, run.id, "review-one", "decision-one", 4]
        if kind == "edit":
            args.append(
                json.dumps(
                    {
                        "interrupt-one": {
                            "decisions": [
                                {
                                    "type": "edit",
                                    "edited_action": {
                                        "name": "save_document",
                                        "args": {"path": "edited.md", "content": "Revised"},
                                    },
                                }
                            ]
                        }
                    }
                )
            )
        event = next(fn for fn in ui.fns.values() if fn.fn is handler)
        response = await ui.process_api(event, args)
        decided = response["data"][0].model_dump()
        saved_run, saved_token, decisions, saved_identity = service.decisions[0]
        assert (saved_run, saved_token, saved_identity) == (run.id, "review-one", "decision-one")
        assert decisions["interrupt-one"]["decisions"][0]["type"] == kind
        assert decided["pending_review"] is None
        assert event.queue is False and event.preprocess is False
    finally:
        await store.close()


def test_review_editor_checks_native_batch_ids_order_allowed_types_and_unchanged_tool_names():
    pending = pending_review()
    default = _review_defaults(pending)
    assert default["decisions"] == {"interrupt-one": {"decisions": [{"type": "approve"}]}}
    assert _review_decisions(pending, "reject") == {
        "interrupt-one": {"decisions": [{"type": "reject"}]}
    }
    for invalid in (
        {},
        {"interrupt-one": {"decisions": []}},
        {
            "interrupt-one": {
                "decisions": [
                    {
                        "type": "edit",
                        "edited_action": {"name": "different_tool", "args": {}},
                    }
                ]
            }
        },
    ):
        with pytest.raises(gr.Error):
            _review_decisions(pending, "edit", json.dumps(invalid))
    pending["interrupts"][0]["review_configs"][0]["allowed_decisions"] = ["reject"]
    assert not _review_defaults(pending)["can_approve"]
    with pytest.raises(gr.Error, match="not allowed"):
        _review_decisions(pending, "approve")


def test_native_multi_interrupt_review_keeps_each_batch_in_its_original_order():
    pending = pending_review()
    pending["interrupts"].append(
        {
            "id": "interrupt-two",
            "action_requests": [{"name": "bind_project_reference", "args": {"path": "note.md"}}],
            "review_configs": [
                {
                    "action_name": "bind_project_reference",
                    "allowed_decisions": ["approve", "reject"],
                }
            ],
        }
    )
    decisions = _review_defaults(pending)["decisions"]
    decisions["interrupt-one"]["decisions"][0] = {
        "type": "edit",
        "edited_action": {
            "name": "save_document",
            "args": {"path": "revised.md", "content": "Revised"},
        },
    }
    decisions["interrupt-two"]["decisions"][0] = {
        "type": "reject",
        "message": "Keep the current reference.",
    }
    assert _review_decisions(pending, "edit", json.dumps(decisions)) == decisions


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["approve", "reject", "edit"])
async def test_ui_review_transport_resumes_actual_sdk_pending_save(settings, tmp_path, kind):
    root = tmp_path / "project"
    root.mkdir()
    container_path = "/projects/fixture" if os.name == "nt" else str(root)
    settings = replace(
        settings, project_mounts=(ProjectMount("fixture", str(root), container_path),)
    )

    class ReviewDriver(Driver):
        def answer(self, call):
            if any(
                isinstance(message, ToolMessage) and message.tool_call_id == "ui-native-save"
                for message in call.messages
            ):
                return AIMessage(content="The review result is recorded.")
            return AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "save_document",
                        "id": "ui-native-save",
                        "args": {
                            "path": "note.md",
                            "content": "Original draft",
                            "bind_reference": True,
                        },
                    }
                ],
            )

    driver = ReviewDriver()
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        project = await runtime.store.create_project("Native review")
        chat = await runtime.store.create_chat(project.id)
        app = FastAPI()
        app.state.runtime = runtime
        ui = _build_chat_ui(app, settings)
        configured = await callback(ui, "configure_workspace")(
            project.id, chat.id, "fixture", "review", 0, 1
        )
        assert configured["binding_revision"] == 1
        await callback(ui, "submit_message")(
            project.id, chat.id, "Save this document", "flash", str(uuid4()), 2
        )
        await idle(runtime)
        shown = await callback(ui, "refresh")(project.id, chat.id, 3)
        pending = shown["pending_review"]
        assert pending is not None and pending["can_decide"]
        assert not shown["can_resume"]
        assert not (root / "note.md").exists()
        handler = callback(ui, f"{kind}_pending")
        inputs = [project.id, chat.id, pending["run_id"], pending["review_token"], str(uuid4()), 4]
        if kind == "edit":
            edited = json.loads(shown["review_defaults"])
            for interrupt in pending["interrupts"]:
                edited[interrupt["id"]]["decisions"] = [
                    {
                        "type": "edit",
                        "edited_action": {
                            "name": action["name"],
                            "args": {
                                **action["args"],
                                "path": "edited.md",
                                "content": "Reviewed draft",
                            },
                        },
                    }
                    for action in interrupt["action_requests"]
                ]
            inputs.append(json.dumps(edited))
        event = next(fn for fn in ui.fns.values() if fn.fn is handler)
        await ui.process_api(event, inputs)
        await idle(runtime)
        assert (await runtime.store.get_run(pending["run_id"])).status == "completed"
        final = await callback(ui, "refresh")(project.id, chat.id, 5)
        assert final["pending_review"] is None
        if kind == "reject":
            assert list(root.iterdir()) == []
        else:
            path = "edited.md" if kind == "edit" else "note.md"
            assert (root / path).read_text(encoding="utf-8") == (
                "Reviewed draft" if kind == "edit" else "Original draft"
            )
            reference = await runtime.store.get_reference(project.id)
            assert reference is not None


@pytest.mark.asyncio
async def test_gradio_request_processing_accepts_guarded_dynamic_selector_ids(settings):
    driver = Driver()
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        app = FastAPI()
        app.state.runtime = runtime
        ui = _build_chat_ui(app, settings)

        async def request(name, inputs):
            event = next(fn for fn in ui.fns.values() if fn.fn and fn.fn.__name__ == name)
            response = await ui.process_api(event, inputs)
            return response["data"][0].model_dump()

        project = await request("create_project", ["Transport project", 1])
        chat = await request("create_chat", [project["project_id"], "Transport chat", 2])
        identity = str(uuid4())
        accepted = await request(
            "submit_message",
            [
                project["project_id"],
                chat["chat_id"],
                "Through Gradio",
                "flash",
                identity,
                3,
                False,
            ],
        )
        assert accepted["ack_submission_id"] == identity
        # Enter and Send target the same native handler. Re-delivery must not
        # create another run when both events deliver the same submission ID.
        repeated = await request(
            "submit_message",
            [project["project_id"], chat["chat_id"], "Through Gradio", "flash", identity, 4, False],
        )
        assert repeated["ack_submission_id"] == identity
        await idle(runtime)
        refreshed = await request("refresh", [project["project_id"], chat["chat_id"], 4, None])
        assert refreshed["status"].startswith(("Completed", "Worked"))
        assert len(await runtime.store.list_runs(chat["chat_id"])) == 1


@pytest.mark.asyncio
async def test_ui_reconnect_and_duplicate_ack_preserve_durable_chat_and_submission(settings):
    driver = Driver()
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        project = await runtime.store.create_project("<b>A project</b>")
        chat = await runtime.store.create_chat(project.id, "<script>Chat title</script>")
        app = FastAPI()
        app.state.runtime = runtime
        ui = _build_chat_ui(app, settings)
        loaded = await callback(ui, "load_workspace")(chat.id, 1)
        assert loaded["chat_id"] == chat.id
        assert loaded["project_id"] == project.id
        assert loaded["selectors"]["projects"][-1] == (project.name, project.id)
        assert loaded["selectors"]["chats"] == [(chat.title, chat.id)]

        identity = str(uuid4())
        submit = callback(ui, "submit_message")
        first = await submit(project.id, chat.id, "Remember this UI turn.", "flash", identity, 2)
        duplicate = await submit(
            project.id, chat.id, "Remember this UI turn.", "flash", identity, 3
        )
        assert first["ack_submission_id"] == duplicate["ack_submission_id"] == identity
        assert first["next_submission_id"] != identity
        await idle(runtime)
        assert len(await runtime.store.list_runs(chat.id)) == 1
        assert [source.role for source in await runtime.store.list_sources(chat.id)] == [
            "user",
            "assistant",
        ]
        view = await callback(ui, "refresh")(project.id, chat.id, 4)
        assert view["messages"][-1]["content"] == [
            {"type": "text", "text": "flash: Remember this UI turn."}
        ]

    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        app.state.runtime = runtime
        rebuilt = _build_chat_ui(app, settings)
        reopened = await callback(rebuilt, "load_workspace")(chat.id, 5)
        assert (reopened["project_id"], reopened["chat_id"]) == (project.id, chat.id)
        assert reopened["messages"] == view["messages"]


@pytest.mark.asyncio
async def test_ui_stop_targets_the_shown_run_and_resume_uses_captured_model(settings, monkeypatch):
    driver = Driver()
    driver.block("blocked UI turn")
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        project = await runtime.store.create_project("Project")
        chat = await runtime.store.create_chat(project.id)
        other = await runtime.store.create_chat(project.id)
        app = FastAPI()
        app.state.runtime = runtime
        ui = _build_chat_ui(app, settings)
        run = await runtime.submit(chat.id, "blocked UI turn", "flash", str(uuid4()))
        await driver.wait_started("blocked UI turn")

        stop = callback(ui, "stop_run")
        with pytest.raises(gr.Error, match="does not belong"):
            await stop(project.id, other.id, run.id, 1)
        assert (await runtime.store.get_run(run.id)).status == "running"
        stopped = await stop(project.id, chat.id, run.id, 2)
        assert stopped["resume_run_id"] == run.id
        assert stopped["can_resume"]
        assert driver.calls[0].closed
        stop_event = next(fn for fn in ui.fns.values() if fn.fn is stop)
        assert stop_event.queue is False
        with pytest.raises(gr.Error, match="does not belong"):
            await callback(ui, "select_run")(project.id, other.id, run.id, 3)

        settled = await runtime.view(chat.id)

        async def draining_view(_chat_id):
            return {
                **settled,
                "active_run_id": run.id,
                "status": "running",
                "can_resume": False,
                "runs": [
                    {
                        **row,
                        "status": "running",
                        "outcome": {**row["outcome"], "reason": "cancel_requested"},
                        "work_trace": {
                            **row["work_trace"],
                            "status": "stopping",
                            "label": "Stopping",
                        },
                    }
                    for row in settled["runs"]
                ],
            }

        with monkeypatch.context() as patch:
            patch.setattr(runtime, "view", draining_view)
            draining = await callback(ui, "refresh")(project.id, chat.id, 4)
            assert draining["status"].startswith("Stopping")
            assert not draining["can_resume"]
            assert not draining["can_stop"]

        async def missing_credential_view(_chat_id):
            return {
                **settled,
                "runs": [
                    {
                        **row,
                        "outcome": {
                            **row["outcome"],
                            "message": "Set the API key to continue.",
                            "error_type": "MissingCredentialError",
                        },
                    }
                    for row in settled["runs"]
                ],
            }

        with monkeypatch.context() as patch:
            patch.setattr(runtime, "view", missing_credential_view)
            missing = await callback(ui, "refresh")(project.id, chat.id, 5)
            assert "Set the API key to continue." in missing["status"]
            assert "MissingCredentialError" not in missing["status"]

        driver.releases["blocked UI turn"].set()
        await callback(ui, "resume_run")(project.id, chat.id, run.id, 3)
        await idle(runtime)
        assert (await runtime.store.get_run(run.id)).status == "completed"
        assert all(call.model_key == "flash" for call in driver.calls)


@pytest.mark.asyncio
async def test_ui_failed_submit_keeps_identity_and_hides_exception_details(settings):
    class FailingService:
        def __init__(self, store):
            self.store = store

        async def submit(self, *args):
            raise RuntimeError("private-provider-diagnostic-value")

    driver = Driver()
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        chat = await runtime.store.create_chat()
        app = FastAPI()
        app.state.runtime = FailingService(runtime.store)
        ui = _build_chat_ui(app, settings)
        identity = str(uuid4())
        with pytest.raises(gr.Error) as caught:
            await callback(ui, "submit_message")(
                "", chat.id, "Unchanged draft", "flash", identity, 1
            )
        assert "Retry the same draft" in str(caught.value)
        assert "private-provider-diagnostic-value" not in str(caught.value)
        assert await runtime.store.list_runs(chat.id) == []


def test_app_lifespan_owns_runtime_and_unhealthy_setup_keeps_diagnostics(settings, monkeypatch):
    driver = Driver()
    app = create_app(settings, model_factory=driver.factory)
    assert app.state.runtime is None
    with TestClient(app) as client:
        assert client.get("/healthz").json()["phase"] == 2
        assert client.get("/healthz").status_code == 200
        assert app.state.runtime is not None
        assert client.get("/").status_code == 200
        config = client.get("/config").json()
        assert config["run_history"] is False
        components = {item["props"].get("elem_id"): item for item in config["components"]}
        assert components["axiom-nav"]["type"] == "sidebar"
        assert components["axiom-nav"]["props"]["width"] == 250
        assert components["axiom-chats"]["type"] == "radio"
        assert components["axiom-activity"]["props"]["position"] == "right"
        assert components["axiom-activity"]["props"]["open"] is False
        assert components["axiom-conversation"]["props"]["sanitize_html"] is True
        assert components["axiom-conversation"]["props"]["allow_tags"] is False
        assert components["axiom-stop"]["props"]["visible"] is False
        assert components["axiom-resume"]["props"]["visible"] is False
        assert components["axiom-project-access"]["props"]["open"] is False
        assert components["axiom-review"]["props"]["visible"] is False
        prompt = components["axiom-prompt"]
        send = components["axiom-send"]
        # Gradio's one-line initial textarea sends on Enter and retains
        # Shift+Enter newlines when max_lines permits growth.
        assert prompt["props"]["lines"] == 1
        assert prompt["props"]["max_lines"] > 1
        submit = next(
            event for event in config["dependencies"] if [send["id"], "click"] in event["targets"]
        )
        assert [prompt["id"], "submit"] in submit["targets"]
        assert components["axiom-model"]["props"]["scale"] == 0
    assert app.state.runtime is None

    monkeypatch.setattr("axiom.app.build_report", lambda _: {"status": "failed"})
    failed = create_app(settings)
    with TestClient(failed) as client:
        assert client.get("/healthz").status_code == 503
        assert failed.state.runtime is None
        assert client.get("/diagnostics").json() == {"status": "failed"}


def test_theme_is_local_dark_burgundy_and_usage_is_readable():
    theme = _theme()
    assert theme.primary_700 == "#7A1C1C"
    assert theme.body_background_fill == theme.body_background_fill_dark == "#111011"
    assert theme._stylesheets == []
    assert "Input tokens | 1,234" in _usage_markdown({"input_tokens": 1234})
    assert "private" not in _usage_markdown({"private": "provider details"})


def test_native_thought_projection_has_stable_positions_and_separate_answer_content():
    trace = {
        "id": "trace:one",
        "run_id": "one",
        "status": "running",
        "label": "Working",
        "elapsed_ms": 1500,
        "timing_incomplete": False,
        "entries": [{"id": "r1", "kind": "reasoning", "text": "Private native reasoning."}],
    }
    pending = {
        "messages": [{"role": "user", "content": "Question"}],
        "message_run_ids": ["one"],
        "work_traces": [trace],
    }
    first = _conversation_messages(pending)
    assert first[1]["metadata"] == {
        "id": "trace:one",
        "title": "Working · 1s",
        "status": "pending",
    }
    assert "Private native reasoning." in first[1]["content"]
    assert first[2] == {"role": "assistant", "content": ""}
    answered = {
        **pending,
        "messages": [
            *pending["messages"],
            {
                "role": "assistant",
                "content": "The final answer.",
                "additional_kwargs": {"reasoning_content": "Must never become answer content"},
            },
        ],
        "message_run_ids": ["one", "one"],
        "work_traces": [{**trace, "status": "completed", "label": "Worked"}],
    }
    final = _conversation_messages(answered)
    assert len(final) == 3
    assert final[1]["metadata"]["id"] == first[1]["metadata"]["id"]
    assert final[1]["metadata"]["status"] == "done"
    assert final[2] == {"role": "assistant", "content": "The final answer."}
    # A later queued run also gets its stable thought before any answer arrives.
    next_view = {
        "messages": [*answered["messages"], {"role": "user", "content": "Next question"}],
        "message_run_ids": ["one", "one", "two"],
        "work_traces": [
            *answered["work_traces"],
            {
                **trace,
                "id": "trace:two",
                "run_id": "two",
                "status": "queued",
                "label": "Queued",
                "entries": [],
                "elapsed_ms": 0,
            },
        ],
    }
    projected = _conversation_messages(next_view)
    assert projected[:3] == final
    assert projected[4]["metadata"]["id"] == "trace:two"
    assert projected[4]["content"] == "Waiting to start."
    normalized = (
        gr.Chatbot(sanitize_html=True, allow_tags=False).postprocess(projected).model_dump()
    )
    assert normalized[1]["metadata"]["id"] == "trace:one"
    assert normalized[2]["content"] == [{"type": "text", "text": "The final answer."}]


def test_work_duration_distinguishes_unrecorded_history_from_measured_zero():
    legacy = {
        "id": "trace:legacy",
        "status": "completed",
        "label": "Worked",
        "elapsed_ms": 0,
        "entries": [],
    }
    # Completed chats predating trace timing must not claim they took zero seconds.
    assert _trace_message(legacy)["metadata"]["title"] == "Worked"
    measured = {**legacy, "started_at": "2026-11-08T00:00:00+00:00"}
    assert _trace_message(measured)["metadata"]["title"] == "Worked for 0s"
    assert _trace_message({**measured, "elapsed_ms": 70_000})["metadata"]["title"] == (
        "Worked for 1m 10s"
    )
    assert (
        _trace_message({**measured, "elapsed_ms": 70_000, "timing_incomplete": True})["metadata"][
            "title"
        ]
        == "Worked · 1m 10s recorded"
    )


def test_queued_run_thought_indices_survive_earlier_answers_and_native_tool_cycles():
    traces = [
        {
            "id": f"trace:{run_id}",
            "run_id": run_id,
            "status": "running" if run_id == "first" else "queued",
            "label": "Working" if run_id == "first" else "Queued",
            "elapsed_ms": 0,
            "entries": [],
        }
        for run_id in ("first", "second")
    ]
    initial = {
        "messages": [
            {"role": "user", "content": "First request"},
            {"role": "user", "content": "Queued request"},
        ],
        "message_run_ids": ["first", "second"],
        "work_traces": traces,
    }
    first_frame = _conversation_messages(initial)
    assert len(first_frame) == 6
    assert first_frame[4]["metadata"]["id"] == "trace:second"
    assert first_frame[2] == first_frame[5] == {"role": "assistant", "content": ""}
    empty_wire = gr.Chatbot(group_consecutive_messages=False).postprocess(first_frame).model_dump()
    assert len(empty_wire) == 6
    assert empty_wire[2]["content"] == [{"type": "text", "text": ""}]

    for answers in (["First partial answer"], ["Before tool", "After tool", "Final answer"]):
        update = {
            **initial,
            "messages": [
                initial["messages"][0],
                *[{"role": "assistant", "content": text} for text in answers],
                initial["messages"][1],
            ],
            "message_run_ids": ["first", *["first" for _ in answers], "second"],
        }
        projected = _conversation_messages(update)
        assert len(projected) == 6
        assert projected[4] == first_frame[4]
        assert projected[3:] == first_frame[3:]
        assert projected[2] == {"role": "assistant", "content": "\n\n".join(answers)}


NODE = shutil.which("node")


def project_in_js(view, *, project="", chat="", draft="", submission="", state=None):
    script = """
const input = JSON.parse(require("node:fs").readFileSync(0, "utf8"));
global.window = {
    __axiomUI: input.state,
    location: {href: "http://127.0.0.1:7860/"},
    history: {replaceState: (_state, _title, url) => window.url = String(url)}
};
const apply = APPLY_FUNCTION;
const result = apply(input.view, input.project, input.chat, input.draft, input.submission);
process.stdout.write(JSON.stringify({result, state: window.__axiomUI, url: window.url}));
""".replace("APPLY_FUNCTION", _APPLY_VIEW_JS)
    completed = subprocess.run(
        [NODE, "-e", script],
        input=json.dumps(
            {
                "view": view,
                "project": project,
                "chat": chat,
                "draft": draft,
                "submission": submission,
                "state": state or {"next": 5, "applied": 3, "selectionToken": 3},
            }
        ),
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=True,
    )
    return json.loads(completed.stdout)


def snapshot(**updates):
    return {
        "chat_id": "chat-b",
        "project_id": "project-b",
        "token": 5,
        "messages": [{"role": "assistant", "content": [{"type": "text", "text": "Current reply"}]}],
        "status": "running",
        "usage": {},
        "active_run_id": "run-b",
        "resume_run_id": "",
        "can_resume": False,
        "binding_mount_id": "fixture",
        "binding_mode": "review",
        "binding_revision": 2,
        "binding_detail": "Current binding",
        "pending_review": None,
        "review_context": "",
        "review_requests": [],
        "review_defaults": "{}",
        "review_decision_id": "decision-new",
        "can_approve": False,
        "can_reject": False,
        **updates,
    }


@pytest.mark.skipif(NODE is None, reason="Browser projection probe needs a JavaScript runtime.")
def test_browser_projection_rejects_stale_selector_and_old_chat_responses():
    state = {"next": 5, "applied": 3, "selectionToken": 5, "pendingSelection": 5}
    stale = snapshot(
        chat_id="chat-a",
        project_id="project-a",
        token=4,
        selectors={"projects": [["A", "project-a"]], "chats": [["A chat", "chat-a"]]},
        initial_submission_id="initial",
    )
    assert all(
        value == {"__type__": "update"}
        for value in project_in_js(stale, project="project-b", chat="chat-a", state=state)["result"]
    )
    current = snapshot(
        selectors={"projects": [["B", "project-b"]], "chats": [["B chat", "chat-b"]]},
        initial_submission_id="initial",
    )
    projected = project_in_js(current, project="project-b", chat="chat-a", state=state)
    assert projected["result"][10]["value"] == "project-b"
    assert projected["result"][11]["value"] == "chat-b"
    assert projected["result"][11]["choices"] == [["B chat", "chat-b"]]
    assert projected["result"][9] == "initial"
    assert "chat=chat-b" in projected["url"]
    late_poll = snapshot(chat_id="chat-a", project_id="project-a", token=6)
    assert all(
        value == {"__type__": "update"}
        for value in project_in_js(
            late_poll, project="project-b", chat="chat-b", state=projected["state"]
        )["result"]
    )


@pytest.mark.skipif(NODE is None, reason="Browser projection probe needs a JavaScript runtime.")
def test_browser_ack_consumes_only_its_identity_and_preserves_a_changed_draft():
    ack = snapshot(
        ack_submission_id="request-one",
        next_submission_id="request-two",
        submitted_text="Sent message",
    )
    result = project_in_js(
        ack,
        project="project-b",
        chat="chat-b",
        draft="A newer draft",
        submission="request-one",
    )["result"]
    assert result[8] == {"__type__": "update"}
    assert result[9] == "request-two"
    repeated = project_in_js(
        ack,
        project="project-b",
        chat="chat-b",
        draft="A newer draft",
        submission="request-two",
    )["result"]
    assert repeated[9] == {"__type__": "update"}
    cleared = project_in_js(
        ack,
        project="project-b",
        chat="chat-b",
        draft="Sent message",
        submission="request-one",
    )["result"]
    assert cleared[8] == ""
    # Acknowledgement may consume the old identity after switching chats, but it
    # must not clear the new chat's draft or repaint its conversation.
    switched = project_in_js(
        ack,
        project="project-c",
        chat="chat-c",
        draft="Sent message",
        submission="request-one",
    )["result"]
    assert all(value == {"__type__": "update"} for value in switched[:9])
    assert switched[9] == "request-two"


@pytest.mark.skipif(NODE is None, reason="Browser projection probe needs a JavaScript runtime.")
def test_browser_optimistic_working_label_lasts_only_until_matching_durable_ack():
    state = {
        "next": 5,
        "applied": 3,
        "selectionToken": 3,
        "pendingSubmission": {"chat": "chat-b", "identity": "request-one"},
    }
    pending = project_in_js(
        snapshot(),
        project="project-b",
        chat="chat-b",
        submission="request-one",
        state=state,
    )
    assert pending["result"][1] == "Working…"
    ack = project_in_js(
        snapshot(
            ack_submission_id="request-one",
            next_submission_id="request-two",
            submitted_text="Draft",
        ),
        project="project-b",
        chat="chat-b",
        draft="Draft",
        submission="request-one",
        state=pending["state"],
    )
    assert ack["result"][1] == "running"
    assert ack["state"]["pendingSubmission"] is None
    assert ack["result"][8] == ""


@pytest.mark.skipif(NODE is None, reason="Browser projection probe needs a JavaScript runtime.")
def test_access_poll_preserves_unapplied_choices_and_review_poll_preserves_editor_identity():
    state = {"next": 5, "applied": 3, "selectionToken": 5, "pendingSelection": 5}
    pending = pending_review()
    first = project_in_js(
        snapshot(
            selectors={},
            pending_review=pending,
            review_defaults='{"editable":"first"}',
            review_decision_id="decision-one",
            can_approve=True,
            can_reject=True,
        ),
        project="project-b",
        chat="chat-b",
        state=state,
    )
    assert first["result"][17]["value"] == "fixture"
    assert first["result"][18]["value"] == "review"
    assert first["result"][21] == 2
    assert first["result"][25] == '{"editable":"first"}'
    assert first["result"][30] == "review-one"
    assert first["result"][31] == "decision-one"
    polled = project_in_js(
        snapshot(
            token=6,
            binding_mode="readonly",
            binding_revision=3,
            pending_review={**pending, "can_decide": False},
            review_defaults='{"different":"server default"}',
            review_decision_id="decision-two",
        ),
        project="project-b",
        chat="chat-b",
        state=first["state"],
    )
    for index in (17, 18, 21, 25, 29, 30, 31):
        assert polled["result"][index] == {"__type__": "update"}
    assert polled["result"][28]["interactive"] is False
    replacement = project_in_js(
        snapshot(
            token=7,
            pending_review=pending_review(token="review-two"),
            review_defaults='{"replacement":"native actions"}',
            review_decision_id="decision-three",
        ),
        project="project-b",
        chat="chat-b",
        state=polled["state"],
    )
    assert replacement["result"][25] == '{"replacement":"native actions"}'
    assert replacement["result"][30] == "review-two"
    stale = project_in_js(
        snapshot(token=6, pending_review=pending),
        project="project-b",
        chat="chat-b",
        state=replacement["state"],
    )
    assert all(item == {"__type__": "update"} for item in stale["result"])
