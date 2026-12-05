"""Bind AXIOM Windows actions to the pinned tools and their live targets."""

from __future__ import annotations

import asyncio
import json
import secrets
import time
from collections import OrderedDict
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlsplit

from fastmcp.exceptions import ToolError
from fastmcp.tools import ToolResult
from jsonschema import Draft202012Validator
from mcp.types import TextContent

from axiom.desktop import (
    CANCEL_NOTEPAD,
    CAPTURE_WINDOW,
    DISPATCH_SECONDS,
    INSERT_NOTEPAD,
    INSPECT_NOTEPAD,
    OBSERVE_WINDOWS,
    OPEN_NOTEPAD_HOST,
    REVIEW_NOTEPAD,
    DesktopError,
    DesktopGuard,
    Window,
)
from axiom.records import readable_text
from axiom.windows_tools import (
    APPLY_WINDOWS,
    CANCEL_WINDOWS,
    INPUT_ACTIONS,
    POINT_ACTIONS,
    PREPARE_WINDOWS,
    UPSTREAM_WINDOWS_TOOLS,
    enabled,
    windows_effect,
    windows_input_error,
)

_CAPTURE_LIMIT = 32
_CONTROL_LIMIT = 24
_REVIEW_LIMIT = 256
_OBSERVE = frozenset(
    {
        PREPARE_WINDOWS,
        CANCEL_WINDOWS,
        OBSERVE_WINDOWS,
        CAPTURE_WINDOW,
        REVIEW_NOTEPAD,
        CANCEL_NOTEPAD,
        INSPECT_NOTEPAD,
    }
)
_STATE_READS = frozenset({"Snapshot", "Screenshot", "WaitFor", "Scrape"})
_GUARDED = frozenset({APPLY_WINDOWS, INSERT_NOTEPAD, OPEN_NOTEPAD_HOST})


@dataclass(frozen=True)
class InputTarget:
    root: int
    identity: tuple
    title: str
    text: tuple[str, ...] = ()


@dataclass(frozen=True)
class _Snapshot:
    epoch: int
    foreground: int
    stamp: str
    labels: tuple
    options: dict


@dataclass
class _Action:
    operation: str
    args: dict
    epoch: int
    title: str
    window: Window | None
    targets: tuple[tuple[tuple[int, int] | None, InputTarget], ...]
    context: tuple[tuple[tuple[int, int], InputTarget], ...]
    resource: tuple | None
    desktop_stamp: str | None = None
    expires_at: float = 0.0


def _point(value) -> tuple[int, int]:
    if isinstance(value, str):
        value = json.loads(value)
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise DesktopError("Choose an observed Windows point with two integer coordinates.")
    points = tuple(int(n) if isinstance(n, str) else n for n in value)
    if any(type(n) is not int for n in points):
        raise DesktopError("Choose an observed Windows point with two integer coordinates.")
    return points


def _array(value) -> list:
    if isinstance(value, str):
        value = json.loads(value)
    if value is None:
        return []
    if not isinstance(value, list):
        raise DesktopError("Windows needs a list of points or labels.")
    return value


def _labels(state) -> tuple:
    tree = state.tree_state if state else None
    if tree is None:
        return ()
    return tuple(
        ((node.center.x, node.center.y), node.window_name, node.control_type, node.name)
        for node in (*tree.interactive_nodes, *tree.scrollable_nodes)
    )


def _page_identity(url: str) -> tuple:
    parsed = urlsplit(url if "://" in url else "//" + url)
    return (
        parsed.netloc.casefold(), parsed.path or "/",
        sorted(parse_qsl(parsed.query, keep_blank_values=True)), parsed.fragment,
    )


def _failure(status: str, reason: str) -> ToolResult:
    return ToolResult(structured_content={"windows_status": status, "reason": reason})


