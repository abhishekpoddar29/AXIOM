"""Stdio MCP server for AXIOM's public information tools."""

from __future__ import annotations

import argparse
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal

import aiohttp
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.tools import ToolResult
from pydantic import Field

from axiom.edgar import compare_annual_facts
from axiom.literature import check_scite, search_arxiv, search_elicit
from axiom.weather import get_weather
from axiom.web_http import (
    HTTP_TIMEOUT,
    MAX_URL_LENGTH,
    RESULT_BUDGET,
    json_size,
    public_url,
    request_json,
    text_prefix,
)
from axiom.web_reader import read_public_page

_SERPER_URL = "https://google.serper.dev"
_READ_ONLY = {"readOnlyHint": True, "openWorldHint": True}
_NEWS_PERIODS = {"day": "qdr:d", "week": "qdr:w", "month": "qdr:m"}
NewsPeriod = Literal["day", "week", "month", "any"]


async def _search_serper(
    key: str,
    query: str,
    limit: int,
    *,
    period: NewsPeriod | None = None,
    country: str | None = None,
) -> dict:
    query = " ".join(query.split())
    if not query:
        raise ToolError("Enter a search query.")
    if not key or not key.isascii() or not key.isprintable() or any(c.isspace() for c in key):
        raise ToolError("Set a valid SERPER_API_KEY for Serper.")
    endpoint, collection = ("news", "news") if period is not None else ("search", "organic")
    parameters = {"q": query, "num": limit}
    if period in _NEWS_PERIODS:
        parameters["tbs"] = _NEWS_PERIODS[period]
    if country:
        parameters["gl"] = country.lower()
    async with aiohttp.ClientSession(timeout=HTTP_TIMEOUT) as session:
        payload = await request_json(
            session,
            "Serper",
            "POST",
            f"{_SERPER_URL}/{endpoint}",
            headers={"X-API-KEY": key},
            json=parameters,
        )
    metadata = payload.get("searchParameters")
    items = payload.get(
        collection, [] if isinstance(metadata, dict) and metadata.get("type") == endpoint else None
    )
    if not isinstance(items, list):
        raise ToolError("Serper returned an invalid search result.")
    rows = []
    result = {
        "provider": "serper",
        "query": query,
        "retrieved_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "results": rows,
    }
    if country:
        result["country"] = country.upper()
    if period is not None:
        result["period"] = period
    seen = set()
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("link"), str):
            continue
        try:
            url = public_url(item["link"])
        except ToolError:
            continue
        title = _short_text(item.get("title"), 300)
        if not title or url in seen:
            continue
        seen.add(url)
        row = {"title": title, "url": url, "snippet": _short_text(item.get("snippet"), 650)}
        if period is not None:
            row["publisher"] = _short_text(item.get("source"), 200) or None
            row["date_label"] = _short_text(item.get("date"), 120) or None
        rows.append(row)
        if json_size(result) > RESULT_BUDGET:
            rows.pop()
            result["truncated"] = True
            break
        if len(rows) == limit:
            break
    return result


def _short_text(value, budget: int) -> str:
    return text_prefix(" ".join(value.split()), budget) if isinstance(value, str) else ""


