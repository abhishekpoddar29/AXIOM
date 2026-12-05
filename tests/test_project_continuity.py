"""Phase 3 acceptance through the archive and real SDK graphs with offline models."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from time import perf_counter
from uuid import uuid4

import aiosqlite
import pytest
from langchain_core.messages import AIMessage, ToolMessage
from test_api import API, api
from test_runtime import Call, Driver, idle
from test_tool_lifecycle import DocumentDriver, decisions, document, project_root
from test_tool_lifecycle import settings as settings

from axiom.memory import History
from axiom.runtime import Runtime
from axiom.storage import ConflictError, StaleHistoryError, Store

pytestmark = pytest.mark.asyncio
_CHOICE = "  I choose SQLite for HeavenPaw's database. Use paw_db-v2.  "
_CHANGE = "Change of plan. We are switching the HeavenPaw database to MariaDB."


async def archive(store, chat, text, sources=(), *, selection=None):
    run, _ = await store.submit(chat.id, str(uuid4()), text, selection or {})
    await store.finalize(run.id, "completed", list(sources), {})
    return run


def source(role, content, **metadata):
    return {"id": str(uuid4()), "role": role, "content": content, "metadata": metadata}


def tool_call(name, **args):
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": name}])


@dataclass
class HistoryDriver(Driver):
    choice_id: str = ""

    def answer(self, call: Call) -> AIMessage:
        if call.text == "Delegate the database lookup.":
            delegated = next(
                (
                    item
                    for item in call.messages
                    if isinstance(item, ToolMessage) and item.name == "task"
                ),
                None,
            )
            if delegated is not None:
                return AIMessage(content=delegated.content)
            return tool_call(
                "task",
                description="Find the earlier database choice.",
                subagent_type="general-purpose",
            )
        if call.text not in {"Find the earlier database choice.", _CHANGE}:
            return super().answer(call)
        results = {
            message.name: json.loads(message.content)
            for message in call.messages
            if isinstance(message, ToolMessage)
            and message.name
            in {
                "search_history",
                "read_history_source",
            }
        }
        if "search_history" not in results:
            return tool_call("search_history", query="SQLite")
        if "read_history_source" not in results:
            item = next(
                item
                for item in results["search_history"]["items"]
                if item["source_id"] == self.choice_id
            )
            return tool_call(
                "read_history_source", source_id=self.choice_id, revision=item["revision"]
            )
        evidence = results["read_history_source"]
        assert evidence["status"] == "user_statement" and evidence["text"] == _CHOICE
        if call.text == _CHANGE:
            return tool_call(
                "supersede_history_source",
                source_id=self.choice_id,
                revision=evidence["revision"],
                correction_quote=_CHANGE,
            )
        return AIMessage(content=f"{evidence['text']} [{evidence['source_id']}]")


async def test_scoped_search_exact_read_and_timeline_survive_backfill(tmp_path, capsys):
    path = tmp_path / "history.sqlite3"
    proposal = source(
        "assistant",
        [
            {"type": "thinking", "text": "reasoningneedle"},
            {"type": "text", "text": "I propose PostgreSQL for the database."},
        ],
        tool_calls=[{"args": {"content": "rawargumentneedle"}}],
    )
    store = await Store.open(path)
    try:
        project = await store.create_project("HeavenPaw")
        first, second = [await store.create_chat(project.id) for _ in range(2)]
        foreign = await store.create_project("Other")
        other = await store.create_chat(foreign.id)
        personal, private = [await store.create_chat() for _ in range(2)]
        proposed, _ = await store.submit(
            first.id, str(uuid4()), "What should the database use?", {}
        )
        queued, _ = await store.submit(first.id, str(uuid4()), "An unrelated queued turn", {})
        await store.finalize(proposed.id, "completed", [proposal], {})
        await store.finalize(queued.id, "completed", [], {})
        selected = await archive(store, first, _CHOICE, [source("tool", "rawreadneedle")])
        for turn in range(30):
            await archive(store, first, f"Unrelated turn {turn}")
        multilingual = "  डेटाबेस का निर्णय — café 🐾\n" + "選択🐾" * 1600
        long = await archive(store, second, multilingual)
        await archive(store, other, "SQLite foreignneedle")
        secret = await archive(store, personal, "SQLite personalneedle")
        # Reset the app projection and leave a real SDK-owned table sentinel.
    finally:
        await store.close()
    async with aiosqlite.connect(path) as conn:
        await conn.execute("DELETE FROM axiom_history")
        await conn.execute("DELETE FROM axiom_history_migration")
        await conn.execute("UPDATE axiom_schema_version SET version=4")
        await conn.execute("CREATE TABLE checkpoints (sentinel TEXT)")
        await conn.execute("INSERT INTO checkpoints VALUES ('untouched')")
        await conn.commit()

    for _ in range(2):
        store = await Store.open(path)
        try:
            history = History(store)
            scope = await store.history_scope(second.id)
            start = perf_counter()
            matches = await history.search(scope, "SQLite")
            exact = await history.read(scope, matches["items"][0]["source_id"])
            elapsed_ms = (perf_counter() - start) * 1000
            with capsys.disabled():
                print(f"\nSQLite search + exact read on the 30-turn fixture: {elapsed_ms:.2f} ms")
            assert exact["text"] == _CHOICE and exact["source_id"] == selected.user_source_id
            assert exact["status"] == "user_statement" and len(matches["items"]) == 1
            assert (await history.read(scope, proposal["id"]))["status"] == "discussion"
            for query in ("paw_db-v2", "डेटाबेस cafe"):
                assert len((await history.search(scope, query))["items"]) == 1
            for query in (
                "reasoningneedle",
                "rawreadneedle",
                "rawargumentneedle",
                "foreignneedle",
                "personalneedle",
            ):
                assert (await history.search(scope, query))["items"] == []
            for chat in (other, personal, private):
                outsider = await store.history_scope(chat.id)
                assert await history.read(outsider, selected.user_source_id) == {
                    "status": "unavailable"
                }
            assert await history.read(scope, secret.user_source_id) == {"status": "unavailable"}
            assert await history.read(scope, "missing") == {"status": "unavailable"}
            first_page = await history.timeline(scope, limit=2)
            assert first_page["items"][1]["source_id"] == queued.user_source_id
            with pytest.raises(ValueError, match="cursor"):
                await history.timeline(
                    await store.history_scope(other.id), first_page["next_cursor"]
                )
            with pytest.raises(ValueError, match="cursor"):
                await history.search(scope, "SQLite", first_page["next_cursor"])
            first_hits = await history.search(scope, "Unrelated", limit=2)
            with pytest.raises(ValueError, match="cursor"):
                await history.search(scope, "SQLite", first_hits["next_cursor"])
            more_hits = await history.search(scope, "Unrelated", first_hits["next_cursor"], limit=2)
            assert (
                len({item["source_id"] for item in first_hits["items"] + more_hits["items"]}) == 4
            )
            continued = await history.timeline(scope, first_page["next_cursor"], limit=2)
            assert [item["source_id"] for item in continued["items"]] == [
                proposal["id"],
                selected.user_source_id,
            ]
            parts = await history.read(scope, long.user_source_id)
            text = parts["text"]
            while parts["next_cursor"]:
                parts = await history.read(scope, long.user_source_id, parts["next_cursor"])
                text += parts["text"]
            assert text == multilingual
        finally:
            await store.close()
    async with (
        aiosqlite.connect(path) as conn,
        conn.execute("SELECT sentinel FROM checkpoints") as rows,
    ):
        assert await rows.fetchone() == ("untouched",)


async def test_native_agent_recovers_exact_choice_then_records_natural_correction(settings):
    driver = HistoryDriver()
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        store = runtime.store
        project = await store.create_project("HeavenPaw")
        first, second, third, delegated = [await store.create_chat(project.id) for _ in range(4)]
        await archive(store, first, "Database?", [source("assistant", "I suggest PostgreSQL.")])
        choice = await archive(store, first, _CHOICE)
        driver.choice_id = choice.user_source_id
        for turn in range(30):
            await archive(store, first, f"Unrelated turn {turn}")
        initial = await store.history_scope(first.id)
        recall = await runtime.submit(
            second.id, "Find the earlier database choice.", "flash", str(uuid4())
        )
        await idle(runtime)
        answer = (await runtime.view(second.id))["messages"][-1]["content"]
        assert answer == f"{_CHOICE} [{choice.user_source_id}]"
        assert [s.role for s in await store.list_sources(second.id) if s.run_id == recall.id] == [
            "user",
            "assistant",
        ]
        await runtime.submit(delegated.id, "Delegate the database lookup.", "flash", str(uuid4()))
        await idle(runtime)
        assert (
            choice.user_source_id in (await runtime.view(delegated.id))["messages"][-1]["content"]
        )
        assert await store.history_scope(first.id) == initial
        correction = await runtime.submit(third.id, _CHANGE, "flash", str(uuid4()))
        await idle(runtime)
        assert (await store.get_run(correction.id)).outcome["reason"] == "history_superseded"
        scope = await store.history_scope(first.id)
        old = await runtime.history.read(scope, choice.user_source_id)
        assert old["text"] == _CHOICE and old["status"] == "superseded"
        assert old["superseded_by"] == correction.user_source_id
        assert await runtime.history.validate(scope, choice.user_source_id, old["revision"]) is None
        assert (await runtime.history.read(scope, correction.user_source_id))["text"] == _CHANGE
        with pytest.raises(StaleHistoryError):
            await runtime.history.read(initial, choice.user_source_id)
        # Withdrawing the original bytes also withdraws the earlier tool-backed quote.
        await runtime.change_history_source(
            first.id, choice.user_source_id, old["revision"], replacement=None
        )
        scope = await store.history_scope(second.id)
        assert (await runtime.history.search(scope, "SQLite"))["items"] == []
        assert all(
            _CHOICE not in message["content"]
            for message in (await runtime.view(second.id))["messages"]
        )


async def test_revision_checked_http_edit_and_delete(settings):
    async with (
        Runtime.open(settings, model_factory=Driver().factory) as runtime,
        api(runtime, settings) as client,
    ):
        chat, outsider = [await runtime.store.create_chat() for _ in range(2)]
        run = await archive(
            runtime.store,
            chat,
            "Original needle " * 400,
            selection=await runtime._selection(chat.id, "flash"),
        )
        route = f"{API}/chats/{chat.id}/sources/{run.user_source_id}"
        unknown = f"{API}/chats/{outsider.id}/sources/{run.user_source_id}"
        first = (await client.get(route)).json()
        assert first["revision"] == 1 and first["next_cursor"]
        edit = {"replacement": "  Revised needle.  ", "revision": 1}
        assert (await client.patch(unknown, json=edit)).status_code == 404
        assert (await client.get(unknown)).json() == {"status": "unavailable"}
        assert (await client.patch(route, json=edit)).status_code == 204
        assert (await client.patch(route, json=edit)).status_code == 204
        assert (
            await client.patch(route, json={**edit, "replacement": "lost update"})
        ).status_code == 409
        assert (await client.get(route, params={"revision": 1})).json() == {
            "status": "stale_revision"
        }
        assert (await client.get(route, params={"cursor": first["next_cursor"]})).status_code == 422
        snapshot = (await client.get(f"{API}/chats/{chat.id}")).json()
        assert snapshot["messages"] == [
            {
                "role": "user",
                "content": edit["replacement"],
                "source_id": run.user_source_id,
                "revision": 2,
            }
        ]
        scope = await runtime.store.history_scope(chat.id)
        assert (await runtime.history.search(scope, "Original"))["items"] == []
        assert len((await runtime.history.search(scope, "Revised"))["items"]) == 1
        assert (
            await client.patch(route, json={"replacement": None, "revision": 2})
        ).status_code == 204
        assert (await client.get(route)).json() == {"status": "unavailable"}


async def test_history_change_fences_live_queued_and_paused_work(settings, monkeypatch):
    slow = Driver()
    slow.block("Keep this run active")
    review_driver = DocumentDriver(stages=[[document(bind=False)]])
    review_chat_ids = set()

    def factory(selection):
        return (review_driver if selection["chat_id"] in review_chat_ids else slow).factory(
            selection
        )

    async with Runtime.open(settings, model_factory=factory) as runtime:
        store = runtime.store
        project = await store.create_project("HeavenPaw")
        await runtime.configure_workspace(project.id, "fixture", "review", 0)
        seed, review_chat, approved_chat, live_chat = [
            await store.create_chat(project.id) for _ in range(4)
        ]
        review_chat_ids.update((review_chat.id, approved_chat.id))
        await archive(store, seed, "Disposable context")
        paused = await runtime.submit(
            review_chat.id, "Save the reviewed note", "flash", str(uuid4())
        )
        approved = await runtime.submit(
            approved_chat.id, "Save another note", "flash", str(uuid4())
        )
        await idle(runtime)
        review = (await runtime.view(review_chat.id))["pending_review"]
        assert review is not None
        approved_review = (await runtime.view(approved_chat.id))["pending_review"]
        with monkeypatch.context() as deferred:
            deferred.setattr(runtime, "_ensure_worker", lambda chat_id: None)
            accepted = await runtime.decide(
                approved.id,
                approved_review["review_token"],
                decisions(approved_review),
            )
            assert accepted.status == "queued" and accepted.outcome.get("review_decision")
        scratch = await runtime.submit(
            live_chat.id, "scratch before finalization", "flash", str(uuid4())
        )
        await idle(runtime)
        snapshot = await runtime._agent(scratch, inspect_only=True).aget_state(
            runtime._config(scratch)
        )
        assert "/recovery-note.txt" in snapshot.values["files"]
        slow.calls.clear()
        active = await runtime.submit(live_chat.id, "Keep this run active", "flash", str(uuid4()))
        await slow.wait_started("Keep this run active")
        await runtime.stop(active.id)
        await idle(runtime)
        slow.started["Keep this run active"].clear()
        await runtime.resume(active.id)
        await slow.wait_started("Keep this run active")
        queued = await runtime.submit(live_chat.id, "Queued before deletion", "flash", str(uuid4()))
        assert (await store.get_run(active.id)).status == "running"
        assert (await store.get_run(queued.id)).status == "queued"
        real_purge = runtime.saver.adelete_thread

        async def fail_once(thread_id):
            if thread_id == review_chat.thread_id:
                raise OSError("Simulate a process loss before the retired review is purged.")
            await real_purge(thread_id)

        monkeypatch.setattr(runtime.saver, "adelete_thread", fail_once)
        await runtime.delete_chat(seed.id)
        await idle(runtime)
        for stale in (active, queued, paused, approved):
            run = await store.get_run(stale.id)
            assert run.status == "cancelled" and run.outcome["reason"] == "history_invalidated"
            assert "review_decision" not in run.outcome
        assert (await runtime.view(review_chat.id))["pending_review"] is None
        with pytest.raises(ConflictError, match="waiting for a review"):
            await runtime.decide(paused.id, review["review_token"], decisions(review))
        assert [call.text for call in slow.calls] == ["Keep this run active"] * 2
        assert list(project_root(settings).iterdir()) == []
    async with Runtime.open(settings, model_factory=factory) as reopened:
        assert await reopened.store.retired_threads() == []
        assert await reopened.saver.aget_tuple(reopened._config(paused)) is None
        assert await reopened.saver.aget_tuple(reopened._config(approved)) is None
        assert await reopened.saver.aget_tuple(reopened._config(scratch)) is None
        await reopened.submit(live_chat.id, "Continue on fresh context", "flash", str(uuid4()))
        await idle(reopened)
        assert all(message.id != active.user_source_id for message in slow.calls[-1].messages)


async def test_invalidation_drains_and_retains_an_effect_already_started(settings, monkeypatch):
    text = "Save the document now"
    driver = DocumentDriver(stages=[[document(content="receiptpayloadneedle", bind=False)]])
    entered, release = asyncio.Event(), asyncio.Event()
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        store = runtime.store
        project = await store.create_project("HeavenPaw")
        await runtime.configure_workspace(project.id, "fixture", "edit", 0)
        seed, worker = [await store.create_chat(project.id) for _ in range(2)]
        earlier = await archive(store, seed, "Remove this context")
        original = runtime.workspace._apply_effect

        async def held_effect(*args):
            driver.block(text)
            entered.set()
            await release.wait()
            return await original(*args)

        monkeypatch.setattr(runtime.workspace, "_apply_effect", held_effect)
        run = await runtime.submit(worker.id, text, "flash", str(uuid4()))
        try:
            await asyncio.wait_for(entered.wait(), 10)
            deletion = asyncio.create_task(
                runtime.change_history_source(
                    seed.id,
                    earlier.user_source_id,
                    1,
                    replacement=None,
                )
            )
            await asyncio.sleep(0)
            assert not deletion.done()
        finally:
            release.set()
        await deletion
        await idle(runtime)
        assert (project_root(settings) / "safePaw.md").read_text() == "receiptpayloadneedle"
        [operation] = await store.list_operations(run_id=run.id)
        assert operation.status == "verified" and "content" not in operation.payload
        assert (await runtime.view(worker.id))["runs"][-1]["outcome"]["workspace_effects"][0][
            "status"
        ] == "verified"
        scope = await store.history_scope(seed.id)
        items = (await runtime.history.search(scope, "safePaw.md"))["items"]
        assert [item["status"] for item in items] == ["verified", "written"]
        receipt = await runtime.history.read(scope, items[0]["source_id"])
        assert json.loads(receipt["text"])["digest"] == operation.receipt["digest"]
        assert (await runtime.history.search(scope, "receiptpayloadneedle"))["items"] == []


@pytest.mark.parametrize("phase", [2, 3, "4A.1", "4A.2"])
async def test_pending_review_can_resume_after_upgrade(settings, phase):
    driver = DocumentDriver(stages=[[document(bind=False)]])
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        project = await runtime.store.create_project(f"Phase {phase} project")
        await runtime.configure_workspace(project.id, "fixture", "review", 0)
        chat = await runtime.store.create_chat(project.id)
        selection = await runtime._selection(chat.id, "flash")
        if phase == 2:
            selection.pop("mcp_servers")
            selection["execution_id"] = runtime._compatible_execution_ids[-1]
            selection.pop("history_epoch")
        elif phase == 3:
            selection.pop("mcp_servers")
            selection["execution_id"] = runtime._phase3_execution_id
        elif phase == "4A.1":
            selection["execution_id"] = runtime._mcp_foundation_execution_id
        else:
            selection["execution_id"] = runtime._browser_observation_execution_id
        run, _ = await runtime.store.submit(chat.id, "legacy", "Save legacy note", selection)
        runtime._ensure_worker(chat.id)
        await idle(runtime)
        review = (await runtime.view(chat.id))["pending_review"]
        assert review and review["can_decide"]
    previous_schema = {2: 4, 3: 5, "4A.1": 5, "4A.2": 6}[phase]
    async with aiosqlite.connect(settings.data_dir / "axiom.sqlite3") as connection:
        await connection.execute("UPDATE axiom_schema_version SET version=?", (previous_schema,))
        await connection.commit()
    async with Runtime.open(settings, model_factory=driver.factory) as reopened:
        current = (await reopened.view(chat.id))["pending_review"]
        assert current["review_token"] == review["review_token"]
        await reopened.decide(run.id, review["review_token"], decisions(review))
        await idle(reopened)
        assert (await reopened.store.get_run(run.id)).status == "completed"
        assert (project_root(settings) / "safePaw.md").read_text() == "# SafePaw\n"
