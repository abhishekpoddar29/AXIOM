"""Isolated browser fixture over the real SDK/runtime; no provider or project credentials.

Run: uv run python tests/ui_preview.py --port 7861
Its deterministic model emits reasoning, a real SDK scratch write, and an answer.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from collections.abc import AsyncIterator
from dataclasses import replace
from html import escape
from pathlib import Path
from urllib.parse import urlencode
from uuid import uuid4

# Set offline defaults before importing SDK/model/UI libraries. Never load .env.
os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
os.environ["LANGSMITH_TRACING"] = "false"
os.environ["GRADIO_ANALYTICS_ENABLED"] = "False"
os.environ["AXIOM_RUN_LIVE"] = "0"
os.environ.pop("DEEPSEEK_API_KEY", None)

import uvicorn  # noqa: E402
from fastapi.responses import HTMLResponse  # noqa: E402
from langchain_core.messages import AIMessageChunk, BaseMessage, HumanMessage, ToolMessage  # noqa: E402
from langchain_core.outputs import ChatGenerationChunk  # noqa: E402
from test_runtime import ControlledModel, Driver  # noqa: E402

from axiom.app import create_app  # noqa: E402
from axiom.config import load_settings  # noqa: E402


class PreviewModel(ControlledModel):
    """Deliberately slow native chunks let a browser inspect real pending updates."""

    async def _astream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager=None,
        **kwargs,
    ) -> AsyncIterator[ChatGenerationChunk]:
        user = next(message for message in reversed(messages) if isinstance(message, HumanMessage))
        call_id = f"preview-tool-{user.id}"
        after_tool = any(
            isinstance(message, ToolMessage) and message.tool_call_id == call_id
            for message in messages
        )
        message_id = f"preview-{uuid4()}"
        reasoning = (
            "The SDK scratch result is available. This deterministic fixture can now return "
            "a separate final answer and finish its recorded work trace. "
            if after_tool
            else "This is an offline UI fixture. Reasoning arrives in its own native stream "
            "field. A checkpointed SDK scratch write will exercise the tool activity view. "
            "No provider request or user project file access is involved. "
        )
        for word in reasoning.split(" "):
            if word:
                yield ChatGenerationChunk(
                    message=AIMessageChunk(
                        id=message_id,
                        content="",
                        additional_kwargs={"reasoning_content": word + " "},
                    )
                )
                await asyncio.sleep(0.12)
        if not after_tool:
            yield ChatGenerationChunk(
                message=AIMessageChunk(
                    id=message_id,
                    content="",
                    tool_call_chunks=[
                        {
                            "id": call_id,
                            "name": "write_file",
                            "args": json.dumps(
                                {"file_path": "/ui-fixture.txt", "content": "OFFLINE UI FIXTURE"}
                            ),
                            "index": 0,
                        }
                    ],
                    response_metadata={"finish_reason": "tool_calls"},
                    usage_metadata={"input_tokens": 12, "output_tokens": 9, "total_tokens": 21},
                )
            )
            return
        answer = (
            "**Offline verification complete.**\n\n"
            "The expandable work trace contains reasoning and the SDK scratch tool activity. "
            "This answer is displayed separately.\n\n"
            "- No model provider was contacted.\n"
            "- The write used private checkpointed scratch.\n"
            "- Usage values are deterministic fixture data."
        )
        for word in answer.split(" "):
            yield ChatGenerationChunk(message=AIMessageChunk(id=message_id, content=word + " "))
            await asyncio.sleep(0.08)
        yield ChatGenerationChunk(
            message=AIMessageChunk(
                id=message_id,
                content="",
                response_metadata={"finish_reason": "stop"},
                usage_metadata={"input_tokens": 14, "output_tokens": 11, "total_tokens": 25},
            )
        )


class PreviewDriver(Driver):
    def factory(self, selection):
        return PreviewModel(
            driver=self,
            model_key=selection["model_key"],
            profile={"max_input_tokens": 100_000, "tool_calling": True},
            custom_get_token_ids=lambda text: list(range(max(1, len(text) // 4))),
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=7861)
    parser.add_argument("--data-dir", type=Path)
    parser.add_argument("--legacy-ui", action="store_true")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    data_dir = args.data_dir or root / ".data" / "ui-preview"
    settings = replace(
        load_settings(root / "config.toml", environ={}),
        data_dir=data_dir.resolve(),
        port=args.port,
        project_mounts=(),
    )
    # Only this injected offline implementation can execute model turns.
    bundle = root / "ui" / "dist"
    frontend = bundle if not args.legacy_ui and (bundle / "index.html").is_file() else None
    app = create_app(settings, model_factory=PreviewDriver().factory, frontend_dir=frontend)

    @app.get("/_preview/narrow", response_class=HTMLResponse)
    def narrow_preview(chat: str = "", width: int = 390) -> str:
        """Give browser QA a genuine narrow iframe viewport, only in this fixture."""
        width = max(320, min(width, 1024))
        source = escape("/?" + urlencode({"chat": chat}), quote=True)
        return (
            '<!doctype html><html><head><meta name="viewport" '
            'content="width=device-width,initial-scale=1"></head>'
            '<body style="margin:0;background:#100e10">'
            f'<iframe title="AXIOM narrow viewport" src="{source}" '
            f'style="width:{width}px;max-width:100%;height:640px;border:0"></iframe>'
            "</body></html>"
        )

    # The fixture-only viewport route must precede Gradio's root mount.
    app.router.routes.insert(0, app.router.routes.pop())
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
