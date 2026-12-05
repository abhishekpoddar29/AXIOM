"""Run-owned MCP connections using the native LangChain adapter."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
from collections.abc import Awaitable, Callable, Iterable
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import asdict, dataclass, replace
from urllib.parse import urlsplit

from fastmcp import Client
from fastmcp.client.elicitation import ElicitResult
from fastmcp.client.group import ClientGroup
from fastmcp.client.transports import StdioTransport, StreamableHttpTransport
from jsonschema import Draft202012Validator
from langchain.agents.middleware import AgentMiddleware, ModelResponse
from langchain.mcp import MCPAdapter
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import BaseTool
from PIL import Image

from axiom.browser import (
    CLICK,
    INTERACTIONS,
    MAX_SCREENSHOT_BYTES,
    SCREENSHOT,
    SNAPSHOT,
    SUBMIT_LABEL,
    SUBMIT_PREVIEW,
    BrowserObservation,
    BrowserObservationError,
    screenshot_png,
    submission_count,
)
from axiom.config import MCPConfig
from axiom.desktop import (
    CANCEL_NOTEPAD,
    CAPTURE_WINDOW,
    EDITOR_CLASSES,
    HANDOFF_SECONDS,
    INSERT_NOTEPAD,
    INSPECT_NOTEPAD,
    INSPECT_NOTEPAD_TOOL,
    OPEN_NOTEPAD,
    OPEN_NOTEPAD_HOST,
    REVIEW_NOTEPAD,
    TARGET_TOKEN,
    TYPE_NOTEPAD,
    WINDOW_SCREENSHOT,
    WINDOWS_CONNECTION_TOOLS,
    WINDOWS_DESKTOP_TOOLS,
    WINDOWS_INTERNAL_TOOLS,
    WINDOWS_RECOVERY_TOOLS,
    WINDOWS_TOOLS,
    DesktopError,
    input_text,
    window_id,
)
from axiom.records import readable_text
from axiom.wikipedia import (
    SEARCH_WIKIPEDIA,
    WIKIPEDIA_TOOLS,
    capture_search_page,
    observe_search,
    search_term,
)
from axiom.windows_tools import (
    APPLY_WINDOWS,
    CANCEL_WINDOWS,
    INPUT_ACTIONS,
    POINT_ACTIONS,
    PREPARE_WINDOWS,
    UPSTREAM_WINDOWS_TOOLS,
    WINDOWS_ACTION_TOOLS,
    WINDOWS_PREFIX,
    WINDOWS_STATE_READS,
    WINDOWS_TARGET_READS,
    enabled,
    windows_effect,
    windows_input_error,
    windows_review,
)

_RESULT_LIMIT = 8_000


def _fingerprint(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def capture_servers(servers: Iterable[MCPConfig]) -> dict[str, str]:
    return {server.key: _fingerprint(asdict(server)) for server in servers if server.enabled}


class _CredentialUnavailable(ValueError):
    pass


def _credential(reference: str) -> str:
    value = os.environ.get(reference, "")
    if not value.strip():
        raise _CredentialUnavailable
    return value


def _transport(server: MCPConfig, stack: AsyncExitStack):
    if server.transport == "stdio":
        assert server.command is not None
        env = {child: _credential(parent) for child, parent in server.env}
        # The SDK merges this map with its own platform-specific base environment.
        return StdioTransport(
            command=server.command,
            args=list(server.args),
            cwd=server.cwd,
            env=env,
            keep_alive=False,
            log_file=stack.enter_context(open(os.devnull, "w", encoding="utf-8")),
        ), tuple(env.values())
    assert server.url is not None
    headers = {}
    secrets = ()
    if server.bearer_token_env:
        token = _credential(server.bearer_token_env)
        if not token.isascii() or not token.isprintable() or any(char.isspace() for char in token):
            raise _CredentialUnavailable
        headers["Authorization"] = f"Bearer {token}"
        secrets = (token,)
    if server.key == "windows":
        endpoint = urlsplit(server.url)
        if endpoint.hostname == "host.docker.internal":
            # Docker routes to the Windows loopback listener, which validates its HTTP host.
            headers["Host"] = f"127.0.0.1:{endpoint.port}" if endpoint.port else "127.0.0.1"
    options = (
        {"max_sse_event_size": 2 * MAX_SCREENSHOT_BYTES}
        if server.key in {"browser", "wikipedia", "windows"}
        else {}
    )
    return StreamableHttpTransport(server.url, headers=headers, **options), secrets


async def _decline_elicitation(*_args, **_kwargs):
    return ElicitResult(action="decline")


async def _discard_log(_message) -> None:
    pass


def _redact(text: str, secrets: tuple[str, ...]) -> str:
    for secret in secrets:
        text = text.replace(secret, "[redacted]")
    return text


def _redact_data(value, secrets: tuple[str, ...]):
    if isinstance(value, str):
        return _redact(value, secrets)
    if isinstance(value, list):
        return [_redact_data(item, secrets) for item in value]
    if isinstance(value, dict):
        return {_redact(key, secrets): _redact_data(item, secrets) for key, item in value.items()}
    return value


def _structured_result(message: ToolMessage) -> dict:
    data = (message.artifact or {}).get("structured_content")
    return data if isinstance(data, dict) else {}


def _windows_png(message: ToolMessage) -> bytes:
    png = screenshot_png(message, source="Windows MCP")
    try:
        with Image.open(io.BytesIO(png)) as image:
            colors = image.convert("RGB").getextrema()
    except (OSError, ValueError) as exc:
        raise BrowserObservationError("Windows returned an unreadable PNG.") from exc
    if all(high == 0 for _, high in colors):
        raise BrowserObservationError(
            "Windows captured an all-black frame. Check the display or region before trying again."
        )
    return png


def _result(message: ToolMessage, receipt: dict, secrets: tuple[str, ...]) -> ToolMessage:
    raw = _structured_result(message)
    stamp = raw.get("desktop_stamp") if receipt["server"] == "windows" else None
    text = _redact(
        readable_text(message.content), (*secrets, stamp) if isinstance(stamp, str) else secrets
    ).strip()
    parts = [text[:_RESULT_LIMIT]] if text else []
    truncated = len(text) > _RESULT_LIMIT
    artifact = {"axiom_mcp": receipt}
    structured = (message.artifact or {}).get("structured_content")
    if structured is not None:
        structured = _redact_data(structured, secrets)
        if isinstance(structured, dict) and receipt["server"] == "windows":
            structured.pop("desktop_stamp", None)
        encoded = json.dumps(structured, separators=(",", ":"))
        if len(encoded) <= _RESULT_LIMIT:
            artifact["structured_content"] = structured
            if encoded != text:
                parts.append(encoded)
        else:
            truncated = True
    if truncated:
        parts.append("[MCP result exceeded the text or structured data limit.]")
    if isinstance(message.content, list) and any(
        not isinstance(block, dict) or block.get("type") not in {"text", "output_text"}
        for block in message.content
    ):
        parts.append("[Non-text MCP content was omitted.]")
    content = "\n".join(parts) or "The MCP server returned no text or structured data."
    receipt.update(
        structured="structured_content" in artifact,
        truncated=truncated,
        result_digest=_fingerprint([content, artifact.get("structured_content")]),
    )
    return message.model_copy(update={"content": content, "artifact": artifact})


@dataclass(frozen=True)
class _Connection:
    server: MCPConfig
    client: Client
    secrets: tuple[str, ...]
    adapter: MCPAdapter


class BrowserSession:
    """Keep one isolated MCP context for a chat's current thread."""

    def __init__(self, thread_id: str) -> None:
        self.page = BrowserObservation(thread_id)
        self.stack = AsyncExitStack()
        self.connection: _Connection | None = None
        self.lost = False

    async def reset(self) -> None:
        self.connection = None
        self.lost = False
        self.page.reset()
        await self.stack.aclose()

    async def close(self) -> None:
        async with self.page.lock:
            await self.reset()