class WindowsActionHost:
    def __init__(self, server, guard: DesktopGuard, stock, run_on_host):
        self.server, self.guard, self.stock, self.run_on_host = server, guard, stock, run_on_host
        self.desktop = guard.desktop
        self.state_lock = asyncio.Lock()
        self._snapshots: OrderedDict[str, _Snapshot] = OrderedDict()
        self._actions: OrderedDict[str, _Action] = OrderedDict()
        self._cancelled: OrderedDict[str, None] = OrderedDict()

    async def route_tool(self, context, call_next, guarded):
        operation = context.message.name
        args = context.message.arguments or {}
        if operation in UPSTREAM_WINDOWS_TOOLS:
            if windows_effect(operation, args):
                raise ToolError("Windows effects must use the approved AXIOM dispatch.")
            if operation == "ControlStatus":
                result = await call_next(context)
                try:
                    stamp = await self.run_on_host(self.guard.control_stamp)
                except DesktopError:
                    stamp = None
                return result.model_copy(update={"structured_content": {
                    **(result.structured_content or {}), "desktop_stamp": stamp,
                }})
            if operation in _STATE_READS and (operation != "Scrape" or enabled(args.get("use_dom"))):
                async with self.state_lock:
                    if operation == "Scrape":
                        return await self.scrape(args)
                    result = await call_next(context)
                    if operation == "Snapshot":
                        return await self.snapshot_result(args, result)
                    return result
            return await call_next(context)
        if operation in _OBSERVE:
            return await call_next(context)
        if operation in _GUARDED:
            async with self.state_lock:
                return await guarded(context, call_next)
        return await guarded(context, call_next)

    def _remember_snapshot(self, options: dict) -> tuple[dict, str]:
        epoch = self.guard._session()
        state = self.stock().desktop_state
        foreground = self.desktop.foreground()
        active = self.desktop.window(foreground)
        labels = _labels(state) if enabled(options.get("use_ui_tree", True)) else ()
        if (
            self.guard._session() != epoch
            or state is None
            or (state.active_window and state.active_window.handle != foreground)
        ):
            raise DesktopError("The foreground changed during the Windows snapshot.")
        key = secrets.token_hex(16)
        stamp = self.guard.control_stamp()
        self._snapshots[key] = _Snapshot(
            epoch, foreground, stamp, labels, {
                "use_dom": enabled(options.get("use_dom")),
                "display_indices": options.get("display"),
                "region": _array(options.get("region")) or None,
            },
        )
        if len(self._snapshots) > _CAPTURE_LIMIT:
            self._snapshots.popitem(last=False)
        # The scoped capture may include other windows. Put the active window's controls first.
        selected = list(enumerate(labels))
        if active and state.active_window:
            title = getattr(state.active_window, "name", active.title).casefold()
            selected.sort(key=lambda item: (
                item[1][1].casefold() != title,
                item[1][2] != "EditControl",
            ))
        controls = [
            {"label": index, "loc": list(pos), "role": role, "name": name[:80]}
            for index, (pos, _, role, name) in selected[:_CONTROL_LIMIT]
        ]
        names = "\n".join(
            f"{item['label']} at {item['loc']}: {item['role']} {item['name']}"
            for item in controls
        )
        evidence = {
            "snapshot_id": key,
            "window_id": self.guard._window_id(active, epoch) if active else None,
            "controls": controls,
        }
        if active:
            evidence.update(app=active.app, title=active.title[:160])
            # For browser chrome snapshots, the address bar value is an actual observation.
            page_url = self.desktop.browser_address(active)
            if page_url:
                evidence["page_url"] = page_url[:2048]
        self.guard.check_control_stamp(stamp)
        return evidence, names

    async def snapshot_result(self, options: dict, result: ToolResult) -> ToolResult:
        if not result.content or any(
            isinstance(block, TextContent) and block.text.startswith("Error capturing")
            for block in result.content
        ):
            return result
        try:
            evidence, names = await self.run_on_host(self._remember_snapshot, options)
        except (ValueError, OSError) as exc:
            return _failure("unavailable", str(exc))
        return result.model_copy(
            update={
                "content": [
                    TextContent(
                        type="text", text=f"Windows snapshot {evidence['snapshot_id']}\n{names}"
                    ),
                    *result.content,
                ],
                "structured_content": {**(result.structured_content or {}), **evidence},
            }
        )

    def _scrape(self, args: dict) -> tuple[dict, str]:
        epoch = self.guard._session()
        stamp = self.guard.control_stamp()
        reference = args.get("window_id")
        window = (
            self.guard._window(reference)[0] if reference
            else self.desktop.window(self.desktop.foreground())
        )
        if window is None or window.handle != self.desktop.foreground():
            raise DesktopError("Focus and observe the selected browser before reading its page.")
        address = self.desktop.browser_address(window)
        if not address or _page_identity(address) != _page_identity(args["url"]):
            raise DesktopError("The active browser address does not match the requested URL.")
        tree = self.stock().tree.get_state(window.handle, [], use_dom=True)
        if (
            not tree.dom_node
            or self.desktop.browser_address(window) != address
            or self.desktop.foreground() != window.handle
        ):
            raise DesktopError("Windows could not confirm the active browser page during extraction.")
        self.guard.check_control_stamp(stamp)
        body = "\n".join(node.text for node in tree.dom_informative_nodes).strip()
        if not body:
            raise DesktopError("The active browser page exposed no readable content.")
        return {"page_url": address[:2048], "window_id": self.guard._window_id(window, epoch)}, body

    async def scrape(self, args: dict) -> ToolResult:
        try:
            if not isinstance(args.get("url"), str) or not args["url"]:
                raise DesktopError("Use the URL observed in the active Windows browser.")
            evidence, body = await self.run_on_host(self._scrape, args)
        except (ValueError, OSError) as exc:
            return ToolResult(structured_content={
                "result": str(exc), "windows_status": "unavailable", "reason": str(exc),
            })
        return ToolResult(
            content=[TextContent(type="text", text=f"Observed browser URL: {evidence['page_url']}\n{body}")],
            structured_content={"result": f"Observed browser URL: {evidence['page_url']}", **evidence},
        )

    def _materialize_points(
        self, operation: str, args: dict, snapshot_id: str | None, epoch: int
    ) -> list:
        labels = _array(args.pop("labels", None))
        label = args.pop("label", None)
        saved = self._snapshots.get(snapshot_id or "")
        if labels or label is not None:
            if saved is None or saved.epoch != epoch or saved.foreground != self.desktop.foreground():
                raise DesktopError(
                    "Use a label from a fresh Windows Snapshot with its snapshot ID."
                )
            self.guard.check_control_stamp(saved.stamp)
            # Resolve all selected labels against one current tree, before asking for ownership.
            live = set(_labels(self.stock().get_state(use_vision=False, **saved.options)))
        else:
            live = ()

        def resolve(index) -> tuple[int, int]:
            if type(index) is not int or saved is None or not 0 <= index < len(saved.labels):
                raise DesktopError("Choose a label from the selected Windows Snapshot.")
            entry = saved.labels[index]
            if entry not in live:
                raise DesktopError("The selected Windows control changed. Take a fresh Snapshot.")
            return entry[0]

        if operation in {"MultiEdit", "MultiSelect"}:
            rows = _array(args.get("locs"))
            if operation == "MultiEdit":
                if any(not isinstance(row, list) or len(row) != 3 for row in rows) or any(
                    not isinstance(row, list) or len(row) != 2 for row in labels
                ):
                    raise DesktopError("Choose a point or label and text for each Windows field.")
                rows = [
                    *rows,
                    *(
                        [*resolve(int(index) if isinstance(index, str) else index), text]
                        for index, text in labels
                    ),
                ]
            else:
                rows = [*rows, *(list(resolve(index)) for index in labels)]
            if not rows:
                raise DesktopError("Choose at least one Windows control.")
            args["locs"] = rows
            return [_point(row[:2] if operation == "MultiEdit" else row) for row in rows]

        loc = resolve(label) if label is not None else args.get("loc")
        if loc is None and operation == "Scroll":
            loc = self.desktop.cursor()
        point = _point(loc)
        args["loc"] = list(point)
        if operation == "Move" and str(args.get("drag", False)).lower() == "true":
            start = _point(args.get("from_loc") or self.desktop.cursor())
            args["from_loc"] = list(start)
            return [start, point]
        return [point]

    def _prepare(self, operation: str, arguments: dict, desktop_stamp: str | None) -> _Action:
        epoch = self.guard._session()
        self.guard.check_control_stamp(desktop_stamp)
        args = dict(arguments)
        reference = args.pop("window_id", None)
        snapshot_id = args.pop("snapshot_id", None)
        context_checks = _array(args.pop("context", None))
        window = self.guard._window(reference)[0] if reference is not None else None
        mode = args.get("mode", "launch")
        if operation == "App" and mode in {"switch", "resize"}:
            if window is None:
                requested = args.get("name")
                foreground = self.desktop.foreground()
                if requested:
                    matches = [
                        item for item in self.desktop.windows(foreground)
                        if requested.casefold() in {item.title.casefold(), item.app.casefold()}
                    ]
                    window = matches[0] if len(matches) == 1 else None
                else:
                    window = self.desktop.window(foreground)
                if window is None:
                    raise DesktopError("Use ObserveWindows to select one exact window_id.")
            args["name"] = window.title
            if mode == "resize":
                for field in ("window_loc", "window_size"):
                    if args.get(field) is not None:
                        args[field] = list(_point(args[field]))
                if args.get("window_size") and min(args["window_size"]) <= 0:
                    raise DesktopError("Windows placement needs a positive width and height.")
        points = (
            self._materialize_points(operation, args, snapshot_id, epoch)
            if operation in POINT_ACTIONS
            else []
        )
        if operation == "Shortcut" and window is None:
            points = [None]
        move_pointer = operation == "Move" and not enabled(args.get("drag"))
        targets = tuple((point, self.desktop.input_target(point)) for point in points if not move_pointer)
        if move_pointer and window and window.bounds:
            x, y = points[0]
            left, top, right, bottom = window.bounds
            if not (left <= x < right and top <= y < bottom):
                raise DesktopError("The requested pointer position is outside the selected window.")
        context = []
        if targets:
            root = targets[0][1].root
            if window and root != window.handle:
                raise DesktopError("The Windows input target is outside the selected window.")
            if any(
                target.root != root for _, target in targets
            ):
                raise DesktopError("Use controls within one window for this Windows action.")
            window = window or self.desktop.window(root)
        if operation in INPUT_ACTIONS and not move_pointer and window is None:
            raise DesktopError("Choose an observed Windows app window for input.")
        if context_checks and window and operation in INPUT_ACTIONS:
            for check in context_checks:
                if (
                    not isinstance(check, dict)
                    or not isinstance(check.get("text"), str)
                    or not check["text"]
                ):
                    raise DesktopError("Each Windows context check needs a point and exact text.")
                point = _point(check.get("loc"))
                observed = self.desktop.input_target(point, include_text=True)
                if observed.root != window.handle or check["text"] not in observed.text:
                    raise DesktopError(
                        "The Windows context text could not be verified in the selected window."
                    )
                context.append((point, observed))
        elif context_checks:
            raise DesktopError("Windows context checks apply to desktop input actions.")
        resource = self.desktop.action_resource(self.stock(), operation, args, window)
        if operation == "App" and mode == "launch":
            args["name"] = resource[-1]
        self.guard.check_control_stamp(desktop_stamp)
        if self.guard._session() != epoch:
            raise DesktopError("The Windows session changed during review.")
        title = ", ".join(dict.fromkeys(target.title for _, target in targets))
        if not title:
            if window:
                title = window.title
            elif operation == "FileSystem":
                title = " → ".join(path for path, _ in resource)
            elif operation == "Process":
                title = ", ".join(f"{name} (PID {pid})" for pid, _, name in resource)
            else:
                title = str(resource[-1]) if resource else "Windows host"
        return _Action(
            operation, args, epoch, title[:240], window, targets, tuple(context), resource,
            desktop_stamp,
        )

    def _check_dispatch(self, action: _Action) -> None:
        self.desktop.checkpoint()
        self.guard.check_control_stamp(action.desktop_stamp)
        if self.guard._session() != action.epoch or time.monotonic() >= action.expires_at:
            raise DesktopError("The Windows session or input handoff expired.")

    def _recheck(self, action: _Action) -> None:
        self._check_dispatch(action)
        window = action.window
        if window:
            current = self.desktop.window(window.handle)
            if not current or (current.process_identity, current.title, current.class_name) != (
                window.process_identity,
                window.title,
                window.class_name,
            ):
                raise DesktopError("The reviewed Windows app or window changed.")
        if (
            self.desktop.action_resource(self.stock(), action.operation, action.args, window)
            != action.resource
        ):
            raise DesktopError("The reviewed Windows resource changed.")
        move_pointer = action.operation == "Move" and not enabled(action.args.get("drag"))
        if window and action.operation in INPUT_ACTIONS and not move_pointer:
            self.desktop.activate(self.stock(), window.handle)
            if self.desktop.foreground() != window.handle:
                raise DesktopError("The selected window could not receive Windows input.")
        if any(self.desktop.input_target(point) != target for point, target in action.targets):
            raise DesktopError("The reviewed Windows control or point changed. Observe it again.")
        if any(
            self.desktop.input_target(point, include_text=True) != target
            for point, target in action.context
        ):
            raise DesktopError("The reviewed Windows context changed. Observe it again.")
        self._check_dispatch(action)

    async def prepare(
        self, operation: str, arguments: dict, desktop_stamp: str | None = None
    ) -> dict:
        if operation not in UPSTREAM_WINDOWS_TOOLS or not windows_effect(operation, arguments):
            raise DesktopError("Choose a Windows effect from the configured catalog.")
        tool = await self.server.get_tool(operation)
        if tool is None:
            raise DesktopError("The selected Windows tool is unavailable.")
        raw = {
            k: v for k, v in arguments.items() if k not in {"window_id", "snapshot_id", "context"}
        }
        if not Draft202012Validator(tool.parameters).is_valid(raw):
            raise DesktopError("The requested arguments do not match the Windows tool schema.")
        if error := windows_input_error(operation, arguments):
            raise DesktopError(error)
        async with self.state_lock:
            action = await self.run_on_host(self._prepare, operation, arguments, desktop_stamp)
        token = secrets.token_hex(16)
        self._actions[token] = action
        if len(self._actions) > _REVIEW_LIMIT:
            self._actions.popitem(last=False)
        return {
            "status": "prepared",
            "target_token": token,
            "target": action.title,
            "args": action.args,
        }

    async def arm(self, token: str) -> dict:
        action = self._actions.get(token)
        if action is None or await self.run_on_host(self.guard._session) != action.epoch:
            raise DesktopError(
                "This Windows review expired. Observe the target and review it again."
            )
        await self.run_on_host(self.guard.check_control_stamp, action.desktop_stamp)
        if self.desktop.control_state() != "ready":
            return {"status": "waiting"}
        action.expires_at = time.monotonic() + DISPATCH_SECONDS
        return {"status": "ready"}

    async def apply(self, token: str) -> ToolResult:
        try:
            action = self._actions.get(token)
            if action is None:
                raise DesktopError(
                    "This Windows action was stopped, expired, or already dispatched."
                )
            await self.run_on_host(self._recheck, action)
            if self._actions.pop(token, None) is not action or time.monotonic() >= action.expires_at:
                raise DesktopError("The Windows handoff was stopped or expired before input.")
        except (DesktopError, OSError) as exc:
            return _failure("unavailable", str(exc))
        mode = action.args.get("mode")
        if action.operation == "App" and mode in {"switch", "resize"}:
            evidence = await self.run_on_host(self._change_window, action, mode, token)
            return ToolResult(structured_content=evidence)
        result = await self.server.call_tool(action.operation, action.args, run_middleware=False)
        status = "executed"
        evidence = {}
        if action.operation == "Move" and not enabled(action.args.get("drag")):
            cursor = await self.run_on_host(self.desktop.cursor)
            evidence["cursor"] = list(cursor)
            status = "verified" if list(cursor) == action.args["loc"] else "failed"
            if status == "failed":
                evidence["reason"] = "Windows did not report the pointer at the requested point."
        output = readable_text([block.model_dump() for block in result.content]).strip()
        if output.startswith(("Error:", "Error ", "Failed to ")) or (
            action.operation == "App" and output.endswith("not found in start menu.")
        ):
            status = "failed"
            evidence["reason"] = output[:260]
        if action.operation == "PowerShell":
            exit_code = output.rpartition("\nStatus Code: ")[2]
            if exit_code.lstrip("-").isdecimal():
                evidence["exit_code"] = int(exit_code)
                if evidence["exit_code"]:
                    status = "failed"
                    evidence["reason"] = "PowerShell returned a nonzero exit code."
        return result.model_copy(
            update={
                "structured_content": {
                    **(result.structured_content or {}),
                    "windows_status": status,
                    "target": action.title,
                    **evidence,
                }
            }
        )

    def _change_window(self, action: _Action, mode: str, token: str) -> dict:
        def check():
            self._check_dispatch(action)
            if token in self._cancelled:
                raise DesktopError("The Windows task was stopped before input.")
            if mode == "resize" and self.desktop.action_resource(
                self.stock(), action.operation, action.args, action.window
            ) != action.resource:
                raise DesktopError("The Windows display layout changed. Observe the monitors again.")

        try:
            evidence = self.desktop.change_window(self.stock(), action.window, mode, action.args, check)
            current = self.desktop.window(action.window.handle)
            self.guard.check_control_stamp(action.desktop_stamp)
            if current is None or current.process_identity != action.window.process_identity:
                raise DesktopError("The selected window changed during placement or activation.")
            return {
                **evidence,
                "windows_status": "verified" if evidence["verified"] else "failed",
                "window_id": self.guard._window_id(current, action.epoch),
            }
        except (DesktopError, OSError) as exc:
            return {"windows_status": "unknown", "reason": str(exc)}

    def register(self) -> None:
        @self.server.tool(name=PREPARE_WINDOWS)
        async def prepare_windows_action(
            operation: str = "",
            arguments: dict | None = None,
            target_token: str | None = None,
            desktop_stamp: str | None = None,
        ) -> dict:
            try:
                if target_token is not None:
                    return await self.arm(target_token)
                return await self.prepare(operation, arguments or {}, desktop_stamp)
            except (DesktopError, ValueError, OSError) as exc:
                return {"status": "unavailable", "reason": str(exc)}

        @self.server.tool(name=APPLY_WINDOWS)
        async def apply_windows_action(target_token: str) -> ToolResult:
            return await self.apply(target_token)

        @self.server.tool(name=CANCEL_WINDOWS)
        async def cancel_windows_action(target_token: str) -> dict:
            self._actions.pop(target_token, None)
            self._cancelled[target_token] = None
            if len(self._cancelled) > _REVIEW_LIMIT:
                self._cancelled.popitem(last=False)
            return {"status": "recorded"}
