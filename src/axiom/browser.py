"""Observation policy and screenshot decoding for the disposable browser preview."""

from __future__ import annotations

import asyncio
import base64
import binascii
import re
from collections.abc import Awaitable, Callable
from uuid import uuid4

from langchain_core.messages import ToolMessage

from axiom.records import readable_text

PREVIEW_URL = "http://preview:8080/"
PREVIEW_URLS = (PREVIEW_URL, PREVIEW_URL.removesuffix("/"), PREVIEW_URL + "index.html")
NAVIGATE = "browser_navigate"
SNAPSHOT = "browser_snapshot"
SCREENSHOT = "browser_take_screenshot"
CLICK = "browser_click"
SELECT = "browser_select_option"
FILL = "browser_fill_form"
PRESS = "browser_press_key"
RESIZE = "browser_resize"
SUBMIT_PREVIEW = "submit_preview_form"
SUBMIT_LABEL = "Submit demo request"
SCREENSHOT_MIME = "image/png"
MAX_SCREENSHOT_BYTES = 4 * 1024 * 1024

_ARGUMENTS = {
    NAVIGATE: {"url"},
    SNAPSHOT: {"depth", "boxes"},
    "browser_console_messages": {"level", "all"},
    SCREENSHOT: {"fullPage"},
}
INTERACTIONS = {
    CLICK: {"target", "element"},
    SELECT: {"target", "element", "values"},
    FILL: {"fields"},
    PRESS: {"key"},
    RESIZE: {"width", "height"},
}
_BUTTONS = {"Maple details", "Pippin details", "Close details"}
_FIELDS = {
    "Demo name": re.compile(r"[A-Za-z0-9][A-Za-z0-9 .'-]{0,59}"),
    "Demo email": re.compile(r"[A-Za-z0-9._+-]{1,48}@example\.test"),
}
_PAGE_URL = re.compile(r"^- Page URL: (\S+)[ \t]*\r?$", re.MULTILINE)
_NODE = re.compile(r'^\s*-\s+([a-z][\w-]*)(?: "([^"\n]*)")?([^:\n]*)', re.MULTILINE)
_REF = re.compile(r"\[ref=(e\d+)\]")
_DOCUMENT = re.compile(r"Preview document: ([0-9a-f]{16})\b")
_COUNT = re.compile(r"Demo submissions: (\d+)\b")
_DRAFT = re.compile(r"Demo draft: ([A-Za-z0-9 .'-]+) \| ([A-Za-z0-9._+@-]+)")

BROWSER_PROMPT = (
    f"\nOpen {PREVIEW_URL} in each new browser connection before collecting observations. "
    "Use the snapshot and console output to describe the page. "
    "A successful screenshot result attaches the PNG to the current turn for the user to view."
)
BROWSER_INTERACTION_PROMPT = (
    f"\nThe disposable preview starts at {PREVIEW_URL} and retains browser state in this chat. "
    "Open it only when starting or reestablishing the session. Get a fresh accessibility snapshot "
    "before interacting and use its exact element refs. The age filter takes all, adult or puppy. "
    "The details buttons and Escape control the modal. Use assert_preview_element to verify visible "
    "or absent elements. For a demo form, use an example.test address and read back the draft. "
    "Call submit_preview_form once for the user's requested commit and wait for approval. If the "
    "result is unknown, read the current Demo submissions counter before proposing another commit. "
    "A screenshot attaches a PNG to the current turn. Use the snapshot and console for observations."
)


class BrowserObservationError(ValueError):
    """The browser request or the evidence it returned is outside the preview contract."""


def _controls(text: str, role: str, labels: set[str]) -> dict[str, str]:
    return {
        match[1]: label
        for actual_role, label, properties in _NODE.findall(text)
        if actual_role == role
        and label in labels
        and "[disabled]" not in properties
        and (match := _REF.search(properties))
    }


def submission_count(text: str) -> int | None:
    match = _COUNT.search(text)
    return int(match[1]) if match else None


