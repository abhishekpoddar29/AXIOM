"""Observable durability/idempotency boundaries using isolated real SQLite databases."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import aiosqlite
import pytest

from axiom.storage import (
    SCHEMA_VERSION,
    ConflictError,
    DataDirectoryInUseError,
    DataDirectoryLease,
    SchemaVersionError,
    StorageError,
    Store,
)


@pytest.fixture
async def store(tmp_path: Path):
    instance = await Store.open(tmp_path / "axiom.sqlite3")
    try:
        yield instance
    finally:
        await instance.close()


async def test_projects_chats_and_selection_preserve_identity_across_reopen(tmp_path: Path):
    path = tmp_path / "shared.sqlite3"
    selection = {"model": "flash", "options": {"thinking": "enabled"}}
    async with aiosqlite.connect(path) as conn:
        await conn.execute("CREATE TABLE checkpoints (sentinel TEXT)")
        await conn.execute("INSERT INTO checkpoints VALUES ('upstream-owned')")
        await conn.commit()
    first = await Store.open(path)
    project = await first.create_project("Same display name", "C:/projects/one")
    other = await first.create_project("Same display name", "C:/projects/two")
    chat = await first.create_chat(project.id, "Work")
    projectless = await first.create_chat()
    run, created = await first.submit(chat.id, "submit-1", "  Exact original text.  ", selection)
    selection["options"]["thinking"] = "disabled"
    assert created
    await first.close()
    reopened = await Store.open(path)
    try:
        assert await reopened.get_chat(chat.id) == chat
        assert (await reopened.get_run(run.id)).selection["options"]["thinking"] == "enabled"
        assert await reopened.list_chats(project.id) == [chat]
        assert await reopened.list_chats(other.id) == []
        assert await reopened.list_chats() == [projectless]
        assert [p.id for p in await reopened.list_projects()] == [project.id, other.id]
        sources = await reopened.list_sources(chat.id)
        assert sources[0].content == "  Exact original text.  "
        assert sources[0].id == run.user_source_id
        assert sources[0].project_id == project.id
        assert (await reopened.get_project(project.id)).source_revision == 1
        async with aiosqlite.connect(path) as conn:
            async with conn.execute("SELECT sentinel FROM checkpoints") as cursor:
                assert (await cursor.fetchone())[0] == "upstream-owned"
    finally:
        await reopened.close()


async def test_duplicate_submission_is_one_run_and_conflicting_payload_is_rejected(store: Store):
    chat = await store.create_chat()
    calls = await asyncio.gather(
        *[store.submit(chat.id, "same-submit", "Hello", {"model": "flash"}) for _ in range(5)]
    )
    assert sum(created for _, created in calls) == 1
    assert len({run.id for run, _ in calls}) == 1
    assert len(await store.list_runs(chat.id)) == len(await store.list_sources(chat.id)) == 1
    for text, selection in [("Changed", {"model": "flash"}), ("Hello", {"model": "pro"})]:
        with pytest.raises(ConflictError):
            await store.submit(chat.id, "same-submit", text, selection)
    other = await store.create_chat()
    with pytest.raises(ConflictError):
        await store.submit(other.id, "same-submit", "Hello", {"model": "flash"})
    assert await store.list_sources(other.id) == []


async def test_project_creation_commits_its_initial_workspace_in_the_same_transaction(
    store: Store, monkeypatch: pytest.MonkeyPatch
):
    workspace = {
        "mount_id": "fixture",
        "host_path": "C:/fixture",
        "container_path": "/project",
        "root_identity": {"device": 1, "inode": 42},
        "mode": "review",
        "revoked": False,
    }
    project = await store.create_project("Bound from creation", workspace=workspace)
    binding = await store.get_workspace(project.id)
    assert binding is not None
    assert binding.revision == 1 and binding.payload == workspace

    set_workspace = store._set_workspace

    async def fail_after_binding(project_id, payload, expected_revision):
        await set_workspace(project_id, payload, expected_revision)
        raise ConflictError("Binding commit failed.")

    with monkeypatch.context() as patch:
        patch.setattr(store, "_set_workspace", fail_after_binding)
        with pytest.raises(ConflictError, match="Binding commit failed"):
            await store.create_project("Failed creation", project_id="retry", workspace=workspace)

    assert await store.get_project("retry") is None
    assert await store.get_workspace("retry") is None
    retried = await store.create_project("Retry", project_id="retry", workspace=workspace)
    assert (await store.get_workspace(retried.id)).revision == 1


async def test_finalization_is_atomic_and_idempotent_preserving_native_content(store: Store):
    project = await store.create_project("Project")
    chat = await store.create_chat(project.id)
    run, _ = await store.submit(chat.id, "submit", "Question", {"model": "flash"})
    blocks = [{"type": "text", "text": "Native block answer"}]
    final_sources = [{"id": "answer", "role": "assistant", "content": blocks, "metadata": {}}]
    outcome = {"usage": {"input_tokens": 4}, "known_effects": [], "unfinished": []}
    done = await store.finalize(run.id, "completed", final_sources, outcome)
    assert await store.finalize(run.id, "completed", final_sources, outcome) == done
    assert done.status == "completed" and done.outcome == outcome
    assert (await store.get_project(project.id)).source_revision == 2
    sources = await store.list_sources(chat.id)
    assert [s.ordinal for s in sources] == [1, 2]
    assert sources[1].content == blocks and sources[1].digest
    with pytest.raises(ConflictError):
        await store.finalize(run.id, "failed", [], {"reason": "a different result"})
    with pytest.raises(ConflictError):
        await store.set_status(run.id, "running")
    assert len(await store.list_sources(chat.id)) == 2


async def test_invalid_final_batch_rolls_back_earlier_sources_and_revision(store: Store):
    project = await store.create_project("Project")
    chat = await store.create_chat(project.id)
    first, _ = await store.submit(chat.id, "first", "One", {})
    second, _ = await store.submit(chat.id, "second", "Two", {})
    with pytest.raises(ConflictError):
        await store.finalize(
            first.id,
            "completed",
            [
                {"id": "new-source", "role": "assistant", "content": "Partial"},
                {
                    "id": second.user_source_id,
                    "role": "assistant",
                    "content": "Conflicting identity",
                },
            ],
            {},
        )
    assert (await store.get_run(first.id)).status == "queued"
    assert [s.id for s in await store.list_sources(chat.id)] == [
        first.user_source_id,
        second.user_source_id,
    ]
    assert (await store.get_project(project.id)).source_revision == 2
    third, _ = await store.submit(chat.id, "third", "Three", {})
    assert third.order == 3


async def test_cancellation_during_submission_rolls_back_run_source_and_revision(
    store: Store,
    monkeypatch: pytest.MonkeyPatch,
):
    project = await store.create_project("Project")
    chat = await store.create_chat(project.id)
    inserted, release = asyncio.Event(), asyncio.Event()
    original = store._insert_source

    async def pause_after_source(*args, **kwargs):
        result = await original(*args, **kwargs)
        inserted.set()
        await release.wait()
        return result

    monkeypatch.setattr(store, "_insert_source", pause_after_source)
    task = asyncio.create_task(store.submit(chat.id, "cancel", "Keep atomic", {}))
    await inserted.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await store.list_runs() == []
    assert await store.list_sources(chat.id) == []
    assert (await store.get_project(project.id)).source_revision == 0
    monkeypatch.setattr(store, "_insert_source", original)
    retry, created = await store.submit(chat.id, "cancel", "Keep atomic", {})
    assert created and retry.order == 1


async def test_interrupted_outcome_survives_reopen_without_invented_reply(tmp_path: Path):
    path = tmp_path / "restart.sqlite3"
    instance = await Store.open(path)
    chat = await instance.create_chat()
    run, _ = await instance.submit(chat.id, "unfinished", "Continue this task", {})
    outcome = {"reason": "cancelled", "known_effects": ["scratch updated"], "unfinished": ["reply"]}
    await instance.set_status(run.id, "running")
    await instance.set_status(run.id, "interrupted", outcome)
    await instance.close()
    instance = await Store.open(path)
    try:
        recovered = await instance.get_run(run.id)
        assert recovered.status == "interrupted" and recovered.outcome == outcome
        assert [s.role for s in await instance.list_sources(chat.id)] == ["user"]
        assert (await instance.set_status(run.id, "queued")).outcome == outcome
        await instance.finalize(run.id, "cancelled", [], outcome)
        assert [s.role for s in await instance.list_sources(chat.id)] == ["user"]
    finally:
        await instance.close()


async def test_partial_checkpoint_sources_survive_resume_and_terminal_publication(store: Store):
    project = await store.create_project("Partial work")
    chat = await store.create_chat(project.id)
    run, _ = await store.submit(chat.id, "partial", "Use the harmless tool", {})
    pending = {
        "id": "assistant-call",
        "role": "assistant",
        "content": "",
        "metadata": {"tool_calls": [{"id": "call-1", "name": "echo", "args": {"value": "hello"}}]},
    }
    paused = await store.finalize(run.id, "paused", [pending], {"unfinished": ["tool call"]})
    assert paused.status == "paused"
    assert (await store.get_project(project.id)).source_revision == 2
    await store.finalize(run.id, "interrupted", [pending], {"reason": "cancelled"})
    assert (await store.get_project(project.id)).source_revision == 2
    await store.set_status(run.id, "queued")
    results = [
        pending,
        {
            "id": "tool-result",
            "role": "tool",
            "content": "hello",
            "metadata": {"tool_call_id": "call-1"},
        },
        {"id": "assistant-final", "role": "assistant", "content": "hello", "metadata": {}},
    ]
    completed = await store.finalize(run.id, "completed", results, {"unfinished": []})
    assert completed.status == "completed"
    sources = await store.list_sources(chat.id)
    assert [s.id for s in sources] == [
        run.user_source_id,
        "assistant-call",
        "tool-result",
        "assistant-final",
    ]
    assert [s.ordinal for s in sources] == [1, 2, 3, 4]
    assert sources[1].metadata == pending["metadata"]
    assert (await store.get_project(project.id)).source_revision == 4
    assert await store.finalize(run.id, "completed", results, {"unfinished": []}) == completed
    with pytest.raises(ConflictError):
        await store.finalize(run.id, "interrupted", [], {"reason": "late cancellation"})


async def test_queue_order_is_durable_and_cross_project_sources_stay_separate(store: Store):
    project = await store.create_project("A")
    other = await store.create_project("B")
    chat = await store.create_chat(project.id)
    foreign = await store.create_chat(other.id)
    runs = [await store.submit(chat.id, f"run-{i}", str(i), {}) for i in range(3)]
    foreign_run, _ = await store.submit(foreign.id, "foreign", "Private", {})
    assert [r.order for r in await store.list_runs(chat.id)] == [1, 2, 3]
    assert {s.run_id for s in await store.list_sources(chat.id)} == {r.id for r, _ in runs}
    assert foreign_run.id not in {r.id for r in await store.list_runs(chat.id)}
    with pytest.raises(StorageError):
        await store.create_chat("missing-project")


async def test_archive_sources_preserves_active_status_and_deduplicates_finalized_native_receipts(
    store: Store,
):
    project = await store.create_project("Receipts")
    chat = await store.create_chat(project.id)
    run, _ = await store.submit(chat.id, "receipts", "Keep useful evidence", {})
    before = await store.set_status(run.id, "running", {"unfinished": True})
    receipts = [
        {
            "id": "native-ai-receipt",
            "role": "assistant",
            "content": "",
            "metadata": {"message_id": "native-ai", "usage": {"input_tokens": 5}},
        },
        {
            "id": "native-tool-receipt",
            "role": "tool",
            "content": [{"type": "text", "text": "Observed result"}],
            "metadata": {"message_id": "native-tool", "tool_call_id": "call-1"},
        },
    ]
    await store.archive_sources(run.id, receipts)
    await store.archive_sources(run.id, receipts)
    assert await store.get_run(run.id) == before
    assert (await store.get_project(project.id)).source_revision == 3
    sources = await store.list_sources(chat.id)
    assert [s.ordinal for s in sources] == [1, 2, 3]
    assert sources[-1].content == receipts[-1]["content"]
    await store.finalize(run.id, "completed", receipts, {"unfinished": False})
    assert len(await store.list_sources(chat.id)) == 3
    assert (await store.get_project(project.id)).source_revision == 3
    await store.archive_sources(run.id, receipts)
    assert (await store.get_run(run.id)).status == "completed"


async def test_archive_batch_conflict_and_terminal_append_roll_back_every_new_source(store: Store):
    project = await store.create_project("Atomic receipts")
    chat = await store.create_chat(project.id)
    run, _ = await store.submit(chat.id, "atomic-receipts", "Original", {})
    receipt = {"id": "known", "role": "tool", "content": "Original result", "metadata": {}}
    new = {"id": "new", "role": "tool", "content": "New result", "metadata": {}}
    await store.archive_sources(run.id, [receipt])
    with pytest.raises(ConflictError):
        await store.archive_sources(run.id, [new, {**receipt, "content": "Changed result"}])
    assert [s.id for s in await store.list_sources(chat.id)] == [run.user_source_id, "known"]
    assert (await store.get_project(project.id)).source_revision == 2
    assert (await store.get_run(run.id)).status == "queued"
    await store.finalize(run.id, "completed", [], {"unfinished": False})
    with pytest.raises(ConflictError, match="finalized"):
        await store.archive_sources(run.id, [receipt, new])
    assert [s.id for s in await store.list_sources(chat.id)] == [run.user_source_id, "known"]
    assert (await store.get_project(project.id)).source_revision == 2


async def test_newer_schema_is_refused_without_wiping_application_or_upstream_data(tmp_path: Path):
    path = tmp_path / "future.sqlite3"
    instance = await Store.open(path)
    project = await instance.create_project("Retain")
    await instance.close()
    async with aiosqlite.connect(path) as conn:
        await conn.execute("UPDATE axiom_schema_version SET version=?", (SCHEMA_VERSION + 1,))
        await conn.commit()
    with pytest.raises(SchemaVersionError):
        await Store.open(path)
    async with aiosqlite.connect(path) as conn:
        async with conn.execute("SELECT id FROM axiom_projects") as cursor:
            assert (await cursor.fetchone())[0] == project.id
        async with conn.execute("SELECT version FROM axiom_schema_version") as cursor:
            assert (await cursor.fetchone())[0] == SCHEMA_VERSION + 1


async def _workspace(store: Store):
    project = await store.create_project("Document project")
    chat = await store.create_chat(project.id)
    run, _ = await store.submit(chat.id, f"request-{chat.id}", "Save this document", {})
    binding = await store.set_workspace(
        project.id,
        {
            "mount_id": "fixture",
            "host_path": "C:/fixture",
            "container_path": "/project",
            "root_identity": {"device": 1, "inode": 42},
            "mode": "edit",
            "revoked": False,
        },
        expected_revision=0,
    )
    payload = {
        "path": "safePaw.md",
        "content": "# Exact retained draft\n",
        "source_id": run.user_source_id,
        "workspace_revision": binding.revision,
        "root_identity": binding.payload["root_identity"],
        "bind_reference": True,
    }
    receipt = {"path": "safePaw.md", "digest": "a" * 64, "identity": {"device": 1, "inode": 43}}
    return project, chat, run, binding, payload, receipt


async def test_workspace_binding_cas_revocation_and_operation_intent_survive_reopen(tmp_path: Path):
    path = tmp_path / "documents.sqlite3"
    instance = await Store.open(path)
    project, chat, run, binding, payload, _ = await _workspace(instance)
    operation, created = await instance.prepare_operation(
        run.id, "save-1", "call-1", "save", payload
    )
    assert created and operation.project_id == project.id and operation.chat_id == chat.id
    with pytest.raises(ConflictError):
        await instance.set_workspace(project.id, binding.payload, expected_revision=0)
    revoked = await instance.revoke_workspace(project.id, expected_revision=binding.revision)
    assert revoked.revision == 2 and revoked.payload["mode"] == "discussion"
    assert revoked.payload["revoked"] is True
    await instance.close()
    instance = await Store.open(path)
    try:
        assert await instance.get_workspace(project.id) == revoked
        assert await instance.get_operation(operation.id) == operation
        assert (await instance.get_project(project.id)).source_revision == 1
        assert (await instance.list_operations(chat_id=chat.id, unfinished_only=True))[
            0
        ].payload == payload
    finally:
        await instance.close()


async def test_workspace_operation_duplicate_conflict_and_scope_are_enforced(store: Store):
    project, chat, run, _, payload, _ = await _workspace(store)
    original, created = await store.prepare_operation(
        run.id, "save-op", "tool-call", "save", payload
    )
    replay, created_again = await store.prepare_operation(
        run.id, "save-op", "tool-call", "save", payload
    )
    assert created and not created_again and replay == original
    with pytest.raises(ConflictError):
        await store.prepare_operation(
            run.id, "save-op", "tool-call", "save", {**payload, "content": "Changed"}
        )
    with pytest.raises(ConflictError):
        await store.prepare_operation(run.id, "save-op", "different-call", "save", payload)
    other_project = await store.create_project("Other")
    other_chat = await store.create_chat(other_project.id)
    other_run, _ = await store.submit(other_chat.id, "other-request", "Other task", {})
    with pytest.raises(ConflictError):
        await store.prepare_operation(other_run.id, "save-op", "tool-call", "save", payload)
    assert await store.list_operations(chat_id=other_chat.id) == []
    assert await store.list_operations(run_id=run.id) == [original]
    assert (await store.get_workspace(project.id)).revision == 1
    projectless = await store.create_chat()
    unbound, _ = await store.submit(projectless.id, "unbound-request", "No project", {})
    with pytest.raises(StorageError):
        await store.prepare_operation(unbound.id, "unbound-op", "unbound-call", "save", {})


async def test_reference_requires_verified_readback_and_keeps_partial_write_receipt(store: Store):
    project, _, run, _, payload, receipt = await _workspace(store)
    await store.prepare_operation(run.id, "save-op", "call", "save", payload)
    await store.update_operation("save-op", "written", receipt)
    with pytest.raises(ConflictError):
        await store.commit_reference("save-op", expected_revision=0)
    assert (await store.get_operation("save-op")).status == "written"
    assert (await store.get_operation("save-op")).receipt == receipt
    assert await store.get_reference(project.id) is None
    await store.update_operation("save-op", "verified", {"path": "safePaw.md"})
    with pytest.raises(ConflictError):
        await store.commit_reference("save-op", expected_revision=0)
    await store.update_operation("save-op", "verified", receipt)
    reference = await store.commit_reference("save-op", expected_revision=0)
    assert reference.revision == 1 and reference.digest == receipt["digest"]
    assert reference.source_id == run.user_source_id and reference.workspace_revision == 1
    assert (await store.get_operation("save-op")).status == "bound"
    assert await store.list_operations(run_id=run.id, unfinished_only=True) == []


async def test_reference_cas_and_old_operation_replay_do_not_restore_superseded_binding(
    store: Store,
):
    project, _, run, _, payload, receipt = await _workspace(store)
    await store.prepare_operation(run.id, "first-save", "call-1", "save", payload)
    await store.update_operation("first-save", "verified", receipt)
    first = await store.commit_reference("first-save", expected_revision=0)
    await store.prepare_operation(
        run.id, "second-save", "call-2", "save", {**payload, "path": "new.md"}
    )
    await store.update_operation(
        "second-save", "verified", {**receipt, "path": "new.md", "digest": "b" * 64}
    )
    with pytest.raises(ConflictError):
        await store.commit_reference("second-save", expected_revision=0)
    assert (await store.get_operation("second-save")).status == "verified"
    second = await store.commit_reference("second-save", expected_revision=1)
    assert second.revision == 2
    assert await store.commit_reference("first-save", expected_revision=999) == first
    assert await store.get_reference(project.id) == second


@pytest.mark.parametrize("defect", ["revoked", "readonly", "root", "source", "no_intent"])
async def test_reference_rejects_stale_or_unauthorized_binding_without_losing_save(
    store: Store,
    defect: str,
):
    project, _, run, binding, payload, receipt = await _workspace(store)
    if defect == "root":
        payload = {**payload, "root_identity": {"device": 9, "inode": 99}}
    elif defect == "source":
        foreign_project = await store.create_project("Foreign")
        foreign_chat = await store.create_chat(foreign_project.id)
        foreign_run, _ = await store.submit(
            foreign_chat.id, "foreign-source", "Foreign content", {}
        )
        payload = {**payload, "source_id": foreign_run.user_source_id}
    elif defect == "no_intent":
        payload = {**payload, "bind_reference": False}
    await store.prepare_operation(run.id, "guarded-save", "call", "save", payload)
    await store.update_operation("guarded-save", "verified", receipt)
    if defect == "revoked":
        await store.revoke_workspace(project.id, expected_revision=binding.revision)
    elif defect == "readonly":
        await store.set_workspace(
            project.id, {**binding.payload, "mode": "readonly"}, expected_revision=1
        )
    with pytest.raises(ConflictError):
        await store.commit_reference("guarded-save", expected_revision=0)
    operation = await store.get_operation("guarded-save")
    assert operation.status == "verified" and operation.receipt == receipt
    assert await store.get_reference(project.id) is None


async def test_unfinished_operations_distinguish_saved_from_reference_binding_pending(store: Store):
    _, _, run, _, payload, receipt = await _workspace(store)
    await store.prepare_operation(
        run.id, "plain-save", "call-1", "save", {**payload, "bind_reference": False}
    )
    await store.update_operation("plain-save", "verified", receipt)
    await store.prepare_operation(run.id, "reference-save", "call-2", "save", payload)
    await store.update_operation("reference-save", "verified", receipt)
    await store.prepare_operation(run.id, "unknown-save", "call-3", "save", payload)
    await store.update_operation("unknown-save", "unknown", {"reason": "process gap"})
    assert [op.id for op in await store.list_operations(run_id=run.id, unfinished_only=True)] == [
        "reference-save",
        "unknown-save",
    ]
    assert len(await store.list_operations(run_id=run.id)) == 3


async def test_project_deletion_fences_all_chats_then_removes_owned_records(store: Store):
    project, saved_chat, saved_run, binding, payload, receipt = await _workspace(store)
    await store.prepare_operation(saved_run.id, "saved", "save-tool", "save_document", payload)
    await store.update_operation("saved", "verified", receipt)
    reference = await store.commit_reference("saved", expected_revision=0)
    await store.finalize(saved_run.id, "completed", [], {})
    await store.begin_chat_deletion(saved_chat.id)
    await store.finish_chat_deletion(saved_chat.id)

    chat = await store.create_chat(project.id, "Second chat")
    run, _ = await store.submit(chat.id, "second-submit", "Keep a queued message", {})
    other_project = await store.create_project("Other project")
    other_chat = await store.create_chat(other_project.id)
    personal_chat = await store.create_chat()
    with pytest.raises(ConflictError, match="Resolve"):
        await store.begin_project_deletion(project.id)
    assert await store.get_project(project.id) is not None
    assert await store.get_chat(chat.id) == chat
    assert await store.get_reference(project.id) == reference

    await store.finalize(run.id, "cancelled", [], {})
    deletion = await store.begin_project_deletion(project.id)
    assert {entry.thread_id for entry in deletion.chats} == {saved_chat.thread_id, chat.thread_id}
    assert await store.pending_project_deletions() == [deletion]
    assert await store.pending_chat_deletions() == []
    assert await store.get_project(project.id) is None
    assert await store.get_chat(chat.id) is None
    assert await store.get_run(run.id) is None
    assert await store.get_workspace(project.id) is None
    assert await store.get_reference(project.id) is None
    with pytest.raises(StorageError, match="Project not found"):
        await store.create_chat(project.id)
    with pytest.raises(StorageError, match="Project not found"):
        await store.set_workspace(project.id, binding.payload, expected_revision=binding.revision)
    with pytest.raises(StorageError, match="Chat not found"):
        await store.submit(chat.id, run.submission_id, "Keep a queued message", {})

    await store.finish_project_deletion(project.id)
    assert (await store.begin_project_deletion(project.id)).completed_at is not None
    assert await store.pending_project_deletions() == []
    assert await store.list_projects() == [other_project]
    assert await store.list_chats(other_project.id) == [other_chat]
    assert await store.list_chats() == [personal_chat]
    with pytest.raises(ConflictError, match="identities"):
        await store.create_project("Reuse deleted ID", project_id=project.id)
    async with aiosqlite.connect(store.path) as connection:
        for table in (
            "axiom_chats",
            "axiom_runs",
            "axiom_sources",
            "axiom_workspace_bindings",
            "axiom_workspace_operations",
            "axiom_reference_bindings",
        ):
            async with connection.execute(
                f"SELECT COUNT(*) FROM {table} WHERE project_id=?", (project.id,)
            ) as cursor:
                assert await cursor.fetchone() == (0,)
        async with connection.execute("PRAGMA foreign_key_check") as cursor:
            assert await cursor.fetchall() == []


@pytest.mark.parametrize("old_version", [1, 2, 3])
async def test_schema_migration_preserves_records_and_upstream_checkpoint(
    tmp_path: Path, old_version: int
):
    path = tmp_path / "migration.sqlite3"
    instance = await Store.open(path)
    project = await instance.create_project("Retain phase one")
    chat = await instance.create_chat(project.id)
    run, _ = await instance.submit(
        chat.id, "old-submit", "Exact phase-one message", {"model": "flash"}
    )
    await instance.close()
    async with aiosqlite.connect(path) as conn:
        await conn.execute("DROP TABLE axiom_project_deletions")
        if old_version < 3:
            await conn.execute("DROP TABLE axiom_chat_deletions")
        if old_version == 1:
            for table in (
                "axiom_reference_bindings",
                "axiom_workspace_operations",
                "axiom_workspace_bindings",
            ):
                await conn.execute(f"DROP TABLE {table}")
        await conn.execute("UPDATE axiom_schema_version SET version=?", (old_version,))
        await conn.execute("CREATE TABLE checkpoints (sentinel TEXT)")
        await conn.execute("INSERT INTO checkpoints VALUES ('native-state')")
        await conn.commit()
    upgraded = await Store.open(path)
    try:
        assert await upgraded.get_project(project.id) == project.__class__(
            project.id,
            project.name,
            project.root,
            1,
            project.created_at,
        )
        assert await upgraded.get_chat(chat.id) == chat
        assert await upgraded.get_run(run.id) == run
        assert await upgraded.pending_chat_deletions() == []
        assert await upgraded.pending_project_deletions() == []
        assert (await upgraded.list_sources(chat.id))[0].content == "Exact phase-one message"
        await upgraded.set_workspace(project.id, {"mode": "discussion"}, expected_revision=0)
        async with aiosqlite.connect(path) as conn:
            async with conn.execute("SELECT version FROM axiom_schema_version") as cursor:
                assert (await cursor.fetchone())[0] == SCHEMA_VERSION
            async with conn.execute("SELECT sentinel FROM checkpoints") as cursor:
                assert (await cursor.fetchone())[0] == "native-state"
    finally:
        await upgraded.close()


def test_data_directory_lease_blocks_real_child_and_releases_without_unlinking(tmp_path: Path):
    probe = (
        "import sys; from axiom.storage import DataDirectoryLease, DataDirectoryInUseError\n"
        "try:\n with DataDirectoryLease(sys.argv[1]): print('acquired')\n"
        "except DataDirectoryInUseError:\n print('busy'); sys.exit(7)\n"
    )
    command = [sys.executable, "-c", probe, str(tmp_path)]
    with DataDirectoryLease(tmp_path):
        result = subprocess.run(command, capture_output=True, text=True, timeout=20)
        assert result.returncode == 7, result.stderr
        assert result.stdout.strip() == "busy"
        with pytest.raises(DataDirectoryInUseError):
            with DataDirectoryLease(tmp_path):
                pytest.fail("A second lease unexpectedly acquired the same directory.")
    assert (tmp_path / ".runtime.lock").exists()
    result = subprocess.run(command, capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "acquired"


def test_lease_is_released_after_owner_process_exits(tmp_path: Path):
    owner = (
        "import sys,time; from axiom.storage import DataDirectoryLease\n"
        "with DataDirectoryLease(sys.argv[1]):\n print('held',flush=True); time.sleep(60)\n"
    )
    process = subprocess.Popen(
        [sys.executable, "-c", owner, str(tmp_path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=dict(os.environ),
    )
    try:
        assert process.stdout.readline().strip() == "held"
        with pytest.raises(DataDirectoryInUseError):
            with DataDirectoryLease(tmp_path):
                pytest.fail("Owner's OS lock was not held.")
    finally:
        process.terminate()
        process.communicate(timeout=20)
    with DataDirectoryLease(tmp_path):
        assert (tmp_path / ".runtime.lock").exists()