def create_server(
    group: Literal["serper", "public"],
    *,
    serper_key: str = "",
    elicit_key: str = "",
    data_dir: Path | None = None,
    sec_user_agent: str = "",
) -> FastMCP:
    server = FastMCP(f"axiom-web-{group}")
    if group == "serper":

        @server.tool(annotations=_READ_ONLY)
        async def web_search_tool(
            query: Annotated[str, Field(min_length=1, max_length=400)],
            limit: Annotated[int, Field(ge=1, le=10)] = 5,
            country: Annotated[str, Field(pattern=r"^[A-Za-z]{2}$")] | None = None,
            source: Literal["web", "arxiv", "elicit", "scite"] = "web",
        ) -> ToolResult:
            """Find public evidence. Use web for Serper, arxiv for preprint metadata, elicit for paper discovery, or scite with a DOI for citation tallies. Send only public search terms. Read relevant URLs with web_scraper_tool before citing their contents."""
            query = " ".join(query.split())
            if not query:
                raise ToolError("Enter a search query.")
            if source == "arxiv":
                if data_dir is None:
                    raise ToolError("The arXiv search connection has no data directory.")
                data = await search_arxiv(query, limit, data_dir)
            elif source == "elicit":
                data = await search_elicit(query, limit, elicit_key)
            elif source == "scite":
                data = await check_scite(query)
            else:
                data = await _search_serper(serper_key, query, limit, country=country)
            return ToolResult(
                content=f"Found {len(data['results'])} results from {data['provider']}.",
                structured_content=data,
            )

        @server.tool(annotations=_READ_ONLY)
        async def news_tool(
            query: Annotated[str, Field(min_length=1, max_length=400)],
            period: NewsPeriod = "week",
            limit: Annotated[int, Field(ge=1, le=10)] = 5,
            country: Annotated[str, Field(pattern=r"^[A-Za-z]{2}$")] | None = None,
        ) -> ToolResult:
            """Find news headlines for a topic. Use the optional country code for regional coverage. Report the provider's date labels as given and cite article URLs."""
            data = await _search_serper(serper_key, query, limit, period=period, country=country)
            return ToolResult(
                content=f"Found {len(data['results'])} news results.", structured_content=data
            )
    else:

        @server.tool(annotations=_READ_ONLY)
        async def web_scraper_tool(
            url: Annotated[str, Field(max_length=MAX_URL_LENGTH)] = "",
            offset: Annotated[int, Field(ge=0)] = 0,
            mode: Literal["page", "edgar_annual"] = "page",
            cik: Annotated[str, Field(pattern=r"^[0-9]{1,10}$")] | None = None,
            taxonomy: Literal["us-gaap", "ifrs-full"] = "us-gaap",
            tag: Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9]{0,159}$")] | None = None,
            currency: Annotated[str, Field(pattern=r"^[A-Za-z]{3}$")] = "USD",
            earlier_end: Annotated[str, Field(max_length=10)] | None = None,
            later_end: Annotated[str, Field(max_length=10)] | None = None,
        ) -> ToolResult:
            """Read public HTML, plain text, or PDF documents (such as exchange filings and earnings releases) by URL and next_offset, or compare two full fiscal years of one filed financial fact in edgar_annual mode. For EDGAR verify issuer CIK, financial tag, currency and exact year-end dates from the source first."""
            if mode == "edgar_annual":
                if not (cik and tag and earlier_end and later_end):
                    raise ToolError(
                        "EDGAR comparison needs a verified CIK, XBRL tag, and both fiscal end dates."
                    )
                data = await compare_annual_facts(
                    cik=cik,
                    taxonomy=taxonomy,
                    tag=tag,
                    currency=currency,
                    earlier_end=earlier_end,
                    later_end=later_end,
                    user_agent=sec_user_agent,
                )
                return ToolResult(
                    content="Compared two full-year EDGAR facts.", structured_content=data
                )
            data = await read_public_page(url.strip(), offset, sec_user_agent=sec_user_agent)
            return ToolResult(content="Read text from the public page.", structured_content=data)

        @server.tool(annotations=_READ_ONLY)
        async def weather_tool(
            location: Annotated[str, Field(max_length=120)] = "",
            when: Annotated[str, Field(min_length=1, max_length=32)] = "current",
            country_code: Annotated[str, Field(pattern=r"^[A-Za-z]{2}$")] | None = None,
            units: Literal["metric", "imperial"] = "metric",
            location_id: Annotated[int, Field(gt=0)] | None = None,
        ) -> ToolResult:
            """Get modeled current conditions or a daily forecast by place. Pass current, today, tomorrow, a weekday, or YYYY-MM-DD. If candidates are returned, clarify the place and use the chosen location_id."""
            data = await get_weather(location, when, country_code, units, location_id)
            content = (
                "The place name matched several locations. Ask which one the user means."
                if data.get("candidates")
                else "Retrieved Open-Meteo weather data."
            )
            return ToolResult(content=content, structured_content=data)

    return server


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("group", choices=("serper", "public"))
    parser.add_argument("--data-dir", type=Path)
    args = parser.parse_args()
    key = os.environ.get("SERPER_API_KEY", "") if args.group == "serper" else ""
    elicit = os.environ.get("ELICIT_API_KEY", "") if args.group == "serper" else ""
    sec_user_agent = (
        os.environ.get("AXIOM_SEC_USER_AGENT", "").strip() if args.group == "public" else ""
    )
    create_server(
        args.group,
        serper_key=key,
        elicit_key=elicit,
        data_dir=args.data_dir,
        sec_user_agent=sec_user_agent,
    ).run(transport="stdio", show_banner=False)


if __name__ == "__main__":
    main()
