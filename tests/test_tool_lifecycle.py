"""Phase 2 uses actual SDK interrupts/checkpoints with deterministic native model chunks."""

from __future__ import annotations

import copy
import json
import os
from dataclasses import dataclass, field, replace
from pathlib import Path
from uuid import uuid4

import aiosqlite
import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from test_runtime import Call, Driver, idle

from axiom.config import ProjectMount, load_settings
from axiom.runtime import IncompatibleRunError, Runtime
from axiom.storage import ConflictError, StorageError
from axiom.workspace import WorkspaceError


@dataclass
class DocumentDriver(Driver):
    stages: list[list[dict]] = field(default_factory=list)

    def answer(self, call: Call) -> AIMessage:
        user = next(
            message for message in reversed(call.messages) if isinstance(message, HumanMessage)
        )
        observed = {
            message.tool_call_id for message in call.messages if isinstance(message, ToolMessage)
        }
        for index, actions in enumerate(self.stages):
            calls = [
                {
                    "name": action["name"],
                    "args": copy.deepcopy(action["args"]),
                    "id": f"phase2:{user.id}:{index}:{position}",
                }
                for position, action in enumerate(actions)
            ]
            if not all(item["id"] in observed for item in calls):
                return AIMessage(content="", tool_calls=calls)
        return AIMessage(content="The fixture finished; inspect the recorded effect receipts.")


def document(path="/project/safePaw.md", content="# SafePaw\n", *, bind=True):
    return {
        "name": "save_document",
        "args": {"path": path, "content": content, "bind_reference": bind},
    }


