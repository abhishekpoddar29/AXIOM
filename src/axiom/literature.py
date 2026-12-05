"""Read-only searches for scholarly metadata and citation evidence."""

from __future__ import annotations

import re
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote, urlsplit
from xml.etree import ElementTree

import aiohttp
from fastmcp.exceptions import ToolError
from filelock import FileLock
from filelock import Timeout as LockTimeout

from axiom.web_http import (
    HTTP_TIMEOUT,
    RESULT_BUDGET,
    json_size,
    public_url,
    request_bytes,
    request_json,
    text_prefix,
)

_ARXIV = "https://export.arxiv.org/api/query"
_ELICIT = "https://elicit.com/api/v2/search/papers"
_SCITE = "https://api.scite.ai/tallies"
_ATOM = "http://www.w3.org/2005/Atom"
_ARXIV_NS = "http://arxiv.org/schemas/atom"
_ARXIV_ID = re.compile(r"(?:[0-9]{4}\.[0-9]{4,5}|[a-zA-Z][a-zA-Z.\-]*/[0-9]{7})(?:v[0-9]+)?")
_DOI = re.compile(r"10\.[0-9]{4,9}/[^\s?#%]{1,240}", re.ASCII)


def _text(value, budget: int) -> str:
    return text_prefix(" ".join(value.split()), budget) if isinstance(value, str) else ""


def _doi(value) -> str | None:
    if isinstance(value, str) and value.isascii() and value.isprintable() and _DOI.fullmatch(value):
        if all(part not in {".", ".."} for part in value.split("/")):
            return value.lower()
    return None


def _link(value) -> str | None:
    if isinstance(value, str):
        try:
            return public_url(value)
        except ToolError:
            pass
    return None


def _result(provider: str, query: str) -> dict:
    return {
        "provider": provider,
        "query": query,
        "retrieved_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "results": [],
    }


def _append(result: dict, row: dict) -> bool:
    result["results"].append(row)
    if json_size(result) <= RESULT_BUDGET - 24:
        return True
    result["results"].pop()
    result["truncated"] = True
    return False


def _parse_arxiv(data: bytes, query: str, limit: int) -> dict:
    # Atom doesn't need a DTD. Scan UTF-8 before parsing so entities can't expand.
    try:
        xml = data.decode("utf-8-sig")
        if "<!DOCTYPE" in xml or "<!ENTITY" in xml:
            raise ValueError
        feed = ElementTree.fromstring(xml)
        if feed.tag != f"{{{_ATOM}}}feed":
            raise ValueError
    except (ValueError, ElementTree.ParseError):
        raise ToolError("arXiv returned an invalid Atom feed.") from None
    result = _result("arxiv", query)
    seen = set()
    for entry in feed.findall(f"{{{_ATOM}}}entry"):
        link = entry.findtext(f"{{{_ATOM}}}id", "")
        if link.startswith(("http://arxiv.org/api/errors", "https://arxiv.org/api/errors")):
            raise ToolError("arXiv rejected the search query.")
        title = _text(entry.findtext(f"{{{_ATOM}}}title"), 360)
        identifiers = [
            link,
            *(
                item.get("href", "")
                for item in entry.findall(f"{{{_ATOM}}}link")
                if item.get("rel") == "alternate"
            ),
        ]
        paper_id = next(
            (
                identifier
                for item in reversed(identifiers)
                if item.startswith(("https://arxiv.org/abs/", "http://arxiv.org/abs/"))
                and _ARXIV_ID.fullmatch(identifier := item.split("/abs/", 1)[1])
            ),
            None,
        )
        if not paper_id or not title or paper_id in seen:
            continue
        seen.add(paper_id)
        row = {
            "arxiv_id": paper_id,
            "title": title,
            "url": f"https://arxiv.org/abs/{paper_id}",
            "abstract": _text(entry.findtext(f"{{{_ATOM}}}summary"), 720),
            "authors": [
                _text(author.findtext(f"{{{_ATOM}}}name"), 110)
                for author in entry.findall(f"{{{_ATOM}}}author")[:5]
            ],
            "submitted_at": _text(entry.findtext(f"{{{_ATOM}}}published"), 45),
            "updated_at": _text(entry.findtext(f"{{{_ATOM}}}updated"), 45),
            "doi": _doi(entry.findtext(f"{{{_ARXIV_NS}}}doi")),
            "journal_reference": _text(entry.findtext(f"{{{_ARXIV_NS}}}journal_ref"), 200),
            "kind": "preprint_record",
        }
        if not _append(result, row) or len(result["results"]) == limit:
            break
    return result


