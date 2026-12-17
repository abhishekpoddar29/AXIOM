"""Lightweight local supervisor and native Windows Startup Tray host for AXIOM.

Design principles (Phase 7.6):
- Zero heavy third-party GUI dependencies (pure Win32 ctypes Shell_NotifyIconW on Windows).
- Supervises at most one local AXIOM process with clean graceful shutdown.
- Never invents a second runtime, database writer, or API daemon.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path
from typing import Literal

from axiom.config import Settings

HealthState = Literal["healthy", "starting", "unhealthy", "stopped"]

_STARTUP_SCRIPT_NAME = "AXIOM Tray.cmd"


def _loopback_host(host: str) -> str:
    return "127.0.0.1" if host in {"0.0.0.0", "::", ""} else host


def default_startup_dir() -> Path:
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    return Path.home() / "AppData" / "Roaming" / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


class AxiomSupervisor:
    """Supervise a single local AXIOM server process and its Windows Startup entry."""

    def __init__(
        self,
        settings: Settings,
        *,
        python_exe: str | None = None,
        startup_dir: Path | None = None,
    ) -> None:
        self.settings = settings
        self.python_exe = python_exe or sys.executable
        self.startup_dir = startup_dir or default_startup_dir()
        self._proc: subprocess.Popen[bytes] | None = None

    @property
    def url(self) -> str:
        return f"http://{_loopback_host(self.settings.host)}:{self.settings.port}"

    @property
    def is_managed_running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def health(self, timeout: float = 1.5) -> HealthState:
        """Probe AXIOM's local /healthz endpoint without side effects."""
        try:
            req = urllib.request.Request(f"{self.url}/healthz", method="GET")
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                if resp.status == 200 and data.get("status") == "ok":
                    return "healthy"
                return "unhealthy"
        except urllib.error.HTTPError:
            return "unhealthy"
        except (OSError, ValueError):
            return "starting" if self.is_managed_running else "stopped"

    def start(self) -> bool:
        """Launch AXIOM if neither our child nor an existing loopback instance is running."""
        if self.is_managed_running:
            return False
        if self.health(timeout=0.6) == "healthy":
            # Avoid spawning a duplicate server against the same data directory.
            return False
        cmd = [
            self.python_exe,
            "-m",
            "axiom",
            "serve",
            "--config",
            str(self.settings.config_path),
        ]
        kwargs: dict = {
            "cwd": str(self.settings.config_path.parent),
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        if os.name == "nt":
            creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(
                subprocess, "CREATE_NO_WINDOW", 0
            )
            kwargs["creationflags"] = creationflags
        self._proc = subprocess.Popen(cmd, **kwargs)
        return True

    def stop(self, timeout: float = 8.0) -> bool:
        """Gracefully stop the managed AXIOM process tree so SQLite checkpoints flush cleanly."""
        proc = self._proc
        if proc is None:
            return False
        if proc.poll() is None:
            try:
                if os.name == "nt" and hasattr(signal, "CTRL_BREAK_EVENT"):
                    proc.send_signal(signal.CTRL_BREAK_EVENT)
                else:
                    proc.terminate()
                proc.wait(timeout=timeout)
            except (OSError, subprocess.TimeoutExpired):
                if os.name == "nt":
                    # On Windows with uv, .venv\Scripts\python.exe is a shim that spawns a
                    # child python.exe. Kill the entire process tree so port 7860 never leaks.
                    subprocess.run(
                        ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        check=False,
                    )
                    try:
                        proc.wait(timeout=3.0)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=3.0)
                else:
                    proc.terminate()
                    try:
                        proc.wait(timeout=3.0)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=3.0)
        elif os.name == "nt":
            # Ensure no shim grandchild survives even if the launcher exited first.
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        self._proc = None
        return True

    def restart(self) -> bool:
        self.stop()
        return self.start()

    def open_browser(self) -> bool:
        return bool(webbrowser.open(self.url))

    def startup_script_path(self) -> Path:
        return self.startup_dir / _STARTUP_SCRIPT_NAME

    def is_startup_enabled(self) -> bool:
        return self.startup_script_path().is_file()

    def install_startup(self) -> Path:
        """Install a reversible Windows Startup folder launcher for AXIOM Tray."""
        target = self.startup_script_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        work_dir = str(self.settings.config_path.parent)
        config_path = str(self.settings.config_path)
        pythonw = Path(self.python_exe).with_name("pythonw.exe")
        launcher = str(pythonw if pythonw.is_file() else Path(self.python_exe))
        script = (
            "@echo off\r\n"
            f'cd /d "{work_dir}"\r\n'
            f'start "" "{launcher}" -m axiom tray --config "{config_path}"\r\n'
        )
        target.write_text(script, encoding="utf-8")
        return target

    def remove_startup(self) -> bool:
        target = self.startup_script_path()
        if target.exists():
            target.unlink()
            return True
        return False


def _run_headless_loop(supervisor: AxiomSupervisor, *, auto_start: bool) -> int:
    running = True

    def _handle_stop(_signum, _frame) -> None:
        nonlocal running
        running = False

    signal.signal(signal.SIGINT, _handle_stop)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_stop)

    if auto_start:
        supervisor.start()
    print(f"AXIOM supervisor active for {supervisor.url} (Ctrl+C to stop).", flush=True)
    try:
        while running:
            time.sleep(0.5)
    finally:
        supervisor.stop()
    return 0