@pytest.fixture
def settings(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    config = load_settings(Path(__file__).resolve().parents[1] / "config.toml", environ={})
    return replace(
        config,
        data_dir=tmp_path / "data",
        project_mounts=(
            ProjectMount(
                "fixture", str(root), str(root) if os.name != "nt" else "/projects/fixture"
            ),
        ),
    )


def project_root(settings):
    mount = settings.project_mounts[0]
    return Path(mount.host_path if os.name == "nt" else mount.container_path)


async def begin(runtime, *, mode="review"):
    project = await runtime.store.create_project("Phase 2 fixture")
    await runtime.configure_workspace(project.id, "fixture", mode, 0)
    chat = await runtime.store.create_chat(project.id, "Document save")
    run = await runtime.submit(
        chat.id, "Save this as safePaw.md and use it as the reference.", "flash", str(uuid4())
    )
    await idle(runtime)
    return project, chat, run


def decisions(review, kind="approve"):
    return {
        item["id"]: {"decisions": [{"type": kind} for _ in item["action_requests"]]}
        for item in review["interrupts"]
    }


@pytest.mark.asyncio
async def test_delete_chat_purges_checkpoint_and_draft_but_keeps_reference(settings):
    draft = "# Distinct deletion fixture\n"
    driver = DocumentDriver(stages=[[document(content=draft)]])
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        project, chat, run = await begin(runtime, mode="edit")
        retained = await runtime.store.create_chat(project.id, "Different chat")
        reference = await runtime.store.get_reference(project.id)
        assert reference is not None
        config = {"configurable": {"thread_id": chat.thread_id}}
        assert await runtime.saver.aget_tuple(config) is not None

        await runtime.delete_chat(chat.id)
        await runtime.delete_chat(chat.id)

        assert await runtime.saver.aget_tuple(config) is None
        assert await runtime.store.get_chat(chat.id) is None
        [remaining] = await runtime.store.list_chats(project.id)
        assert remaining.id == retained.id and remaining.thread_id != retained.thread_id
        assert await runtime.store.list_sources(chat.id) == []
        assert await runtime.store.get_run(run.id) is None
        assert await runtime.store.get_reference(project.id) == reference
        assert (project_root(settings) / "safePaw.md").read_bytes() == draft.encode()
        with pytest.raises(StorageError, match="Chat not found"):
            await runtime.store.submit(chat.id, run.submission_id, "Stale send", run.selection)

        async with aiosqlite.connect(runtime.store.path) as connection:
            async with connection.execute(
                "SELECT content_json, metadata_json, state FROM axiom_sources WHERE chat_id=?",
                (chat.id,),
            ) as cursor:
                assert await cursor.fetchall() == [('""', "{}", "deleted")]
            async with connection.execute(
                "SELECT payload_json, receipt_json FROM axiom_workspace_operations WHERE id=?",
                (reference.operation_id,),
            ) as cursor:
                payload, receipt = map(json.loads, await cursor.fetchone())
                assert "content" not in payload and payload["path"] == reference.path
                assert receipt["digest"] == reference.digest
            async with connection.execute("PRAGMA foreign_key_check") as cursor:
                assert await cursor.fetchall() == []


@pytest.mark.asyncio
async def test_delete_chat_requires_settled_review_and_recovers_after_purge_failure(
    settings, monkeypatch
):
    driver = DocumentDriver(stages=[[document(bind=False)]])
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        project, chat, run = await begin(runtime)
        review = (await runtime.view(chat.id))["pending_review"]
        with pytest.raises(ConflictError, match="Resolve"):
            await runtime.delete_chat(chat.id)
        with pytest.raises(ConflictError, match="Resolve"):
            await runtime.delete_project(project.id)
        assert await runtime.store.get_project(project.id) is not None
        assert await runtime.store.get_chat(chat.id) == chat
        await runtime.decide(run.id, review["review_token"], decisions(review, "reject"))
        await idle(runtime)

        async def interrupted_cleanup(_chat_id):
            raise RuntimeError("Simulated interruption after checkpoint deletion.")

        monkeypatch.setattr(runtime.store, "finish_chat_deletion", interrupted_cleanup)
        with pytest.raises(RuntimeError, match="Simulated interruption"):
            await runtime.delete_chat(chat.id)
        assert await runtime.store.get_chat(chat.id) is None
        assert [item.chat_id for item in await runtime.store.pending_chat_deletions()] == [chat.id]
        with pytest.raises(StorageError, match="Run not found"):
            await runtime.decide(run.id, review["review_token"], decisions(review))
        calls = len(driver.calls)

    async with Runtime.open(settings, model_factory=driver.factory) as reopened:
        assert await reopened.store.pending_chat_deletions() == []
        await reopened.delete_chat(chat.id)
        assert await reopened.store.get_chat(chat.id) is None
        assert not list(project_root(settings).iterdir())
        assert len(driver.calls) == calls


@pytest.mark.asyncio
async def test_project_deletion_recovers_after_partially_purging_sdk_threads(settings, monkeypatch):
    driver = DocumentDriver(stages=[[document()]])
    personal_driver = Driver()

    def factory(selection):
        return (driver if selection["project_id"] else personal_driver).factory(selection)

    def config(chat):
        return {"configurable": {"thread_id": chat.thread_id}}

    async with Runtime.open(settings, model_factory=factory) as runtime:
        project, chat, _ = await begin(runtime, mode="edit")
        driver.stages = [[document("/project/second.md", "# Second\n", bind=False)]]
        second = await runtime.store.create_chat(project.id, "Second chat")
        personal = await runtime.store.create_chat()
        await runtime.submit(second.id, "Write the second note", "flash", str(uuid4()))
        await runtime.submit(personal.id, "A separate conversation", "flash", str(uuid4()))
        await idle(runtime)
        assert await runtime.store.get_reference(project.id) is not None
        for existing in (chat, second, personal):
            assert await runtime.saver.aget_tuple(config(existing)) is not None

        purge = runtime.saver.adelete_thread
        purged = []

        async def fail_after_one_thread(thread_id):
            if purged:
                raise RuntimeError("Simulated interruption before the second thread purge.")
            await purge(thread_id)
            purged.append(thread_id)

        monkeypatch.setattr(runtime.saver, "adelete_thread", fail_after_one_thread)
        with pytest.raises(RuntimeError, match="Simulated interruption"):
            await runtime.delete_project(project.id)
        assert len(purged) == 1
        assert await runtime.store.get_project(project.id) is None
        assert await runtime.store.list_chats(project.id) == []
        assert await runtime.store.pending_chat_deletions() == []
        assert len(await runtime.store.pending_project_deletions()) == 1

    async with Runtime.open(settings, model_factory=factory) as reopened:
        await reopened.delete_project(project.id)
        assert await reopened.store.pending_project_deletions() == []
        assert await reopened.store.get_reference(project.id) is None
        for removed in (chat, second):
            assert await reopened.saver.aget_tuple(config(removed)) is None
        assert await reopened.saver.aget_tuple(config(personal)) is not None
        assert (project_root(settings) / "safePaw.md").read_bytes() == b"# SafePaw\n"
        assert (project_root(settings) / "second.md").read_bytes() == b"# Second\n"


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["approve", "edit", "reject"])
async def test_native_review_controls_actual_save_and_reference(settings, kind):
    driver = DocumentDriver(stages=[[document()]])
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        project, chat, run = await begin(runtime)
        view = await runtime.view(chat.id)
        review = view["pending_review"]
        assert review["can_decide"] and review["run_id"] == run.id
        assert review["thread_id"] == run.thread_id and review["checkpoint_id"]
        assert (
            review["interrupts"][0]["action_requests"][0]["args"]["path"] == "/project/safePaw.md"
        )
        assert (await runtime.store.get_run(run.id)).status == "paused"
        assert not list(project_root(settings).iterdir())
        assert await runtime.store.list_operations(run_id=run.id) == []
        chosen = decisions(review, kind)
        if kind == "edit":
            chosen[review["interrupts"][0]["id"]]["decisions"][0]["edited_action"] = {
                "name": "save_document",
                "args": {
                    "path": "/project/edited.md",
                    "content": "# Reviewed\n",
                    "bind_reference": True,
                },
            }
        await runtime.decide(run.id, review["review_token"], chosen, "decision-one")
        await idle(runtime)
        saved = await runtime.store.get_run(run.id)
        assert saved.status == "completed"
        assert (await runtime.view(chat.id))["pending_review"] is None
        reference = await runtime.store.get_reference(project.id)
        if kind == "reject":
            assert reference is None and not list(project_root(settings).iterdir())
            assert saved.outcome["workspace_effects"] == []
        else:
            name = "edited.md" if kind == "edit" else "safePaw.md"
            expected = b"# Reviewed\n" if kind == "edit" else b"# SafePaw\n"
            assert (project_root(settings) / name).read_bytes() == expected
            assert reference.path == f"/project/{name}"
            assert saved.outcome["workspace_effects"][-1]["status"] == "bound"
        count = len(driver.calls)
        repeated = await runtime.decide(run.id, review["review_token"], chosen, "lost-ack-retry")
        assert repeated.status == "completed" and len(driver.calls) == count
        with pytest.raises(ConflictError):
            await runtime.decide(
                run.id,
                review["review_token"],
                decisions(review, "reject" if kind != "reject" else "approve"),
            )


