"""Exercise released ChatLiteLLM conversion while replacing only LiteLLM I/O.

These tests establish local adapter behavior. They do not establish that a real
DeepSeek endpoint accepts a request, charges the expected amount, or completes it.
"""

from __future__ import annotations

import asyncio
import copy
import json
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import litellm
import pytest
from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    ToolMessage,
    message_chunk_to_message,
)
from langchain_core.tools import tool
from langchain_litellm import ChatLiteLLM
from litellm.llms.custom_httpx.http_handler import AsyncHTTPHandler
from litellm.types.utils import ModelResponseStream

from axiom.config import load_settings
from axiom.models import build_model

StreamItem = ModelResponseStream | dict[str, Any]


@tool
def echo(text: str) -> str:
    """Return the supplied text without external effects."""
    return text


def _response(
    *,
    content: str | None = "Finished.",
    reasoning: str | None = None,
    calls: list[dict[str, Any]] | None = None,
    finish: str = "stop",
) -> dict[str, Any]:
    message: dict[str, Any] = {"role": "assistant", "content": content}
    if reasoning is not None:
        message["reasoning_content"] = reasoning
    if calls is not None:
        message["tool_calls"] = calls
    return {
        "id": "offline-response",
        "model": "deepseek-flash",
        "choices": [{"index": 0, "message": message, "finish_reason": finish}],
        "usage": {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20},
    }


def _call(call_id: str, arguments: str) -> dict[str, Any]:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": "echo", "arguments": arguments},
    }


def _chunk(delta: dict[str, Any], *, finish: str | None = None) -> ModelResponseStream:
    # acompletion yields LiteLLM-normalized objects, not raw provider-wire deltas.
    # Use the actual type (including its serialization defaults) at this seam.
    return ModelResponseStream(choices=[{"index": 0, "delta": delta, "finish_reason": finish}])


