"""Offline provider contracts and tool results through AXIOM's MCP runtime."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import aiohttp
import pytest
from fastmcp import Client
from test_mcp_integration import (
    ROOT,
    action,
    configured,
    native_results,
    receipts,
    saved_turn,
)
from test_tool_lifecycle import DocumentDriver
from yarl import URL

from axiom import mcp, weather
from axiom.config import load_settings
from axiom.runtime import Runtime
from axiom.web_connector import create_server

_GEOCODE = "https://geocoding-api.open-meteo.com/v1/search"
_GEOCODE_ID = "https://geocoding-api.open-meteo.com/v1/get"
_FORECAST = "https://api.open-meteo.com/v1/forecast"
_BENGALURU = {
    "id": 1277333,
    "name": "Bengaluru",
    "admin1": "Karnataka",
    "country": "India",
    "country_code": "IN",
    "latitude": 12.97,
    "longitude": 77.59,
    "timezone": "Asia/Kolkata",
}


@pytest.fixture
def offline_http(monkeypatch):
    routes = {}
    calls = []

    class Response:
        def __init__(self, url, status, headers, body):
            self.url, self.status, self.headers = URL(url), status, headers
            self.content_type = headers.get("Content-Type", "application/json")
            self.charset = None
            self.content = self
            self.body = body if isinstance(body, bytes) else json.dumps(body).encode()

        async def iter_chunked(self, size):
            for start in range(0, len(self.body), size):
                yield self.body[start : start + size]

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

    def request(_session, method, url, **kwargs):
        assert kwargs["allow_redirects"] is False
        calls.append((method, url, kwargs))
        return Response(url, *routes[method, url])

    monkeypatch.setattr(aiohttp.ClientSession, "request", request)
    monkeypatch.setattr(
        aiohttp.ClientSession, "get", lambda s, url, **kw: request(s, "GET", url, **kw)
    )
    return routes, calls


def test_web_connections_are_opt_in_and_scope_the_key():
    def web_servers(**environ):
        return {
            s.key: s
            for s in load_settings(ROOT / "config.toml", environ=environ).mcp_servers
            if s.key in {"serper", "public-web"}
        }

    assert not any(s.enabled for s in web_servers().values())
    servers = web_servers(AXIOM_WEB_ENABLED="true")
    assert set(servers) == {"serper", "public-web"}
    assert all(s.enabled for s in servers.values())
    # The connection remains useful without a Serper key for arXiv and Scite.
    # Credentials enter the child process only when the relevant provider is enabled.
    assert servers["serper"].env == ()
    keyed = web_servers(AXIOM_WEB_ENABLED="true", SERPER_API_KEY="test-key")
    assert keyed["serper"].env == (("SERPER_API_KEY", "SERPER_API_KEY"),)
    assert servers["public-web"].env == ()


async def test_web_stdio_starts_without_a_key_and_records_discovery(tmp_path, monkeypatch):
    monkeypatch.delenv("SERPER_API_KEY", raising=False)
    settings = configured(
        tmp_path,
        *(
            server
            for server in load_settings(
                ROOT / "config.toml", environ={"AXIOM_WEB_ENABLED": "true"}
            ).mcp_servers
            if server.enabled
        ),
    )
    driver = DocumentDriver(
        stages=[
            [action("public-web", "web_scraper_tool", url="http://127.0.0.1/")],
        ]
    )
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        chat = await runtime.store.create_chat()
        run = await saved_turn(runtime, chat)
        assert set(run.outcome["work_trace"]["mcp_catalog"]) == {
            "mcp-public-web_web_scraper_tool",
            "mcp-public-web_weather_tool",
            "mcp-serper_web_search_tool",
        }
        assert receipts(run)[0]["status"] == "failed"
        assert "public HTTP(S) URL" in (await native_results(runtime, run))[0].content


async def test_search_then_read_records_observed_source(tmp_path, monkeypatch, offline_http):
    routes, calls = offline_http
    key = "offline-search-key"
    url, final_url = "https://docs.example.com/start", "https://docs.example.com/guide"
    routes["POST", "https://google.serper.dev/search"] = (
        200,
        {},
        {
            "organic": [
                {"link": url, "title": "  Example   docs ", "snippet": "Search preview"},
                {"link": url + "#duplicate", "title": "Same page"},
                {"link": "http://127.0.0.1/", "title": "Private address"},
            ]
        },
    )
    routes["GET", url] = (302, {"Location": "/guide"}, b"")
    routes["GET", final_url] = (
        200,
        {"Content-Type": "text/html"},
        b"""
        <html><head><title>Example Guide</title></head><body>
        <script>script-only text</script><nav>Navigation</nav>
        <main><h1>Guide</h1><p>Build artifacts are stored in <b>dist</b>.</p>
        <a href="/details">More details</a><a href="/details#dup">Duplicate</a></main></body></html>
        """,
    )
    connections = {
        "serper": (create_server("serper", serper_key=key), (key,)),
        "public-web": (create_server("public"), ()),
    }
    monkeypatch.setattr(mcp, "_transport", lambda server, _stack: connections[server.key])
    settings = configured(
        tmp_path,
        *(
            server
            for server in load_settings(
                ROOT / "config.toml", environ={"AXIOM_WEB_ENABLED": "true"}
            ).mcp_servers
            if server.enabled
        ),
    )
    driver = DocumentDriver(
        stages=[
            [action("serper", "web_search_tool", query=" Example  docs ")],
            [action("public-web", "web_scraper_tool", url=url)],
        ]
    )
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        project = await runtime.store.create_project("Web MCP fixture")
        chat = await runtime.store.create_chat(project.id)
        run = await saved_turn(runtime, chat)
        search, page = [
            item.artifact["structured_content"] for item in await native_results(runtime, run)
        ]
        assert search["results"] == [
            {"title": "Example docs", "url": url, "snippet": "Search preview"}
        ]
        assert page["url"] == final_url
        assert page["title"] == "Example Guide"
        assert "Build artifacts are stored in dist." in page["text"]
        assert "script-only text" not in page["text"]
        assert page["links"] == [
            {"url": "https://docs.example.com/details", "text": "More details"}
        ]
        assert all(
            entry["status"] == "success" and entry["mcp"]["structured"] for entry in receipts(run)
        )
        assert key not in json.dumps(run.outcome)
    assert calls[0][2]["json"] == {"q": "Example docs", "num": 5}
    assert calls[0][2]["headers"] == {"X-API-KEY": key}
    assert [call[1] for call in calls] == ["https://google.serper.dev/search", url, final_url]


async def test_reader_keeps_unicode_excerpts_and_rejects_private_redirects(offline_http):
    routes, calls = offline_http
    url = "https://www.example.com/long"
    text = "你好🌍" * 3_000
    routes["GET", url] = (200, {"Content-Type": "text/plain"}, text.encode())
    redirect = "https://www.example.com/redirect"
    routes["GET", redirect] = (302, {"Location": "http://127.0.0.1/"}, b"")
    async with Client(create_server("public")) as client:
        first = (await client.call_tool("web_scraper_tool", {"url": url})).structured_content
        second = (
            await client.call_tool(
                "web_scraper_tool",
                {
                    "url": url,
                    "offset": first["next_offset"],
                },
            )
        ).structured_content
        assert first["text"] + second["text"] == text[: second["next_offset"]]
        assert len(json.dumps(first, separators=(",", ":"))) < 8_000
        error = await client.call_tool("web_scraper_tool", {"url": redirect}, raise_on_error=False)
        assert error.is_error and "public HTTP(S) URL" in error.content[0].text
    assert [call[1] for call in calls] == [url, url, redirect]


async def test_reader_rejects_resolved_private_address_before_connect(monkeypatch):
    async def resolve(_self, host, port, family):
        return [
            {
                "hostname": host,
                "host": "127.0.0.1",
                "port": port,
                "family": family,
                "proto": 0,
                "flags": 0,
            }
        ]

    monkeypatch.setattr(aiohttp.ThreadedResolver, "resolve", resolve)
    async with Client(create_server("public")) as client:
        result = await client.call_tool(
            "web_scraper_tool",
            {"url": "https://public.example.com/"},
            raise_on_error=False,
        )
    assert result.is_error and "non-public network address" in result.content[0].text


async def test_serper_error_never_echoes_provider_body_or_key(offline_http):
    routes, calls = offline_http
    key = "fixture-serper-credential"
    routes["POST", "https://google.serper.dev/search"] = (429, {}, {"message": key})
    async with Client(create_server("serper", serper_key=key)) as client:
        result = await client.call_tool("web_search_tool", {"query": "docs"}, raise_on_error=False)
    assert result.is_error and "rate or quota limit" in result.content[0].text
    assert key not in result.content[0].text
    assert len(calls) == 1


async def test_news_and_weather_use_provider_metadata_through_axiom(
    tmp_path, monkeypatch, offline_http
):
    routes, calls = offline_http
    clock = datetime(2026, 11, 13, 20, 0, tzinfo=UTC)
    monkeypatch.setattr(weather, "_utc_now", lambda: clock)
    key = "offline-search-key"
    routes["POST", "https://google.serper.dev/news"] = (
        200,
        {},
        {
            "news": [
                {
                    "link": "https://news.example.com/update",
                    "title": "New release",
                    "snippet": "A release overview",
                    "source": "Example News",
                    "date": "2 hours ago",
                },
                {"link": "https://news.example.com/update#dup", "title": "Duplicate"},
            ]
        },
    )
    routes["GET", _GEOCODE] = (200, {}, {"results": [_BENGALURU]})
    routes["GET", _FORECAST] = (
        200,
        {},
        {
            "timezone": "Asia/Kolkata",
            "daily_units": {
                "temperature_2m_min": "°C",
                "temperature_2m_max": "°C",
                "weather_code": "wmo code",
                "precipitation_probability_max": "%",
            },
            "daily": {
                "time": ["2026-11-14", "2026-11-15"],
                "temperature_2m_min": [17, 18],
                "temperature_2m_max": [25, 27],
                "weather_code": [0, 61],
                "precipitation_probability_max": [0, 46],
            },
        },
    )
    connections = {
        "serper": (create_server("serper", serper_key=key), (key,)),
        "public-web": (create_server("public"), ()),
    }
    monkeypatch.setattr(mcp, "_transport", lambda server, _stack: connections[server.key])
    servers = load_settings(
        ROOT / "config.toml",
        environ={"AXIOM_WEB_ENABLED": "true", "SERPER_API_KEY": key},
    ).mcp_servers
    settings = configured(tmp_path, *(server for server in servers if server.enabled))
    driver = DocumentDriver(
        stages=[
            [
                action("serper", "news_tool", query="Python release", period="day", country="IN"),
                action(
                    "public-web",
                    "weather_tool",
                    location="Bangalore",
                    when="tomorrow",
                    country_code="in",
                ),
            ]
        ]
    )
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        chat = await runtime.store.create_chat()
        run = await saved_turn(runtime, chat)
        outputs = {
            item.name: item.artifact["structured_content"]
            for item in await native_results(runtime, run)
        }
        (article,) = outputs["mcp-serper_news_tool"]["results"]
        assert article["url"] == "https://news.example.com/update"
        assert (article["publisher"], article["date_label"]) == ("Example News", "2 hours ago")
        report = outputs["mcp-public-web_weather_tool"]
        assert report["location"]["name"] == "Bengaluru"
        assert report["weather"]["date"] == "2026-11-15"
        assert report["weather"]["condition"] == "Light rain"
        assert report["weather"]["temperature_2m_max"] == 27
        assert report["units"]["precipitation_probability_max"] == "%"
        assert {entry["status"] for entry in receipts(run)} == {"success"}
        assert key not in json.dumps(run.outcome)
    by_url = {url: kwargs for _, url, kwargs in calls}
    assert by_url["https://google.serper.dev/news"]["json"] == {
        "q": "Python release",
        "num": 5,
        "tbs": "qdr:d",
        "gl": "in",
    }
    assert by_url[_GEOCODE]["params"]["countryCode"] == "IN"
    assert by_url[_GEOCODE]["params"]["name"] == "Bengaluru"
    assert by_url[_FORECAST]["params"]["start_date"] == "2026-11-15"
    assert by_url[_FORECAST]["params"]["end_date"] == "2026-11-15"


async def test_current_weather_uses_provider_time_and_units(offline_http):
    routes, calls = offline_http
    routes["GET", _GEOCODE] = (200, {}, {"results": [_BENGALURU]})
    routes["GET", _FORECAST] = (
        200,
        {},
        {
            "timezone": "Asia/Calcutta",
            "current_units": {
                "temperature_2m": "°F",
                "wind_speed_10m": "mph",
                "weather_code": "wmo code",
            },
            "current": {
                "time": int(datetime(2026, 11, 13, 12, 15, tzinfo=UTC).timestamp()),
                "temperature_2m": 74.5,
                "wind_speed_10m": 0,
                "weather_code": 2,
            },
        },
    )
    async with Client(create_server("public")) as client:
        report = (
            await client.call_tool(
                "weather_tool",
                {
                    "location": "Bengaluru, Karnataka",
                    "units": "imperial",
                },
            )
        ).structured_content
    assert report["kind"] == "modeled_current_conditions"
    assert report["weather"]["local_time"] == "2026-11-13T17:45:00+05:30"
    assert report["weather"]["wind_speed_10m"] == 0
    assert report["units"]["temperature_2m"] == "°F"
    assert calls[1][2]["params"]["timeformat"] == "unixtime"
    assert calls[1][2]["params"]["temperature_unit"] == "fahrenheit"


async def test_weather_uses_the_chosen_id_after_an_ambiguous_lookup(offline_http):
    routes, calls = offline_http
    springfield = {
        "id": 4250542,
        "name": "Springfield",
        "admin1": "Illinois",
        "country": "United States",
        "country_code": "US",
        "latitude": 39.80,
        "longitude": -89.65,
        "timezone": "America/Chicago",
    }
    routes["GET", _GEOCODE] = (
        200,
        {},
        {
            "results": [
                springfield,
                {
                    **springfield,
                    "id": 4951788,
                    "admin1": "Massachusetts",
                    "latitude": 42.10,
                    "longitude": -72.59,
                    "timezone": "America/New_York",
                },
            ]
        },
    )
    routes["GET", _GEOCODE_ID] = (200, {}, springfield)
    routes["GET", _FORECAST] = (
        200,
        {},
        {
            "current_units": {"temperature_2m": "°C"},
            "current": {"time": 1794572100, "temperature_2m": 15},
        },
    )
    async with Client(create_server("public")) as client:
        lookup = await client.call_tool("weather_tool", {"location": "Springfield"})
        candidates = {
            place["region"]: place["location_id"]
            for place in lookup.structured_content["candidates"]
        }
        assert candidates == {"Illinois": 4250542, "Massachusetts": 4951788}
        assert [url for _, url, _ in calls] == [_GEOCODE]
        report = await client.call_tool("weather_tool", {"location_id": candidates["Illinois"]})
    assert report.structured_content["location"]["region"] == "Illinois"
    assert calls[1][2]["params"]["id"] == 4250542
    assert calls[2][2]["params"]["latitude"] == springfield["latitude"]


@pytest.mark.parametrize(
    ("when", "message"),
    [
        ("2026-12-10", "next 15 local days"),
        ("2026-11-01", "next 15 local days"),
        ("2026-11-99", "YYYY-MM-DD"),
    ],
)
async def test_weather_rejects_invalid_and_unavailable_dates(
    monkeypatch, offline_http, when, message
):
    routes, calls = offline_http
    monkeypatch.setattr(weather, "_utc_now", lambda: datetime(2026, 11, 13, 12, tzinfo=UTC))
    routes["GET", _GEOCODE] = (200, {}, {"results": [_BENGALURU]})
    async with Client(create_server("public")) as client:
        error = await client.call_tool(
            "weather_tool",
            {"location": "Bengaluru", "when": when},
            raise_on_error=False,
        )
    assert error.is_error and message in error.content[0].text
    assert len(calls) == 1


def _minimal_pdf(text: str, title: str = "Q2 FY27 Results") -> bytes:
    """Build a valid single-page PDF with embedded ASCII text using pypdf's writer."""
    from io import BytesIO

    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    font_ref = writer._add_object(font)
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})}
    )
    stream = DecodedStreamObject()
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream.set_data(f"BT /F1 12 Tf 72 720 Td ({escaped}) Tj ET".encode("latin-1"))
    page[NameObject("/Contents")] = writer._add_object(stream)
    writer.add_metadata({"/Title": title})
    buf = BytesIO()
    writer.write(buf)
    return buf.getvalue()


async def test_web_scraper_reads_public_pdf_and_rejects_invalid_pdf(offline_http):
    routes, _calls = offline_http
    pdf_url = "https://example.com/filings/itc-q2-fy27.pdf"
    bad_url = "https://example.com/filings/corrupt.pdf"
    routes["GET", pdf_url] = (
        200,
        {"Content-Type": "application/pdf"},
        _minimal_pdf("ITC Q2 FY27 Consolidated Operating Profit 5645 Crore"),
    )
    routes["GET", bad_url] = (
        200,
        {"Content-Type": "application/pdf"},
        b"not-actually-a-pdf-file",
    )
    async with Client(create_server("public")) as client:
        ok = await client.call_tool("web_scraper_tool", {"url": pdf_url})
        data = ok.structured_content
        assert data["content_type"] == "application/pdf"
        assert data["title"] == "Q2 FY27 Results"
        assert data["page_count"] == 1
        assert data["pages_extracted"] == 1
        assert "Operating Profit 5645 Crore" in data["text"]
        assert "--- Page 1 ---" in data["text"]

        err = await client.call_tool(
            "web_scraper_tool", {"url": bad_url}, raise_on_error=False
        )
        assert err.is_error
        assert "PDF" in err.content[0].text
