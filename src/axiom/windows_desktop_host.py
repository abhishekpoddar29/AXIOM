"""AXIOM's narrow desktop tools on the pinned Windows MCP host."""

from __future__ import annotations

import ctypes
import io
import logging
import os
import subprocess
import sys
import threading
import time
from contextlib import suppress
from contextvars import copy_context
from ctypes import wintypes
from pathlib import Path, PureWindowsPath
from urllib.parse import urlsplit

from fastmcp.tools import ToolResult
from fastmcp.utilities.types import Image

from axiom.desktop import (
    CANCEL_NOTEPAD,
    CAPTURE_WINDOW,
    EDITOR_CLASSES,
    INSERT_NOTEPAD,
    INSPECT_NOTEPAD,
    MAX_INPUT_LENGTH,
    OBSERVE_WINDOWS,
    OPEN_NOTEPAD_HOST,
    REVIEW_NOTEPAD,
    WINDOWS_TOOLS,
    DesktopError,
    DesktopGuard,
    Editor,
    Window,
)
from axiom.windows_action_host import InputTarget, WindowsActionHost

_WM_GETTEXT = 0x000D
_EM_REPLACESEL = 0x00C2
_SEND_FLAGS = 0x0001 | 0x0002 | 0x0020  # BLOCK, ABORTIFHUNG, ERRORONEXIT
_NOTEPAD_PACKAGE = "microsoft.windowsnotepad_8wekyb3d8bbwe"
_SESSION_CHANGE = 0x02B1  # WM_WTSSESSION_CHANGE
_WM_CLOSE = 0x0010


class _SessionNotifications:
    """Invalidate window observations on a lock, unlock, or session transition."""

    def __init__(self, gui, api, terminal_services):
        self._gui, self._api, self._services = gui, api, terminal_services
        self._generation = 0
        self._handle = 0
        self._ready = threading.Event()
        self._thread = None
        self._closed = False
        self._start_lock = threading.Lock()

    def current(self) -> int | None:
        with self._start_lock:
            if self._closed:
                return None
            if self._thread is None:
                self._thread = threading.Thread(
                    target=self._watch, name="axiom-windows-session", daemon=True
                )
                self._thread.start()
        return self._generation if self._ready.wait(2) and self._handle else None

    def _watch(self) -> None:
        gui = self._gui
        handle = atom = 0
        subscribed = False
        class_name = "AXIOMDesktopSessionNotifications"

        def receive(hwnd, message, wparam, lparam):
            if message == _SESSION_CHANGE:
                self._generation += 1
                return 0
            if message == _WM_CLOSE:
                gui.PostQuitMessage(0)
                return 0
            return gui.DefWindowProc(hwnd, message, wparam, lparam)

        try:
            module = self._api.GetModuleHandle(None)
            window_class = gui.WNDCLASS()
            window_class.hInstance = module
            window_class.lpszClassName = class_name
            window_class.lpfnWndProc = receive
            atom = gui.RegisterClass(window_class)
            handle = gui.CreateWindowEx(0, atom, "", 0, 0, 0, 0, 0, 0, 0, module, None)
            self._services.WTSRegisterSessionNotification(
                handle, self._services.NOTIFY_FOR_THIS_SESSION
            )
            subscribed = True
            self._handle = handle
            self._ready.set()
            if not self._closed:
                gui.PumpMessages()
        except Exception:
            logging.getLogger(__name__).exception("Windows session notifications are unavailable.")
        finally:
            self._handle = 0
            self._ready.set()
            if subscribed:
                with suppress(gui.error):
                    self._services.WTSUnRegisterSessionNotification(handle)
            if handle:
                with suppress(gui.error):
                    gui.DestroyWindow(handle)
            if atom:
                with suppress(gui.error):
                    gui.UnregisterClass(class_name, module)

    def close(self) -> None:
        self._closed = True
        if self._handle:
            try:
                self._gui.PostMessage(self._handle, _WM_CLOSE, 0, 0)
            except self._gui.error:
                pass
        if self._thread is not None:
            self._thread.join(2)


