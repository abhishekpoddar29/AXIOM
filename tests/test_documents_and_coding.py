"""Phase 2 documents: real SDK files, authority, receipts and recovery; no provider/UI."""

import asyncio
import json
import os
import threading
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest
from deepagents import create_deep_agent
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from test_sdk_integration import RecordingFakeChatModel

from axiom.config import ProjectMount, load_settings
from axiom.storage import ConflictError, Store
from axiom.workspace import Workspace, WorkspaceError


@pytest.fixture
async def workspace(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    settings = replace(
        load_settings(Path(__file__).resolve().parents[1] / "config.toml", environ={}),
        data_dir=tmp_path / "data",
        project_mounts=(ProjectMount("fixture", str(root), root.as_posix()),),
    )
    store = await Store.open(tmp_path / "application.sqlite3")
    project = await store.create_project("Documents")
    service = Workspace(settings, store)
    await service.bind(project.id, "fixture", "edit", 0)
    chat = await store.create_chat(project.id)

    async def new_run(text="Save the document"):
        run, _ = await store.submit(
            chat.id,
            str(uuid4()),
            text,
            {"model_key": "flash", "workspace": await service.capture(project.id)},
        )
        return run

    try:
        yield service, store, root, project, new_run
    finally:
        await store.close()


def fake(messages):
    return RecordingFakeChatModel(
        messages=iter(messages),
        profile={"max_input_tokens": 100_000, "tool_calling": True},
        custom_get_token_ids=lambda text: list(range(max(1, len(text) // 4))),
    )


def call(name, arguments, identity):
    return AIMessage(content="", tool_calls=[{"name": name, "args": arguments, "id": identity}])


@pytest.mark.asyncio
async def test_browse_lists_only_immediate_safe_directories(workspace):
    service, _store, root, _project, _new_run = workspace
    (root / "Alpha" / "Nested").mkdir(parents=True)
    (root / "zeta").mkdir()
    (root / ".git").mkdir()
    (root / ".env-folder").mkdir()
    (root / "file.txt").write_text("Contents are outside the directory listing.", encoding="utf-8")

    assert await service.browse("fixture") == {
        "mount_id": "fixture",
        "folder": "",
        "parent": None,
        "host_path": str(root),
        "container_path": root.as_posix(),
        "directories": [
            {"name": "Alpha", "folder": "Alpha"},
            {"name": "zeta", "folder": "zeta"},
        ],
    }
    inner = await service.browse("fixture", "Alpha")
    assert inner["parent"] == ""
    assert inner["directories"] == [{"name": "Nested", "folder": "Alpha/Nested"}]
    assert (await service.browse("fixture", "Alpha/Nested"))["parent"] == "Alpha"
    for folder in (
        "../outside",
        "Alpha/../zeta",
        "/project/Alpha",
        "C:/outside",
        "Alpha\\Nested",
        ".git",
        ".env-folder",
        "file.txt",
        "missing",
    ):
        with pytest.raises(WorkspaceError):
            await service.browse("fixture", folder)
        with pytest.raises(WorkspaceError):
            await service.binding_payload("fixture", "edit", folder=folder)


@pytest.mark.asyncio
async def test_browse_rejects_redirected_directory(workspace, tmp_path):
    service, _store, root, _project, _new_run = workspace
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        (root / "link").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("Directory symlink creation is unavailable on this host.")
    assert (await service.browse("fixture"))["directories"] == []
    with pytest.raises(WorkspaceError, match="Symlinks"):
        await service.browse("fixture", "link")
    with pytest.raises(WorkspaceError, match="Symlinks"):
        await service.binding_payload("fixture", "edit", folder="link")


@pytest.mark.asyncio
async def test_browse_rejects_a_mount_covering_application_data(workspace):
    service, store, root, _project, _new_run = workspace
    data_dir = root / "data"
    data_dir.mkdir()
    unsafe = Workspace(replace(service.settings, data_dir=data_dir), store)
    with pytest.raises(WorkspaceError, match="Application data"):
        await unsafe.browse("fixture")
    with pytest.raises(WorkspaceError, match="Application data"):
        await unsafe.binding_payload("fixture", "edit", folder="data")


@pytest.mark.asyncio
async def test_subfolder_binding_limits_effects_and_invalidates_old_access(workspace):
    service, store, root, project, new_run = workspace
    child = root / "A folder" / "Documents"
    child.mkdir(parents=True)
    original = await new_run()
    assert "folder" not in original.selection["workspace"]

    payload = await service.binding_payload("fixture", "edit", folder="A folder/Documents")
    assert (await store.get_workspace(project.id)).revision == 1
    binding = await service.bind(project.id, "fixture", "edit", 1, folder="A folder/Documents")
    assert binding.payload == payload
    assert payload["folder"] == "A folder/Documents"
    assert Path(payload["host_path"]) == child
    assert payload["container_path"] == child.as_posix()
    with pytest.raises(ConflictError, match="binding changed"):
        await service.bind(project.id, "fixture", "edit", 1)
    with pytest.raises(WorkspaceError, match="access changed"):
        await service.save(original, "old-scope", "no.md", "Blocked")

    scoped = await new_run()
    await service.save(scoped, "scoped", "yes.md", "Nested document")
    assert (child / "yes.md").read_bytes() == b"Nested document"
    assert not (root / "yes.md").exists()
    assert not (root / "no.md").exists()


@pytest.mark.asyncio
async def test_subfolder_binding_checks_declared_anchor_identity(workspace, tmp_path):
    service, _store, root, project, _new_run = workspace
    (root / "selected").mkdir()
    await service.bind(project.id, "fixture", "edit", 1, folder="selected")
    old_root = tmp_path / "old-root"
    root.rename(old_root)
    root.mkdir()
    (old_root / "selected").rename(root / "selected")
    with pytest.raises(WorkspaceError, match="declared project mount was replaced"):
        await service.capture(project.id)


@pytest.mark.asyncio
async def test_real_sdk_file_tools_keep_scratch_separate_and_verify_project_mutations(workspace):
    service, store, root, _project, new_run = workspace
    run = await new_run()
    model = fake(
        [
            call(
                "write_file", {"file_path": "/scratch.txt", "content": "private scratch"}, "scratch"
            ),
            call("write_file", {"file_path": "/project/safe.md", "content": "hello\n"}, "create"),
            call("read_file", {"file_path": "/project/safe.md"}, "read"),
            call(
                "edit_file",
                {"file_path": "/project/safe.md", "old_string": "hello", "new_string": "world"},
                "edit",
            ),
            AIMessage(content="The verified document is saved."),
        ]
    )
    async with AsyncSqliteSaver.from_conn_string(str(store.path)) as saver:
        agent = create_deep_agent(
            model=model,
            backend=service.backend(run),
            middleware=[service.middleware(run)],
            checkpointer=saver,
        )
        result = await agent.ainvoke(
            {"messages": [HumanMessage(content="Create then edit the document.")]},
            {"configurable": {"thread_id": run.thread_id}},
        )
    assert (root / "safe.md").read_bytes() == b"world\n"
    assert not (root / "scratch.txt").exists()
    assert result["files"]["/scratch.txt"]["content"] == "private scratch"
    assert all(
        message.status == "success"
        for message in result["messages"]
        if isinstance(message, ToolMessage)
    )
    operations = await store.list_operations(run_id=run.id)
    assert [op.kind for op in operations] == ["write_file", "edit_file"]
    assert all(op.status == "verified" and op.receipt["verified"] for op in operations)
    assert {op.tool_call_id for op in operations} == {"create", "edit"}


@pytest.mark.asyncio
async def test_project_route_cannot_fall_back_to_scratch_without_access(workspace):
    service, store, root, _project, new_run = workspace
    run = await new_run()
    unbound = replace(run, selection={**run.selection, "workspace": None})
    model = fake(
        [
            call("write_file", {"file_path": "/project/safe.md", "content": "draft"}, "denied"),
            call("read_file", {"file_path": "/project/safe.md"}, "also-denied"),
            AIMessage(content="Project access is unavailable."),
        ]
    )
    agent = create_deep_agent(
        model=model, backend=service.backend(unbound), middleware=[service.middleware(unbound)]
    )
    result = await agent.ainvoke({"messages": [HumanMessage(content="Save the draft.")]})
    assert "/project/safe.md" not in result.get("files", {})
    assert [message.status for message in result["messages"] if isinstance(message, ToolMessage)] == [
        "error",
        "error",
    ]
    assert not list(root.iterdir())
    assert await store.list_operations(run_id=run.id) == []


@pytest.mark.asyncio
async def test_save_binding_failure_retries_binding_without_rewriting(workspace, monkeypatch):
    service, store, root, project, new_run = workspace
    run = await new_run()
    commit = store.commit_reference

    async def fail_binding(*args, **kwargs):
        raise RuntimeError("Simulated reference transaction failure")

    monkeypatch.setattr(store, "commit_reference", fail_binding)
    receipt = await service.save(run, "save", "safePaw.md", "Accepted project reference\n", True)
    assert receipt["verified"] and receipt["bound"] is False
    original_identity = (root / "safePaw.md").stat().st_ino
    operation = (await store.list_operations(run_id=run.id))[0]
    assert operation.status == "verified"
    assert "binding_error" in operation.receipt
    monkeypatch.setattr(store, "commit_reference", commit)
    retry = await new_run("Retry the previous step")
    # Native tool schemas require these resolved arguments; the retained context
    # gives the model the complete proposal before a possible approval interrupt.
    context = await service.context(retry)
    assert "safePaw.md" in context and "Accepted project reference" in context
    rebound = await service.save(
        retry, "retry", "/project/safePaw.md", "Accepted project reference\n", True
    )
    assert rebound["bound"] is True
    assert (root / "safePaw.md").stat().st_ino == original_identity
    assert len(await store.list_operations()) == 1
    reference = await store.get_reference(project.id)
    assert reference.source_id == run.user_source_id
    assert reference.operation_id == operation.id
    assert '"unfinished_document": null' in await service.context(retry)


@pytest.mark.asyncio
async def test_collision_retains_draft_and_completed_save_never_revives_old_intent(workspace):
    service, store, root, _project, new_run = workspace
    (root / "existing.md").write_bytes(b"User work")
    run = await new_run()
    with pytest.raises(WorkspaceError, match="already exists"):
        await service.save(run, "collision", "existing.md", "Proposed draft")
    assert (root / "existing.md").read_bytes() == b"User work"
    failed = (await store.list_operations(run_id=run.id))[0]
    assert failed.status == "failed" and failed.payload["content"] == "Proposed draft"
    assert "Proposed draft" in await service.context(run)
    await service.save(run, "new-destination", "new.md", "Final accepted draft")
    assert '"unfinished_document": null' in await service.context(run)
    with pytest.raises(WorkspaceError, match="No unfinished document"):
        await service.save(run, "do-not-revive")


@pytest.mark.asyncio
async def test_receipt_gap_reconciles_matching_bytes_without_second_write(workspace, monkeypatch):
    service, store, root, _project, new_run = workspace
    run = await new_run()
    update = store.update_operation

    async def gap(operation_id, status, receipt=None):
        if status == "written":
            raise RuntimeError("Simulated process gap after file effect")
        return await update(operation_id, status, receipt)

    monkeypatch.setattr(store, "update_operation", gap)
    with pytest.raises(RuntimeError, match="process gap"):
        await service.save(run, "gap", "gap.md", "Durable bytes")
    assert (root / "gap.md").read_bytes() == b"Durable bytes"
    identity = (root / "gap.md").stat().st_ino
    monkeypatch.setattr(store, "update_operation", update)
    retry = await new_run("Save the file")
    receipt = await service.save(retry, "retry")
    assert receipt["verified"]
    assert (root / "gap.md").stat().st_ino == identity
    assert len(await store.list_operations()) == 1


@pytest.mark.asyncio
async def test_changed_partial_effect_is_not_blindly_overwritten(workspace, monkeypatch):
    service, store, root, _project, new_run = workspace
    run = await new_run()
    update = store.update_operation

    async def gap(operation_id, status, receipt=None):
        if status == "written":
            (root / "partial.md").write_bytes(b"External or partial contents")
            raise RuntimeError("Gap")
        return await update(operation_id, status, receipt)

    monkeypatch.setattr(store, "update_operation", gap)
    with pytest.raises(RuntimeError):
        await service.save(run, "partial", "partial.md", "Intended content")
    monkeypatch.setattr(store, "update_operation", update)
    with pytest.raises(WorkspaceError, match="uncertain or changed"):
        await service.save(await new_run("retry"), "retry")
    assert (root / "partial.md").read_bytes() == b"External or partial contents"


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["discussion", "readonly"])
async def test_modes_refuse_project_effects_independently_of_model_or_human_text(workspace, mode):
    service, _store, root, project, new_run = workspace
    await service.bind(project.id, "fixture", mode, 1)
    run = await new_run("I approve any write")
    with pytest.raises(WorkspaceError, match="mode"):
        await service.save(run, "forbidden", "not-created.md", "must not be written")
    assert not (root / "not-created.md").exists()


@pytest.mark.asyncio
async def test_review_covers_hidden_files_and_rejects_stale_approval_bytes(workspace):
    service, store, root, project, new_run = workspace
    await service.bind(project.id, "fixture", "review", 1)
    run = await new_run()
    native_tool = service.tools(run)[0]
    schema = native_tool.tool_call_schema.model_json_schema()
    assert {"path", "content"} <= set(schema["required"])
    assert "runtime" not in schema["properties"]
    actions = [
        {"name": "save_document", "args": {"path": "/project/.notes.md", "content": "Reviewed"}}
    ]
    approved = await service.review_snapshot(run, actions)
    assert approved == {"/project/.notes.md": {"exists": False, "digest": None, "identity": None}}
    with pytest.raises(WorkspaceError, match="requires approval"):
        await service.save(run, "unapproved", ".notes.md", "Reviewed")
    await store.set_status(run.id, "running", {"review_decision": {"preconditions": approved}})
    (root / ".notes.md").write_bytes(b"Unexpected user work")
    with pytest.raises(WorkspaceError, match="changed while approval"):
        await service.check_review_snapshot(run, approved)
    with pytest.raises(WorkspaceError, match="requires approval"):
        await service.save(run, "stale", ".notes.md", "Reviewed", overwrite=True)
    assert (root / ".notes.md").read_bytes() == b"Unexpected user work"


@pytest.mark.asyncio
async def test_revocation_root_replacement_and_protected_paths_fail_closed(workspace):
    service, _store, root, project, new_run = workspace
    run = await new_run()
    for path in ("../escape.md", "/outside.md", ".env", ".git/config", "NUL.txt", "file:stream"):
        with pytest.raises(WorkspaceError):
            await service.save(run, "unsafe-" + path, path, "blocked")
    await service.revoke(project.id, 1)
    assert (await service.capture(project.id))["revoked"] is True
    with pytest.raises(WorkspaceError, match="access changed"):
        await service.save(run, "revoked", "no.md", "blocked")
    assert not (root / "no.md").exists()


@pytest.mark.asyncio
async def test_native_document_tool_runtime_binds_verified_source_and_reports_collision(workspace):
    service, store, root, project, new_run = workspace
    run = await new_run()
    model = fake(
        [
            call(
                "save_document",
                {
                    "path": "reference.md",
                    "content": "Governing project document",
                    "bind_reference": True,
                },
                "native-save",
            ),
            call(
                "save_document",
                {"path": "reference.md", "content": "Must not overwrite"},
                "native-collision",
            ),
            AIMessage(content="The original reference is saved; the second proposal was refused."),
        ]
    )
    async with AsyncSqliteSaver.from_conn_string(str(store.path)) as saver:
        graph = create_deep_agent(
            model=model,
            tools=service.tools(run),
            backend=service.backend(run),
            middleware=[service.middleware(run)],
            checkpointer=saver,
        )
        result = await graph.ainvoke(
            {"messages": [HumanMessage(content="Save and bind.")]},
            {"configurable": {"thread_id": run.thread_id}},
        )
    results = [m for m in result["messages"] if isinstance(m, ToolMessage)]
    assert [m.status for m in results] == ["success", "error"]
    assert json.loads(results[0].content)["bound"] is True
    assert (root / "reference.md").read_bytes() == b"Governing project document"
    reference = await store.get_reference(project.id)
    assert reference.source_id == run.user_source_id
    assert (await store.list_operations())[0].tool_call_id == "native-save"


@pytest.mark.asyncio
async def test_native_edit_preserves_bom_crlf_and_requires_fresh_observation(workspace):
    service, _store, root, _project, new_run = workspace
    path = root / "windows.md"
    path.write_bytes(b"\xef\xbb\xbfhello\r\n")
    run = await new_run()
    backend = service.backend(run).routes["/project/"]
    await backend.aread("/windows.md")
    receipt = await service._effect(
        run, "edit-bytes", "edit_file", "windows.md", old_string="hello", new_string="world"
    )
    assert receipt["verified"]
    assert path.read_bytes() == b"\xef\xbb\xbfworld\r\n"
    await backend.aread("/windows.md")
    path.write_bytes(b"\xef\xbb\xbfworld from user\r\n")
    with pytest.raises(WorkspaceError, match="base must be fresh"):
        await service._effect(
            run, "stale", "edit_file", "windows.md", old_string="world", new_string="ours"
        )
    assert path.read_bytes() == b"\xef\xbb\xbfworld from user\r\n"
    assert backend.write("/bypass.md", "no").error
    assert not (root / "bypass.md").exists()


@pytest.mark.asyncio
async def test_hardlink_target_and_replaced_root_are_refused(workspace, tmp_path):
    service, _store, root, _project, new_run = workspace
    outside = tmp_path / "outside.md"
    outside.write_bytes(b"outside")
    os.link(outside, root / "hard.md")
    run = await new_run()
    with pytest.raises(WorkspaceError, match="one link"):
        await service.save(run, "hard", "hard.md", "blocked", overwrite=True)
    assert outside.read_bytes() == b"outside"
    root.rename(tmp_path / "old-project")
    root.mkdir()
    with pytest.raises(WorkspaceError, match="access changed|replaced"):
        await service.save(run, "root", "no.md", "blocked")
    assert list(root.iterdir()) == []
    with pytest.raises(WorkspaceError, match="replaced"):
        await service.capture(run.project_id)


@pytest.mark.asyncio
async def test_reference_freshness_is_explicit_and_discussion_never_reads_contents(
    workspace, monkeypatch
):
    service, _store, root, project, new_run = workspace
    run = await new_run()
    await service.save(run, "reference", "governing.md", "Accepted reference", True)
    assert json.loads(await service.context(run))["reference"]["status"] == "verified"
    (root / "governing.md").write_bytes(b"Changed elsewhere")
    assert json.loads(await service.context(run))["reference"]["status"] == "stale"
    # A stale reference must not prohibit an unrelated, explicitly requested save.
    await service.save(run, "unrelated", "other.md", "Independent document")
    await service.bind(project.id, "fixture", "discussion", 1)
    discussion = await new_run("Discuss only")

    async def forbidden_read(*args, **kwargs):
        raise AssertionError("Discussion attempted a project-content read")

    monkeypatch.setattr(service, "_snapshot", forbidden_read)
    assert json.loads(await service.context(discussion))["reference"]["status"] == "not_read"


@pytest.mark.asyncio
async def test_cancellation_drains_actual_writer_and_journal_before_revocation(
    workspace, monkeypatch
):
    service, store, root, project, new_run = workspace
    run = await new_run()
    started, release = threading.Event(), threading.Event()
    write = service._write_bytes

    def blocked_writer(path, content, before):
        started.set()
        if not release.wait(timeout=15):
            raise AssertionError("The fixture failed to release its writer")
        return write(path, content, before)

    monkeypatch.setattr(service, "_write_bytes", blocked_writer)
    task = asyncio.create_task(service.save(run, "drain", "drained.md", "Observed effect"))
    assert await asyncio.to_thread(started.wait, 10)
    task.cancel()
    revoke = asyncio.create_task(service.revoke(project.id, 1))
    await asyncio.sleep(0)
    assert not task.done() and not revoke.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    await revoke
    assert (root / "drained.md").read_bytes() == b"Observed effect"
    operation = (await store.list_operations(run_id=run.id))[0]
    assert operation.status == "verified"
    assert (await service.capture(project.id))["revoked"]


@pytest.mark.asyncio
async def test_save_creates_missing_nested_project_directories_safely(workspace):
    service, _store, root, _project, new_run = workspace
    run = await new_run("Create nested module")
    receipt = await service.save(run, "nested-save", "/project/src/audio/sfx.ts", "export {};\n")
    assert receipt["verified"] is True
    assert (root / "src" / "audio" / "sfx.ts").read_bytes() == b"export {};\n"