async def search_arxiv(query: str, limit: int, data_dir: Path) -> dict:
    # Runs have separate stdio children. The lock and timestamp cover all chats.
    data_dir.mkdir(parents=True, exist_ok=True)
    lock = FileLock(data_dir / "arxiv.lock")
    now = time.monotonic()
    stamp = data_dir / "arxiv-last-request"
    try:
        with lock.acquire(timeout=0):
            try:
                last = float(stamp.read_text(encoding="ascii"))
            except (FileNotFoundError, ValueError):
                last = -1
            if 0 <= now - last < 3.1:
                raise ToolError("arXiv is rate limited. Wait a few seconds before searching again.")
            stamp.write_text(str(now), encoding="ascii")
            search = (
                query
                if re.search(r"\b(?:ti|au|abs|co|jr|cat|rn|all|submittedDate):", query)
                else f"all:({query})"
            )
            async with aiohttp.ClientSession(timeout=HTTP_TIMEOUT) as session:
                data = await request_bytes(
                    session,
                    "arXiv",
                    "GET",
                    _ARXIV,
                    headers={"Accept": "application/atom+xml"},
                    params={
                        "search_query": search,
                        "max_results": str(limit),
                        "sortBy": "relevance",
                    },
                )
    except LockTimeout:
        raise ToolError("Another AXIOM chat is searching arXiv. Try again shortly.") from None
    except OSError:
        raise ToolError("AXIOM cannot open its arXiv rate-limit state.") from None
    return _parse_arxiv(data, query, limit)


async def search_elicit(query: str, limit: int, key: str) -> dict:
    if not key or not key.isascii() or not key.isprintable() or any(c.isspace() for c in key):
        raise ToolError("Set ELICIT_API_KEY with paper-search access to use Elicit.")
    async with aiohttp.ClientSession(timeout=HTTP_TIMEOUT) as session:
        payload = await request_json(
            session,
            "Elicit",
            "POST",
            _ELICIT,
            headers={"Authorization": f"Bearer {key}"},
            json={"query": query, "maxResults": limit},
        )
    papers = payload.get("papers")
    if not isinstance(papers, list):
        raise ToolError("Elicit returned an invalid paper list.")
    result = _result("elicit", query)
    warnings = payload.get("warnings")
    if isinstance(warnings, list):
        result["warnings"] = [
            _text(warning.get("message"), 180)
            for warning in warnings[:3]
            if isinstance(warning, dict)
        ]
    seen = set()
    for paper in papers[:limit]:
        if not isinstance(paper, dict) or not (title := _text(paper.get("title"), 360)):
            continue
        doi = _doi(paper.get("doi"))
        raw_links = paper.get("urls")
        url = (
            next(filter(None, map(_link, raw_links)), None) if isinstance(raw_links, list) else None
        )
        full_text = _link(paper.get("fullTextUrl"))
        url = url or (f"https://doi.org/{quote(doi, safe='/')}" if doi else full_text)
        if not url or (doi or url) in seen:
            continue
        seen.add(doi or url)
        authors = paper.get("authors")
        row = {
            "title": title,
            "url": url,
            "doi": doi,
            "abstract": _text(paper.get("abstract"), 720),
            "authors": [_text(author, 110) for author in authors[:5]]
            if isinstance(authors, list)
            else [],
            "year": paper["year"]
            if type(paper.get("year")) is int and 1 <= paper["year"] <= 9999
            else None,
            "venue": _text(paper.get("venue"), 200),
            "full_text_url": full_text,
            "kind": "paper_metadata",
        }
        if not _append(result, row):
            break
    return result


async def check_scite(query: str) -> dict:
    try:
        value = urlsplit(query)
    except ValueError:
        raise ToolError("Scite citation lookup requires one valid DOI.") from None
    doi = _doi(value.path.lstrip("/") if value.netloc.lower() == "doi.org" else query)
    if not doi:
        raise ToolError("Scite citation lookup requires one DOI, such as 10.1038/nature12373.")
    url = f"{_SCITE}/{quote(doi, safe='/')}"
    async with aiohttp.ClientSession(timeout=HTTP_TIMEOUT) as session:
        payload = await request_json(session, "Scite", "GET", url)
    fields = (
        "total",
        "supporting",
        "contradicting",
        "mentioning",
        "unclassified",
        "citingPublications",
    )
    counts = {
        field: payload[field]
        for field in fields
        if type(payload.get(field)) is int and payload[field] >= 0
    }
    if _doi(payload.get("doi")) != doi or "total" not in counts:
        raise ToolError("Scite did not return citation counts for the requested DOI.")
    return {
        **_result("scite", doi),
        "results": [
            {
                "doi": doi,
                "url": f"https://doi.org/{quote(doi, safe='/')}",
                "tally_url": url,
                "kind": "citation_tally",
                **counts,
            }
        ],
    }
