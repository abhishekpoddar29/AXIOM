"""Real DeepAgents and SQLite integration, with a deterministic local model."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest
from deepagents import create_deep_agent
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatResult
from langchain_core.tools import tool
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.store.sqlite.aio import AsyncSqliteStore
from langgraph.types import Command
from pydantic import Field


class RecordingFakeChatModel(GenericFakeChatModel):
    """Use native messages and record the context the SDK actually gives a model."""

    seen_messages: list[list[BaseMessage]] = Field(default_factory=list)

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> RecordingFakeChatModel:
        # The responses are scripted native AIMessage calls. The real graph still
        # validates/dispatches tools and handles approval/checkpoint lifecycle.
        return self

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        self.seen_messages.append(list(messages))
        return super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)


@pytest.fixture
def scripted_model() -> Callable[[Sequence[AIMessage]], RecordingFakeChatModel]:
    def make(messages: Sequence[AIMessage]) -> RecordingFakeChatModel:
        return RecordingFakeChatModel(
            messages=iter(messages),
            profile={"max_input_tokens": 100_000, "tool_calling": True},
            # Avoid an optional tokenizer/model download for this local fixture.
            custom_get_token_ids=lambda text: list(range(max(1, len(text) // 4))),
        )

    return make


@pytest.mark.asyncio
async def test_same_thread_continues_after_saver_close_and_graph_recreation(
    tmp_path: Path,
    scripted_model: Callable[..., RecordingFakeChatModel],
) -> None:
    database = str(tmp_path / "checkpoint.sqlite3")
    config = {"configurable": {"thread_id": "conversation-one"}}
    first_model = scripted_model(
        [
            AIMessage(
                content="I recorded the codename QUARTZ.",
                additional_kwargs={"reasoning_content": "Protocol-only fixture data."},
            )
        ]
    )
    async with AsyncSqliteSaver.from_conn_string(database) as saver:
        agent = create_deep_agent(model=first_model, checkpointer=saver)
        await agent.ainvoke({"messages": [HumanMessage(content="Our codename is QUARTZ.")]}, config)

    second_model = scripted_model([AIMessage(content="The codename is QUARTZ.")])
    async with AsyncSqliteSaver.from_conn_string(database) as saver:
        agent = create_deep_agent(model=second_model, checkpointer=saver)
        result = await agent.ainvoke(
            {"messages": [HumanMessage(content="What is our codename?")]}, config
        )
        snapshot = await agent.aget_state(config)
        unrelated = await agent.aget_state({"configurable": {"thread_id": "conversation-two"}})

    supplied = second_model.seen_messages[0]
    assert any(
        isinstance(item, HumanMessage) and item.content == "Our codename is QUARTZ."
        for item in supplied
    )
    recalled = next(
        item
        for item in supplied
        if isinstance(item, AIMessage) and item.content == "I recorded the codename QUARTZ."
    )
    assert recalled.additional_kwargs["reasoning_content"] == "Protocol-only fixture data."
    assert result["messages"][-1].content == "The codename is QUARTZ."
    assert snapshot.next == ()
    assert not unrelated.values


@pytest.mark.asyncio
@pytest.mark.parametrize("decision", ["approve", "reject"])
async def test_actual_pending_tool_resumes_after_saver_recreation(
    tmp_path: Path,
    scripted_model: Callable[..., RecordingFakeChatModel],
    decision: str,
) -> None:
    observed: list[str] = []

    @tool
    def record_note(note: str) -> str:
        """Record an in-memory note for this harmless integration fixture."""
        observed.append(note)
        return f"Recorded: {note}"

    database = str(tmp_path / "approval.sqlite3")
    config = {"configurable": {"thread_id": "pending-thread"}}
    policy = {"record_note": {"allowed_decisions": ["approve", "reject"]}}
    requested = AIMessage(
        content="",
        tool_calls=[
            {"name": "record_note", "args": {"note": "checkpoint-safe"}, "id": "call-pending"}
        ],
    )
    async with AsyncSqliteSaver.from_conn_string(database) as saver:
        agent = create_deep_agent(
            model=scripted_model([requested]),
            tools=[record_note],
            interrupt_on=policy,
            checkpointer=saver,
        )
        paused = await agent.ainvoke(
            {"messages": [HumanMessage(content="Record the note.")]}, config
        )
        pending = paused["__interrupt__"][0]
        assert pending.value["action_requests"][0]["name"] == "record_note"
        assert observed == []

    outcome = "approved" if decision == "approve" else "rejected"
    resumed_model = scripted_model([AIMessage(content=f"The action was {outcome}.")])
    async with AsyncSqliteSaver.from_conn_string(database) as saver:
        agent = create_deep_agent(
            model=resumed_model,
            tools=[record_note],
            interrupt_on=policy,
            checkpointer=saver,
        )
        saved = await agent.aget_state(config)
        assert saved.interrupts
        assert saved.interrupts[0].id == pending.id
        resolution: dict[str, str] = {"type": decision}
        if decision == "reject":
            resolution["message"] = "Keep the note in the conversation."
        result = await agent.ainvoke(Command(resume={"decisions": [resolution]}), config)
        completed = await agent.aget_state(config)

    assert observed == (["checkpoint-safe"] if decision == "approve" else [])
    assert completed.next == ()
    assert not completed.interrupts
    results = [
        item
        for item in result["messages"]
        if isinstance(item, ToolMessage) and item.tool_call_id == "call-pending"
    ]
    assert len(results) == 1
    if decision == "approve":
        assert results[0].content == "Recorded: checkpoint-safe"
    else:
        assert "Keep the note in the conversation." in str(results[0].content)
    assert resumed_model.seen_messages


@pytest.mark.asyncio
async def test_official_sqlite_store_persists_scoped_values_and_deletion(tmp_path: Path) -> None:
    database = str(tmp_path / "store.sqlite3")
    namespace = ("axiom", "projects", "project-one", "knowledge")
    async with AsyncSqliteStore.from_conn_string(database) as store:
        await store.setup()
        await store.aput(namespace, "decision-one", {"content": "Use SQLite", "status": "proposed"})

    async with AsyncSqliteStore.from_conn_string(database) as store:
        await store.setup()
        item = await store.aget(namespace, "decision-one")
        assert item is not None
        assert item.value == {"content": "Use SQLite", "status": "proposed"}
        assert (
            await store.aget(("axiom", "projects", "project-two", "knowledge"), "decision-one")
            is None
        )
        assert [item.key for item in await store.asearch(namespace)] == ["decision-one"]
        await store.adelete(namespace, "decision-one")

    async with AsyncSqliteStore.from_conn_string(database) as store:
        await store.setup()
        assert await store.aget(namespace, "decision-one") is None
        assert await store.asearch(namespace) == []
