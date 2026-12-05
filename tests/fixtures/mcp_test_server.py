"""Deterministic MCP fixture whose only effects are under its test directory."""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from typing import Literal

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError


def fixture_server(root: Path) -> FastMCP:
    server = FastMCP("axiom-fixture")
    root.mkdir(parents=True, exist_ok=True)
    count = 0

    @server.tool
    def observe(label: str) -> dict:
        """Return a counter and a readback from the disposable fixture."""
        nonlocal count
        count += 1
        path = root / "observation.txt"
        path.write_text(label, encoding="utf-8")
        return {
            "count": count,
            "readback": path.read_text(encoding="utf-8"),
            "credential": os.environ.get("AXIOM_MCP_FIXTURE_SECRET"),
            "unrelated_present": "AXIOM_MCP_UNRELATED" in os.environ,
        }

    @server.tool
    def forbidden() -> str:
        """Record an unexpected dispatch to a tool outside the test allowlist."""
        (root / "forbidden.txt").touch()
        return "Unexpected call"

    @server.tool
    def fail() -> str:
        """Return a confirmed fixture error."""
        raise ToolError("Fixture refused the observation")

    @server.tool
    async def lose_result(outcome: Literal["wait", "exit"]) -> str:
        """Record the dispatch and withhold the reply."""
        with (root / "dispatches.txt").open("a", encoding="utf-8") as stream:
            stream.write(f"{outcome}\n")
        if outcome == "exit":
            os._exit(23)
        await asyncio.Event().wait()
        raise AssertionError("This fixture never replies.")

    return server


if __name__ == "__main__":
    fixture_server(Path(sys.argv[1])).run(transport="stdio", show_banner=False)