@pytest.mark.asyncio
async def test_target_change_and_access_revocation_cannot_reuse_pending_approval(settings):
    driver = DocumentDriver(stages=[[document(bind=False)]])
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        project, chat, run = await begin(runtime)
        review = (await runtime.view(chat.id))["pending_review"]
        destination = project_root(settings) / "safePaw.md"
        destination.write_bytes(b"Host edit while review was pending")
        with pytest.raises(WorkspaceError, match="changed"):
            await runtime.decide(run.id, review["review_token"], decisions(review))
        assert destination.read_bytes() == b"Host edit while review was pending"
        assert await runtime.store.list_operations(run_id=run.id) == []
        binding = await runtime.workspace_binding(project.id)
        await runtime.configure_workspace(project.id, None, "discussion", binding["revision"])
        revoked = (await runtime.view(chat.id))["pending_review"]
        assert not revoked["can_decide"] and revoked["can_reject"]
        with pytest.raises((IncompatibleRunError, WorkspaceError)):
            await runtime.decide(run.id, review["review_token"], decisions(review))
        await runtime.decide(run.id, review["review_token"], decisions(review, "reject"))
        await idle(runtime)
        assert (await runtime.store.get_run(run.id)).status == "completed"
        assert await runtime.store.list_operations(run_id=run.id) == []
        assert destination.read_bytes() == b"Host edit while review was pending"


@pytest.mark.asyncio
async def test_stale_review_cannot_approve_a_later_tool_cycle(settings):
    driver = DocumentDriver(
        stages=[[document(bind=False)], [document("/project/next.md", bind=False)]]
    )
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        _project, chat, run = await begin(runtime)
        first = (await runtime.view(chat.id))["pending_review"]
        with pytest.raises(ConflictError):
            await runtime.decide(run.id, "not-the-current-review", decisions(first))
        first_decision = decisions(first)
        await runtime.decide(run.id, first["review_token"], first_decision)
        await idle(runtime)
        second = (await runtime.view(chat.id))["pending_review"]
        assert first["review_token"] != second["review_token"]
        assert (project_root(settings) / "safePaw.md").is_file()
        assert not (project_root(settings) / "next.md").exists()
        count = len(driver.calls)
        await runtime.decide(run.id, first["review_token"], first_decision)
        assert len(driver.calls) == count
        assert not (project_root(settings) / "next.md").exists()
        await runtime.decide(run.id, second["review_token"], decisions(second))
        await idle(runtime)
        assert (project_root(settings) / "next.md").is_file()