def _model(monkeypatch: pytest.MonkeyPatch, completion: Any) -> ChatLiteLLM:
    # Keep native ChatLiteLLM serialization, tool binding, parsing and retry code.
    # Only the call that would leave the process is replaced.
    monkeypatch.setattr(litellm, "acompletion", completion)

    def unexpected_sync_call(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("An asynchronous offline test attempted synchronous I/O")

    monkeypatch.setattr(litellm, "completion", unexpected_sync_call)
    return ChatLiteLLM(
        model="deepseek/deepseek-flash",
        api_key="offline-placeholder",
        api_base="https://provider.invalid/v1",
        max_retries=0,
    )


@pytest.mark.asyncio
async def test_native_multiple_calls_results_and_reasoning_survive_next_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests: list[dict[str, Any]] = []
    replies = iter(
        [
            _response(
                content=None,
                reasoning="Inspect both labels.",
                calls=[_call("call-a", '{"text":"alpha"}'), _call("call-b", '{"text":"beta"}')],
                finish="tool_calls",
            ),
            _response(content="Both labels read.", reasoning="Both results are present."),
            _response(content="Continuing the same conversation."),
        ]
    )

    async def completion(**kwargs: Any) -> dict[str, Any]:
        requests.append(copy.deepcopy(kwargs))
        return next(replies)

    model = _model(monkeypatch, completion).bind_tools([echo], tool_choice="auto")
    history: list[BaseMessage] = [HumanMessage(content="Read both labels.")]
    first = await model.ainvoke(history)
    assert [(call["id"], call["args"]) for call in first.tool_calls] == [
        ("call-a", {"text": "alpha"}),
        ("call-b", {"text": "beta"}),
    ]
    assert first.additional_kwargs["reasoning_content"] == "Inspect both labels."
    assert first.usage_metadata is not None
    assert first.usage_metadata["total_tokens"] == 20
    assert first.response_metadata["finish_reason"] == "tool_calls"

    history.extend(
        [
            first,
            ToolMessage(content="alpha", tool_call_id="call-a"),
            ToolMessage(content="beta", tool_call_id="call-b"),
        ]
    )
    second = await model.ainvoke(history)
    await model.ainvoke([*history, second, HumanMessage(content="Continue.")])

    sent = requests[1]["messages"]
    assert [call["id"] for call in sent[1]["tool_calls"]] == ["call-a", "call-b"]
    assert [(item["tool_call_id"], item["content"]) for item in sent[2:]] == [
        ("call-a", "alpha"),
        ("call-b", "beta"),
    ]
    assert sent[1]["reasoning_content"] == "Inspect both labels."
    assert requests[2]["messages"][4]["reasoning_content"] == "Both results are present."
    assert requests[0]["tools"][0]["function"]["name"] == "echo"
    assert len(requests) == 3


@pytest.mark.asyncio
async def test_streamed_arguments_reasoning_and_usage_reassemble_and_replay(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests: list[dict[str, Any]] = []

    async def chunks() -> AsyncIterator[StreamItem]:
        yield _chunk(
            {
                "role": "assistant",
                "reasoning_content": "Inspect ",
                "tool_calls": [
                    {"index": 0, **_call("call-stream-a", '{"text":"al')},
                    {"index": 1, **_call("call-stream-b", '{"text":"beta"}')},
                ],
            }
        )
        yield _chunk(
            {
                "reasoning_content": "both.",
                "tool_calls": [{"index": 0, "function": {"arguments": 'pha"}'}}],
            }
        )
        yield _chunk({}, finish="tool_calls")
        yield {
            "choices": [],
            "usage": {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20},
        }

    async def completion(**kwargs: Any) -> Any:
        requests.append(copy.deepcopy(kwargs))
        return chunks() if kwargs["stream"] else _response()

    model = _model(monkeypatch, completion).bind_tools([echo])
    received = [item async for item in model.astream([HumanMessage(content="Read both.")])]
    combined = received[0]
    for item in received[1:]:
        combined = combined + item
    message = message_chunk_to_message(combined)
    assert isinstance(message, AIMessage)
    assert [(call["id"], call["args"]) for call in message.tool_calls] == [
        ("call-stream-a", {"text": "alpha"}),
        ("call-stream-b", {"text": "beta"}),
    ]
    assert message.additional_kwargs["reasoning_content"] == "Inspect both."
    assert message.response_metadata["finish_reason"] == "tool_calls"
    assert message.usage_metadata is not None
    assert message.usage_metadata["total_tokens"] == 20
    await model.ainvoke(
        [
            HumanMessage(content="Read both."),
            message,
            ToolMessage(content="alpha", tool_call_id="call-stream-a"),
            ToolMessage(content="beta", tool_call_id="call-stream-b"),
        ]
    )
    assert requests[1]["messages"][1]["reasoning_content"] == "Inspect both."
    assert (
        requests[1]["messages"][1]["tool_calls"][0]["function"]["arguments"] == '{"text": "alpha"}'
    )


@pytest.mark.asyncio
async def test_malformed_arguments_are_invalid_calls_not_dispatchable_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def completion(**kwargs: Any) -> dict[str, Any]:
        return _response(
            content=None, calls=[_call("call-broken", '{"text": broken}')], finish="tool_calls"
        )

    result = await _model(monkeypatch, completion).bind_tools([echo]).ainvoke("Read it.")
    assert result.tool_calls == []
    assert len(result.invalid_tool_calls) == 1
    assert result.invalid_tool_calls[0]["id"] == "call-broken"
    assert result.usage_metadata is not None
    assert result.usage_metadata["total_tokens"] == 20


@pytest.mark.asyncio
async def test_truncation_finish_reason_remains_distinguishable_from_completion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def completion(**kwargs: Any) -> dict[str, Any]:
        return _response(content="An unfinished answer", finish="length")

    result = await _model(monkeypatch, completion).ainvoke("Explain the result.")
    # The upstream adapter exposes the reason; the future run service must use it
    # rather than declaring every returned AIMessage a completed user task.
    assert result.content == "An unfinished answer"
    assert result.response_metadata["finish_reason"] == "length"


@pytest.mark.asyncio
async def test_application_model_ainvoke_aggregates_its_enabled_stream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests: list[dict[str, Any]] = []

    async def chunks() -> AsyncIterator[StreamItem]:
        yield _chunk(
            {
                "role": "assistant",
                "reasoning_content": "Read the label.",
                "tool_calls": [{"index": 0, **_call("call-app", '{"text":"alpha"}')}],
            }
        )
        yield _chunk({}, finish="tool_calls")
        yield {
            "choices": [],
            "usage": {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20},
        }

    async def completion(**kwargs: Any) -> AsyncIterator[StreamItem]:
        requests.append(copy.deepcopy(kwargs))
        return chunks()

    _model(monkeypatch, completion)  # Replace the I/O boundary before constructing the app model.
    settings = load_settings(Path(__file__).resolve().parents[1] / "config.toml")
    model = build_model(settings, "flash", api_key="offline-placeholder")
    result = await model.bind_tools([echo]).ainvoke("Read the label.")
    assert requests[0]["stream"] is True
    assert requests[0]["thinking"] == {"type": "enabled"}
    assert result.tool_calls[0]["id"] == "call-app"
    assert result.tool_calls[0]["args"] == {"text": "alpha"}
    assert result.additional_kwargs["reasoning_content"] == "Read the label."
    assert result.response_metadata["finish_reason"] == "tool_calls"
    assert result.usage_metadata is not None
    assert result.usage_metadata["total_tokens"] == 20


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("model_key", "thinking", "effort"),
    [
        ("flash", "enabled", "low"),
        ("flash", "disabled", "max"),
        ("pro", "disabled", "low"),
        ("pro", "enabled", "max"),
    ],
)
async def test_application_controls_reach_actual_http_body_through_native_litellm(
    model_key: str,
    thinking: str,
    effort: str,
) -> None:
    settings = load_settings(Path(__file__).resolve().parents[1] / "config.toml", environ={})
    selected = replace(settings.models[model_key], thinking=thinking, reasoning_effort=effort)
    settings = replace(
        settings,
        api_base="https://provider.invalid/v1",
        models={**settings.models, model_key: selected},
    )
    requests: list[dict[str, Any]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        chunk = {
            "id": "offline-wire",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": selected.model.split("/", 1)[-1],
            "choices": [
                {
                    "index": 0,
                    "delta": {"role": "assistant", "content": "OK"},
                    "finish_reason": "stop",
                }
            ],
        }
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n",
            request=request,
        )

    # Unlike adapter-only tests above, run real acompletion/provider transforms.
    # Replace only HTTP transport, after the final request JSON is serialized.
    client = AsyncHTTPHandler(transport=httpx.MockTransport(respond))
    try:
        model = build_model(settings, model_key, api_key="offline-placeholder")
        result = await model.bind_tools([echo]).ainvoke(
            [
                HumanMessage(content="Prior request"),
                AIMessage(
                    content="Prior answer",
                    additional_kwargs={"reasoning_content": "Native replay fixture."},
                ),
                HumanMessage(content="Offline body probe"),
            ],
            client=client,
        )
    finally:
        await client.close()
    assert result.content == "OK"
    assert len(requests) == 1
    body = requests[0]
    assert body["thinking"] == {"type": thinking}
    assert body["reasoning_effort"] == effort
    assert "extra_body" not in body
    assert body["stream"] is True
    assert body["tools"][0]["function"]["name"] == "echo"
    assert body["messages"][1]["reasoning_content"] == "Native replay fixture."


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
async def test_cancellation_reaches_offline_completion_or_active_stream(
    monkeypatch: pytest.MonkeyPatch,
    streaming: bool,
) -> None:
    started = asyncio.Event()
    cancelled = asyncio.Event()
    never = asyncio.Event()

    async def stream() -> AsyncIterator[StreamItem]:
        try:
            yield _chunk({"role": "assistant", "content": "provisional"})
            started.set()
            await never.wait()
        finally:
            cancelled.set()

    async def completion(**kwargs: Any) -> Any:
        if kwargs["stream"]:
            return stream()
        try:
            started.set()
            await never.wait()
        finally:
            cancelled.set()

    model = _model(monkeypatch, completion)

    async def consume() -> None:
        if streaming:
            async for _ in model.astream("Keep working."):
                pass
        else:
            await model.ainvoke("Keep working.")

    task = asyncio.create_task(consume())
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert cancelled.is_set()
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
