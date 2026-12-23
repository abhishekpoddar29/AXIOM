"""Durable runtime behaviour through real DeepAgents graphs and SQLite checkpoints."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    BaseMessage,
    HumanMessage,
    RemoveMessage,
    SystemMessage,
    ToolMessage,
    message_chunk_to_message,
)
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langgraph.graph.message import REMOVE_ALL_MESSAGES
from pydantic import Field

import axiom.runtime as runtime_module
from axiom.config import Settings, load_settings
from axiom.runtime import IncompatibleRunError, Runtime
from axiom.storage import ConflictError


@dataclass
class Call:
    model_key: str
    text: str
    messages: list[BaseMessage]
    closed: bool = False


@dataclass
class Driver:
    """Control provider progress without replacing the SDK or its checkpoint logic."""

    calls: list[Call] = field(default_factory=list)
    started: dict[str, asyncio.Event] = field(default_factory=dict)
    releases: dict[str, asyncio.Event] = field(default_factory=dict)
    active: int = 0
    peak_active: int = 0
    finish_reasons: dict[str, str] = field(default_factory=dict)
    reasoning_parts: tuple[str, ...] = ("Native protocol fixture.",)

    def block(self, text: str) -> None:
        self.started[text] = asyncio.Event()
        self.releases[text] = asyncio.Event()

    def factory(self, selection: dict[str, Any]) -> BaseChatModel:
        return ControlledModel(
            driver=self,
            model_key=selection["model_key"],
            profile={"max_input_tokens": 100_000, "tool_calling": True},
            custom_get_token_ids=lambda text: list(range(max(1, len(text) // 4))),
        )

    async def wait_started(self, text: str) -> None:
        await asyncio.wait_for(self.started[text].wait(), timeout=15)

    def answer(self, call: Call) -> AIMessage:
        if call.text == "invalid tool arguments":
            return AIMessage(
                content="I will write that note.",
                invalid_tool_calls=[
                    {
                        "name": "write_file",
                        "args": "not-json",
                        "id": "invalid-call",
                        "error": "Invalid JSON",
                    }
                ],
            )
        # This is the SDK's actual StateBackend tool, not a replacement tool runner.
        if call.text == "scratch before finalization" and not any(
            isinstance(message, ToolMessage) and message.tool_call_id == "scratch-call"
            for message in call.messages
        ):
            return AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "write_file",
                        "args": {"file_path": "/recovery-note.txt", "content": "RECOVERY"},
                        "id": "scratch-call",
                    }
                ],
            )
        return AIMessage(content=f"{call.model_key}: {call.text}")


class ControlledModel(BaseChatModel):
    """Native async model/chunks with observable cancellation and protocol metadata."""

    driver: Any = Field(exclude=True)
    model_key: str

    @property
    def _llm_type(self) -> str:
        return "axiom-controlled-offline"

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> ControlledModel:
        return self

    def _generate(self, messages: list[BaseMessage], **kwargs: Any) -> ChatResult:
        raise AssertionError("The runtime must use the native asynchronous model path.")

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        merged = None
        async for chunk in self._astream(messages, stop=stop, **kwargs):
            merged = chunk if merged is None else merged + chunk
        assert merged is not None
        return ChatResult(
            generations=[ChatGeneration(message=message_chunk_to_message(merged.message))]
        )

    async def _astream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> AsyncIterator[ChatGenerationChunk]:
        raw_content = next(
            message.content for message in reversed(messages) if isinstance(message, HumanMessage)
        )
        if isinstance(raw_content, list):
            text = "\n".join(
                block["text"]
                for block in raw_content
                if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str)
            )
        else:
            assert isinstance(raw_content, str)
            text = raw_content
        call = Call(self.model_key, text, list(messages))
        self.driver.calls.append(call)
        self.driver.active += 1
        self.driver.peak_active = max(self.driver.peak_active, self.driver.active)
        message_id = f"fixture-{uuid4()}"
        answer = self.driver.answer(call)
        raw_calls = [*answer.tool_calls, *answer.invalid_tool_calls]
        try:
            # The first provisional chunk is visible before the cancellable provider wait.
            yield ChatGenerationChunk(
                message=AIMessageChunk(
                    content=answer.content[:7],
                    id=message_id,
                    additional_kwargs={"reasoning_content": self.driver.reasoning_parts[0]},
                )
            )
            self.driver.started.setdefault(text, asyncio.Event()).set()
            release = self.driver.releases.get(text)
            if release is not None:
                await release.wait()
            for part in self.driver.reasoning_parts[1:]:
                yield ChatGenerationChunk(
                    message=AIMessageChunk(
                        content="", id=message_id, additional_kwargs={"reasoning_content": part}
                    )
                )
            yield ChatGenerationChunk(
                message=AIMessageChunk(
                    id=message_id,
                    content=answer.content[7:],
                    tool_call_chunks=[
                        {
                            "name": item["name"],
                            "args": item["args"]
                            if isinstance(item["args"], str)
                            else json.dumps(item["args"]),
                            "id": item["id"],
                            "index": index,
                        }
                        for index, item in enumerate(raw_calls)
                    ],
                    response_metadata={
                        "finish_reason": self.driver.finish_reasons.get(
                            text, "tool_calls" if raw_calls else "stop"
                        )
                    },
                    usage_metadata={"input_tokens": 5, "output_tokens": 3, "total_tokens": 8},
                )
            )
        finally:
            call.closed = True
            self.driver.active -= 1


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return replace(
        load_settings(Path(__file__).resolve().parents[1] / "config.toml", environ={}),
        data_dir=tmp_path / "data",
    )


async def idle(runtime: Runtime) -> None:
    """Join application-owned workers; browser delivery is deliberately absent."""
    await asyncio.wait_for(asyncio.gather(*list(runtime._workers.values())), timeout=20)


@pytest.mark.asyncio
async def test_offline_startup_and_duplicate_delivery_have_one_native_turn(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(settings.api_key_env, raising=False)
    driver = Driver()
    driver.block("same submission")
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        project = await runtime.store.create_project("Fixture project")
        chat = await runtime.store.create_chat(project.id)
        first = await runtime.submit(chat.id, "same submission", "flash", "delivery-one")
        await driver.wait_started("same submission")
        provisional = await runtime.view(chat.id)
        assert provisional["active_run_id"] == first.id
        assert provisional["messages"][-1] == {"role": "assistant", "content": "flash: "}
        assert [item.role for item in await runtime.store.list_sources(chat.id)] == ["user"]
        duplicate = await runtime.submit(chat.id, "same submission", "flash", "delivery-one")
        assert duplicate.id == first.id
        with pytest.raises(ConflictError):
            await runtime.submit(chat.id, "different payload", "flash", "delivery-one")
        driver.releases["same submission"].set()
        await idle(runtime)
        saved = await runtime.store.get_run(first.id)
        assert saved.status == "completed"
        assert saved.project_id == project.id
        assert saved.selection["model_key"] == "flash"
        assert saved.selection["api_key_env"] == settings.api_key_env
        assert "api_key" not in saved.selection
        sources = await runtime.store.list_sources(chat.id)
        assert [(item.role, item.content) for item in sources] == [
            ("user", "same submission"),
            ("assistant", "flash: same submission"),
        ]
        assert saved.outcome["usage"] == {"input_tokens": 5, "output_tokens": 3, "total_tokens": 8}
        assert len(driver.calls) == 1
        view = await runtime.view(chat.id)
        assert view["runs"][0]["id"] == first.id
        assert view["active_run_id"] is None
        assert [{key: item[key] for key in ("role", "content")} for item in view["messages"]] == [
            {"role": "user", "content": "same submission"},
            {"role": "assistant", "content": "flash: same submission"},
        ]


@pytest.mark.asyncio
async def test_same_chat_queue_and_independent_chat_concurrency_capture_each_model(
    settings: Settings,
) -> None:
    driver = Driver()
    driver.block("first chat")
    driver.block("independent chat")
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        chat = await runtime.store.create_chat()
        other = await runtime.store.create_chat()
        first = await runtime.submit(chat.id, "first chat", "flash", "first")
        await driver.wait_started("first chat")
        second = await runtime.submit(chat.id, "queued second", "pro", "second")
        independent = await runtime.submit(other.id, "independent chat", "flash", "other")
        await driver.wait_started("independent chat")
        assert not any(call.text == "queued second" for call in driver.calls)
        assert (await runtime.store.get_run(second.id)).status == "queued"
        assert driver.peak_active == 2
        driver.releases["first chat"].set()
        driver.releases["independent chat"].set()
        await idle(runtime)
        for run in (first, second, independent):
            assert (await runtime.store.get_run(run.id)).status == "completed"
        second_call = next(call for call in driver.calls if call.text == "queued second")
        assert second_call.model_key == "pro"
        assert any(
            isinstance(item, HumanMessage) and item.id == first.user_source_id
            for item in second_call.messages
        )
        prior_answer = next(
            item
            for item in second_call.messages
            if isinstance(item, AIMessage) and item.content == "flash: first chat"
        )
        assert prior_answer.additional_kwargs["reasoning_content"] == "Native protocol fixture."
        other_call = next(call for call in driver.calls if call.text == "independent chat")
        assert not any(item.id == first.user_source_id for item in other_call.messages)
        assert [item["content"] for item in (await runtime.view(chat.id))["messages"]] == [
            "first chat",
            "flash: first chat",
            "queued second",
            "pro: queued second",
        ]


@pytest.mark.asyncio
async def test_reopen_keeps_native_history_and_allows_next_turn_model_switch(
    settings: Settings,
) -> None:
    driver = Driver()
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        chat = await runtime.store.create_chat()
        first = await runtime.submit(chat.id, "remember QUARTZ", "flash", "remember")
        await idle(runtime)
        before = await runtime._agent(first).aget_state(runtime._config(first))
        native_answer = before.values["messages"][-1]
        original_selection = (await runtime.store.get_run(first.id)).selection
    async with Runtime.open(settings, model_factory=driver.factory) as restored:
        second = await restored.submit(chat.id, "recall the codename", "pro", "recall")
        await idle(restored)
        supplied = driver.calls[-1].messages
        retained = next(item for item in supplied if item.id == native_answer.id)
        assert retained == native_answer
        assert retained.additional_kwargs["reasoning_content"] == "Native protocol fixture."
        assert driver.calls[-1].model_key == "pro"
        assert (await restored.store.get_run(first.id)).selection == original_selection
        assert (await restored.store.get_run(second.id)).selection["model_key"] == "pro"
        assert (await restored.store.get_run(second.id)).status == "completed"
        assert len([item for item in supplied if item.id == first.user_source_id]) == 1
        assert len([item for item in supplied if item.id == second.user_source_id]) == 1
        assert len(driver.calls) == 2


@pytest.mark.asyncio
async def test_stop_closes_stream_and_resume_keeps_original_input_and_selection(
    settings: Settings,
) -> None:
    driver = Driver()
    driver.block("cancel and resume")
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        chat = await runtime.store.create_chat()
        first = await runtime.submit(chat.id, "cancel and resume", "flash", "stop-one")
        await driver.wait_started("cancel and resume")
        second = await runtime.submit(chat.id, "after resume", "pro", "stop-two")
        stopped = await runtime.stop(first.id)
        await idle(runtime)
        assert driver.calls[0].closed
        assert driver.active == 0
        assert stopped.status == "interrupted"
        assert stopped.outcome["reason"] == "cancelled"
        assert stopped.outcome["unfinished"] is True
        assert (await runtime.store.get_run(second.id)).status == "queued"
        assert not any(call.text == "after resume" for call in driver.calls)
        assert (await runtime.view(chat.id))["resume_run_id"] == first.id
        driver.releases["cancel and resume"].set()
        resumed = await runtime.resume(first.id)
        assert resumed.id == first.id
        await idle(runtime)
        assert (await runtime.store.get_run(first.id)).status == "completed"
        assert (await runtime.store.get_run(second.id)).status == "completed"
        resumed_call = [call for call in driver.calls if call.text == "cancel and resume"][-1]
        assert resumed_call.model_key == "flash"
        assert len([item for item in resumed_call.messages if item.id == first.user_source_id]) == 1
        users = [item for item in await runtime.store.list_sources(chat.id) if item.role == "user"]
        assert [item.content for item in users] == ["cancel and resume", "after resume"]


@pytest.mark.asyncio
async def test_stop_before_execution_entry_is_durable_and_requires_explicit_resume(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    driver = Driver()
    entered, never_release = asyncio.Event(), asyncio.Event()
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        execute = runtime._execute

        async def before_execution(run: Any) -> None:
            # Cancel outside the execution coroutine's try block, exercising the
            # same fallback as Task.cancel() before that coroutine first enters.
            entered.set()
            await never_release.wait()
            await execute(run)

        monkeypatch.setattr(runtime, "_execute", before_execution)
        chat = await runtime.store.create_chat()
        run = await runtime.submit(chat.id, "cancel before SDK", "flash", "early-stop")
        await asyncio.wait_for(entered.wait(), timeout=15)
        stopped = await runtime.stop(run.id)
        await idle(runtime)
        assert stopped.status == "interrupted"
        assert stopped.outcome["reason"] == "cancelled"
        assert stopped.outcome["unfinished"] is True
        assert not driver.calls
        monkeypatch.setattr(runtime, "_execute", execute)
    async with Runtime.open(settings, model_factory=driver.factory) as restored:
        await idle(restored)
        assert not driver.calls
        assert (await restored.store.get_run(run.id)).status == "interrupted"
        await restored.resume(run.id)
        await idle(restored)
        assert (await restored.store.get_run(run.id)).status == "completed"
        assert len(driver.calls) == 1


@pytest.mark.asyncio
async def test_truncated_native_response_stays_unfinished_instead_of_completed(
    settings: Settings,
) -> None:
    driver = Driver(finish_reasons={"truncated response": "length"})
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        chat = await runtime.store.create_chat()
        run = await runtime.submit(chat.id, "truncated response", "flash", "truncated")
        await idle(runtime)
        saved = await runtime.store.get_run(run.id)
        assert saved.status == "interrupted"
        assert saved.outcome["reason"] == "incomplete_response"
        assert saved.outcome["unfinished"] is True
        assert (await runtime.view(chat.id))["resume_run_id"] == run.id
        assert driver.calls[0].closed


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["invalid tool arguments", "empty tool call list"])
async def test_native_invalid_or_unresolved_tool_response_cannot_complete(
    settings: Settings,
    text: str,
) -> None:
    driver = Driver(finish_reasons={text: "tool_calls"})
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        chat = await runtime.store.create_chat()
        run = await runtime.submit(chat.id, text, "flash", f"invalid-{text}")
        await idle(runtime)
        snapshot = await runtime._agent(run).aget_state(runtime._config(run))
        last = snapshot.values["messages"][-1]
        assert isinstance(last, AIMessage)
        assert last.content
        assert last.response_metadata["finish_reason"] == "tool_calls"
        if text == "invalid tool arguments":
            assert last.invalid_tool_calls[0]["id"] == "invalid-call"
        assert not last.tool_calls
        saved = await runtime.store.get_run(run.id)
        assert saved.status == "interrupted"
        assert saved.outcome["unfinished"] is True
        assert saved.outcome["reason"] == "incomplete_response"
    async with Runtime.open(settings, model_factory=driver.factory) as restored:
        assert (await restored.store.get_run(run.id)).status == "interrupted"
        assert len(driver.calls) == 1


@pytest.mark.asyncio
async def test_concurrent_stop_and_close_drain_provider_and_preserve_waiting_queue(
    settings: Settings,
) -> None:
    driver = Driver()
    driver.block("stop while closing")
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        chat = await runtime.store.create_chat()
        running = await runtime.submit(chat.id, "stop while closing", "flash", "closing-one")
        await driver.wait_started("stop while closing")
        queued = await runtime.submit(chat.id, "waiting at close", "pro", "closing-two")
        stopped, _closed = await asyncio.wait_for(
            asyncio.gather(runtime.stop(running.id), runtime.close()), timeout=20
        )
        assert stopped.status == "interrupted"
        assert stopped.outcome["unfinished"] is True
        assert driver.calls[0].closed
        assert driver.active == 0
        assert not any(call.text == "waiting at close" for call in driver.calls)
        assert all(worker.done() for worker in runtime._workers.values())
        assert (await runtime.store.get_run(queued.id)).status == "queued"
    async with Runtime.open(settings, model_factory=driver.factory) as restored:
        await idle(restored)
        assert (await restored.store.get_run(running.id)).status == "interrupted"
        assert (await restored.store.get_run(queued.id)).status == "queued"
        assert len(driver.calls) == 1


@pytest.mark.asyncio
async def test_stop_of_queued_resume_preserves_the_existing_unfinished_sdk_cycle(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    driver = Driver()
    driver.block("queued resume stopped")
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        chat = await runtime.store.create_chat()
        run = await runtime.submit(chat.id, "queued resume stopped", "flash", "queued-resume")
        await driver.wait_started("queued resume stopped")
        await runtime.stop(run.id)
        await idle(runtime)
        worker = runtime._ensure_worker
        monkeypatch.setattr(runtime, "_ensure_worker", lambda _chat_id: None)
        assert (await runtime.resume(run.id)).status == "queued"
        stopped_again = await runtime.stop(run.id)
        assert stopped_again.status == "interrupted"
        assert stopped_again.outcome["reason"] == "cancelled"
        assert stopped_again.outcome["unfinished"] is True
        snapshot = await runtime._agent(run).aget_state(runtime._config(run))
        assert snapshot.next
        assert (
            len([item for item in snapshot.values["messages"] if item.id == run.user_source_id])
            == 1
        )
        assert len(driver.calls) == 1
        monkeypatch.setattr(runtime, "_ensure_worker", worker)
        driver.releases["queued resume stopped"].set()
        await runtime.resume(run.id)
        await idle(runtime)
        assert (await runtime.store.get_run(run.id)).status == "completed"
        assert len(driver.calls) == 2
        assert (
            len([item for item in driver.calls[-1].messages if item.id == run.user_source_id]) == 1
        )
        assert (
            len([item for item in await runtime.store.list_sources(chat.id) if item.role == "user"])
            == 1
        )


@pytest.mark.asyncio
async def test_actual_sdk_compaction_cannot_erase_observed_tool_receipts_or_usage(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    driver = Driver()
    compacted: list[Any] = []
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        finish = runtime._finish

        async def compact_before_finish(
            snapshot: Any, run: Any, status: str, reason: str, **extra: Any
        ) -> Any:
            if status == "completed":
                agent = runtime._agent(run)
                final = snapshot.values["messages"][-1]
                assert any(isinstance(item, ToolMessage) for item in snapshot.values["messages"])
                # Apply real SDK reducer/update semantics, as a context compactor
                # can: retain summary/final but remove the original input anchor.
                await agent.aupdate_state(
                    runtime._config(run),
                    {
                        "messages": [
                            RemoveMessage(id=REMOVE_ALL_MESSAGES),
                            HumanMessage(
                                content="Summary: recovery scratch note written.",
                                id="fixture-summary",
                            ),
                            final,
                        ]
                    },
                    as_node="model",
                )
                snapshot = await agent.aget_state(runtime._config(run))
                # Updating as the model legitimately schedules the SDK's
                # after-agent notifier. Drain its housekeeping, without a new
                # model/tool turn, before claiming the compacted graph is done.
                generation_count = len(driver.calls)
                if snapshot.next:
                    await agent.ainvoke(None, runtime._config(run), durability="sync")
                    snapshot = await agent.aget_state(runtime._config(run))
                assert len(driver.calls) == generation_count
                compacted.append(snapshot)
                assert runtime._belongs(snapshot, run)
                assert not snapshot.next
                assert not any(
                    item.id == run.user_source_id for item in snapshot.values["messages"]
                )
                assert not any(
                    isinstance(item, ToolMessage) for item in snapshot.values["messages"]
                )
            return await finish(snapshot, run, status, reason, **extra)

        monkeypatch.setattr(runtime, "_finish", compact_before_finish)
        chat = await runtime.store.create_chat()
        run = await runtime.submit(chat.id, "scratch before finalization", "flash", "compacted")
        await idle(runtime)
        assert len(compacted) == 1
        assert not compacted[0].next
        saved = await runtime.store.get_run(run.id)
        assert saved.status == "completed"
        assert saved.outcome["usage"] == {
            "input_tokens": 10,
            "output_tokens": 6,
            "total_tokens": 16,
        }
        assert saved.outcome["known_tools"] == [
            {"tool_call_id": "scratch-call", "name": "write_file", "status": "success"}
        ]
        trace_entries = saved.outcome["work_trace"]["entries"]
        assert len([entry for entry in trace_entries if entry["kind"] == "reasoning"]) == 2
        assert [entry["name"] for entry in trace_entries if entry["kind"] == "tool_result"] == [
            "write_file"
        ]
        sources = await runtime.store.list_sources(chat.id)
        assert len([item for item in sources if item.role == "tool"]) == 1
        assert any(item.role == "assistant" and item.metadata["tool_calls"] for item in sources)
        assert [item.content for item in sources if item.role == "user"] == [
            "scratch before finalization"
        ]
        source_ids = [item.id for item in sources]
    async with Runtime.open(settings, model_factory=driver.factory) as restored:
        assert [item.id for item in await restored.store.list_sources(chat.id)] == source_ids
        assert (await restored.store.get_run(run.id)).outcome["usage"]["total_tokens"] == 16
        assert (await restored.store.get_run(run.id)).outcome["work_trace"][
            "entries"
        ] == trace_entries
        assert len(driver.calls) == 2


@pytest.mark.asyncio
async def test_queued_submission_recovers_after_process_gap_before_sdk_start(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    driver = Driver()
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        chat = await runtime.store.create_chat()
        monkeypatch.setattr(runtime, "_ensure_worker", lambda _chat_id: None)
        run = await runtime.submit(chat.id, "durable before execution", "flash", "gap-before")
        assert not driver.calls
    async with Runtime.open(settings, model_factory=driver.factory) as restored:
        await idle(restored)
        assert (await restored.store.get_run(run.id)).status == "completed"
        sources = await restored.store.list_sources(chat.id)
        assert [item.id for item in sources if item.role == "user"] == [run.user_source_id]
        assert len(driver.calls) == 1


@pytest.mark.asyncio
async def test_sdk_completed_gap_recovers_exact_results_without_replaying_tool_or_model(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    driver = Driver()
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        chat = await runtime.store.create_chat()
        monkeypatch.setattr(runtime, "_ensure_worker", lambda _chat_id: None)
        run = await runtime.submit(chat.id, "scratch before finalization", "flash", "gap-after")
        await runtime.store.set_status(run.id, "running")
        agent = runtime._agent(run)
        result = await agent.ainvoke(
            {
                "messages": [
                    HumanMessage(content="scratch before finalization", id=run.user_source_id)
                ]
            },
            runtime._config(run),
            durability="sync",
        )
        assert result["files"]["/recovery-note.txt"]["content"] == "RECOVERY"
        assert any(isinstance(item, ToolMessage) for item in result["messages"])
        expected_tool_result = next(
            item.content for item in result["messages"] if isinstance(item, ToolMessage)
        )
        before = len(driver.calls)
        assert before == 2
        assert [item.role for item in await runtime.store.list_sources(chat.id)] == ["user"]
    async with Runtime.open(settings, model_factory=driver.factory) as restored:
        await idle(restored)
        saved = await restored.store.get_run(run.id)
        assert saved.status == "completed"
        assert saved.outcome["unfinished"] is False
        assert (
            len(
                [
                    entry
                    for entry in saved.outcome["work_trace"]["entries"]
                    if entry["kind"] == "reasoning"
                ]
            )
            == 2
        )
        assert len(driver.calls) == before
        sources = await restored.store.list_sources(chat.id)
        tool_results = [item for item in sources if item.role == "tool"]
        assert len(tool_results) == 1
        assert tool_results[0].metadata["tool_call_id"] == "scratch-call"
        assert tool_results[0].content == expected_tool_result
        source_ids = [item.id for item in sources]
    async with Runtime.open(settings, model_factory=driver.factory) as restored_again:
        assert [item.id for item in await restored_again.store.list_sources(chat.id)] == source_ids
        assert len(driver.calls) == before


@pytest.mark.asyncio
async def test_old_completed_checkpoint_cannot_complete_new_inflight_submission(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    driver = Driver()
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        chat = await runtime.store.create_chat()
        old = await runtime.submit(chat.id, "old completed answer", "flash", "old")
        await idle(runtime)
        monkeypatch.setattr(runtime, "_ensure_worker", lambda _chat_id: None)
        new = await runtime.submit(chat.id, "new uncertain run", "pro", "new")
        await runtime.store.set_status(new.id, "running")
    async with Runtime.open(settings, model_factory=driver.factory) as restored:
        recovered = await restored.store.get_run(new.id)
        assert recovered.status == "interrupted"
        assert recovered.outcome["unfinished"] is True
        assert len(driver.calls) == 1
        assert (await restored.store.get_run(old.id)).status == "completed"
        assert not [
            item
            for item in await restored.store.list_sources(chat.id)
            if item.run_id == new.id and item.role != "user"
        ]
        await restored.resume(new.id)
        await idle(restored)
        assert (await restored.store.get_run(new.id)).status == "completed"
        assert driver.calls[-1].model_key == "pro"
        assert (
            len([item for item in driver.calls[-1].messages if item.id == new.user_source_id]) == 1
        )


@pytest.mark.asyncio
async def test_project_update_accepts_exact_prior_checkpoint_identities(settings: Settings):
    async with Runtime.open(settings, model_factory=Driver().factory) as runtime:
        chat = await runtime.store.create_chat(None, "Upgrade fixture")
        selection = await runtime._selection(chat.id, "flash")
        assert len(runtime._compatible_execution_ids) == 5
        for index, execution_id in enumerate(runtime._compatible_execution_ids):
            selection["execution_id"] = execution_id
            run, _created = await runtime.store.submit(
                chat.id, f"prior-build-{index}", "Continue", selection
            )
            await runtime._check_compatible(run)
        with pytest.raises(IncompatibleRunError):
            await runtime._check_compatible(
                replace(run, selection={**selection, "execution_id": "unknown-execution"})
            )


@pytest.mark.asyncio
async def test_personality_is_captured_on_resume_and_reasoning_still_streams(settings: Settings):
    original = replace(settings, personality=replace(settings.personality, address_name="Rowan"))
    updated = replace(settings, personality=replace(settings.personality, address_name="Lee"))
    driver = Driver(reasoning_parts=("Inspect ", "the result."))
    text = "Help debug this build ASAP."
    driver.block(text)
    async with Runtime.open(original, model_factory=driver.factory) as runtime:
        chat = await runtime.store.create_chat()
        run = await runtime.submit(chat.id, text, "flash", "original-voice")
        await driver.wait_started(text)
        live_trace = (await runtime.view(chat.id))["work_traces"][0]
        assert any(entry["kind"] == "reasoning" for entry in live_trace["entries"])
        await runtime.stop(run.id)
        await idle(runtime)

    driver.releases[text].set()
    async with Runtime.open(updated, model_factory=driver.factory) as restored:
        await restored.resume(run.id)
        await idle(restored)
        resumed_prompt = " ".join(
            str(message.content)
            for message in driver.calls[-1].messages
            if isinstance(message, SystemMessage)
        )
        assert "Delivery style:" in resumed_prompt and "Under urgency" in resumed_prompt
        assert "Rowan" in resumed_prompt and "Lee" not in resumed_prompt
        assert (await restored.store.get_run(run.id)).status == "completed"
        await restored.submit(chat.id, "What is the result?", "flash", "updated-voice")
        await idle(restored)
        new_prompt = " ".join(
            str(message.content)
            for message in driver.calls[-1].messages
            if isinstance(message, SystemMessage)
        )
        assert "Lee" in new_prompt and "Rowan" not in new_prompt


@pytest.mark.asyncio
async def test_changed_execution_identity_blocks_resume_without_invoking_model(
    settings: Settings,
) -> None:
    driver = Driver()
    driver.block("incompatible resume")
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        chat = await runtime.store.create_chat()
        run = await runtime.submit(chat.id, "incompatible resume", "flash", "incompatible")
        await driver.wait_started("incompatible resume")
        await runtime.stop(run.id)
        await idle(runtime)
        runtime.execution_id = "different-graph-or-prompt"
        with pytest.raises(IncompatibleRunError, match="different runtime or model"):
            await runtime.resume(run.id)
        assert len(driver.calls) == 1
        saved = await runtime.store.get_run(run.id)
        assert saved.status == "interrupted"
        assert saved.selection["execution_id"] != runtime.execution_id


@pytest.mark.asyncio
async def test_nonvision_selection_explicitly_refuses_retained_image_history(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    driver = Driver()
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        chat = await runtime.store.create_chat()
        monkeypatch.setattr(runtime, "_ensure_worker", lambda _chat_id: None)
        run = await runtime.submit(chat.id, "text after image", "pro", "image-history")
        agent = runtime._agent(run)
        await agent.aupdate_state(
            runtime._config(run),
            {
                "messages": [
                    HumanMessage(
                        content=[
                            {
                                "type": "image_url",
                                "image_url": {"url": "data:image/png;base64,AA=="},
                            }
                        ],
                        id="prior-image",
                    )
                ]
            },
        )
        await runtime._execute(run)
        assert not driver.calls
        saved = await runtime.store.get_run(run.id)
        assert saved.status == "interrupted"
        assert saved.outcome["error_type"] == "IncompatibleHistoryError"
        assert "image history" in saved.outcome["message"]
        assert saved.outcome["unfinished"] is True


@pytest.mark.asyncio
async def test_provider_reasoning_is_separate_live_plain_text_and_reopens_without_provider(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = "offline-secret-probe"
    monkeypatch.setenv(settings.api_key_env, secret)
    driver = Driver(reasoning_parts=("Inspect ", f"the result {secret}."))
    driver.block("trace stream")
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        chat = await runtime.store.create_chat()
        run = await runtime.submit(chat.id, "trace stream", "flash", "trace-stream")
        await driver.wait_started("trace stream")
        live = await runtime.view(chat.id)
        trace = live["work_traces"][0]
        assert trace["run_id"] == run.id
        assert trace["status"] == "running"
        assert trace["label"] == "Working"
        assert trace["entries"][0]["text"] == "Inspect "
        assert trace["entries"][0]["status"] == "streaming"
        assert live["messages"][-1]["content"] == "flash: "
        assert live["message_run_ids"] == [run.id, run.id]
        # Token deltas remain provisional; durable trace writes occur at native
        # model/tool update boundaries, not once per chunk.
        assert (await runtime.store.get_run(run.id)).outcome["work_trace"]["entries"] == []
        driver.releases["trace stream"].set()
        await idle(runtime)
        saved = await runtime.store.get_run(run.id)
        completed = (await runtime.view(chat.id))["work_traces"][0]
        reasoning = [entry for entry in completed["entries"] if entry["kind"] == "reasoning"]
        assert len(reasoning) == 1
        assert reasoning[0]["text"] == "Inspect the result [redacted]."
        assert reasoning[0]["status"] == "done"
        assert completed["status"] == "completed"
        assert completed["label"] == "Worked"
        assert completed["elapsed_ms"] >= 0
        assert completed["segment_open"] is False
        assert secret not in json.dumps(saved.outcome["work_trace"])
        sources = await runtime.store.list_sources(chat.id)
        assert [item.content for item in sources] == ["trace stream", "flash: trace stream"]
        assert not any("reasoning_content" in item.metadata for item in sources)
        snapshot = await runtime._agent(run).aget_state(runtime._config(run))
        assert snapshot.values["messages"][-1].additional_kwargs["reasoning_content"] == (
            f"Inspect the result {secret}."
        )
    async with Runtime.open(settings, model_factory=driver.factory) as restored:
        assert (await restored.store.get_run(run.id)).outcome["work_trace"] == saved.outcome[
            "work_trace"
        ]
        assert (await restored.view(chat.id))["work_traces"][0] == completed
        assert len(driver.calls) == 1


@pytest.mark.asyncio
async def test_work_trace_keeps_native_model_tool_order_without_arguments_or_duplicate_text(
    settings: Settings,
) -> None:
    driver = Driver(reasoning_parts=("Plan ", "the step."))
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        chat = await runtime.store.create_chat()
        run = await runtime.submit(chat.id, "scratch before finalization", "flash", "trace-tools")
        await idle(runtime)
        trace = (await runtime.view(chat.id))["work_traces"][0]
        assert [entry["kind"] for entry in trace["entries"]] == [
            "reasoning",
            "model",
            "tool_call",
            "tool_result",
            "reasoning",
            "model",
        ]
        reasoning = [entry for entry in trace["entries"] if entry["kind"] == "reasoning"]
        assert [entry["text"] for entry in reasoning] == ["Plan the step.", "Plan the step."]
        assert len({entry["message_id"] for entry in reasoning}) == 2
        assert len({entry["id"] for entry in trace["entries"]}) == 6
        tool = next(entry for entry in trace["entries"] if entry["kind"] == "tool_result")
        assert tool["name"] == "write_file"
        assert tool["status"] == "success"
        assert tool["tool_call_id"] == "scratch-call"
        assert "RECOVERY" not in json.dumps(trace)
        assert "file_path" not in json.dumps(trace)
        assert (await runtime.store.get_run(run.id)).outcome["work_trace"]["entries"] == trace[
            "entries"
        ]


@pytest.mark.asyncio
async def test_trace_stop_drains_before_resume_and_measures_only_execution_segments(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [10.0]
    monkeypatch.setattr(runtime_module, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    driver = Driver(reasoning_parts=("Read ", "the result."))
    driver.block("trace resume")
    finishing, release_cleanup = asyncio.Event(), asyncio.Event()
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        chat = await runtime.store.create_chat()
        run = await runtime.submit(chat.id, "trace resume", "flash", "trace-resume")
        await driver.wait_started("trace resume")
        clock[0] = 12.5
        assert (await runtime.view(chat.id))["work_traces"][0]["elapsed_ms"] == 2500
        finish = runtime._finish

        async def hold_cleanup(snapshot, current, status, reason, **extra):
            if reason == "cancelled":
                finishing.set()
                await release_cleanup.wait()
            return await finish(snapshot, current, status, reason, **extra)

        monkeypatch.setattr(runtime, "_finish", hold_cleanup)
        stop_task = asyncio.create_task(runtime.stop(run.id))
        await asyncio.wait_for(finishing.wait(), timeout=15)
        draining = await runtime.view(chat.id)
        assert draining["work_traces"][0]["status"] == "stopping"
        assert draining["can_resume"] is False
        assert (await runtime.store.get_run(run.id)).outcome["reason"] == "cancel_requested"
        clock[0] = 13.0
        release_cleanup.set()
        stopped = await stop_task
        await idle(runtime)
        assert stopped.outcome["work_trace"]["elapsed_ms"] == 3000
        assert stopped.outcome["work_trace"]["entries"][0]["status"] == "interrupted"
        assert (await runtime.view(chat.id))["can_resume"] is True
        # A long idle period must not inflate the measured work duration.
        clock[0] = 1000.0
        driver.releases["trace resume"].set()
        await runtime.resume(run.id)
        await idle(runtime)
        saved = await runtime.store.get_run(run.id)
        assert saved.status == "completed"
        assert saved.outcome["reason"] == "completed"
        assert saved.outcome["work_trace"]["elapsed_ms"] == 3000
        reasoning = [
            entry
            for entry in saved.outcome["work_trace"]["entries"]
            if entry["kind"] == "reasoning"
        ]
        assert [entry["status"] for entry in reasoning] == ["interrupted", "done"]
        assert [entry["text"] for entry in reasoning] == ["Read ", "Read the result."]
        assert len(driver.calls) == 2
        assert (
            len([item for item in await runtime.store.list_sources(chat.id) if item.role == "user"])
            == 1
        )


@pytest.mark.asyncio
async def test_abrupt_process_gap_preserves_recorded_time_without_counting_downtime(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    driver = Driver()
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        chat = await runtime.store.create_chat()
        monkeypatch.setattr(runtime, "_ensure_worker", lambda _chat_id: None)
        run = await runtime.submit(chat.id, "uncertain process", "flash", "trace-crash")
        queued = (await runtime.view(chat.id))["work_traces"][0]
        assert queued["status"] == "queued"
        assert queued["entries"] == []
        assert queued["elapsed_ms"] == 0
        await runtime.store.set_status(
            run.id,
            "running",
            {
                "work_trace": {
                    "entries": [],
                    "elapsed_ms": 1250,
                    "started_at": "2020-01-01T00:00:00+00:00",
                    "segment_open": True,
                    "timing_incomplete": False,
                }
            },
        )
    async with Runtime.open(settings, model_factory=driver.factory) as restored:
        recovered = await restored.store.get_run(run.id)
        assert recovered.status == "interrupted"
        assert recovered.outcome["reason"] == "process_interrupted"
        trace = (await restored.view(chat.id))["work_traces"][0]
        assert trace["elapsed_ms"] == 1250
        assert trace["segment_open"] is False
        assert trace["timing_incomplete"] is True
        assert not driver.calls