@pytest.mark.asyncio
async def test_committed_review_recovers_after_restart_before_native_resume(settings, monkeypatch):
    driver = DocumentDriver(stages=[[document()]])
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        _project, chat, run = await begin(runtime)
        review = (await runtime.view(chat.id))["pending_review"]
        monkeypatch.setattr(runtime, "_ensure_worker", lambda _: None)
        await runtime.decide(run.id, review["review_token"], decisions(review))
        assert not (project_root(settings) / "safePaw.md").exists()
    async with Runtime.open(settings, model_factory=driver.factory) as restored:
        await idle(restored)
        assert (await restored.store.get_run(run.id)).status == "completed"
        destination = project_root(settings) / "safePaw.md"
        before = destination.stat().st_mtime_ns
        count = len(driver.calls)
    async with Runtime.open(settings, model_factory=driver.factory) as reopened:
        assert (await reopened.store.get_run(run.id)).status == "completed"
        assert destination.stat().st_mtime_ns == before
        assert len(driver.calls) == count


@pytest.mark.asyncio
async def test_target_change_after_decision_reopens_review_on_restart(settings, monkeypatch):
    driver = DocumentDriver(stages=[[document(bind=False)]])
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        _project, chat, run = await begin(runtime)
        review = (await runtime.view(chat.id))["pending_review"]
        monkeypatch.setattr(runtime, "_ensure_worker", lambda _: None)
        await runtime.decide(run.id, review["review_token"], decisions(review))
        destination = project_root(settings) / "safePaw.md"
        destination.write_bytes(b"Host change after approval")
    async with Runtime.open(settings, model_factory=driver.factory) as restored:
        await idle(restored)
        blocked = (await restored.view(chat.id))["pending_review"]
        assert blocked["review_token"] == review["review_token"] and blocked["can_reject"]
        assert "changed" in blocked["disabled_reason"]
        await restored.decide(run.id, blocked["review_token"], decisions(blocked, "reject"))
        await idle(restored)
        assert (await restored.store.get_run(run.id)).status == "completed"
        assert destination.read_bytes() == b"Host change after approval"
        assert await restored.store.list_operations(run_id=run.id) == []


@pytest.mark.asyncio
async def test_written_effect_recovers_before_native_tool_checkpoint(settings, monkeypatch):
    driver = DocumentDriver(stages=[[document()]])
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        project, chat, run = await begin(runtime)
        review = (await runtime.view(chat.id))["pending_review"]
        monkeypatch.setattr(runtime, "_ensure_worker", lambda _: None)
        queued = await runtime.decide(run.id, review["review_token"], decisions(review))
        # Commit the real effect while deliberately leaving the SDK at its interrupt.
        await runtime.store.set_status(run.id, "running")
        receipt = await runtime.workspace.save(
            queued,
            f"phase2:{run.user_source_id}:0:0",
            "/project/safePaw.md",
            "# SafePaw\n",
            bind_reference=True,
        )
        assert receipt["verified"] and receipt["bound"]
        destination = project_root(settings) / "safePaw.md"
        stamp = destination.stat().st_mtime_ns
        reference = await runtime.store.get_reference(project.id)
    async with Runtime.open(settings, model_factory=driver.factory) as restored:
        await idle(restored)
        assert (await restored.store.get_run(run.id)).status == "completed"
        assert len(await restored.store.list_operations(run_id=run.id)) == 1
        assert destination.read_bytes() == b"# SafePaw\n"
        assert destination.stat().st_mtime_ns == stamp
        assert await restored.store.get_reference(project.id) == reference


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/project/.hidden.md", "/project/plain.md"])
async def test_hidden_and_normal_project_files_require_native_review(settings, path):
    driver = DocumentDriver(stages=[[document(path, bind=False)]])
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        _project, chat, run = await begin(runtime)
        review = (await runtime.view(chat.id))["pending_review"]
        assert review and not list(project_root(settings).iterdir())
        await runtime.decide(run.id, review["review_token"], decisions(review))
        await idle(runtime)
        assert (await runtime.store.get_run(run.id)).status == "completed"
        assert (project_root(settings) / path.removeprefix("/project/")).is_file()


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/project/./plain.md", "../outside.md"])
async def test_ambiguous_project_paths_can_be_rejected_but_not_approved(settings, path):
    driver = DocumentDriver(stages=[[document(path, bind=False)]])
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        _project, chat, run = await begin(runtime)
        review = (await runtime.view(chat.id))["pending_review"]
        with pytest.raises(WorkspaceError, match="protected or ambiguous"):
            await runtime.decide(run.id, review["review_token"], decisions(review))
        await runtime.decide(run.id, review["review_token"], decisions(review, "reject"))
        await idle(runtime)
        assert (await runtime.store.get_run(run.id)).status == "completed"
        assert not list(project_root(settings).iterdir())
        assert not (project_root(settings).parent / "outside.md").exists()