class _GuiThreadInfo(ctypes.Structure):
    _fields_ = [
        ("size", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("active", wintypes.HWND),
        ("focus", wintypes.HWND),
        ("capture", wintypes.HWND),
        ("menu_owner", wintypes.HWND),
        ("move_size", wintypes.HWND),
        ("caret", wintypes.HWND),
        ("caret_rect", wintypes.RECT),
    ]


class WindowsDesktop:
    def __init__(self, stock):
        import psutil
        import win32api
        import win32con
        import win32gui
        import win32process
        import win32ts
        from windows_mcp import uia
        from windows_mcp.desktop.control import ControlBlocked, get_controller
        from windows_mcp.desktop.control_context import current_token
        from windows_mcp.desktop.control_win32 import _interactive_desktop

        self.psutil, self.api, self.gui, self.process, self.uia = (
            psutil,
            win32api,
            win32gui,
            win32process,
            uia,
        )
        self._controller = get_controller()
        self.con = win32con
        self._control_blocked = ControlBlocked
        self._control_token = current_token
        self._interactive_desktop = _interactive_desktop
        self._stock = stock
        self._session = _SessionNotifications(win32gui, win32api, win32ts)
        user = ctypes.WinDLL("user32", use_last_error=True)
        self._gui_thread = user.GetGUIThreadInfo
        self._gui_thread.argtypes = [wintypes.DWORD, ctypes.POINTER(_GuiThreadInfo)]
        self._gui_thread.restype = wintypes.BOOL
        self._send_message = user.SendMessageTimeoutW
        self._send_message.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
            wintypes.UINT,
            wintypes.UINT,
            ctypes.POINTER(ctypes.c_size_t),
        ]
        self._send_message.restype = wintypes.LPARAM
        self._package_family = ctypes.WinDLL("kernel32").GetPackageFamilyName
        self._package_family.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.UINT),
            wintypes.LPWSTR,
        ]
        self._package_family.restype = wintypes.LONG

    def session_stamp(self) -> int | None:
        epoch = self._session.current()
        if epoch is None or not self._interactive_desktop() or self._session.current() != epoch:
            return None
        return epoch

    def close(self) -> None:
        self._session.close()

    def foreground(self) -> int:
        return self.gui.GetForegroundWindow()

    def window(self, handle: int) -> Window | None:
        try:
            if not self.gui.IsWindowVisible(handle):
                return None
            title = " ".join(self.gui.GetWindowText(handle).split())
            if not title:
                return None
            _, pid = self.process.GetWindowThreadProcessId(handle)
            process = self.psutil.Process(pid)
            with process.oneshot():
                return Window(
                    handle,
                    pid,
                    int(process.create_time() * 1_000_000),
                    process.exe(),
                    title,
                    self.gui.GetClassName(handle),
                    self.gui.GetWindowRect(handle),
                    self.gui.IsIconic(handle),
                )
        except (self.gui.error, self.psutil.Error, OSError, OverflowError):
            return None

    def windows(self, foreground: int) -> list[Window]:
        handles = []
        self.gui.EnumWindows(lambda handle, _: handles.append(handle) or True, None)
        handles.sort(key=lambda handle: handle != foreground)
        windows = []
        for handle in handles:
            window = self.window(handle)
            if window:
                windows.append(window)
            if len(windows) == 16:
                break
        return windows

    def is_notepad(self, window: Window) -> bool:
        if window.class_name.casefold() != "notepad" or window.app.casefold() != "notepad.exe":
            return False
        image = PureWindowsPath(window.image)
        system = PureWindowsPath(os.environ["SystemRoot"])
        if image in {system / "System32" / "notepad.exe", system / "SysWOW64" / "notepad.exe"}:
            return True
        family = ctypes.create_unicode_buffer(256)
        length = wintypes.UINT(len(family))
        try:
            process = self.api.OpenProcess(0x1000, False, window.pid)
        except self.gui.error:
            return False
        try:
            status = self._package_family(int(process), ctypes.byref(length), family)
        finally:
            process.Close()
        return status == 0 and family.value.casefold() == _NOTEPAD_PACKAGE

    def editor(self, window: Window) -> Editor:
        candidates = []

        def find(handle, _):
            if self.gui.IsWindowVisible(handle) and self.gui.IsWindowEnabled(handle):
                control = self.gui.GetClassName(handle)
                if control in EDITOR_CLASSES:
                    candidates.append((handle, control))
            return True

        try:
            if not self.gui.IsWindowEnabled(window.handle):
                raise DesktopError("Dismiss Notepad's open dialog before reviewing input.")
            self.gui.EnumChildWindows(window.handle, find, None)
            if len(candidates) != 1:
                raise DesktopError("Windows could not identify one visible Notepad editor.")
            handle, control = candidates[0]
            if self.process.GetWindowThreadProcessId(handle)[1] != window.pid:
                raise DesktopError("The Notepad editor changed.")
            tab = self._selected_tab(window.handle) if control == "RichEditD2DPT" else ()
        except DesktopError:
            raise
        except Exception as exc:
            raise DesktopError("Windows could not identify the Notepad editor.") from exc
        return Editor(handle, control, tab)

    def _selected_tab(self, handle: int) -> tuple[int, ...]:
        uia = self.uia
        root = uia.ControlFromHandle(handle)
        condition = uia.CreatePropertyCondition(
            uia.PropertyId.ControlTypeProperty, uia.ControlType.TabItemControl
        )
        selected = [
            tuple(tab.GetRuntimeId())
            for tab in root.FindAll(uia.TreeScope.TreeScope_Descendants, condition)
            if tab.GetPropertyValue(uia.PropertyId.SelectionItemIsSelectedProperty)
        ]
        if len(selected) != 1 or not selected[0]:
            raise DesktopError("Windows could not identify the selected Notepad tab.")
        return selected[0]

    def _foreground_editor(self, window: int, editor: int) -> bool:
        state = _GuiThreadInfo(size=ctypes.sizeof(_GuiThreadInfo))
        return bool(
            self.foreground() == window
            and self._gui_thread(0, ctypes.byref(state))
            and state.active == window
            and state.focus == editor
            and self.foreground() == window
        )

    def handoff_ready(self, window: int, editor: int) -> bool:
        return self.control_state() == "ready"

    def control_state(self) -> str:
        return self._controller.status()["state"]

    def physical_input_stamp(self) -> float:
        # The pinned controller updates this in its input hooks, including between leases.
        return self._controller._last_physical_event

    def checkpoint(self) -> None:
        if self._control_token.get() is None:
            raise DesktopError("Windows control has not been acquired.")
        self._controller.checkpoint_current()

    def activate(self, stock, handle: int) -> None:
        self.checkpoint()
        try:
            if self.foreground() != handle or self.gui.IsIconic(handle):
                stock.bring_window_to_top(handle)
            deadline = time.monotonic() + 1.0
            while self.foreground() != handle or self.gui.IsIconic(handle):
                self.checkpoint()
                if time.monotonic() >= deadline:
                    raise DesktopError("Windows could not focus the selected window.")
                time.sleep(0.05)
        except self.gui.error as exc:
            raise DesktopError("Windows could not focus the selected window.") from exc

    def focus_editor(self, window: int, editor: int) -> bool:
        self.activate(self._stock(), window)
        if not self._foreground_editor(window, editor):
            self.checkpoint()
            control = self.uia.ControlFromHandle(editor)
            if control:
                control.SetFocus()
        return self.focused(window, editor)

    def change_window(self, stock, window: Window, mode: str, args: dict, check) -> dict:
        """Apply window operations to the bound HWND on the UIA thread."""
        hwnd = window.handle

        def observe() -> Window:
            current = self.window(hwnd)
            if (
                current is None
                or current.process_identity != window.process_identity
                or current.class_name != window.class_name
                or current.bounds is None
            ):
                raise DesktopError("Windows could not re-identify the selected app window.")
            return current

        current = observe()
        check()
        expected = None
        if mode == "switch":
            self.activate(stock, hwnd)
        else:
            if current.minimized or self.gui.GetWindowPlacement(hwnd)[1] == self.con.SW_SHOWMAXIMIZED:
                self.gui.ShowWindow(hwnd, self.con.SW_SHOWNORMAL)
                current = observe()
            left, top, right, bottom = current.bounds
            x, y = args.get("window_loc") or (left, top)
            width, height = args.get("window_size") or (right - left, bottom - top)
            expected = (x, y, x + width, y + height)
            check()
            self.gui.SetWindowPos(
                hwnd, 0, x, y, width, height,
                self.con.SWP_NOACTIVATE | self.con.SWP_NOZORDER | self.con.SWP_ASYNCWINDOWPOS,
            )
            deadline = time.monotonic() + 1.0
            while True:
                current = observe()
                if not current.minimized and all(
                    abs(actual - requested) <= 12
                    for actual, requested in zip(current.bounds, expected, strict=True)
                ):
                    break
                self.checkpoint()
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.05)
        current = observe()
        foreground = self.foreground() == hwnd
        evidence = {
            "app": current.app,
            "title": current.title[:160],
            "bounds": list(current.bounds),
            "foreground": foreground,
            "minimized": current.minimized,
        }
        if expected is None:
            verified = foreground and not current.minimized
            reason = "Windows did not confirm the selected window in the foreground."
        else:
            verified = not current.minimized and all(
                abs(actual - requested) <= 12
                for actual, requested in zip(current.bounds, expected, strict=True)
            )
            evidence["requested_bounds"] = list(expected)
            reason = "Windows reported different bounds after placing the selected window."
        return {**evidence, "verified": verified, **({} if verified else {"reason": reason})}

    def cursor(self) -> tuple[int, int]:
        return self.gui.GetCursorPos()

    def browser_address(self, window: Window) -> str | None:
        """Read browser chrome for the exact foreground HWND."""
        browser_ids = {
            "chrome.exe": "addressEditBox",
            "msedge.exe": "addressEditBox",
            "firefox.exe": "urlbar-input",
        }
        automation_id = browser_ids.get(window.app.casefold())
        if automation_id is None or window.handle != self.foreground():
            return None
        try:
            root = self.uia.ControlFromHandle(window.handle)
            control = root.EditControl(AutomationId=automation_id, searchDepth=8)
            if not control.Exists(maxSearchSeconds=0):
                control = root.EditControl(Name="Address and search bar", searchDepth=8)
                if not control.Exists(maxSearchSeconds=0):
                    return None
            value = control.GetValuePattern().Value.strip()
            if not value:
                return None
            parsed = urlsplit(value if "://" in value else "//" + value)
            if parsed.scheme in {"", "http", "https"} and parsed.hostname and not any(
                char.isspace() for char in parsed.netloc
            ):
                return value
        except Exception:
            return None
        return None

    def input_target(
        self, point: tuple[int, int] | None, *, include_text: bool = False
    ) -> InputTarget:
        try:
            if point is None:
                root = self.foreground()
                state = _GuiThreadInfo(size=ctypes.sizeof(_GuiThreadInfo))
                handle = state.focus if self._gui_thread(0, ctypes.byref(state)) else None
                handle = handle or root
            else:
                handle = self.gui.WindowFromPoint(point)
                root = self.gui.GetAncestor(handle, 2) or handle  # GA_ROOT
            if not root or not handle:
                raise DesktopError("Windows could not identify the input target.")
            _, pid = self.process.GetWindowThreadProcessId(root)
            name = self.gui.GetWindowText(root) or self.gui.GetClassName(root)
            control_id, label, text = (), "", ()
            try:
                control = (
                    self.uia.GetFocusedControl()
                    if point is None
                    else self.uia.ControlFromPoint(*point)
                )
                if control:
                    label = control.Name or control.ControlTypeName
                    control_id = (
                        tuple(control.GetRuntimeId()),
                        control.ControlTypeName,
                        control.Name,
                        control.ProcessId,
                    )
                    if include_text and not control.IsPassword:
                        text = (control.Name,)
                        value = control.GetPattern(self.uia.PatternId.ValuePattern)
                        if value and isinstance(value.Value, str):
                            text += (value.Value,)
            except Exception:
                pass  # Some native surfaces expose only a window handle.
            identity = (
                handle,
                self.gui.GetClassName(handle),
                pid,
                self.psutil.Process(pid).create_time(),
                control_id,
            )
            return InputTarget(root, identity, " ".join(f"{name} {label}".split())[:160], text)
        except (self.gui.error, self.psutil.Error, OSError) as exc:
            raise DesktopError("The Windows input target could not be checked.") from exc

    def action_resource(
        self, stock, operation: str, args: dict, window: Window | None
    ) -> tuple | None:
        mode = args.get("mode", "launch")
        if operation == "App" and mode == "launch":
            from thefuzz import process

            apps = stock.get_apps_from_start_menu()
            requested = args.get("name") or ""
            if requested in apps:
                return ("launch", apps[requested], requested)
            candidates = [
                name
                for name, app_id in apps.items()
                if len(requested) >= 3 and requested.casefold() in app_id.casefold()
            ]
            if len(candidates) == 1:
                name = candidates[0]
                return ("launch", apps[name], name)
            matched = process.extractOne(requested, apps.keys(), score_cutoff=70)
            if not matched:
                raise DesktopError("Choose an installed Windows app by its Start Menu name.")
            name = matched[0]
            return ("launch", apps[name], name)
        if operation == "App" and mode == "launch_executable":
            path = Path(args.get("executable") or "").resolve(strict=True)
            return ("executable", path.stat().st_mtime_ns, str(path))
        if operation == "App" and mode == "resize":
            return tuple(
                (
                    display.device_name,
                    display.effective_dpi,
                    *(
                        (rect.left, rect.top, rect.right, rect.bottom) if rect else None
                        for rect in (display.rect, display.work_rect)
                    ),
                )
                for display in stock.get_displays()
            )
        if operation == "Process" and mode == "kill":
            pid, name = args.get("pid"), args.get("name")
            try:
                processes = (
                    [self.psutil.Process(pid)]
                    if pid is not None
                    else [
                        item
                        for item in self.psutil.process_iter(["name"])
                        if name and (item.info["name"] or "").casefold() == name.casefold()
                    ]
                )
                if not processes:
                    raise DesktopError("The requested Windows process is unavailable.")
                return tuple(sorted((p.pid, p.create_time(), p.name()) for p in processes))
            except self.psutil.Error as exc:
                raise DesktopError("The requested Windows process could not be checked.") from exc
        if operation == "FileSystem":
            from platformdirs import user_desktop_dir

            paths = []
            for key in ("path", "destination"):
                if value := args.get(key):
                    path = (Path(user_desktop_dir()) / value).resolve()
                    try:
                        stat = path.stat()
                        stamp = (stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size)
                    except FileNotFoundError:
                        stamp = None
                    paths.append((str(path), stamp))
            return tuple(paths)
        return None

    def focused(self, window: int, editor: int) -> bool:
        if self._control_token.get() is None:
            return False
        try:
            self._controller.checkpoint_current()
        except self._control_blocked:
            return False
        return self._foreground_editor(window, editor)

    def _send(self, handle: int, message: int, value: int, buffer) -> None:
        result = ctypes.c_size_t()
        if not self._send_message(
            handle,
            message,
            value,
            ctypes.addressof(buffer),
            _SEND_FLAGS,
            750,
            ctypes.byref(result),
        ):
            raise OSError("The Notepad editor did not answer the Windows message.")

    def read(self, handle: int) -> str:
        buffer = ctypes.create_unicode_buffer(2 * MAX_INPUT_LENGTH + 2)
        self._send(handle, _WM_GETTEXT, len(buffer), buffer)
        return buffer.value

    def insert(self, window: int, editor: int, text: str, epoch: int, expires_at: float) -> None:
        buffer = ctypes.create_unicode_buffer(text.replace("\n", "\r\n"))
        if (
            self.session_stamp() != epoch
            or not self.focused(window, editor)
            or time.monotonic() >= expires_at
        ):
            raise DesktopError("Windows control or foreground focus changed before input.")
        self._send(editor, _EM_REPLACESEL, 1, buffer)
        self._controller.record_step_current()

    def launch_notepad(self) -> None:
        executable = Path(os.environ["SystemRoot"]) / "System32" / "notepad.exe"
        self.checkpoint()
        subprocess.Popen([str(executable)], close_fds=True)

    def new_notepad_tab(self, window: Window) -> bool:
        self.activate(self._stock(), window.handle)
        current = self.window(window.handle)
        if (
            current is None
            or current.process_identity != window.process_identity
            or current.title != window.title
            or not self.is_notepad(current)
        ):
            raise DesktopError("The Notepad window changed before creating a scratch tab.")
        uia = self.uia
        root = uia.ControlFromHandle(window.handle)
        buttons = root.FindAll(
            uia.TreeScope.TreeScope_Descendants,
            uia.CreatePropertyCondition(
                uia.PropertyId.ControlTypeProperty,
                uia.ControlType.ButtonControl,
            ),
        )
        candidates = [button for button in buttons if button.Name == "Add New Tab"]
        if len(candidates) != 1:
            return False
        pattern = candidates[0].GetInvokePattern()
        if pattern is None:
            return False
        self.checkpoint()
        if self.foreground() != window.handle:
            raise DesktopError("Notepad lost focus before opening the scratch tab.")
        pattern.Invoke()
        self._controller.record_step_current()
        return True

    def capture(self, handle: int) -> bytes:
        from PIL import ImageGrab

        _, _, width, height = self.gui.GetClientRect(handle)
        if not 0 < width * height <= 16_000_000:
            raise DesktopError("The selected window is too large to capture.")
        with ImageGrab.grab(window=handle) as source:
            image = source.convert("RGB")
            image.thumbnail((1280, 960))
            with io.BytesIO() as output:
                image.save(output, format="PNG")
                return output.getvalue()


