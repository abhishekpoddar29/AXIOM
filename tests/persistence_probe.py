"""Pipe into the runtime container to prove an actual SDK checkpoint survives replacement.

PowerShell:
  Get-Content -Raw tests/persistence_probe.py | docker compose exec -T axiom python - write
  docker compose up -d --force-recreate --wait axiom
  Get-Content -Raw tests/persistence_probe.py | docker compose exec -T axiom python - read

Uses only a fake model and its own /data/phase0-acceptance.sqlite3, never a paid API.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

from deepagents import create_deep_agent
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver


class ProbeModel(GenericFakeChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


async def probe(mode: str) -> None:
    if mode not in {"write", "read"}:
        raise ValueError("Expected write or read.")
    root = Path(os.environ["AXIOM_DATA_DIR"])
    database = root / "phase0-acceptance.sqlite3"
    config = {"configurable": {"thread_id": "phase0-container-recreation"}}
    sentinel = "AXIOM-PHASE0-PERSISTENCE"
    model = ProbeModel(
        messages=iter(
            [
                AIMessage(
                    content=sentinel, additional_kwargs={"reasoning_content": "fixture-metadata"}
                )
            ]
        ),
        profile={"max_input_tokens": 100_000, "tool_calling": True},
        custom_get_token_ids=lambda text: list(range(max(1, len(text) // 4))),
    )
    async with AsyncSqliteSaver.from_conn_string(str(database)) as saver:
        graph = create_deep_agent(model=model, checkpointer=saver)
        if mode == "write":
            await graph.ainvoke(
                {"messages": [HumanMessage(content="Retain the sentinel.")]}, config
            )
        state = await graph.aget_state(config)
        final = state.values["messages"][-1]
        assert final.content == sentinel
        assert final.additional_kwargs["reasoning_content"] == "fixture-metadata"
        assert state.next == ()
    print(
        json.dumps(
            {
                "status": "passed",
                "mode": mode,
                "thread_id": config["configurable"]["thread_id"],
                "database": str(database),
                "uid": os.getuid() if hasattr(os, "getuid") else None,
            }
        )
    )


if __name__ == "__main__":
    asyncio.run(probe(sys.argv[1]))