def screenshot_png(message: ToolMessage, *, source: str = "Playwright") -> bytes:
    images = [
        block
        for block in message.content
        if isinstance(block, dict) and block.get("type") == "image"
    ]
    if len(images) != 1 or images[0].get("mime_type") != SCREENSHOT_MIME:
        raise BrowserObservationError(f"{source} did not return a PNG screenshot.")
    encoded = images[0].get("base64")
    if not isinstance(encoded, str) or len(encoded) > ((MAX_SCREENSHOT_BYTES + 2) // 3) * 4:
        raise BrowserObservationError(
            "The screenshot is missing or exceeds the artifact size limit."
        )
    try:
        png = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise BrowserObservationError(f"{source} returned malformed screenshot data.") from exc
    if (
        not 45 <= len(png) <= MAX_SCREENSHOT_BYTES
        or not png.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR")
        or not png.endswith(b"\x00\x00\x00\x00IEND\xaeB`\x82")
    ):
        raise BrowserObservationError(f"{source} returned an invalid PNG screenshot.")
    width = int.from_bytes(png[16:20], "big")
    height = int.from_bytes(png[20:24], "big")
    if not 0 < width * height <= 8_000_000:
        raise BrowserObservationError("The screenshot dimensions exceed the artifact limit.")
    return png


class BrowserObservation:
    """Own the verified page and serialize checks and dispatch within its session."""

    def __init__(self, owner: str | None = None) -> None:
        self.owner = owner
        self.page_url: str | None = None
        self.generation = uuid4().hex
        self.lock = asyncio.Lock()

    @property
    def preview_url(self) -> str:
        return f"{PREVIEW_URL}session/{self.owner}/" if self.owner else PREVIEW_URL

    def reset(self) -> None:
        self.page_url = None
        self.generation = uuid4().hex

    def _arguments(self, tool: str) -> set[str] | None:
        return (
            INTERACTIONS.get(tool) if self.owner and tool in INTERACTIONS else _ARGUMENTS.get(tool)
        )

    def schema(self, tool: str, schema: dict) -> dict | None:
        allowed = self._arguments(tool)
        if allowed is None:
            return None
        properties = {
            key: value for key, value in schema.get("properties", {}).items() if key in allowed
        }
        if tool == NAVIGATE and "url" in properties:
            urls = (PREVIEW_URL, self.preview_url) if self.owner else PREVIEW_URLS
            properties["url"] = {**properties["url"], "enum": list(urls)}
        required = [key for key in schema.get("required", []) if key in properties]
        if tool in {CLICK, SELECT} and "element" in properties:
            properties["element"] = {
                **properties["element"],
                "description": "Exact accessible name from the current snapshot",
            }
            if "element" not in required:
                required.append("element")
        return {
            **schema,
            "properties": properties,
            "required": required,
            "additionalProperties": False,
        }

    def prepare(self, tool: str, args: dict, *, snapshot: str | None = None) -> dict:
        allowed = self._arguments(tool)
        if allowed is None or args.keys() - allowed:
            raise BrowserObservationError(
                "This browser tool only accepts scoped preview arguments."
            )
        if tool == NAVIGATE:
            if args.get("url") not in (*PREVIEW_URLS, self.preview_url):
                raise BrowserObservationError(f"Browser navigation is scoped to {PREVIEW_URL}")
            self.page_url = None
            return {"url": self.preview_url} if self.owner else args
        elif self.page_url is None:
            raise BrowserObservationError(f"Open {PREVIEW_URL} in this browser connection first.")
        if tool == SCREENSHOT:
            return {**args, "type": "png", "scale": "css"}
        if tool in INTERACTIONS:
            assert snapshot is not None
            return self._interaction(tool, args, snapshot)
        return args

    def snapshot_text(self, message: ToolMessage) -> str:
        text = readable_text(message.content)
        reported = _PAGE_URL.search(text)
        if (
            message.status == "error"
            or not self.page_url
            or not reported
            or reported[1] != self.page_url
            or "- Page status: crashed" in text
            or "- HTTP status:" in text
        ):
            self.page_url = None
            raise BrowserObservationError(
                f"The preview target changed. Open {PREVIEW_URL} and inspect it again."
            )
        return text.partition("### Snapshot")[2] or text

    @staticmethod
    def _interaction(tool: str, args: dict, snapshot: str) -> dict:
        if tool == FILL:
            return BrowserObservation._form_fields(args.get("fields"), snapshot)
        if tool == PRESS:
            if args.get("key") == "Escape" and any(
                BrowserObservation.element_visible(snapshot, "dialog", label) for label in _BUTTONS
            ):
                return args
            raise BrowserObservationError("Escape is available while a dog details dialog is open.")
        if tool == RESIZE:
            width, height = args.get("width"), args.get("height")
            if (
                type(width) is int
                and type(height) is int
                and 320 <= width <= 1920
                and 300 <= height <= 1200
            ):
                return args
            raise BrowserObservationError("Use an integer viewport between 320×300 and 1920×1200.")
        role, labels = ("button", _BUTTONS) if tool == CLICK else ("combobox", {"Filter by age"})
        target = args.get("target")
        label = _controls(snapshot, role, labels).get(target) if isinstance(target, str) else None
        if label is None or args.get("element") != label:
            raise BrowserObservationError("Choose an allowed control from the current snapshot.")
        if tool == SELECT:
            if args.get("values") not in (["all"], ["adult"], ["puppy"]):
                raise BrowserObservationError("Choose all, adult or puppy for the age filter.")
            return {"target": target, "element": label, "values": args["values"]}
        return {"target": target, "element": label}

    @staticmethod
    def _form_fields(fields, snapshot: str) -> dict:
        if not isinstance(fields, list) or not 1 <= len(fields) <= 2:
            raise BrowserObservationError(
                "Fill the demo name and demo email fields from the current snapshot."
            )
        refs = _controls(snapshot, "textbox", set(_FIELDS))
        prepared = {}
        for field in fields:
            ref = field.get("target") if isinstance(field, dict) else None
            value = field.get("value") if isinstance(field, dict) else None
            label = refs.get(ref) if isinstance(ref, str) else None
            if (
                label is None
                or ref in prepared
                or field.get("name") != label
                or field.get("type") != "textbox"
                or not isinstance(value, str)
                or (value and not _FIELDS[label].fullmatch(value))
            ):
                raise BrowserObservationError(
                    "Use current demo field refs and an example.test email address."
                )
            prepared[ref] = {"target": ref, "name": label, "type": "textbox", "value": value}
        return {"fields": list(prepared.values())}

    @staticmethod
    def element_visible(snapshot: str, role: str, accessible_name: str) -> bool:
        return any(
            (actual_role, label) == (role, accessible_name)
            for actual_role, label, _ in _NODE.findall(snapshot)
        )

    def submission_target(self, snapshot: str, call_id: str, args: dict) -> dict:
        if set(args) != {"name", "email"} or not all(
            isinstance(args[key], str) and _FIELDS[label].fullmatch(args[key])
            for key, label in (("name", "Demo name"), ("email", "Demo email"))
        ):
            raise BrowserObservationError(
                "Review a complete demo draft using an example.test email address."
            )
        refs = _controls(snapshot, "button", {SUBMIT_LABEL})
        document, draft = _DOCUMENT.search(snapshot), _DRAFT.search(snapshot)
        count = submission_count(snapshot)
        if (
            len(refs) != 1
            or not document
            or count is None
            or not draft
            or draft.groups() != (args["name"], args["email"])
        ):
            raise BrowserObservationError(
                "The open preview must show the exact demo draft, counter and submit button."
            )
        return {
            "session": self.generation,
            "page_url": self.page_url,
            "document": document[1],
            "target": next(iter(refs)),
            "before_count": count,
            "tool_call_id": call_id,
            "name": args["name"],
            "email": args["email"],
        }

    async def observe(
        self,
        tool: str,
        message: ToolMessage,
        save_screenshot: Callable[[str, str, bytes], Awaitable[dict]],
    ) -> ToolMessage:
        text = readable_text(message.content)
        reported = _PAGE_URL.search(text)
        allowed_urls = (self.preview_url,) if self.owner else PREVIEW_URLS
        if reported and reported[1] not in allowed_urls:
            self.page_url = None
            raise BrowserObservationError(
                "The browser reported a page outside the disposable preview."
            )
        if tool == NAVIGATE:
            if not reported or "- HTTP status:" in text or "- Page status: crashed" in text:
                raise BrowserObservationError(
                    "Playwright did not confirm a successful preview navigation."
                )
            self.page_url = reported[1]
        if tool != SCREENSHOT:
            return message
        assert self.page_url is not None
        target = reported[1] if reported else self.page_url
        artifact = await save_screenshot(message.tool_call_id, target, screenshot_png(message))
        return message.model_copy(
            update={
                "content": f"Attached a browser screenshot of {target}",
                "artifact": {"structured_content": {"screenshot": artifact}},
            }
        )
