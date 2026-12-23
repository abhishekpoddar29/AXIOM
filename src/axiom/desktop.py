"""The window identity and guarded input shared by the Windows host and AXIOM."""

from __future__ import annotations

import hmac
import json
import re
import secrets
import threading
import time
from dataclasses import dataclass
from itertools import pairwise
from pathlib import PureWindowsPath

from axiom.windows_tools import UPSTREAM_WINDOWS_TOOLS, WINDOWS_ACTION_TOOLS

OBSERVE_WINDOWS = "ObserveWindows"
CAPTURE_WINDOW = "CaptureWindow"
REVIEW_NOTEPAD = "ReviewNotepad"
INSERT_NOTEPAD = "InsertNotepad"
CANCEL_NOTEPAD = "CancelNotepad"
OPEN_NOTEPAD_HOST = "OpenNotepad"
INSPECT_NOTEPAD = "InspectNotepad"
INSPECT_NOTEPAD_TOOL = "inspect_notepad_text"
OPEN_NOTEPAD = "open_notepad"
TYPE_NOTEPAD = "type_notepad_text"
_NOTEPAD_INTERNAL = frozenset(
    {
        CAPTURE_WINDOW,
        REVIEW_NOTEPAD,
        INSERT_NOTEPAD,
        CANCEL_NOTEPAD,
        OPEN_NOTEPAD_HOST,
    }
)
WINDOWS_INTERNAL_TOOLS = _NOTEPAD_INTERNAL | WINDOWS_ACTION_TOOLS
WINDOWS_CONNECTION_TOOLS = ("ControlStatus", "DisplayInventory")
WINDOWS_DESKTOP_TOOLS = tuple(
    sorted(
        (*WINDOWS_CONNECTION_TOOLS, OBSERVE_WINDOWS, CAPTURE_WINDOW, REVIEW_NOTEPAD, INSERT_NOTEPAD)
    )
)
WINDOWS_RECOVERY_TOOLS = tuple(
    sorted(
        _NOTEPAD_INTERNAL
        | {
            OBSERVE_WINDOWS,
            INSPECT_NOTEPAD,
            *WINDOWS_CONNECTION_TOOLS,
        }
    )
)
WINDOWS_TOOLS = frozenset(WINDOWS_RECOVERY_TOOLS) | UPSTREAM_WINDOWS_TOOLS | WINDOWS_ACTION_TOOLS
WINDOW_SCREENSHOT = "capture_window_screenshot"
HANDOFF_SECONDS = 25
DISPATCH_SECONDS = 5
MAX_INPUT_LENGTH = 4096
EDITOR_CLASSES = frozenset({"Edit", "RichEditD2DPT"})
WINDOW_ID = re.compile(r"[1-9a-f][0-9a-f]{0,15}\.[0-9a-f]{64}")
TARGET_TOKEN = re.compile(r"[0-9a-f]{32}\.[0-9a-f]{64}")
DESKTOP_PROMPT = (
    "\nUse ObserveWindows to identify the user-requested Windows window. Use the current "
    "window ID for a screenshot or approved literal text in a blank Notepad editor. "
    "Window screenshots require foreground focus. Use open_notepad if the user requests opening "
    "Notepad. After approval, ask the user to leave the desktop idle. AXIOM restores and verifies "
    "the reviewed editor before writing. If input is uncertain, observe the current window and use InspectNotepad "
    "to compare its contents with the exact reviewed text. A retry requires a blank editor and "
    "fresh approval. Report only observed outcomes."
)


class DesktopError(ValueError):
    """The requested window or editor could not be verified."""


def document_text(value: str) -> str:
    return value.replace("\r\n", "\n").replace("\r", "\n")


def input_text(value: str) -> str:
    if not isinstance(value, str):
        raise DesktopError("Notepad input needs printable text.")
    value = document_text(value)
    if (
        not 1 <= len(value) <= MAX_INPUT_LENGTH
        or not value.strip()
        or not all(char == "\n" or char.isprintable() for char in value)
    ):
        raise DesktopError(
            f"Use printable text with line breaks and at most {MAX_INPUT_LENGTH} characters."
        )
    return value


def window_id(value: str) -> str:
    if not isinstance(value, str) or not WINDOW_ID.fullmatch(value):
        raise DesktopError("Choose a window ID from the current Windows observation.")
    return value


@dataclass(frozen=True)
class Window:
    handle: int
    pid: int
    started: int
    image: str
    title: str
    class_name: str
    bounds: tuple[int, int, int, int] | None = None
    minimized: bool = False

    @property
    def process_identity(self) -> tuple[int, int, str]:
        return self.pid, self.started, self.image

    @property
    def app(self) -> str:
        return PureWindowsPath(self.image).name

    @property
    def package(self) -> str | None:
        parts = PureWindowsPath(self.image).parts
        return next(
            (
                part.split("_", 1)[0]
                for parent, part in pairwise(parts)
                if parent.casefold() == "windowsapps"
            ),
            None,
        )