def register_desktop_tools(server, guard: DesktopGuard, run_on_host) -> None:
    @server.tool(name=OBSERVE_WINDOWS)
    async def observe_windows() -> dict:
        """List visible Windows app windows with their current IDs and foreground state."""
        return await run_on_host(guard.observe)

    @server.tool(name=CAPTURE_WINDOW)
    async def capture_window(window_id: str) -> ToolResult:
        title, png = await run_on_host(guard.capture, window_id)
        return ToolResult(
            content=[Image(data=png, format="png").to_image_content()],
            structured_content={"window_id": window_id, "window_title": title},
        )

    @server.tool(name=REVIEW_NOTEPAD)
    async def review_notepad(window_id: str, text: str, target_token: str | None = None) -> dict:
        try:
            if target_token is not None:
                return await run_on_host(guard.handoff, window_id, text, target_token)
            return await run_on_host(guard.review, window_id, text)
        except DesktopError as exc:
            return {"status": "unavailable", "reason": str(exc)}

    @server.tool(name=CANCEL_NOTEPAD)
    async def cancel_notepad(target_token: str) -> dict:
        guard.cancel(target_token)
        return {"status": "recorded"}

    @server.tool(name=INSPECT_NOTEPAD)
    async def inspect_notepad(window_id: str, expected_text: str) -> dict:
        """Compare the selected Notepad document with the exact earlier reviewed text."""
        return await run_on_host(guard.inspect, window_id, expected_text)

    @server.tool(name=OPEN_NOTEPAD_HOST)
    async def open_notepad(desktop_stamp: str | None = None) -> dict:
        try:
            if desktop_stamp is None:
                return await run_on_host(guard.open_notepad)
            return await run_on_host(checked, desktop_stamp, guard.open_notepad)
        except DesktopError as exc:
            return {"status": "unavailable", "reason": str(exc)}

    @server.tool(name=INSERT_NOTEPAD)
    async def insert_notepad(
        window_id: str, text: str, target_token: str, desktop_stamp: str | None = None
    ) -> dict:
        try:
            if desktop_stamp is None:
                return await run_on_host(guard.insert, window_id, text, target_token)
            return await run_on_host(checked, desktop_stamp, guard.insert, window_id, text, target_token)
        except DesktopError as exc:
            return {"status": "unavailable", "reason": str(exc)}

    def checked(stamp, operation, *args):
        guard.check_control_stamp(stamp)
        return operation(*args)


