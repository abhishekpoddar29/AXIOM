"""Opt-in, billable acceptance against the configured DeepSeek models.

Run explicitly with AXIOM_RUN_LIVE=1 and DEEPSEEK_API_KEY configured. Each model
gets a short streamed tool turn and a second turn after closing/reopening SQLite.
The normal test suite skips these tests, even when a credential is present.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from deepagents import create_deep_agent
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from axiom.config import load_settings
from axiom.models import build_model

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(
        os.environ.get("AXIOM_RUN_LIVE") != "1"
        or not os.environ.get("DEEPSEEK_API_KEY", "").strip(),
        reason="Paid provider gate: set AXIOM_RUN_LIVE=1 and DEEPSEEK_API_KEY explicitly.",
    ),
]


def _protocol_fingerprints(messages: list[BaseMessage]) -> list[tuple[str | None, str]]:
    """Compare native assistant state without printing provider reasoning in failures."""
    return [
        (
            message.id,
            hashlib.sha256(
                json.dumps(
                    {
                        "content": message.content,
                        "tool_calls": message.tool_calls,
                        "additional_kwargs": message.additional_kwargs,
                    },
                    sort_keys=True,
                    ensure_ascii=False,
                ).encode("utf-8")
            ).hexdigest(),
        )
        for message in messages
        if isinstance(message, AIMessage)
    ]


async def _stream_turn(agent: Any, user_text: str, config: dict[str, Any]) -> int:
    """Drain the actual graph stream; the durable snapshot supplies final messages."""
    model_events = 0
    async for mode, payload in agent.astream(
        {"messages": [HumanMessage(content=user_text)]},
        config,
        stream_mode=["messages", "updates"],
    ):
        if mode == "messages":
            chunk, _metadata = payload
            if chunk.content or chunk.additional_kwargs or getattr(chunk, "tool_call_chunks", None):
                model_events += 1
    return model_events


@pytest.mark.asyncio
@pytest.mark.parametrize("model_key", ["flash", "pro"])
async def test_live_streamed_tool_turn_and_restarted_thread(
    tmp_path: Path,
    model_key: str,
) -> None:
    settings = load_settings(Path(__file__).resolve().parents[1] / "config.toml")
    assert model_key in settings.models, f"Live gate requires configured model {model_key!r}."
    token = f"AXIOM-PROBE-{uuid4().hex}"
    expected_value = f"{token}:BA"
    observed: list[str] = []

    @tool
    def echo_probe(value: str) -> str:
        """Echo a computed probe value without touching files or external services."""
        observed.append(value)
        return f"PROBE_RESULT:{value}"

    instructions = (
        "You are executing a short provider compatibility test. "
        "Use only echo_probe when a tool is requested. Do not use filesystem, "
        "delegation or other tools. Follow the requested tool call exactly. "
        "After observing its result, give a brief final answer containing that result. "
        "On subsequent recall-only turns, answer from conversation history without tools."
    )
    config = {"configurable": {"thread_id": f"live-{model_key}-{uuid4().hex}"}}
    database = str(tmp_path / f"live-{model_key}.sqlite3")

    async with AsyncSqliteSaver.from_conn_string(database) as saver:
        agent = create_deep_agent(
            model=build_model(settings, model_key),
            tools=[echo_probe],
            checkpointer=saver,
            system_prompt=instructions,
        )
        events = await _stream_turn(
            agent,
            "Solve this short scheduling problem privately before calling the tool: "
            "a single machine runs jobs A and B with no idle time, starting at minute 0. "
            "A takes 7 minutes and is due at minute 8; B takes 2 minutes and is due at minute 4. "
            "Choose the order that minimizes maximum lateness (completion time minus due time). "
            f"Call echo_probe exactly once with value {token!r} followed by a colon and the "
            "two job letters in the chosen order, with no spaces. "
            "Then report the exact tool result in one sentence without giving your reasoning.",
            config,
        )
        snapshot = await agent.aget_state(config)
        messages = snapshot.values["messages"]
        assert observed == [expected_value], (
            f"{model_key}: required one actual echo_probe execution with the computed probe value; "
            "the fixture did not establish the required tool round trip."
        )
        calls = [
            call
            for message in messages
            if isinstance(message, AIMessage)
            for call in message.tool_calls
        ]
        assert [call["name"] for call in calls] == ["echo_probe"], (
            f"{model_key}: the fixture required one echo_probe call and no other tools."
        )
        assert any(
            isinstance(message, ToolMessage)
            and message.tool_call_id == calls[0]["id"]
            and message.content == f"PROBE_RESULT:{expected_value}"
            for message in messages
        ), f"{model_key}: expected matching native tool result is absent."
        assert events > 0, f"{model_key}: no model stream events were observed."
        assert snapshot.next == (), (
            f"{model_key}: first turn did not reach a completed graph state."
        )
        assert isinstance(messages[-1], AIMessage) and expected_value in messages[-1].text, (
            f"{model_key}: final answer did not contain the observed probe result."
        )
        assert messages[-1].response_metadata.get("finish_reason") == "stop", (
            f"{model_key}: provider did not identify the first answer as complete."
        )
        if settings.models[model_key].thinking == "enabled":
            assert any(
                isinstance(message, AIMessage)
                and message.additional_kwargs.get("reasoning_content")
                for message in messages
            ), (
                f"{model_key}: thinking metadata was not observed; reasoning replay remains unverified."
            )
        fingerprints = _protocol_fingerprints(messages)

    async with AsyncSqliteSaver.from_conn_string(database) as saver:
        agent = create_deep_agent(
            model=build_model(settings, model_key),
            tools=[echo_probe],
            checkpointer=saver,
            system_prompt=instructions,
        )
        recovered = await agent.aget_state(config)
        assert _protocol_fingerprints(recovered.values["messages"]) == fingerprints, (
            f"{model_key}: native assistant protocol metadata changed across saver reconstruction."
        )
        events = await _stream_turn(
            agent,
            "Recall-only: repeat the exact PROBE_RESULT from the previous tool result. "
            "Do not call any tool or generate a new token.",
            config,
        )
        continued = await agent.aget_state(config)

    assert observed == [expected_value], (
        f"{model_key}: recall turn unexpectedly executed another probe."
    )
    assert events > 0, f"{model_key}: restarted continuation produced no model stream events."
    assert continued.next == (), f"{model_key}: restarted continuation did not finish."
    final = continued.values["messages"][-1]
    assert isinstance(final, AIMessage) and f"PROBE_RESULT:{expected_value}" in final.text, (
        f"{model_key}: restarted thread did not recall the actual earlier tool result."
    )
    assert final.response_metadata.get("finish_reason") == "stop", (
        f"{model_key}: provider did not identify the recall answer as complete."
    )
    assert (
        sum(
            len(message.tool_calls)
            for message in continued.values["messages"]
            if isinstance(message, AIMessage)
        )
        == 1
    ), f"{model_key}: recall-only turn unexpectedly introduced another tool call."
    assert (
        _protocol_fingerprints(continued.values["messages"])[: len(fingerprints)] == fingerprints
    ), f"{model_key}: second user turn altered earlier native assistant protocol state."