@dataclass(frozen=True)
class Editor:
    handle: int
    class_name: str
    tab: tuple[int, ...]


class DesktopGuard:
    """Bind one use of reviewed text to a window, editor and Windows session."""

    def __init__(self, desktop):
        self.desktop = desktop
        self._secret = secrets.token_bytes(32)
        self._retired: set[str] = set()
        self._permit: tuple[str, float] | None = None
        self._lock = threading.Lock()

    def _sign(self, *parts) -> str:
        return hmac.digest(self._secret, json.dumps(parts).encode(), "sha256").hex()

    def _session(self) -> int:
        epoch = self.desktop.session_stamp()
        if epoch is None:
            raise DesktopError("The interactive Windows desktop is locked or unavailable.")
        return epoch

    def _window_id(self, window: Window, epoch: int) -> str:
        stamp = self._sign(
            epoch, window.handle, window.process_identity, window.title, window.class_name
        )
        return f"{window.handle:x}.{stamp}"

    def control_stamp(self) -> str:
        return self._sign(self._session(), self.desktop.physical_input_stamp())

    def check_control_stamp(self, stamp: str | None) -> None:
        if stamp is not None and not hmac.compare_digest(self.control_stamp(), stamp):
            raise DesktopError("Windows control or the session changed during this task.")

    def _window(self, reference: str) -> tuple[Window, int]:
        epoch = self._session()
        handle = int(window_id(reference).split(".", 1)[0], 16)
        window = self.desktop.window(handle)
        if window is None or not hmac.compare_digest(self._window_id(window, epoch), reference):
            raise DesktopError("The observed window changed. Inspect the Windows desktop again.")
        return window, epoch

    def observe(self) -> dict:
        epoch = self._session()
        foreground = self.desktop.foreground()
        windows = [
            {
                "window_id": self._window_id(window, epoch),
                "app": window.app,
                "title": window.title[:160],
                "foreground": window.handle == foreground,
                "minimized": window.minimized,
                **({"bounds": list(window.bounds)} if window.bounds else {}),
                **({"package": package} if (package := window.package) else {}),
            }
            for window in self.desktop.windows(foreground)
        ]
        if self._session() != epoch:
            raise DesktopError("Windows changed sessions during observation.")
        return {"windows": windows}

    def capture(self, reference: str) -> tuple[str, bytes]:
        window, epoch = self._window(reference)
        if self.desktop.foreground() != window.handle:
            raise DesktopError("Bring the selected window to the foreground before capturing it.")
        png = self.desktop.capture(window.handle)
        if self._window(reference) != (window, epoch) or self.desktop.foreground() != window.handle:
            raise DesktopError("The foreground window changed during capture.")
        return window.title[:160], png

    def _notepad_editor(self, reference: str) -> tuple[Window, Editor, int]:
        window, epoch = self._window(reference)
        if not self.desktop.is_notepad(window):
            raise DesktopError("Choose a blank document in Windows Notepad.")
        return window, self.desktop.editor(window), epoch

    def _blank_editor(self, reference: str) -> tuple[Window, Editor, int]:
        window, editor, epoch = self._notepad_editor(reference)
        if window.title.casefold() != "untitled - notepad":
            raise DesktopError("Select an untitled scratch document in Windows Notepad.")
        if self.desktop.read(editor.handle):
            raise DesktopError("The selected Notepad document must be blank.")
        if self._session() != epoch:
            raise DesktopError("The Windows session changed. Inspect and review the editor again.")
        return window, editor, epoch

    def _target(self, reference: str, editor: Editor, text: str, nonce: str) -> str:
        return f"{nonce}.{self._sign(reference, editor.handle, editor.class_name, editor.tab, text, nonce)}"

    def _check_target(self, reference: str, text: str, token: str) -> tuple[Window, Editor, int]:
        window, editor, epoch = self._blank_editor(reference)
        if not TARGET_TOKEN.fullmatch(token) or not hmac.compare_digest(
            self._target(reference, editor, text, token.split(".", 1)[0]), token
        ):
            raise DesktopError("The reviewed Notepad window, editor, or text changed.")
        with self._lock:
            if token in self._retired:
                raise DesktopError("This Notepad review already dispatched input or was stopped.")
        return window, editor, epoch

    def review(self, reference: str, text: str) -> dict:
        text = input_text(text)
        window, editor, _ = self._blank_editor(reference)
        return {
            "target_token": self._target(reference, editor, text, secrets.token_hex(16)),
            "app": "Notepad",
            "window_title": window.title[:160],
            "control": editor.class_name,
        }

    def handoff(self, reference: str, text: str, token: str) -> dict:
        window, editor, epoch = self._check_target(reference, input_text(text), token)
        if self._session() != epoch:
            raise DesktopError("The Windows session changed. Inspect and review the editor again.")
        if not self.desktop.handoff_ready(window.handle, editor.handle):
            return {"status": "waiting"}
        with self._lock:
            if token in self._retired:
                raise DesktopError("This Notepad review already dispatched input or was stopped.")
            now = time.monotonic()
            if self._permit and self._permit[1] > now:
                return {"status": "ready" if self._permit[0] == token else "waiting"}
            self._permit = (token, now + DISPATCH_SECONDS)
        return {"status": "ready"}

    def cancel(self, token: str) -> None:
        if TARGET_TOKEN.fullmatch(token):
            with self._lock:
                self._retired.add(token)
                if self._permit and self._permit[0] == token:
                    self._permit = None

    def inspect(self, reference: str, expected: str) -> dict:
        expected = input_text(expected)
        window, editor, epoch = self._notepad_editor(reference)
        observed = document_text(self.desktop.read(editor.handle))
        if self._window(reference) != (window, epoch) or self.desktop.editor(window) != editor:
            raise DesktopError("The Notepad editor changed while Windows read the document.")
        return {
            "window_title": window.title[:160],
            "content_state": "matches"
            if observed == expected
            else "different"
            if observed
            else "blank",
        }

    def _find_blank(self, epoch: int) -> Window | None:
        matches = []
        for window in self.desktop.windows(self.desktop.foreground()):
            if self.desktop.is_notepad(window):
                try:
                    self._blank_editor(self._window_id(window, epoch))
                except (DesktopError, OSError):
                    continue
                matches.append(window)
        if len(matches) > 1:
            raise DesktopError(
                "Several blank Notepad windows are open. Select one by its observed window ID."
            )
        return matches[0] if matches else None

    def open_notepad(self) -> dict:
        epoch = self._session()
        window = self._find_blank(epoch)
        if window is None:
            if self._session() != epoch:
                raise DesktopError("The Windows session changed before Notepad could open.")
            opened = [
                w
                for w in self.desktop.windows(self.desktop.foreground())
                if self.desktop.is_notepad(w)
            ]
            if len(opened) > 1:
                raise DesktopError("Select a Notepad window before opening a new scratch tab.")
            previous_tab = self.desktop.editor(opened[0]).tab if opened else ()
            created_tab = bool(opened and self.desktop.new_notepad_tab(opened[0]))
            if not created_tab:
                self.desktop.launch_notepad()
            deadline = time.monotonic() + 8
            try:
                while self._session() == epoch and time.monotonic() < deadline:
                    window = self._find_blank(epoch)
                    if window and (
                        not created_tab
                        or (
                            window.handle == opened[0].handle
                            and self.desktop.editor(window).tab != previous_tab
                        )
                    ):
                        break
                    window = None
                    time.sleep(0.25)
            except DesktopError as exc:
                return {"status": "unknown", "reason": str(exc)}
        if window is None or self._session() != epoch:
            return {
                "status": "unknown",
                "reason": "Windows could not verify a blank Notepad window.",
            }
        return {
            "status": "verified",
            "window_id": self._window_id(window, epoch),
            "window_title": window.title[:160],
        }

    def insert(self, reference: str, text: str, target_token: str) -> dict:
        try:
            text = input_text(text)
            window, editor, epoch = self._check_target(reference, text, target_token)
            with self._lock:
                if target_token in self._retired:
                    raise DesktopError("This Notepad approval is no longer current.")
                permit = self._permit
                if not permit or permit[0] != target_token or permit[1] <= time.monotonic():
                    raise DesktopError(
                        "The Notepad handoff expired. Inspect and review the editor again."
                    )
                self._retired.add(target_token)
                self._permit = None
            if not self.desktop.focus_editor(window.handle, editor.handle):
                raise DesktopError(
                    "Windows could not restore focus to the reviewed Notepad editor."
                )
            _, current_editor, current_epoch = self._blank_editor(reference)
            if current_editor != editor or current_epoch != epoch:
                raise DesktopError("The Notepad editor changed when Windows restored focus.")
        except DesktopError as exc:
            return {"status": "unavailable", "reason": str(exc)}
        except OSError:
            return {"status": "unavailable", "reason": "Windows could not recheck the editor."}

        try:
            self.desktop.insert(window.handle, editor.handle, text, epoch, permit[1])
        except DesktopError as exc:
            return {"status": "unavailable", "reason": str(exc)}
        except OSError:
            return {"status": "unknown", "reason": "Windows did not confirm the Notepad input."}

        try:
            observed = document_text(self.desktop.read(editor.handle))
            current = self.desktop.window(window.handle)
            if (
                observed == text
                and current
                and current.process_identity == window.process_identity
                and self.desktop.editor(current) == editor
                and self._session() == epoch
            ):
                return {"status": "verified", "observed_text": text}
        except (DesktopError, OSError):
            pass
        return {"status": "unknown", "reason": "Windows could not verify the text after input."}