def main() -> None:
    from windows_mcp import __main__ as upstream
    from windows_mcp.desktop import control
    from windows_mcp.infrastructure import run_uia_affine
    from windows_mcp.tools.control_notifications import ControlToolGate

    class DesktopToolGate(ControlToolGate):
        async def on_call_tool(self, context, call_next):
            return await actions.route_tool(context, call_next, super().on_call_tool)

    class DesktopControlCoordinator(control.ControlCoordinator):
        def end_call(self, token: int) -> None:
            super().end_call(token)
            with self._lock:
                if not self._active_calls:
                    self._lease_until = 0.0
            self.status()

    async def run_on_host(operation, *args):
        return await run_uia_affine(copy_context().run, operation, *args)

    # The pinned CLI applies its auth, loopback Host check and desktop control gate.
    control._controller = DesktopControlCoordinator()
    server = upstream._build_mcp()
    index, gate = next(
        (index, item)
        for index, item in enumerate(server.middleware)
        if isinstance(item, ControlToolGate)
    )
    server.middleware[index] = DesktopToolGate(gate.controller, gate.notifier)
    desktop = WindowsDesktop(lambda: upstream.desktop)
    guard = DesktopGuard(desktop)
    actions = WindowsActionHost(server, guard, lambda: upstream.desktop, run_on_host)
    actions.register()
    register_desktop_tools(server, guard, run_on_host)
    try:
        upstream.main(args=[*sys.argv[1:], "--tools", ",".join(sorted(WINDOWS_TOOLS))])
    finally:
        desktop.close()


if __name__ == "__main__":
    main()