class MCPRun(AgentMiddleware):
    """Discover once per run segment and fence dispatch through its captured catalog."""

    def __init__(
        self,
        *,
        prior_catalog: dict[str, str] | None,
        dispatched: Iterable[tuple[str, str]],
        record_dispatch: Callable[[str, str, str], Awaitable[None]],
        provider_secret: str | None,
        browser: BrowserObservation | None = None,
        browser_session: BrowserSession | None = None,
        save_screenshot: Callable[[str, str, bytes], Awaitable[dict]] | None = None,
        approved_browser: dict | None = None,
        save_desktop_screenshot: Callable[[str, str, bytes], Awaitable[dict]] | None = None,
        approved_desktop: dict | None = None,
        approved_windows: dict | None = None,
        desktop_lock: asyncio.Lock | None = None,
        desktop_session: str | None = None,
        current_windows: bool = False,
        windows_task: bool = False,
        unknown_windows: str | None = None,
    ) -> None:
        self.available_tools: list[BaseTool] = []
        self.availability: dict[str, tuple[str, str]] = {}
        self.catalog = {} if prior_catalog is None else dict(prior_catalog)
        self._prior_catalog = prior_catalog
        self._routes: dict[str, _Connection] = {}
        self._lost: set[str] = set()
        self._dispatched = set(dispatched)
        self._record_dispatch = record_dispatch
        self._provider_secret = provider_secret
        self.browser = browser_session.page if browser_session else browser
        self._browser_session = browser_session
        self._save_screenshot = save_screenshot
        self._approved_browser = approved_browser
        self._browser_tools: dict[str, BaseTool] = {}
        self._wikipedia_connection: _Connection | None = None
        self._wikipedia_tools: dict[str, BaseTool] = {}
        self._wikipedia_lock = asyncio.Lock()
        self._save_desktop_screenshot = save_desktop_screenshot
        self._approved_desktop = approved_desktop
        self._approved_windows = approved_windows or {}
        self._desktop_connection: _Connection | None = None
        self._desktop_tools: dict[str, BaseTool] = {}
        self._desktop_lock = desktop_lock if desktop_lock is not None else asyncio.Lock()
        self._windows_lock = asyncio.Lock()
        self._desktop_session = desktop_session
        self._current_windows = current_windows
        self._windows_task = windows_task
        self._owns_desktop = False
        self._desktop_stamp: str | None = None
        self._desktop_blocked: str | None = None
        self._windows_prepared: dict[str, dict] = {}
        self._unknown_windows = unknown_windows

    async def discover(
        self, stack: AsyncExitStack, servers: Iterable[MCPConfig], captured: dict[str, str]
    ) -> None:
        by_key = {server.key: server for server in servers}
        current = capture_servers(by_key.values())
        # Each adapter has one group member. An offline optional connector cannot
        # unwind a healthy connector during the group's initialization.
        async with asyncio.TaskGroup() as group:
            for key, fingerprint in captured.items():
                server = by_key.get(key)
                matches = current.get(key) == fingerprint
                if not matches and key == "windows" and server and server.enabled:
                    # Recover only tools in the run's exact captured Windows allowlist.
                    for allowed in (
                        WINDOWS_CONNECTION_TOOLS,
                        WINDOWS_DESKTOP_TOOLS,
                        WINDOWS_RECOVERY_TOOLS,
                    ):
                        if set(allowed) <= set(server.tools):
                            prior = replace(server, tools=allowed)
                            if _fingerprint(asdict(prior)) == fingerprint:
                                server, matches = prior, True
                                break
                if not matches or server is None:
                    self.availability[key] = ("unavailable", "Connection configuration changed")
                    continue
                group.create_task(self._discover_server(stack, server))
        self.available_tools.sort(key=lambda tool: tool.name)

    async def _connect(
        self, stack: AsyncExitStack, server: MCPConfig
    ) -> tuple[_Connection, list[BaseTool]]:
        transport, secrets = _transport(server, stack)
        if self._provider_secret:
            secrets += (self._provider_secret,)
        secrets = tuple(sorted(set(secrets), key=len, reverse=True))
        client = Client(
            transport,
            elicitation_handler=_decline_elicitation,
            log_handler=_discard_log,
            init_timeout=server.connect_timeout_seconds,
        )
        adapter = MCPAdapter(ClientGroup({server.namespace: client}))
        async with asyncio.timeout(server.connect_timeout_seconds):
            await stack.enter_async_context(adapter)
            tools = await adapter.list_tools(cache_mode="refresh")
        return _Connection(server, client, secrets, adapter), tools

    async def _browser_connection(self, server: MCPConfig, session: BrowserSession):
        async with session.page.lock:
            connection = session.connection
            if connection and not session.lost and connection.server == server:
                try:
                    async with asyncio.timeout(server.connect_timeout_seconds):
                        return connection, await connection.adapter.list_tools(cache_mode="refresh")
                except Exception:
                    pass  # Discovery can reconnect. Tool calls are never replayed here.
            await session.reset()
            async with AsyncExitStack() as candidate:
                session.connection, tools = await self._connect(candidate, server)
                session.stack.push_async_callback(candidate.pop_all().aclose)
            return session.connection, tools

    async def _discover_server(self, stack: AsyncExitStack, server: MCPConfig) -> None:
        expected = {server.tool_name(name) for name in server.tools}
        if server.key == "windows":
            expected &= {server.tool_name(name) for name in WINDOWS_TOOLS}
        if server.key == "wikipedia":
            required = {server.tool_name(name) for name in WIKIPEDIA_TOOLS}
            if not required <= expected:
                self.availability[server.key] = (
                    "unavailable",
                    "The Wikipedia workflow needs all of its configured browser tools",
                )
                return
            expected = required
        if self._prior_catalog is not None and expected.isdisjoint(self._prior_catalog):
            self.availability[server.key] = ("unavailable", "No tools captured for this run")
            return
        try:
            async with AsyncExitStack() as connector:
                if server.key == "browser" and self._browser_session:
                    connection, tools = await self._browser_connection(
                        server, self._browser_session
                    )
                else:
                    connection, tools = await self._connect(connector, server)

                accepted = {}
                for tool in tools:
                    if tool.name not in expected or not isinstance(tool.args_schema, dict):
                        continue
                    schema = _redact_data(tool.args_schema, connection.secrets)
                    description = _redact(tool.description, connection.secrets)
                    revision = _fingerprint([schema, description])
                    if self._prior_catalog is not None and self.catalog.get(tool.name) != revision:
                        continue
                    if self.browser and server.key == "browser":
                        operation = tool.name.removeprefix(f"{server.namespace}_")
                        schema = self.browser.schema(operation, schema)
                        if schema is None:
                            continue
                        self._browser_tools[operation] = tool
                    if server.key == "windows":
                        operation = tool.name.removeprefix(f"{server.namespace}_")
                        if operation in INPUT_ACTIONS or operation in {"App", "Scrape"}:
                            fields = dict(schema.get("properties", {}))
                            fields["window_id"] = {
                                "type": "string",
                                "description": "Exact window ID from ObserveWindows or Snapshot.",
                            }
                            if operation in INPUT_ACTIONS:
                                fields["context"] = {
                                    "type": "array",
                                    "description": "Exact text at observed points to recheck, such as the active recipient and draft before sending.",
                                    "items": {
                                        "type": "object",
                                        "required": ["loc", "text"],
                                        "properties": {
                                            "loc": {
                                                "type": "array",
                                                "items": {"type": "integer"},
                                                "minItems": 2,
                                                "maxItems": 2,
                                            },
                                            "text": {"type": "string"},
                                        },
                                    },
                                }
                            if operation in POINT_ACTIONS:
                                fields["snapshot_id"] = {
                                    "type": "string",
                                    "description": "Snapshot ID required when selecting controls by label.",
                                }
                            schema = {**schema, "properties": fields}
                            if self._current_windows and operation == "App":
                                description += (
                                    " For switch or resize pass the exact window_id from "
                                    "ObserveWindows. Resize uses virtual-desktop pixel coordinates."
                                )
                            if self._current_windows and operation == "Scrape":
                                description += (
                                    " For use_dom=true use the observed foreground browser window_id "
                                    "and its actual page URL from Snapshot."
                                )
                    accepted[tool.name] = (
                        revision,
                        tool.model_copy(
                            update={
                                "description": description,
                                "args_schema": schema,
                                "metadata": None,
                            }
                        ),
                    )
                if accepted:
                    stack.push_async_callback(connector.pop_all().aclose)
                    for name, (revision, tool) in accepted.items():
                        self.catalog[name] = revision
                        operation = name.removeprefix(f"{server.namespace}_")
                        if server.key == "wikipedia":
                            self._wikipedia_connection = connection
                            self._wikipedia_tools[operation] = tool
                        elif server.key == "windows" and operation in WINDOWS_INTERNAL_TOOLS:
                            self._desktop_connection = connection
                            self._desktop_tools[operation] = tool
                        else:
                            self.available_tools.append(tool)
                            self._routes[name] = connection
            count = len(accepted)
            status = (
                "ready"
                if count and count == len(expected)
                else "partial"
                if count
                else "unavailable"
            )
            self.availability[server.key] = (
                status,
                f"{count} of {len(expected)} allowed tools available",
            )
        except _CredentialUnavailable:
            self.availability[server.key] = (
                "unavailable",
                "Connection credential is missing or invalid",
            )
        except TimeoutError:
            self.availability[server.key] = ("unavailable", "Connection or discovery timed out")
        except Exception:
            self.availability[server.key] = ("unavailable", "Connection or discovery failed")

    async def awrap_model_call(self, request, handler):
        """Return malformed or stale reviewed Windows requests to the model before HITL."""
        response = await handler(request)
        if not self._current_windows:
            return response
        last = response.result[-1] if response.result else None
        if not isinstance(last, AIMessage):
            return response
        errors = []
        self._windows_prepared.clear()
        for call in last.tool_calls:
            name, args, call_id = call["name"], call["args"], call["id"]
            operation = name.removeprefix(WINDOWS_PREFIX)
            if name != TYPE_NOTEPAD and not (
                name.startswith(WINDOWS_PREFIX) and windows_effect(operation, args)
            ):
                continue
            if (name, call_id) in self._dispatched:
                errors.append(self._desktop_result(
                    name, call_id, "unknown",
                    "This Windows action already dispatched. Inspect its actual target.",
                    dispatched=True, replayed=True, stage="dispatch",
                ))
                continue
            try:
                if name == TYPE_NOTEPAD:
                    if not self._windows_task:
                        self._windows_prepared[call_id] = await self.review_notepad(call_id, args)
                else:
                    self._validate_windows(name, args)
                    if windows_review(operation, args, task=self._windows_task):
                        self._windows_prepared[call_id] = await self.review_windows(
                            call_id, name, args
                        )
            except DesktopError as exc:
                errors.append(self._desktop_result(
                    name, call_id, "unavailable", str(exc), stage="preflight",
                ))
        return (
            ModelResponse([*response.result, *errors], response.structured_response)
            if errors else response
        )

    def _validate_windows(self, name: str, args: dict) -> None:
        route = next((tool for tool in self.available_tools if tool.name == name), None)
        if route is None:
            raise DesktopError("This Windows tool is unavailable in the current catalog.")
        if not Draft202012Validator(route.args_schema).is_valid(args):
            raise DesktopError("The requested arguments do not match the Windows tool schema.")
        if error := windows_input_error(name.removeprefix(WINDOWS_PREFIX), args):
            raise DesktopError(error)

    async def windows_review_target(self, call_id: str, name: str, args: dict) -> dict:
        if prepared := self._windows_prepared.pop(call_id, None):
            return prepared
        if name == TYPE_NOTEPAD:
            return await self.review_notepad(call_id, args)
        return await self.review_windows(call_id, name, args)

    async def awrap_tool_call(self, request, handler):
        name = request.tool_call["name"]
        if not name.startswith("mcp-"):
            return await handler(request)
        if self.browser and name.startswith("mcp-browser_"):
            async with self.browser.lock:
                return await self._call(request, handler, browser=self.browser)
        if name.startswith(WINDOWS_PREFIX):
            operation = name.removeprefix(WINDOWS_PREFIX)
            if windows_effect(operation, request.tool_call["args"]):
                return await self._apply_windows(request.tool_call)
            if operation in WINDOWS_STATE_READS:
                async with self._windows_lock:
                    if self._desktop_lock.locked() and not self._owns_desktop:
                        return self._desktop_result(
                            name, request.tool_call["id"], "unavailable",
                            "Another AXIOM chat is using the Windows desktop.", stage="ownership",
                        )
                    message = await self._call(request, handler)
                    if (
                        message.status == "success"
                        and operation in WINDOWS_TARGET_READS
                        and self._unknown_windows != TYPE_NOTEPAD
                    ):
                        self._unknown_windows = None
                    return message
        return await self._call(request, handler)

    async def _call(self, request, handler, *, browser: BrowserObservation | None = None):
        name, call_id = request.tool_call["name"], request.tool_call["id"]
        key = name.split("_", 1)[0].removeprefix("mcp-")
        identity = (name, call_id)

        def error(status: str, text: str, *, dispatched: bool, replayed: bool = False):
            return ToolMessage(
                name=name,
                tool_call_id=call_id,
                status="error",
                content=text,
                artifact={
                    "axiom_mcp": {
                        "server": key,
                        "status": status,
                        "dispatched": dispatched,
                        "replayed": replayed,
                    }
                },
            )

        if identity in self._dispatched:
            return error(
                "unknown",
                "This call was already dispatched. Check its outcome before trying again.",
                dispatched=True,
                replayed=True,
            )
        route = self._routes.get(name)
        if (
            route is None
            or request.tool is None
            or key in self._lost
            or not route.client.is_connected()
        ):
            return error(
                "unavailable",
                "This MCP tool is unavailable for the captured run.",
                dispatched=False,
            )
        if browser:
            operation = name.removeprefix("mcp-browser_")
            try:
                needs_check = operation in INTERACTIONS or (
                    self._browser_session is not None
                    and operation in {SCREENSHOT, "browser_console_messages"}
                )
                snapshot = await self._fresh_browser_snapshot() if needs_check else None
                args = browser.prepare(operation, request.tool_call["args"], snapshot=snapshot)
            except BrowserObservationError as exc:
                return error("unavailable", str(exc), dispatched=False)
            request = request.override(tool_call={**request.tool_call, "args": args})

        self._dispatched.add(identity)
        await self._record_dispatch(key, name, call_id)
        try:
            async with asyncio.timeout(route.server.call_timeout_seconds):
                message = await handler(request)
        except TimeoutError:
            if key == "windows":
                return self._desktop_result(
                    name, call_id, "unknown", "Windows did not return the observation in time.",
                    dispatched=True, stage="transport",
                )
            return error(
                "unknown",
                "The MCP call timed out after dispatch. Its outcome is unknown.",
                dispatched=True,
            )
        except Exception:
            if key == "windows":
                return self._desktop_result(
                    name, call_id, "unknown", "Windows lost the observation result.",
                    dispatched=True, stage="transport",
                )
            self._lost.add(key)
            if browser and self._browser_session:
                self._browser_session.lost = True
            return error(
                "unknown",
                "The MCP call lost its result after dispatch. Its outcome is unknown.",
                dispatched=True,
            )

        if browser and self._save_screenshot and message.status != "error":
            try:
                message = await browser.observe(operation, message, self._save_screenshot)
            except BrowserObservationError as exc:
                return error("failed", str(exc), dispatched=True)
        if key == "windows":
            operation = name.removeprefix(WINDOWS_PREFIX)
            data = _structured_result(message)
            output = readable_text(message.content).strip()
            if message.status == "error" or data.get("windows_status") == "unavailable" or (
                operation in {"Scrape", "Screenshot", "Snapshot", "FileSystem", "Registry", "Process"}
                and output.startswith(("Error:", "Error capturing", "No DOM information found."))
            ):
                reason = data.get("reason") or output or "Windows returned an observation error."
                return self._desktop_result(
                    name, call_id, "unavailable" if data.get("windows_status") == "unavailable" else "failed",
                    reason[:260], dispatched=True, stage="observation",
                )
            if operation in {"Screenshot", "Snapshot"}:
                try:
                    message = await self._windows_screenshot(
                        name, request.tool_call["args"], message
                    )
                except BrowserObservationError as exc:
                    if operation == "Snapshot" and data.get("snapshot_id"):
                        content = [
                            block for block in message.content
                            if isinstance(block, dict) and block.get("type") in {"text", "output_text"}
                        ]
                        content.insert(0, {"type": "text", "text": f"Screenshot capture failed. {exc}\n"})
                        return _result(
                            message.model_copy(update={"content": content}),
                            {
                                "server": key, "status": "partial", "dispatched": True,
                                "stage": "screenshot", "reason": str(exc),
                            },
                            route.secrets,
                        )
                    return self._desktop_result(
                        name, call_id, "failed", str(exc), dispatched=True, stage="observation",
                    )
        return _result(
            message,
            {
                "server": key,
                "status": "failed" if message.status == "error" else "success",
                "dispatched": True,
            },
            route.secrets,
        )

    @property
    def can_assert(self) -> bool:
        return self._browser_session is not None and SNAPSHOT in self._browser_tools

    @property
    def can_submit(self) -> bool:
        return self.can_assert and CLICK in self._browser_tools

    async def _browser_rpc(self, operation: str, args: dict, call_id: str) -> ToolMessage:
        tool = self._browser_tools[operation]
        return await self._invoke_tool(self._routes[tool.name], tool, args, call_id)

    @staticmethod
    async def _invoke_tool(
        route: _Connection, tool: BaseTool, args: dict, call_id: str
    ) -> ToolMessage:
        async with asyncio.timeout(route.server.call_timeout_seconds):
            return await tool.ainvoke(
                {"name": tool.name, "args": args, "id": call_id, "type": "tool_call"}
            )

    async def _fresh_browser_snapshot(self) -> str:
        if (
            not self.browser
            or not self.browser.page_url
            or SNAPSHOT not in self._browser_tools
            or "browser" in self._lost
        ):
            raise BrowserObservationError(
                "Open the disposable preview in this session before checking its target."
            )
        try:
            message = await self._browser_rpc(SNAPSHOT, {}, "preview-target-check")
        except Exception as exc:
            if not isinstance(exc, TimeoutError) and self._browser_session:
                self._browser_session.lost = True
                self._lost.add("browser")
            raise BrowserObservationError(
                "The preview is unavailable for a fresh target check."
            ) from None
        return self.browser.snapshot_text(message)

    def _browser_result(
        self,
        name: str,
        call_id: str,
        status: str,
        text: str,
        *,
        dispatched=False,
        evidence=None,
        replayed=False,
        stage=None,
        server="browser",
        secrets=(),
    ) -> ToolMessage:
        return _result(
            ToolMessage(
                name=name,
                tool_call_id=call_id,
                content=text,
                status="success" if status in {"success", "verified"} else "error",
                artifact={"structured_content": evidence} if evidence is not None else None,
            ),
            {
                "server": server, "status": status, "dispatched": dispatched, "replayed": replayed,
                **({"stage": stage, "reason": _redact(text[:260], secrets)} if stage else {}),
            },
            secrets,
        )

    @property
    def can_search_wikipedia(self) -> bool:
        return WIKIPEDIA_TOOLS <= self._wikipedia_tools.keys()

    async def search_wikipedia(
        self, call_id: str, query: str, capture_screenshot: bool
    ) -> ToolMessage:
        route = self._wikipedia_connection
        evidence = {}

        def result(status: str, text: str, *, dispatched=False, replayed=False) -> ToolMessage:
            return self._browser_result(
                SEARCH_WIKIPEDIA,
                call_id,
                status,
                text,
                dispatched=dispatched,
                evidence=evidence or None,
                replayed=replayed,
                server="wikipedia",
                secrets=route.secrets if route else (),
            )

        async with self._wikipedia_lock:
            identity = (SEARCH_WIKIPEDIA, call_id)
            if identity in self._dispatched:
                return result(
                    "unknown",
                    "This Wikipedia call was already dispatched.",
                    dispatched=True,
                    replayed=True,
                )
            if (
                route is None
                or not self.can_search_wikipedia
                or "wikipedia" in self._lost
                or not route.client.is_connected()
            ):
                return result("unavailable", "The Wikipedia browser is unavailable for this turn.")
            try:
                term = search_term(query)
            except BrowserObservationError as exc:
                return result("failed", str(exc))

            async def rpc(operation: str, args: dict) -> ToolMessage:
                return await self._invoke_tool(
                    route, self._wikipedia_tools[operation], args, call_id
                )

            self._dispatched.add(identity)
            await self._record_dispatch("wikipedia", SEARCH_WIKIPEDIA, call_id)
            try:
                await observe_search(rpc, term, evidence)
                if capture_screenshot:
                    if self._save_screenshot is None:
                        raise BrowserObservationError("Screenshot storage is unavailable.")
                    url = evidence["page_url"]
                    image = await capture_search_page(rpc, url)
                    evidence["screenshot"] = await self._save_screenshot(
                        call_id, url, screenshot_png(image)
                    )
            except BrowserObservationError as exc:
                return result("failed", str(exc), dispatched=True)
            except TimeoutError:
                return result("unknown", "The Wikipedia browser timed out.", dispatched=True)
            except Exception:
                self._lost.add("wikipedia")
                return result("unknown", "The Wikipedia browser lost its result.", dispatched=True)

            text = (
                "Verified the Wikipedia search field and opened the matching article."
                if evidence["matched"]
                else "Verified the Wikipedia search field and results. There was no exact title match."
            )
            return result("verified", text, dispatched=True)

    @property
    def can_capture_window(self) -> bool:
        return CAPTURE_WINDOW in self._desktop_tools and self._save_desktop_screenshot is not None

    @property
    def can_type_notepad(self) -> bool:
        return {REVIEW_NOTEPAD, INSERT_NOTEPAD, CANCEL_NOTEPAD} <= self._desktop_tools.keys()

    @property
    def can_open_notepad(self) -> bool:
        return OPEN_NOTEPAD_HOST in self._desktop_tools

    @property
    def can_inspect_notepad(self) -> bool:
        return INSPECT_NOTEPAD in self._desktop_tools

    @property
    def can_use_windows_actions(self) -> bool:
        return WINDOWS_ACTION_TOOLS <= self._desktop_tools.keys() and any(
            tool.name.removeprefix(WINDOWS_PREFIX)
            in UPSTREAM_WINDOWS_TOOLS - {"ControlStatus", "DisplayInventory"}
            for tool in self.available_tools
            if tool.name.startswith(WINDOWS_PREFIX)
        )

    async def _windows_screenshot(self, name: str, args: dict, message: ToolMessage) -> ToolMessage:
        if not self._save_desktop_screenshot:
            return message
        operation = name.removeprefix(WINDOWS_PREFIX)
        if operation == "Snapshot" and not enabled(args.get("use_vision")):
            return message
        png = _windows_png(message)
        if args.get("region") is not None:
            label = "Windows desktop region"
        elif displays := args.get("display"):
            label = "Windows display " + ", ".join(str(index) for index in displays)
        else:
            label = "Windows desktop"
        artifact = await self._save_desktop_screenshot(message.tool_call_id, label, png)
        content = [
            block
            for block in message.content
            if not isinstance(block, dict) or block.get("type") != "image"
        ]
        content.insert(0, {"type": "text", "text": f"Attached a screenshot of {label}."})
        return message.model_copy(
            update={
                "content": content,
                "artifact": {
                    "structured_content": {**_structured_result(message), "screenshot": artifact}
                },
            }
        )

    def _desktop_ready(self) -> bool:
        route = self._desktop_connection
        return bool(route and "windows" not in self._lost and route.client.is_connected())

    async def _desktop_rpc(self, operation: str, args: dict, call_id: str) -> ToolMessage:
        assert self._desktop_connection is not None
        return await self._invoke_tool(
            self._desktop_connection, self._desktop_tools[operation], args, call_id
        )

    async def review_windows(
        self, call_id: str, name: str, args: dict, *, desktop_stamp: str | None = None
    ) -> dict:
        if (
            not self.can_use_windows_actions
            or not self._desktop_ready()
            or name not in self._routes
        ):
            raise DesktopError("The Windows tool is unavailable for review.")
        try:
            target = {"operation": name.removeprefix(WINDOWS_PREFIX), "arguments": args}
            if desktop_stamp is not None:
                target["desktop_stamp"] = desktop_stamp
            message = await self._desktop_rpc(PREPARE_WINDOWS, target, call_id)
        except Exception as exc:
            raise DesktopError("Windows could not confirm the action's target.") from exc
        data = _structured_result(message)
        token, target, actual = data.get("target_token"), data.get("target"), data.get("args")
        assert self._desktop_connection is not None
        secrets = self._desktop_connection.secrets
        if (
            message.status != "success"
            or data.get("status") != "prepared"
            or not isinstance(token, str)
            or len(token) != 32
            or not isinstance(target, str)
            or not 1 <= len(target) <= 240
            or not isinstance(actual, dict)
        ):
            reason = data.get("reason")
            raise DesktopError(
                _redact(reason[:260], secrets)
                if isinstance(reason, str)
                else "Windows could not prepare this action."
            )
        return {
            "name": name,
            "arguments_digest": _fingerprint(args),
            "target_token": token,
            "target": _redact(target, secrets),
            "runtime_session": self._desktop_session,
            "resolved_args": _redact_data(
                {k: v for k, v in actual.items() if args.get(k) != v}, secrets
            ),
        }

    async def _await_windows_ready(self, probe, *, field: str = "status", wait: bool = True) -> dict:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + HANDOFF_SECONDS
        while self._desktop_ready():
            try:
                async with asyncio.timeout(max(0.5, deadline - loop.time())):
                    message = await probe()
            except Exception as exc:
                raise DesktopError("Windows MCP could not recheck desktop ownership.") from exc
            data = _structured_result(message)
            state = data.get(field)
            if message.status == "success" and state == "ready":
                return data
            if state in {"waiting", "user", "takeover_pending"} and not wait:
                raise DesktopError("The user took control of Windows during this task.")
            if message.status != "success" or state not in {
                "waiting",
                "user",
                "ai",
                "takeover_pending",
            }:
                reason = data.get("reason")
                raise DesktopError(
                    reason[:260]
                    if isinstance(reason, str)
                    else "Windows desktop control is unavailable."
                )
            remaining = deadline - loop.time()
            if remaining <= 0:
                break
            await asyncio.sleep(min(0.5, remaining))
        raise DesktopError("Windows did not return control during the handoff.")

    def release_windows_task(self) -> None:
        if self._owns_desktop:
            self._desktop_lock.release()
            self._owns_desktop = False
        self._desktop_stamp = None

    def _block_windows_task(self, reason: str) -> None:
        self._desktop_blocked = reason
        self.release_windows_task()

    @asynccontextmanager
    async def _reserve_desktop(self):
        if not self._owns_desktop and self._desktop_lock.locked():
            raise DesktopError("Another AXIOM chat is using the Windows desktop.")
        if not self._owns_desktop:
            await self._desktop_lock.acquire()
            self._owns_desktop = True
        try:
            yield
        finally:
            if not self._windows_task:
                self.release_windows_task()

    async def _windows_task_ready(self, call_id: str) -> None:
        if not self._windows_task:
            return
        if self._desktop_blocked:
            raise DesktopError(self._desktop_blocked)
        status_tool = next(
            (tool for tool in self.available_tools if tool.name == WINDOWS_PREFIX + "ControlStatus"),
            None,
        )
        if status_tool is None:
            raise DesktopError("Windows ControlStatus is unavailable for this task.")

        async def status():
            return await self._invoke_tool(self._routes[status_tool.name], status_tool, {}, call_id)

        if self._desktop_stamp is None:
            data = await self._await_windows_ready(status, field="state")
        else:
            try:
                data = _structured_result(await status())
            except Exception as exc:
                reason = "Windows could not recheck desktop control."
                self._block_windows_task(reason)
                raise DesktopError(reason) from exc
        stamp = data.get("desktop_stamp")
        if (
            data.get("state") != "ready"
            or not isinstance(stamp, str)
            or len(stamp) != 64
            or (self._desktop_stamp is not None and stamp != self._desktop_stamp)
        ):
            reason = "Windows control or the session changed during this task."
            self._block_windows_task(reason)
            raise DesktopError(reason)
        self._desktop_stamp = stamp

    async def _cancel_windows(self, call_id: str, token: str) -> None:
        try:
            async with asyncio.timeout(1.5):
                await self._desktop_rpc(CANCEL_WINDOWS, {"target_token": token}, call_id)
        except Exception:
            pass

    async def _apply_windows(self, call: dict) -> ToolMessage:
        name, call_id, args = call["name"], call["id"], call["args"]
        operation = name.removeprefix(WINDOWS_PREFIX)

        def result(status: str, message: str, **kwargs) -> ToolMessage:
            return self._desktop_result(name, call_id, status, message, **kwargs)

        identity = (name, call_id)
        if identity in self._dispatched:
            self._unknown_windows = self._unknown_windows or name
            return result(
                "unknown",
                "This Windows action already dispatched. Inspect its actual target.",
                dispatched=True,
                replayed=True,
                stage="dispatch",
            )
        if not self.can_use_windows_actions or not self._desktop_ready():
            return result("unavailable", "Windows MCP is unavailable for this action.", stage="connection")
        try:
            self._validate_windows(name, args)
        except DesktopError as exc:
            return result("unavailable", str(exc), stage="preflight")
        requires_review = windows_review(operation, args, task=self._windows_task)
        review = self._approved_windows.get(call_id) if requires_review else None
        if requires_review and (
            not review
            or review.get("stopped")
            or review.get("name") != name
            or review.get("runtime_session") != self._desktop_session
            or review.get("arguments_digest") != _fingerprint(args)
        ):
            return result(
                "unavailable", "Observe the target and request a fresh Windows action review.",
                stage="review",
            )

        try:
            async with self._windows_lock, self._reserve_desktop():
                if self._windows_task and self._unknown_windows:
                    return result(
                        "unavailable",
                        "Inspect the actual Windows target after the unknown outcome before acting.",
                        stage="observation",
                    )
                token = None
                stage = "ownership"
                try:
                    await self._windows_task_ready(call_id)
                    stage = "preflight"
                    if review is None:
                        review = await self.review_windows(
                            call_id, name, args, desktop_stamp=self._desktop_stamp
                        )
                    token = review["target_token"]
                    arguments = {"target_token": token}
                    stage = "ownership"
                    await self._await_windows_ready(
                        lambda: self._desktop_rpc(PREPARE_WINDOWS, arguments, call_id),
                        wait=not self._windows_task,
                    )
                    self._dispatched.add(identity)
                    await self._record_dispatch("windows", name, call_id)
                    try:
                        message = await self._desktop_rpc(APPLY_WINDOWS, arguments, call_id)
                    except Exception:
                        self._unknown_windows = name
                        return result(
                            "unknown",
                            "Windows lost the result after dispatch. Inspect the actual target.",
                            dispatched=True,
                            stage="transport",
                        )
                    data = _structured_result(message)
                    status = data.get("windows_status")
                    if message.status == "success" and status in {"unavailable", "failed", "unknown"}:
                        reason = data.get("reason", "Windows could not confirm the requested effect.")
                        self._unknown_windows = name if status == "unknown" else None
                        return result(
                            status, reason, evidence=data, dispatched=True,
                            stage="target_check" if status == "unavailable" else "effect",
                        )
                    if message.status != "success" or status not in {"executed", "verified"}:
                        self._unknown_windows = name
                        return result(
                            "unknown",
                            "Windows could not confirm this effect. Inspect the actual target.",
                            dispatched=True,
                            stage="effect",
                        )
                    token = None  # The host consumed the reviewed action.
                except DesktopError as exc:
                    if self._windows_task and (
                        stage == "ownership" or "control or the session changed" in str(exc)
                    ):
                        self._block_windows_task(str(exc))
                    return result("unavailable", str(exc), stage=stage)
                finally:
                    if token is not None:
                        await self._cancel_windows(call_id, token)
        except DesktopError as exc:
            return result("unavailable", str(exc), stage="ownership")
        assert self._desktop_connection is not None
        return _result(
            message.model_copy(update={"name": name}),
            {
                "server": "windows",
                "status": "verified" if status == "verified" else "success",
                "dispatched": True,
            },
            self._desktop_connection.secrets,
        )

    def _desktop_result(
        self, name: str, call_id: str, status: str, text: str, **kwargs
    ) -> ToolMessage:
        route = self._desktop_connection
        return self._browser_result(
            name,
            call_id,
            status,
            text,
            server="windows",
            secrets=route.secrets if route else (),
            **kwargs,
        )

    async def capture_window(self, call_id: str, reference: str) -> ToolMessage:
        name = WINDOW_SCREENSHOT
        identity = (name, call_id)
        if identity in self._dispatched:
            return self._desktop_result(
                name,
                call_id,
                "unknown",
                "This window capture was already dispatched.",
                dispatched=True,
                replayed=True,
            )
        try:
            window_id(reference)
        except DesktopError as exc:
            return self._desktop_result(name, call_id, "failed", str(exc))
        if not self.can_capture_window or not self._desktop_ready():
            return self._desktop_result(
                name, call_id, "unavailable", "Window capture is unavailable."
            )
        if self._desktop_lock.locked() and not self._owns_desktop:
            return self._desktop_result(
                name, call_id, "unavailable", "Another AXIOM chat is using the Windows desktop.",
                stage="ownership",
            )
        self._dispatched.add(identity)
        await self._record_dispatch("windows", name, call_id)
        try:
            message = await self._desktop_rpc(CAPTURE_WINDOW, {"window_id": reference}, call_id)
            observed = _structured_result(message)
            title = observed.get("window_title")
            if (
                message.status == "error"
                or observed.get("window_id") != reference
                or not isinstance(title, str)
                or not 1 <= len(title) <= 160
                or not title.isprintable()
            ):
                raise DesktopError("Windows could not confirm the selected foreground window.")
            assert (
                self._save_desktop_screenshot is not None and self._desktop_connection is not None
            )
            artifact = await self._save_desktop_screenshot(
                call_id,
                _redact(title, self._desktop_connection.secrets),
                _windows_png(message),
            )
        except (DesktopError, BrowserObservationError) as exc:
            return self._desktop_result(name, call_id, "failed", str(exc), dispatched=True)
        except Exception:
            return self._desktop_result(
                name,
                call_id,
                "unknown",
                "Windows did not return a confirmed screenshot.",
                dispatched=True,
            )
        return self._desktop_result(
            name,
            call_id,
            "verified",
            f"Attached a screenshot of {title}.",
            evidence={"screenshot": artifact, "window_id": reference},
            dispatched=True,
        )

    async def review_notepad(self, call_id: str, args: dict) -> dict:
        if set(args) != {"window_id", "text"}:
            raise DesktopError("Choose one observed Notepad window and the exact text to insert.")
        reference, text = window_id(args["window_id"]), input_text(args["text"])
        if not self.can_type_notepad or not self._desktop_ready():
            raise DesktopError("Windows MCP is unavailable for reviewing the Notepad target.")
        try:
            message = await self._desktop_rpc(REVIEW_NOTEPAD, args, call_id)
        except Exception:
            raise DesktopError("Windows MCP could not confirm the Notepad target.") from None
        assert self._desktop_connection is not None
        data = _structured_result(message)
        token, title = data.get("target_token"), data.get("window_title")
        if (
            message.status == "error"
            or data.get("app") != "Notepad"
            or not isinstance(data.get("control"), str)
            or data["control"] not in EDITOR_CLASSES
            or not isinstance(title, str)
            or not 1 <= len(title) <= 160
            or not title.isprintable()
            or not isinstance(token, str)
            or not TARGET_TOKEN.fullmatch(token)
        ):
            reason = data.get("reason")
            raise DesktopError(
                _redact(reason, self._desktop_connection.secrets)
                if isinstance(reason, str) and 1 <= len(reason) <= 240
                else "Windows could not verify a blank Notepad editor for review."
            )
        return {
            "call_id": call_id,
            "window_id": reference,
            "text": text,
            "target_token": token,
            "app": "Notepad",
            "window_title": _redact(title, self._desktop_connection.secrets),
            "control": data["control"],
            "handoff_seconds": HANDOFF_SECONDS,
            "runtime_session": self._desktop_session,
        }

    async def inspect_notepad(self, call_id: str, reference: str, expected: str) -> ToolMessage:
        def result(status: str, message: str, **kwargs):
            return self._desktop_result(INSPECT_NOTEPAD_TOOL, call_id, status, message, **kwargs)

        identity = (INSPECT_NOTEPAD_TOOL, call_id)
        if identity in self._dispatched:
            return result(
                "unknown", "This Notepad readback already dispatched.",
                dispatched=True, replayed=True, stage="observation",
            )
        try:
            window_id(reference)
            expected = input_text(expected)
            if not self.can_inspect_notepad or not self._desktop_ready():
                raise DesktopError("The Notepad readback tool is unavailable.")
            if self._desktop_lock.locked() and not self._owns_desktop:
                raise DesktopError("Another AXIOM chat is using the Windows desktop.")
        except DesktopError as exc:
            return result("unavailable", str(exc), stage="observation")
        self._dispatched.add(identity)
        await self._record_dispatch("windows", INSPECT_NOTEPAD_TOOL, call_id)
        try:
            message = await self._desktop_rpc(
                INSPECT_NOTEPAD, {"window_id": reference, "expected_text": expected}, call_id
            )
            evidence = _structured_result(message)
            state = evidence.get("content_state")
            if message.status == "success" and state in {"matches", "different", "blank"}:
                if self._unknown_windows == TYPE_NOTEPAD:
                    self._unknown_windows = None
                return result(
                    "verified", f"Observed Notepad content state: {state}.",
                    dispatched=True, evidence=evidence,
                )
        except Exception:
            pass
        return result(
            "failed", "Windows could not verify the selected Notepad editor.",
            dispatched=True, stage="observation",
        )

    async def open_notepad(self, call_id: str) -> ToolMessage:
        try:
            async with self._windows_lock, self._reserve_desktop():
                await self._windows_task_ready(call_id)
                return await self._open_notepad(call_id)
        except DesktopError as exc:
            return self._desktop_result(OPEN_NOTEPAD, call_id, "unavailable", str(exc), stage="ownership")

    async def _open_notepad(self, call_id: str) -> ToolMessage:
        def result(status: str, message: str, **kwargs) -> ToolMessage:
            return self._desktop_result(OPEN_NOTEPAD, call_id, status, message, **kwargs)

        identity = (OPEN_NOTEPAD, call_id)
        if identity in self._dispatched:
            return result(
                "unknown",
                "Notepad launch already dispatched. Inspect the current windows.",
                dispatched=True,
                replayed=True,
            )
        if not self.can_open_notepad or not self._desktop_ready():
            return result("unavailable", "Windows MCP is unavailable for opening Notepad.")
        if self._windows_task and self._unknown_windows:
            return result("unavailable", "Inspect Notepad before launching it again.", stage="observation")
        if not self._windows_task and self.can_use_windows_actions:
            status_tool = next(
                (tool for tool in self.available_tools if tool.name == WINDOWS_PREFIX + "ControlStatus"),
                None,
            )
            if status_tool is not None:
                try:
                    await self._await_windows_ready(
                        lambda: self._invoke_tool(
                            self._routes[status_tool.name], status_tool, {}, call_id
                        ),
                        field="state",
                    )
                except DesktopError as exc:
                    return result("unavailable", str(exc), stage="ownership")
        self._dispatched.add(identity)
        await self._record_dispatch("windows", OPEN_NOTEPAD, call_id)
        try:
            args = {"desktop_stamp": self._desktop_stamp} if self._desktop_stamp else {}
            message = await self._desktop_rpc(OPEN_NOTEPAD_HOST, args, call_id)
            data = _structured_result(message)
            if message.status == "success" and data.get("status") == "verified":
                reference = window_id(data.get("window_id"))
                title = data.get("window_title")
                if isinstance(title, str) and 1 <= len(title) <= 160 and title.isprintable():
                    return result(
                        "verified",
                        "A blank Notepad editor is available.",
                        evidence={"window_id": reference, "window_title": title},
                        dispatched=True,
                    )
            reason = data.get("reason")
            if data.get("status") == "unavailable" and isinstance(reason, str) and reason:
                return result("unavailable", reason[:240], dispatched=True, stage="target_check")
        except Exception:
            pass
        self._unknown_windows = OPEN_NOTEPAD
        return result(
            "unknown",
            "Windows could not confirm a blank Notepad editor. Inspect the current windows.",
            dispatched=True, stage="effect",
        )

    async def _wait_for_notepad(self, call_id: str, args: dict) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + HANDOFF_SECONDS
        while self._desktop_ready():
            try:
                async with asyncio.timeout(max(0.5, deadline - loop.time())):
                    message = await self._desktop_rpc(REVIEW_NOTEPAD, args, call_id)
            except Exception:
                raise DesktopError(
                    "Windows MCP could not recheck the reviewed Notepad editor."
                ) from None
            data = _structured_result(message)
            if message.status == "success" and data.get("status") == "ready":
                return
            if message.status != "success" or data.get("status") != "waiting":
                reason = data.get("reason")
                raise DesktopError(
                    reason
                    if isinstance(reason, str) and 1 <= len(reason) <= 240
                    else "The reviewed Notepad target is unavailable."
                )
            remaining = deadline - loop.time()
            if remaining <= 0:
                break
            await asyncio.sleep(min(0.5, remaining))
        raise DesktopError(
            "The reviewed Notepad editor did not regain focus and desktop control in time."
        )

    async def _cancel_notepad(self, call_id: str, token: str) -> None:
        try:
            async with asyncio.timeout(1.5):
                await self._desktop_rpc(CANCEL_NOTEPAD, {"target_token": token}, call_id)
        except Exception:
            pass

    async def type_notepad(self, call_id: str, reference: str, text: str) -> ToolMessage:
        try:
            async with self._windows_lock, self._reserve_desktop():
                await self._windows_task_ready(call_id)
                return await self._type_notepad(call_id, reference, text)
        except DesktopError as exc:
            return self._desktop_result(TYPE_NOTEPAD, call_id, "unavailable", str(exc), stage="ownership")

    async def _type_notepad(self, call_id: str, reference: str, text: str) -> ToolMessage:
        def result(status: str, message: str, **kwargs) -> ToolMessage:
            return self._desktop_result(TYPE_NOTEPAD, call_id, status, message, **kwargs)

        approved = self._approved_desktop or {}
        try:
            text = input_text(text)
        except DesktopError as exc:
            return result("failed", str(exc))
        identity = (TYPE_NOTEPAD, call_id)
        if identity in self._dispatched:
            return result(
                "unknown",
                "This Notepad input was already dispatched. Use InspectNotepad to verify the document.",
                dispatched=True,
                replayed=True,
            )
        if self._windows_task:
            if self._unknown_windows:
                return result(
                    "unavailable", "Inspect the actual Notepad editor after the unknown outcome.",
                    stage="observation",
                )
            try:
                approved = await self.review_notepad(call_id, {"window_id": reference, "text": text})
            except DesktopError as exc:
                return result("unavailable", str(exc), stage="preflight")
        elif (
            approved.get("call_id") != call_id
            or approved.get("window_id") != reference
            or approved.get("text") != text
            or approved.get("runtime_session") != self._desktop_session
            or approved.get("stopped")
        ):
            return result("unavailable", "Inspect the Notepad editor and request a fresh approval.")
        if not self.can_type_notepad or not self._desktop_ready():
            return result(
                "unavailable", "Windows MCP is unavailable for the reviewed Notepad input."
            )
        token = approved["target_token"]
        args = {"window_id": reference, "text": text, "target_token": token}
        try:
            try:
                await self._wait_for_notepad(call_id, args)
            except DesktopError as exc:
                await self._cancel_notepad(call_id, token)
                return result("unavailable", str(exc), stage="ownership")
            self._dispatched.add(identity)
            await self._record_dispatch("windows", TYPE_NOTEPAD, call_id)
            if self._desktop_stamp:
                args["desktop_stamp"] = self._desktop_stamp
            try:
                message = await self._desktop_rpc(INSERT_NOTEPAD, args, call_id)
            except Exception:
                await self._cancel_notepad(call_id, token)
                self._unknown_windows = TYPE_NOTEPAD
                return result(
                    "unknown",
                    "Windows lost the Notepad result. Use InspectNotepad before proposing a retry.",
                    dispatched=True, stage="transport",
                )
        except asyncio.CancelledError:
            await self._cancel_notepad(call_id, token)
            raise
        data = _structured_result(message)
        if message.status != "success" or data.get("status") != "verified":
            await self._cancel_notepad(call_id, token)
        if message.status == "success":
            if data.get("status") == "verified" and data.get("observed_text") == text:
                word_count = len(text.split())
                return result(
                    "verified",
                    f"Verified the exact text in the reviewed Notepad editor ({word_count} words).",
                    evidence={
                        "window_title": approved["window_title"],
                        "control": approved["control"],
                        "observed_text": text,
                        "word_count": word_count,
                    },
                    dispatched=True,
                )
            reason = data.get("reason")
            if data.get("status") == "unavailable" and isinstance(reason, str) and reason:
                return result("unavailable", reason[:240], dispatched=True, stage="target_check")
        self._unknown_windows = TYPE_NOTEPAD
        return result(
            "unknown",
            "Windows could not verify the input. Use InspectNotepad before proposing a retry.",
            dispatched=True, stage="effect",
        )

    async def assert_preview_element(
        self, call_id: str, role: str, name: str, visible: bool
    ) -> ToolMessage:
        try:
            assert self.browser is not None
            async with self.browser.lock:
                snapshot = await self._fresh_browser_snapshot()
            observed = self.browser.element_visible(snapshot, role, name)
        except BrowserObservationError as exc:
            return self._browser_result("assert_preview_element", call_id, "unavailable", str(exc))
        state = "visible" if observed else "absent"
        return self._browser_result(
            "assert_preview_element",
            call_id,
            "verified" if observed == visible else "failed",
            f'The current preview shows {role} "{name}" as {state}.',
        )

    def _check_submission_ready(self) -> None:
        if any(name == SUBMIT_PREVIEW for name, _ in self._dispatched):
            raise BrowserObservationError(
                "This turn already dispatched a demo submission. Read the actual counter."
            )
        if not self.can_submit:
            raise BrowserObservationError(
                "The browser session is unavailable for reviewing the demo draft."
            )

    async def review_preview_submission(self, call_id: str, args: dict) -> dict:
        self._check_submission_ready()
        assert self.browser is not None
        async with self.browser.lock:
            snapshot = await self._fresh_browser_snapshot()
            return self.browser.submission_target(snapshot, call_id, args)

    async def submit_preview(self, call_id: str, name: str, email: str) -> ToolMessage:
        def result(status: str, text: str, *, dispatched=False, evidence=None, replayed=False):
            return self._browser_result(
                SUBMIT_PREVIEW,
                call_id,
                status,
                text,
                dispatched=dispatched,
                evidence=evidence,
                replayed=replayed,
            )

        if (SUBMIT_PREVIEW, call_id) in self._dispatched:
            return result(
                "unknown",
                "This submission was already dispatched. Read the actual counter.",
                dispatched=True,
                replayed=True,
            )
        try:
            self._check_submission_ready()
            assert self.browser is not None
            async with self.browser.lock:
                self._check_submission_ready()
                if (
                    not self._approved_browser
                    or self._approved_browser.get("session") != self.browser.generation
                ):
                    raise BrowserObservationError(
                        "The reviewed browser session changed. Inspect the preview and request fresh approval."
                    )
                snapshot = await self._fresh_browser_snapshot()
                target = self.browser.submission_target(
                    snapshot, call_id, {"name": name, "email": email}
                )
                if target != self._approved_browser:
                    raise BrowserObservationError(
                        "The reviewed preview target or draft changed. Request fresh approval."
                    )
                self._dispatched.add((SUBMIT_PREVIEW, call_id))
                await self._record_dispatch("browser", SUBMIT_PREVIEW, call_id)
                try:
                    clicked = await self._browser_rpc(
                        CLICK, {"target": target["target"], "element": SUBMIT_LABEL}, call_id
                    )
                    observed = await self._fresh_browser_snapshot()
                except Exception as exc:
                    if (
                        not isinstance(exc, (TimeoutError, BrowserObservationError))
                        and self._browser_session
                    ):
                        self._browser_session.lost = True
                        self._lost.add("browser")
                    return result(
                        "unknown",
                        "The demo submission outcome is unknown. Read the actual counter before any retry.",
                        dispatched=True,
                    )
                count = submission_count(observed)
                evidence = {
                    "page_url": target["page_url"],
                    "before_count": target["before_count"],
                    "observed_count": count,
                }
                if count == target["before_count"] + 1 and "Demo request recorded" in observed:
                    return result(
                        "verified",
                        f"The preview confirmed one demo submission. The counter is now {count}.",
                        dispatched=True,
                        evidence=evidence,
                    )
                if clicked.status == "error" and count == target["before_count"]:
                    return result(
                        "failed",
                        "The demo click failed and the preview counter is unchanged.",
                        dispatched=True,
                        evidence=evidence,
                    )
                return result(
                    "unknown",
                    "The preview did not confirm the submission. Read the actual counter before any retry.",
                    dispatched=True,
                    evidence=evidence,
                )
        except BrowserObservationError as exc:
            return result("unavailable", str(exc))
