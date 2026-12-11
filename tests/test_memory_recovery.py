"""Phase 5 acceptance: source-backed LangMem derivation, crash recovery and invalidation races."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from time import perf_counter
from typing import Any
from uuid import uuid4

import aiosqlite
import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.store.sqlite.aio import AsyncSqliteStore
from pydantic import Field
from test_api import API, api
from test_project_continuity import archive, source, tool_call
from test_runtime import Call, Driver, idle
from test_tool_lifecycle import DocumentDriver, decisions, document, project_root
from test_tool_lifecycle import settings as settings

from axiom.config import MemoryConfig, load_settings
from axiom.memory import (
    MEMORY_SCHEMA_VERSION,
    DerivedMemory,
    extract_candidates,
    project_namespace,
)
from axiom.records import MemoryBatch
from axiom.runtime import Runtime
from axiom.storage import SCHEMA_VERSION, StaleHistoryError, Store

pytestmark = pytest.mark.asyncio
ROOT = Path(__file__).resolve().parents[1]
FIXTURE_PATH = ROOT / "tests" / "fixtures" / "memory_candidates.json"


def memory_settings(tmp_path: Path, *, enabled: bool = True, extraction_model: str = "run_default"):
    loaded = load_settings(
        ROOT / "config.toml",
        environ={
            "AXIOM_DATA_DIR": str(tmp_path / "data"),
            "AXIOM_MEMORY_ENABLED": "true" if enabled else "false",
            "AXIOM_MEMORY_MODEL": extraction_model,
        },
    )
    return loaded


class ScriptedLangMemModel(BaseChatModel):
    """Deterministic tool-calling chat model exercising real LangMem create_memory_manager."""

    tool_calls_to_emit: list[dict[str, Any]] = Field(default_factory=list)
    seen_messages: list[list[BaseMessage]] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "axiom-scripted-langmem"

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any):
        return self.bind(tools=list(tools))

    def _generate(self, messages: list[BaseMessage], **kwargs: Any) -> ChatResult:
        raise AssertionError("Use async invocation for LangMem extraction.")

    async def _agenerate(self, messages: list[BaseMessage], **kwargs: Any) -> ChatResult:
        self.seen_messages.append(list(messages))
        return ChatResult(
            generations=[
                ChatGeneration(
                    message=AIMessage(content="", tool_calls=list(self.tool_calls_to_emit))
                )
            ]
        )


async def _seed_failed_effect(store: Store, chat, project_id: str) -> str:
    run, _ = await store.submit(chat.id, str(uuid4()), "Run project save check", {})
    op, _ = await store.prepare_operation(
        run.id,
        str(uuid4()),
        "call-build-fail",
        "save_document",
        {"path": "/project/build.md", "workspace_revision": 1},
    )
    await store.update_operation(op.id, "failed", {"error": "Check failed on test target."})
    await store.finalize(run.id, "completed", [], {})
    rows, _, _ = await store.project_history_since(project_id, 0)
    effect_row = next(row for row in rows if row["operation_id"] == op.id and row["status"] == "failed")
    return effect_row["source_id"]


def _load_fixture_candidates(mapping: dict[str, str]) -> list[dict[str, Any]]:
    raw = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))["candidates"]
    resolved = []
    for item in raw:
        resolved.append(
            {
                **item,
                "source_ids": [sid.format(**mapping) for sid in item["source_ids"]],
            }
        )
    return resolved


async def test_fixture_validation_enforces_proposal_acceptance_direction_and_effect_truth(tmp_path):
    db_path = tmp_path / "memory.sqlite3"
    store = await Store.open(db_path)
    async with AsyncSqliteStore.from_conn_string(str(db_path)) as knowledge_store:
        await knowledge_store.setup()
        derived = DerivedMemory(store, knowledge_store)
        try:
            project = await store.create_project("HeavenPaw")
            foreign = await store.create_project("Foreign")
            chat = await store.create_chat(project.id)
            foreign_chat = await store.create_chat(foreign.id)

            proposal = source("assistant", "I propose PostgreSQL for HeavenPaw.")
            direction = source("assistant", "We can use a dark burgundy UI theme with a compact composer.")
            await archive(store, chat, "What database and theme?", [proposal, direction])
            choice_run = await archive(store, chat, "No, use SQLite (paw_db-v2) for HeavenPaw.")
            failed_effect_id = await _seed_failed_effect(store, chat, project.id)
            foreign_run = await archive(store, foreign_chat, "Foreign project secret decision.")

            candidates = _load_fixture_candidates(
                {
                    "assistant_proposal": proposal["id"],
                    "user_choice": choice_run.user_source_id,
                    "assistant_direction": direction["id"],
                    "failed_effect": failed_effect_id,
                    "foreign_source": foreign_run.user_source_id,
                }
            )
            validated = await derived.validate_candidates(project.id, candidates, [])
            by_id = {item["id"]: item for item in validated}

            # Assistant-only 'accepted' candidate is downgraded to 'proposed' (model direction preserved,
            # never falsely elevated to user-accepted).
            assert by_id["dec-postgres"]["status"] == "proposed"
            assert by_id["dec-model-direction"]["status"] == "proposed"
            # User choice is accepted with exact source ID and revision.
            assert by_id["dec-sqlite"]["status"] == "accepted"
            assert by_id["dec-sqlite"]["source_ids"] == [choice_run.user_source_id]
            assert by_id["dec-sqlite"]["source_revisions"] == {choice_run.user_source_id: 1}
            # Failed build is recorded as failed; false verified / prose-implemented / foreign / missing dropped.
            assert by_id["out-build-failed"]["status"] == "failed"
            assert "out-build-false-verified" not in by_id
            assert "out-prose-implemented" not in by_id
            assert "dec-foreign-leak" not in by_id
            assert "dec-missing-source" not in by_id

            epoch = await store.project_history_epoch(project.id)
            rows, _, latest_seq = await store.project_history_since(project.id, 0)
            batch = MemoryBatch(
                id="batch-1",
                project_id=project.id,
                from_seq=0,
                to_seq=latest_seq,
                history_epoch=epoch,
                baseline_pub_seq=0,
                schema_version=MEMORY_SCHEMA_VERSION,
                model_selection={"model_key": "flash"},
                candidates=tuple(validated),
                status="prepared",
                publication_seq=None,
                error=None,
                created_at="2026-12-06T00:00:00+00:00",
                updated_at="2026-12-06T00:00:00+00:00",
            )
            await store.save_prepared_memory_batch(batch)
            # Incomplete prepared batch is hidden from normal reads before publish.
            assert await derived.current_records(project.id) == []

            published, applied = await derived.publish_prepared_batch(batch.id)
            assert applied is True and published.publication_seq == 1
            # Replaying an already-published batch is idempotent and does not allocate another sequence.
            replayed, applied_again = await derived.publish_prepared_batch(batch.id)
            assert applied_again is False and replayed.publication_seq == 1

            records = {rec.id: rec for rec in await derived.current_records(project.id)}
            assert set(records) == {"dec-postgres", "dec-sqlite", "dec-model-direction", "out-build-failed"}
            assert records["dec-sqlite"].status == "accepted"
            assert records["dec-postgres"].status == "proposed"
            assert records["out-build-failed"].status == "failed"
            assert await derived.current_records(foreign.id) == []
        finally:
            await store.close()


async def test_real_langmem_create_memory_manager_insert_update_skip_and_delete(tmp_path):
    db_path = tmp_path / "langmem.sqlite3"
    store = await Store.open(db_path)
    async with AsyncSqliteStore.from_conn_string(str(db_path)) as knowledge_store:
        await knowledge_store.setup()
        derived = DerivedMemory(store, knowledge_store)
        try:
            project = await store.create_project("HeavenPaw")
            chat = await store.create_chat(project.id)
            run1 = await archive(store, chat, "Use SQLite for HeavenPaw.")
            rows1, epoch, seq1 = await store.project_history_since(project.id, 0)

            insert_model = ScriptedLangMemModel(
                tool_calls_to_emit=[
                    {
                        "id": "call-insert-1",
                        "name": "ProjectKnowledgeCandidate",
                        "args": {
                            "kind": "decision",
                            "content": "Use SQLite for HeavenPaw.",
                            "status": "accepted",
                            "source_ids": [run1.user_source_id],
                            "supersedes_id": None,
                        },
                    }
                ]
            )
            candidates1 = await extract_candidates(insert_model, rows1, [])
            assert len(candidates1) == 1 and candidates1[0]["op"] == "upsert"
            validated1 = await derived.validate_candidates(project.id, candidates1, [])
            batch1 = MemoryBatch(
                id="lm-batch-1",
                project_id=project.id,
                from_seq=0,
                to_seq=seq1,
                history_epoch=epoch,
                baseline_pub_seq=0,
                schema_version=MEMORY_SCHEMA_VERSION,
                model_selection={"model_key": "flash"},
                candidates=tuple(validated1),
                status="prepared",
                publication_seq=None,
                error=None,
                created_at="2026-12-06T00:00:00+00:00",
                updated_at="2026-12-06T00:00:00+00:00",
            )
            await store.save_prepared_memory_batch(batch1)
            await derived.publish_prepared_batch(batch1.id)
            existing = await derived.current_records(project.id)
            assert len(existing) == 1
            first_id = existing[0].id

            # Turn 2: no-op extraction (model emits no tool calls; LangMem echoes existing untouched -> AXIOM skips).
            run2 = await archive(store, chat, "Thanks, looks good.")
            rows2, _, seq2 = await store.project_history_since(project.id, seq1)
            noop_model = ScriptedLangMemModel(tool_calls_to_emit=[])
            assert await extract_candidates(noop_model, rows2, existing) == []

            # Turn 3: LangMem emits RemoveDoc for the existing memory -> AXIOM produces a tombstone delete.
            delete_model = ScriptedLangMemModel(
                tool_calls_to_emit=[
                    {
                        "id": "call-del-1",
                        "name": "RemoveDoc",
                        "args": {"json_doc_id": first_id},
                    }
                ]
            )
            candidates3 = await extract_candidates(delete_model, rows2, existing)
            assert candidates3 == [{"op": "delete", "id": first_id}]
            validated3 = await derived.validate_candidates(project.id, candidates3, existing)
            batch3 = MemoryBatch(
                id="lm-batch-3",
                project_id=project.id,
                from_seq=seq1,
                to_seq=seq2,
                history_epoch=epoch,
                baseline_pub_seq=1,
                schema_version=MEMORY_SCHEMA_VERSION,
                model_selection={"model_key": "flash"},
                candidates=tuple(validated3),
                status="prepared",
                publication_seq=None,
                error=None,
                created_at="2026-12-06T00:00:00+00:00",
                updated_at="2026-12-06T00:00:00+00:00",
            )
            await store.save_prepared_memory_batch(batch3)
            await derived.publish_prepared_batch(batch3.id)
            # Tombstoned logical ID is suppressed and does NOT fall back to lm-batch-1!
            assert await derived.current_records(project.id) == []
            assert run2.user_source_id
        finally:
            await store.close()


async def test_crash_recovery_before_and_during_store_writes_replays_exact_saved_batch(
    tmp_path, monkeypatch
):
    cfg = memory_settings(tmp_path, enabled=True)
    extractor_calls = 0

    async def two_record_extractor(_model, rows, _existing):
        nonlocal extractor_calls
        extractor_calls += 1
        user_row = next(r for r in rows if r["kind"] == "user")
        return [
            {
                "op": "upsert",
                "id": "rec-a",
                "kind": "decision",
                "content": "Choose SQLite for persistence.",
                "status": "accepted",
                "source_ids": [user_row["source_id"]],
            },
            {
                "op": "upsert",
                "id": "rec-b",
                "kind": "constraint",
                "content": "Keep local-first deployment.",
                "status": "accepted",
                "source_ids": [user_row["source_id"]],
            },
        ]

    # Case 1: Simulated crash after writing 1 of 2 records to AsyncSqliteStore (partial publication).
    async with Runtime.open(
        cfg, model_factory=Driver().factory, memory_extractor=two_record_extractor
    ) as runtime:
        project = await runtime.store.create_project("CrashTest")
        chat = await runtime.store.create_chat(project.id)
        real_aput = runtime.knowledge_store.aput
        writes = 0

        async def crash_on_second_write(*args, **kwargs):
            nonlocal writes
            writes += 1
            if writes == 2:
                raise RuntimeError("Simulated SIGKILL after first store write")
            return await real_aput(*args, **kwargs)

        monkeypatch.setattr(runtime.knowledge_store, "aput", crash_on_second_write)
        await runtime.submit(chat.id, "Use SQLite and stay local-first.", "flash", str(uuid4()))
        await idle(runtime)
        await runtime.memory_worker.wait_idle()

        # Partial batch must stay hidden and prepared; cursor must not have advanced.
        assert await runtime.knowledge.current_records(project.id) == []
        prepared = await runtime.store.pending_memory_batches(project.id)
        assert len(prepared) == 1
        saved_batch_id = prepared[0].id
        state = await runtime.store.project_memory_state(project.id)
        assert state.cursor_seq == 0 and state.publication_seq == 0 and state.last_status == "error"

    # Reopen runtime with a failing extractor to PROVE restart replays the exact saved batch
    # without asking the LLM to invent another batch!
    async def must_not_reextract(_model, _rows, _existing):
        raise AssertionError("Startup replay should publish the exact saved batch without re-extracting.")

    async with Runtime.open(
        cfg, model_factory=Driver().factory, memory_extractor=must_not_reextract
    ) as reopened:
        await reopened.memory_worker.wait_idle()
        assert await reopened.store.pending_memory_batches(project.id) == []
        records = {rec.id: rec for rec in await reopened.knowledge.current_records(project.id)}
        assert set(records) == {"rec-a", "rec-b"}
        assert all(rec.batch_id == saved_batch_id for rec in records.values())
        state = await reopened.store.project_memory_state(project.id)
        assert state.publication_seq == 1 and state.cursor_seq > 0 and state.last_status == "idle"
        assert extractor_calls == 1


async def test_correction_edit_and_deletion_race_during_extraction_never_restores_stale_fact(
    tmp_path,
):
    cfg = memory_settings(tmp_path, enabled=True)
    started = asyncio.Event()
    release = asyncio.Event()
    calls = 0

    async def racing_extractor(_model, rows, existing):
        nonlocal calls
        calls += 1
        user_rows = [r for r in rows if r["kind"] == "user" and r["superseded_by"] is None]
        if calls == 1:
            started.set()
            await release.wait()
            return [
                {
                    "op": "upsert",
                    "id": "dec-db",
                    "kind": "decision",
                    "content": "Use SQLite.",
                    "status": "accepted",
                    "source_ids": [user_rows[0]["source_id"]],
                }
            ]
        latest = user_rows[-1]
        return [
            {
                "op": "upsert",
                "id": "dec-db-new",
                "kind": "decision",
                "content": latest["body"],
                "status": "accepted",
                "source_ids": [latest["source_id"]],
                "supersedes_id": existing[0].id if existing else None,
            }
        ]

    async with Runtime.open(
        cfg, model_factory=Driver().factory, memory_extractor=racing_extractor
    ) as runtime:
        project = await runtime.store.create_project("RaceProject")
        chat = await runtime.store.create_chat(project.id)
        run1 = await runtime.submit(chat.id, "Use SQLite.", "flash", str(uuid4()))
        await idle(runtime)
        await asyncio.wait_for(started.wait(), timeout=10)

        # While extraction 1 is paused in flight, edit the original source to DuckDB!
        await runtime.change_history_source(
            chat.id, run1.user_source_id, 1, replacement="Use DuckDB instead."
        )
        release.set()
        await runtime.memory_worker.wait_idle()

        records = await runtime.knowledge.current_records(project.id)
        assert len(records) == 1
        assert "DuckDB" in records[0].content and "SQLite" not in records[0].content
        assert records[0].source_revisions == {run1.user_source_id: 2}

        # Now delete the source completely; immediate read suppresses it, worker tombstones it.
        await runtime.change_history_source(chat.id, run1.user_source_id, 2, replacement=None)
        assert await runtime.knowledge.current_records(project.id) == []
        await runtime.memory_worker.wait_idle()
        assert await runtime.knowledge.current_records(project.id) == []

    # Reopening cannot resurrect the deleted source.
    async with Runtime.open(
        cfg, model_factory=Driver().factory, memory_extractor=racing_extractor
    ) as reopened:
        await reopened.memory_worker.wait_idle()
        assert await reopened.knowledge.current_records(project.id) == []


async def test_continuous_chat_coalesces_without_starvation_and_captures_run_model(tmp_path):
    cfg = memory_settings(tmp_path, enabled=True, extraction_model="run_default")
    first_started = asyncio.Event()
    first_release = asyncio.Event()
    observed_batches: list[tuple[str, list[str]]] = []

    async def coalescing_extractor(model, rows, _existing):
        user_rows = [r for r in rows if r["kind"] == "user"]
        observed_batches.append((model.model_key, [r["body"] for r in user_rows]))
        if len(observed_batches) == 1:
            first_started.set()
            await first_release.wait()
        return [
            {
                "op": "upsert",
                "id": f"fact-{len(observed_batches)}",
                "kind": "fact",
                "content": " | ".join(r["body"] for r in user_rows),
                "status": "accepted",
                "source_ids": [user_rows[-1]["source_id"]],
            }
        ]

    async with Runtime.open(
        cfg, model_factory=Driver().factory, memory_extractor=coalescing_extractor
    ) as runtime:
        project = await runtime.store.create_project("ContinuousChat")
        chat = await runtime.store.create_chat(project.id)

        # Turn 1 submitted with 'pro'; extraction captures 'pro'.
        await runtime.submit(chat.id, "Turn one choice", "pro", str(uuid4()))
        await idle(runtime)
        await asyncio.wait_for(first_started.wait(), timeout=10)

        # While Batch 1 is running, Turns 2 and 3 complete with 'flash' (unrelated appends).
        await runtime.submit(chat.id, "Turn two update", "flash", str(uuid4()))
        await runtime.submit(chat.id, "Turn three update", "flash", str(uuid4()))
        await idle(runtime)

        # Release Batch 1; it must NOT be invalidated by unrelated appends, and Turns 2+3 coalesce.
        first_release.set()
        await runtime.memory_worker.wait_idle()

        assert len(observed_batches) == 2
        assert observed_batches[0] == ("pro", ["Turn one choice"])
        assert observed_batches[1][0] == "flash"
        assert observed_batches[1][1] == ["Turn two update", "Turn three update"]
        records = {rec.id: rec for rec in await runtime.knowledge.current_records(project.id)}
        assert set(records) == {"fact-1", "fact-2"}


class KnowledgeLookupDriver(Driver):
    def answer(self, call: Call) -> AIMessage:
        if call.text == "Check project knowledge via tool.":
            found = next(
                (
                    msg
                    for msg in call.messages
                    if isinstance(msg, ToolMessage) and msg.name == "search_project_knowledge"
                ),
                None,
            )
            if found is not None:
                data = json.loads(found.content)
                return AIMessage(
                    content=f"Found {len(data['items'])}: {data['items'][0]['content']}"
                )
            return tool_call("search_project_knowledge", query="SQLite")
        return super().answer(call)


async def test_cross_chat_briefing_tool_isolation_api_and_project_deletion_purge(tmp_path):
    cfg = memory_settings(tmp_path, enabled=True)

    async def simple_extractor(_model, rows, _existing):
        user_row = next((r for r in rows if r["kind"] == "user" and "SQLite" in r["body"]), None)
        if user_row is None:
            return []
        return [
            {
                "op": "upsert",
                "id": "dec-sqlite",
                "kind": "decision",
                "content": "Use SQLite for HeavenPaw.",
                "status": "accepted",
                "source_ids": [user_row["source_id"]],
            }
        ]

    driver = KnowledgeLookupDriver()
    async with (
        Runtime.open(cfg, model_factory=driver.factory, memory_extractor=simple_extractor) as runtime,
        api(runtime, cfg) as client,
    ):
        project_a = await runtime.store.create_project("HeavenPaw")
        project_b = await runtime.store.create_project("OtherProject")
        chat_a1 = await runtime.store.create_chat(project_a.id)
        chat_a2 = await runtime.store.create_chat(project_a.id)
        chat_b = await runtime.store.create_chat(project_b.id)
        personal = await runtime.store.create_chat()

        await runtime.submit(chat_a1.id, "I accept SQLite for HeavenPaw.", "flash", str(uuid4()))
        await idle(runtime)
        await runtime.memory_worker.wait_idle()

        # API exposes project memory & chat memory_status.
        mem_resp = (await client.get(f"{API}/projects/{project_a.id}/memory")).json()
        assert mem_resp["status"]["status"] == "idle"
        assert mem_resp["status"]["record_count"] == 1
        assert mem_resp["items"][0]["content"] == "Use SQLite for HeavenPaw."

        snap_a2 = (await client.get(f"{API}/chats/{chat_a2.id}")).json()
        assert snap_a2["memory_status"]["record_count"] == 1
        assert (await client.get(f"{API}/chats/{personal.id}")).json()["memory_status"] is None

        # New Chat A2 automatically receives the compact project briefing in its system prompt
        # AND can query search_project_knowledge tool.
        await runtime.submit(chat_a2.id, "Check project knowledge via tool.", "flash", str(uuid4()))
        await idle(runtime)
        system_prompt = str(driver.calls[-1].messages[0].content)
        assert "Project derived knowledge" in system_prompt
        assert "Use SQLite for HeavenPaw." in system_prompt
        assert "Found 1: Use SQLite for HeavenPaw." in (await runtime.view(chat_a2.id))["messages"][-1]["content"]

        # Project B and projectless chat cannot see Project A's knowledge.
        scope_b = await runtime.store.history_scope(chat_b.id)
        scope_personal = await runtime.store.history_scope(personal.id)
        assert (await runtime.knowledge.search(scope_b, query="SQLite"))["items"] == []
        assert (await runtime.knowledge.search(scope_personal, query="SQLite"))["items"] == []

        # Deleting Project A purges its AsyncSqliteStore namespace completely.
        await runtime.memory_worker.wait_idle()
        await runtime.delete_project(project_a.id)
        assert await runtime.knowledge_store.asearch(project_namespace(project_a.id)) == []


async def test_extraction_failure_never_delays_reply_or_breaks_exact_history(tmp_path):
    cfg = memory_settings(tmp_path, enabled=True)

    async def broken_extractor(_model, _rows, _existing):
        raise RuntimeError("Simulated provider 500 during extraction")

    async with Runtime.open(
        cfg, model_factory=Driver().factory, memory_extractor=broken_extractor
    ) as runtime:
        project = await runtime.store.create_project("Resilience")
        chat = await runtime.store.create_chat(project.id)
        run = await runtime.submit(chat.id, "Choose SQLite even if LangMem fails.", "flash", str(uuid4()))
        await idle(runtime)
        assert (await runtime.store.get_run(run.id)).status == "completed"
        await runtime.memory_worker.wait_idle()

        status = await runtime.memory_status(project.id)
        assert status["status"] == "error"
        assert status["last_error"] == "RuntimeError"
        assert status["pending"] is True

        # Exact Phase 3 search remains 100% usable.
        scope = await runtime.store.history_scope(chat.id)
        hits = await runtime.history.search(scope, "SQLite")
        assert any(item["source_id"] == run.user_source_id for item in hits["items"])


async def test_phase5_retrieval_benchmark_and_paging_past_invalid_records(tmp_path, capsys):
    db_path = tmp_path / "bench.sqlite3"
    store = await Store.open(db_path)
    async with AsyncSqliteStore.from_conn_string(str(db_path)) as knowledge_store:
        await knowledge_store.setup()
        derived = DerivedMemory(store, knowledge_store)
        try:
            project = await store.create_project("Benchmark")
            chat = await store.create_chat(project.id)
            sources = []
            for idx in range(15):
                run = await archive(store, chat, f"Decision {idx}: select component_{idx}")
                sources.append(run.user_source_id)
            rows, epoch, latest = await store.project_history_since(project.id, 0)
            candidates = [
                {
                    "op": "upsert",
                    "id": f"rec-{idx}",
                    "kind": "decision",
                    "content": f"Select component_{idx} for module {idx}.",
                    "status": "accepted",
                    "source_ids": [sid],
                }
                for idx, sid in enumerate(sources)
            ]
            validated = await derived.validate_candidates(project.id, candidates, [])
            batch = MemoryBatch(
                id="bench-batch",
                project_id=project.id,
                from_seq=0,
                to_seq=latest,
                history_epoch=epoch,
                baseline_pub_seq=0,
                schema_version=MEMORY_SCHEMA_VERSION,
                model_selection={"model_key": "flash"},
                candidates=tuple(validated),
                status="prepared",
                publication_seq=None,
                error=None,
                created_at="2026-12-06T00:00:00+00:00",
                updated_at="2026-12-06T00:00:00+00:00",
            )
            await store.save_prepared_memory_batch(batch)
            await derived.publish_prepared_batch(batch.id)

            # Delete the first 5 sources directly to simulate stale top hits before cleanup.
            for idx in range(5):
                scope = await store.history_scope(chat.id)
                await store.change_history_source(scope, sources[idx], 1, replacement=None)

            scope = await store.history_scope(chat.id)
            start = perf_counter()
            page1 = await derived.search(scope, limit=4)
            page2 = await derived.search(scope, cursor=page1["next_cursor"], limit=4)
            page3 = await derived.search(scope, cursor=page2["next_cursor"], limit=4)
            elapsed_ms = (perf_counter() - start) * 1000
            with capsys.disabled():
                print(f"\nPhase 5 validated knowledge search (15 records, 5 invalidated): {elapsed_ms:.2f} ms")

            collected = page1["items"] + page2["items"] + page3["items"]
            assert len(collected) == 10
            assert page3["next_cursor"] is None
            assert all(item["id"] not in {f"rec-{i}" for i in range(5)} for item in collected)
        finally:
            await store.close()


async def test_stale_prepared_batch_raises_and_marks_invalidated_without_overwriting(tmp_path):
    db_path = tmp_path / "stale.sqlite3"
    store = await Store.open(db_path)
    async with AsyncSqliteStore.from_conn_string(str(db_path)) as knowledge_store:
        await knowledge_store.setup()
        derived = DerivedMemory(store, knowledge_store)
        try:
            project = await store.create_project("StaleGuard")
            chat = await store.create_chat(project.id)
            run = await archive(store, chat, "Pick SQLite")
            rows, epoch, latest = await store.project_history_since(project.id, 0)
            validated = await derived.validate_candidates(
                project.id,
                [
                    {
                        "op": "upsert",
                        "id": "dec-1",
                        "kind": "decision",
                        "content": "Pick SQLite.",
                        "status": "accepted",
                        "source_ids": [run.user_source_id],
                    }
                ],
                [],
            )
            batch = MemoryBatch(
                id="stale-batch",
                project_id=project.id,
                from_seq=0,
                to_seq=latest,
                history_epoch=epoch,
                baseline_pub_seq=0,
                schema_version=MEMORY_SCHEMA_VERSION,
                model_selection={"model_key": "flash"},
                candidates=tuple(validated),
                status="prepared",
                publication_seq=None,
                error=None,
                created_at="2026-12-06T00:00:00+00:00",
                updated_at="2026-12-06T00:00:00+00:00",
            )
            await store.save_prepared_memory_batch(batch)
            # Invalidate the source before publication completes.
            scope = await store.history_scope(chat.id)
            await store.change_history_source(scope, run.user_source_id, 1, replacement=None)
            with pytest.raises(StaleHistoryError):
                await derived.publish_prepared_batch(batch.id)
            saved = await store.get_memory_batch(batch.id)
            assert saved is not None and saved.status == "invalidated"
            assert await derived.current_records(project.id) == []
        finally:
            await store.close()


async def test_phase4_windows_task_pending_review_resumes_after_phase5_upgrade(settings):
    cfg = settings
    driver = DocumentDriver(stages=[[document(bind=False)]])
    async with Runtime.open(cfg, model_factory=driver.factory) as runtime:
        project = await runtime.store.create_project("Phase 4 Upgrade")
        await runtime.configure_workspace(project.id, "fixture", "review", 0)
        chat = await runtime.store.create_chat(project.id)
        selection = await runtime._selection(chat.id, "flash")
        selection["execution_id"] = runtime._windows_task_execution_id
        run, _ = await runtime.store.submit(chat.id, "phase4-upgrade", "Save upgraded note", selection)
        runtime._ensure_worker(chat.id)
        await idle(runtime)
        review = (await runtime.view(chat.id))["pending_review"]
        assert review and review["can_decide"]

    async with aiosqlite.connect(cfg.data_dir / "axiom.sqlite3") as connection:
        await connection.execute("UPDATE axiom_schema_version SET version=7")
        await connection.commit()

    async with Runtime.open(
        replace(cfg, memory=MemoryConfig(enabled=False)), model_factory=driver.factory
    ) as reopened:
        current = (await reopened.view(chat.id))["pending_review"]
        assert current["review_token"] == review["review_token"]
        await reopened.decide(run.id, review["review_token"], decisions(review))
        await idle(reopened)
        assert (await reopened.store.get_run(run.id)).status == "completed"
        assert (project_root(cfg) / "safePaw.md").read_text() == "# SafePaw\n"
        assert SCHEMA_VERSION == 8


async def test_extraction_disables_thinking_blocks_assistant_contamination_and_ranks_multiterm_search(
    tmp_path,
):
    cfg = memory_settings(tmp_path, enabled=True)
    captured_selections: list[dict[str, Any]] = []

    def capture_model_factory(selection: dict[str, Any]):
        captured_selections.append(selection)
        return Driver().factory(selection)

    async def noop_extractor(_model, _rows, _existing):
        return []

    async with Runtime.open(
        cfg,
        model_factory=Driver().factory,
        memory_model_factory=capture_model_factory,
        memory_extractor=noop_extractor,
    ) as runtime:
        store = runtime.store
        derived = runtime.knowledge
        project = await store.create_project("HardeningCheck")
        chat1 = await store.create_chat(project.id)
        chat2 = await store.create_chat(project.id)

        # 1. Background extraction captures thinking="disabled" even though chat uses thinking="enabled".
        await runtime.submit(chat1.id, "Kick off project", "flash", str(uuid4()))
        await idle(runtime)
        await runtime.memory_worker.wait_idle()
        assert captured_selections and captured_selections[0]["model"]["thinking"] == "disabled"

        # 2. Seed initial assistant proposal + meta-fact, then test anti-contamination & multi-term search.
        proposal = source(
            "assistant",
            "Four defaults proposed: (1) line-clear flash 120ms vs instant removal, (2) level cap 15, (3) auto-pause on blur, (4) flat fill + inner border.",
        )
        meta_run = await archive(store, chat1, "We are testing Phase-5 memory.", [proposal])
        stale_recap = source("assistant", "All four are still NOT user-confirmed; default is flash.")
        await archive(store, chat1, "Are the pending decisions clear?", [stale_recap])
        confirm_run = await archive(
            store,
            chat2,
            "Confirm D1 instant removal, D2 15 level cap, D3 auto-pause yes, D4 flat fill + subtle inner border.",
        )

        # First batch: brand-new proposed direction from assistant IS allowed, plus an older meta-fact.
        rows, epoch, latest = await store.project_history_since(project.id, 0)
        initial_valid = await derived.validate_candidates(
            project.id,
            [
                {
                    "op": "upsert",
                    "id": "meta-fact",
                    "kind": "fact",
                    "content": "Phase-5 testing started.",
                    "status": "accepted",
                    "source_ids": [meta_run.user_source_id],
                },
                {
                    "op": "upsert",
                    "id": "dec-d1-d4",
                    "kind": "decision",
                    "content": "Four requirement defaults proposed: line-clear flash vs instant, level cap 15, auto-pause on blur, flat fill + inner border.",
                    "status": "proposed",
                    "source_ids": [proposal["id"]],
                },
            ],
            [],
        )
        assert {item["id"] for item in initial_valid} == {"meta-fact", "dec-d1-d4"}
        state = await store.project_memory_state(project.id)
        batch1 = MemoryBatch(
            id="hardening-1",
            project_id=project.id,
            from_seq=state.cursor_seq,
            to_seq=latest,
            history_epoch=epoch,
            baseline_pub_seq=state.publication_seq,
            schema_version=MEMORY_SCHEMA_VERSION,
            model_selection={"model_key": "flash"},
            candidates=tuple(initial_valid),
            status="prepared",
            publication_seq=None,
            error=None,
            created_at="2026-12-11T00:00:00+00:00",
            updated_at="2026-12-11T00:00:00+00:00",
        )
        await store.save_prepared_memory_batch(batch1)
        await derived.publish_prepared_batch(batch1.id)
        existing = await derived.current_records(project.id)

        # 3. Stale assistant-only update to existing decision dec-d1-d4 MUST be rejected!
        contaminated = await derived.validate_candidates(
            project.id,
            [
                {
                    "op": "upsert",
                    "id": "dec-d1-d4",
                    "kind": "decision",
                    "content": "Still NOT user-confirmed per later assistant recap.",
                    "status": "proposed",
                    "source_ids": [proposal["id"], stale_recap["id"]],
                }
            ],
            existing,
        )
        assert contaminated == []

        # 4. User confirmation in chat2 upgrades dec-d1-d4 to accepted!
        confirmed = await derived.validate_candidates(
            project.id,
            [
                {
                    "op": "upsert",
                    "id": "dec-d1-d4",
                    "kind": "decision",
                    "content": "D1 instant removal (flash rejected), D2 level cap 15, D3 auto-pause on blur on, D4 flat fill + subtle inner border.",
                    "status": "accepted",
                    "source_ids": [confirm_run.user_source_id],
                }
            ],
            existing,
        )
        assert len(confirmed) == 1 and confirmed[0]["status"] == "accepted"
        state2 = await store.project_memory_state(project.id)
        batch2 = MemoryBatch(
            id="hardening-2",
            project_id=project.id,
            from_seq=state2.cursor_seq,
            to_seq=latest,
            history_epoch=epoch,
            baseline_pub_seq=state2.publication_seq,
            schema_version=MEMORY_SCHEMA_VERSION,
            model_selection={"model_key": "flash"},
            candidates=tuple(confirmed),
            status="prepared",
            publication_seq=None,
            error=None,
            created_at="2026-12-11T00:05:00+00:00",
            updated_at="2026-12-11T00:05:00+00:00",
        )
        await store.save_prepared_memory_batch(batch2)
        await derived.publish_prepared_batch(batch2.id)
        existing2 = await derived.current_records(project.id)

        # 5. Assistant-only update cannot overwrite the already-accepted decision either!
        overwrite_attempt = await derived.validate_candidates(
            project.id,
            [
                {
                    "op": "upsert",
                    "id": "dec-d1-d4",
                    "kind": "decision",
                    "content": "Reverted to flash default.",
                    "status": "accepted",
                    "source_ids": [confirm_run.user_source_id, stale_recap["id"]],
                }
            ],
            existing2,
        )
        assert overwrite_attempt == []

        # 6. Multi-term keyword-stuffed query returns ranked hit + unambiguous caught_up/pending flags!
        scope = await store.history_scope(chat1.id)
        search_res = await derived.search(
            scope,
            query="D-1 D-2 D-3 D-4 accepted line clear flash level cap auto-pause block style",
        )
        assert search_res["items"] and search_res["items"][0]["id"] == "dec-d1-d4"
        assert search_res["pending"] is False and search_res["caught_up"] is True

        # 7. Briefing surfaces decision ahead of older meta-fact and includes publication_seq + updated_at!
        briefing = await derived.briefing(scope, limit=8)
        assert briefing[0]["id"] == "dec-d1-d4"
        assert briefing[0]["publication_seq"] == state2.publication_seq + 1
        assert briefing[0]["updated_at"]

