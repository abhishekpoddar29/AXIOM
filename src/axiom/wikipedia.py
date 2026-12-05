"""Read an English Wikipedia article through the live search form."""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from urllib.parse import parse_qs, unquote, urlsplit

from langchain_core.messages import ToolMessage

from axiom.browser import CLICK, FILL, NAVIGATE, SCREENSHOT, SNAPSHOT, BrowserObservationError
from axiom.records import readable_text

WIKIPEDIA_HOST = "en.wikipedia.org"
WIKIPEDIA_ORIGIN = f"https://{WIKIPEDIA_HOST}"
SEARCH_PATH = "/wiki/Special:Search"
SEARCH_URL = WIKIPEDIA_ORIGIN + SEARCH_PATH
SEARCH_WIKIPEDIA = "search_wikipedia"
WIKIPEDIA_TOOLS = frozenset({NAVIGATE, FILL, SNAPSHOT, CLICK, SCREENSHOT})
WIKIPEDIA_PROMPT = (
    "\nUse search_wikipedia for public English Wikipedia searches when requested. Send only "
    "the user's search terms. The tool verifies the live form value, opens an exact-title "
    "match when available, reads its headings and can attach a screenshot."
)

_FIELD = "form#search input[name=search]"
_SUBMIT = "form#search button[type=submit]"
_RESULTS = ".mw-search-results, .mw-search-nonefound"
_TITLE = "#firstHeading"
_CONTENTS = "#mw-content-text .mw-parser-output"
_PAGE_URL = re.compile(r"^### Page\r?\n- Page URL: (\S+)\r?$", re.MULTILINE)
_FIELD_VALUE = re.compile(r"^- (?:combobox|searchbox|textbox) .*?: (.+)$", re.MULTILINE)
_QUOTED = r'"(?:[^"\\\n]|\\.)*"'
_RESULT_LINK = re.compile(
    rf"^(?P<indent> *)- link (?P<label>{_QUOTED}) \[ref=(?P<ref>(?:f\d+)?e\d+)\][^\n]*\n"
    r"(?P=indent)  - /url: (?P<path>\S+)\s*$",
    re.MULTILINE,
)
_HEADING = re.compile(rf"^ *- heading ({_QUOTED}) \[level=([12])\]", re.MULTILINE)

BrowserRPC = Callable[[str, dict], Awaitable[ToolMessage]]


def search_term(query: str) -> str:
    term = query.strip()
    if not 1 <= len(term) <= 160 or not term.isprintable():
        raise BrowserObservationError(
            "Enter a Wikipedia search term of 1 to 160 printable characters."
        )
    return term


def _value(text: str) -> str:
    if text.startswith('"'):
        try:
            return json.loads(text)
        except ValueError:
            pass
    return text


async def _page(rpc: BrowserRPC, operation: str, args: dict, stage: str) -> tuple[str, str]:
    message = await rpc(operation, args)
    if message.status == "error":
        raise BrowserObservationError(f"Playwright could not {stage} on Wikipedia.")
    text = readable_text(message.content)
    match = _PAGE_URL.search(text)
    url = match[1] if match else ""
    if not url.startswith(WIKIPEDIA_ORIGIN + "/"):
        raise BrowserObservationError("Playwright did not confirm a page on English Wikipedia.")
    return url, text.partition("### Snapshot\n")[2]


def _search_page(url: str, query: str) -> bool:
    page = urlsplit(url)
    params = parse_qs(page.query)
    return params.get("search") == [query] and (
        page.path == SEARCH_PATH
        or (page.path == "/w/index.php" and params.get("title") == ["Special:Search"])
    )


def _article_path(path: str) -> bool:
    if not path.startswith("/wiki/") or any(char in path for char in "?#\\"):
        return False
    title = unquote(path.removeprefix("/wiki/"))
    return (
        bool(title)
        and title.isprintable()
        and not title.casefold().startswith("special:")
        and not {".", ".."}.intersection(title.split("/"))
    )


def _normalized(title: str) -> str:
    return " ".join(title.replace("_", " ").split()).casefold()


async def observe_search(rpc: BrowserRPC, query: str, evidence: dict) -> None:
    """Add verified observations to the receipt as each step completes."""
    url, _ = await _page(rpc, NAVIGATE, {"url": SEARCH_URL}, "open the search page")
    if url != SEARCH_URL:
        raise BrowserObservationError("Wikipedia redirected away from its search form.")
    await _page(
        rpc,
        FILL,
        {
            "fields": [
                {"name": "Search Wikipedia", "type": "textbox", "target": _FIELD, "value": query}
            ]
        },
        "fill the search field",
    )
    url, snapshot = await _page(rpc, SNAPSHOT, {"target": _FIELD}, "read back the search field")
    value = _FIELD_VALUE.search(snapshot)
    if url != SEARCH_URL or not value or _value(value[1]) != query:
        raise BrowserObservationError("Wikipedia's search field did not show the requested value.")
    evidence.update(field_value=_value(value[1]), page_url=url)

    await _page(rpc, CLICK, {"target": _SUBMIT, "element": "Search"}, "run the search")
    url, snapshot = await _page(rpc, SNAPSHOT, {"target": _RESULTS}, "read the search results")
    if not _search_page(url, query):
        raise BrowserObservationError(
            "Wikipedia did not show results for the verified search term."
        )
    evidence["page_url"] = url
    links = [
        (_value(label), ref, path)
        for _, label, ref, path in _RESULT_LINK.findall(snapshot)
        if _article_path(path)
    ]
    exact = next(
        ((title, ref) for title, ref, _ in links if _normalized(title) == _normalized(query)),
        None,
    )
    if exact is None:
        evidence.update(matched=False, suggestions=[title[:200] for title, _, _ in links[:3]])
        return

    label, ref = exact
    url, _ = await _page(rpc, CLICK, {"target": ref, "element": label}, "open the matching result")
    if not _article_path(url.removeprefix(WIKIPEDIA_ORIGIN)):
        raise BrowserObservationError("The selected Wikipedia result did not open an article.")
    title_url, title_snapshot = await _page(
        rpc, SNAPSHOT, {"target": _TITLE}, "read the article title"
    )
    body_url, body_snapshot = await _page(
        rpc, SNAPSHOT, {"target": _CONTENTS, "depth": 4}, "read the article headings"
    )
    title = _HEADING.search(title_snapshot)
    if url != title_url or url != body_url or not title or title[2] != "1":
        raise BrowserObservationError(
            "Wikipedia's article changed or its title could not be verified."
        )
    headings = [
        _value(label)[:200] for label, level in _HEADING.findall(body_snapshot) if level == "2"
    ]
    evidence.update(matched=True, page_url=url, title=_value(title[1])[:200], headings=headings[:2])


async def capture_search_page(rpc: BrowserRPC, url: str) -> ToolMessage:
    message = await rpc(SCREENSHOT, {"type": "png", "scale": "css"})
    if message.status == "error":
        raise BrowserObservationError("Playwright could not capture the Wikipedia screenshot.")
    observed, _ = await _page(rpc, SNAPSHOT, {"target": _TITLE}, "verify the screenshot page")
    if observed != url:
        raise BrowserObservationError("The Wikipedia page changed during screenshot capture.")
    return message