def _run_win32_tray(supervisor: AxiomSupervisor, *, auto_start: bool) -> int:
    """Native Win32 notification area icon using ctypes only (zero extra packages)."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    shell32 = ctypes.windll.shell32
    kernel32 = ctypes.windll.kernel32

    WM_USER = 0x0400
    WM_TRAY = WM_USER + 20
    WM_DESTROY = 0x0002
    WM_COMMAND = 0x0111
    WM_LBUTTONUP = 0x0202
    WM_RBUTTONUP = 0x0205

    NIM_ADD = 0x00000000
    NIM_DELETE = 0x00000002
    NIF_MESSAGE = 0x00000001
    NIF_ICON = 0x00000002
    NIF_TIP = 0x00000004

    MF_STRING = 0x00000000
    MF_GRAYED = 0x00000001
    MF_SEPARATOR = 0x00000800
    MF_CHECKED = 0x00000008
    TPM_LEFTALIGN = 0x0000
    TPM_BOTTOMALIGN = 0x0020
    IDI_APPLICATION = 32512

    CMD_OPEN = 1001
    CMD_START = 1002
    CMD_STOP = 1003
    CMD_RESTART = 1004
    CMD_STARTUP = 1005
    CMD_EXIT = 1006

    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [
            ("style", wintypes.UINT),
            ("lpfnWndProc", WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HICON),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
        ]

    class NOTIFYICONDATAW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("hWnd", wintypes.HWND),
            ("uID", wintypes.UINT),
            ("uFlags", wintypes.UINT),
            ("uCallbackMessage", wintypes.UINT),
            ("hIcon", wintypes.HICON),
            ("szTip", wintypes.WCHAR * 128),
        ]

    user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.DefWindowProcW.restype = LRESULT

    def _show_menu(hwnd: int) -> None:
        menu = user32.CreatePopupMenu()
        state = supervisor.health(timeout=0.5).upper()
        startup_flag = MF_CHECKED if supervisor.is_startup_enabled() else 0
        user32.AppendMenuW(menu, MF_STRING, CMD_OPEN, f"Open AXIOM ({supervisor.url})")
        user32.AppendMenuW(menu, MF_STRING | MF_GRAYED, 0, f"Status: {state}")
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(menu, MF_STRING, CMD_START, "Start AXIOM")
        user32.AppendMenuW(menu, MF_STRING, CMD_STOP, "Stop AXIOM")
        user32.AppendMenuW(menu, MF_STRING, CMD_RESTART, "Restart AXIOM")
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(menu, MF_STRING | startup_flag, CMD_STARTUP, "Start with Windows")
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(menu, MF_STRING, CMD_EXIT, "Exit Tray & Stop AXIOM")

        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        user32.SetForegroundWindow(hwnd)
        user32.TrackPopupMenu(menu, TPM_LEFTALIGN | TPM_BOTTOMALIGN, pt.x, pt.y, 0, hwnd, None)
        user32.DestroyMenu(menu)

    def _wnd_proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        if msg == WM_TRAY:
            event = lparam & 0xFFFF
            if event == WM_LBUTTONUP:
                supervisor.open_browser()
            elif event == WM_RBUTTONUP:
                _show_menu(hwnd)
            return 0
        if msg == WM_COMMAND:
            cmd = wparam & 0xFFFF
            if cmd == CMD_OPEN:
                supervisor.open_browser()
            elif cmd == CMD_START:
                supervisor.start()
            elif cmd == CMD_STOP:
                supervisor.stop()
            elif cmd == CMD_RESTART:
                supervisor.restart()
            elif cmd == CMD_STARTUP:
                if supervisor.is_startup_enabled():
                    supervisor.remove_startup()
                else:
                    supervisor.install_startup()
            elif cmd == CMD_EXIT:
                supervisor.stop()
                user32.DestroyWindow(hwnd)
            return 0
        if msg == WM_DESTROY:
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    wndproc = WNDPROC(_wnd_proc)
    hinstance = kernel32.GetModuleHandleW(None)
    class_name = f"AxiomTrayWindow_{os.getpid()}"
    wc = WNDCLASSW()
    wc.lpfnWndProc = wndproc
    wc.hInstance = hinstance
    wc.lpszClassName = class_name
    user32.RegisterClassW(ctypes.byref(wc))

    hwnd = user32.CreateWindowExW(
        0, class_name, "AXIOM Tray", 0, 0, 0, 0, 0, None, None, hinstance, None
    )
    if not hwnd:
        return _run_headless_loop(supervisor, auto_start=auto_start)

    nid = NOTIFYICONDATAW()
    nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
    nid.hWnd = hwnd
    nid.uID = 1
    nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
    nid.uCallbackMessage = WM_TRAY
    nid.hIcon = user32.LoadIconW(None, IDI_APPLICATION)
    nid.szTip = f"AXIOM · {supervisor.url}"
    shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid))

    if auto_start:
        supervisor.start()

    msg = wintypes.MSG()
    try:
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
    finally:
        shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
        supervisor.stop()
    return 0


def run_desktop_host(
    settings: Settings,
    *,
    auto_start: bool = True,
    headless: bool = False,
) -> int:
    supervisor = AxiomSupervisor(settings)
    if headless or os.name != "nt":
        return _run_headless_loop(supervisor, auto_start=auto_start)
    return _run_win32_tray(supervisor, auto_start=auto_start)
