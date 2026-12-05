"""Offline checks for Google authorization, read receipts, and local drafts."""

from __future__ import annotations

import base64
import json
import os
from dataclasses import asdict
from datetime import UTC, datetime
from email.message import EmailMessage
from types import SimpleNamespace

import aiohttp
import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from google.auth.exceptions import RefreshError
from test_mcp_integration import ROOT, action, configured, native_results, receipts, saved_turn
from test_tool_lifecycle import DocumentDriver
from test_web_connector import offline_http as offline_http

from axiom import google_auth, mcp
from axiom.config import google_token_file, load_settings
from axiom.google_auth import GMAIL, SCOPES, GoogleGrant
from axiom.google_connector import create_server
from axiom.runtime import Runtime

ACCOUNT = "axiom@example.org"
CALENDAR = "https://www.googleapis.com/calendar/v3/calendars/primary/events"
GRANT = GoogleGrant(
    ACCOUNT, "fixture.apps.googleusercontent.com", "client-secret-value", "refresh-secret-value"
)


@pytest.fixture
def refresh_grant(monkeypatch):
    joined = []

    def refresh(grant):
        joined.append(grant.account)
        return SimpleNamespace(token="access-token-value", valid=True)

    monkeypatch.setattr(GoogleGrant, "refresh", refresh)
    return joined


def test_grant_rejects_unexpected_credentials_and_saves_privately(tmp_path):
    destination = google_token_file(tmp_path)
    GRANT.save(destination)
    assert GoogleGrant.parse(destination.read_bytes()) == GRANT
    if os.name != "nt":
        assert destination.stat().st_mode & 0o777 == 0o600
        assert destination.parent.stat().st_mode & 0o777 == 0o700
    assert GRANT.refresh_token not in repr(GRANT)
    assert GRANT.client_secret not in repr(GRANT)
    with pytest.raises(ToolError, match="Invalid AXIOM Google grant"):
        GoogleGrant.parse(
            json.dumps({**asdict(GRANT), "token_uri": "https://example.org"}).encode()
        )


def test_google_refresh_uses_fixed_server_and_narrow_scopes(monkeypatch):
    def refresh(credentials, _transport):
        assert credentials.token_uri == "https://oauth2.googleapis.com/token"
        assert credentials.scopes == SCOPES
        assert credentials.refresh_token == GRANT.refresh_token
        credentials.token = "access-token-value"
        credentials._granted_scopes = list(SCOPES)

    monkeypatch.setattr(google_auth.Credentials, "refresh", refresh)
    assert GRANT.refresh().token == "access-token-value"


def test_revoked_google_grant_returns_a_sanitized_error(monkeypatch):
    def refresh(_credentials, _transport):
        raise RefreshError(f"invalid_grant: {GRANT.refresh_token}")

    monkeypatch.setattr(google_auth.Credentials, "refresh", refresh)
    with pytest.raises(ToolError, match="Sign in again") as error:
        GRANT.refresh()
    assert GRANT.refresh_token not in str(error.value)


def test_desktop_flow_requests_pkce_and_verifies_the_selected_account(tmp_path, monkeypatch):
    flow_module = pytest.importorskip("google_auth_oauthlib.flow")
    downloaded = tmp_path / "downloaded-client.json"
    downloaded.write_text(
        json.dumps(
            {
                "installed": {
                    "client_id": GRANT.client_id,
                    "client_secret": GRANT.client_secret,
                    "auth_uri": "https://ignored.example.org/",
                    "token_uri": "https://ignored.example.org/",
                }
            }
        ),
        encoding="utf-8",
    )

    def local_server(flow, **options):
        assert options["host"] == "127.0.0.1" and options["port"] == 0
        assert options["login_hint"] == ACCOUNT and options["prompt"] == "consent"
        assert flow.client_config["token_uri"] == google_auth.TOKEN_URI
        assert flow.autogenerate_code_verifier
        assert tuple(flow.oauth2session.scope) == SCOPES
        return SimpleNamespace(
            granted_scopes=SCOPES, token="test-access-token", refresh_token=GRANT.refresh_token
        )

    async def verify(token, account):
        assert (token, account) == ("test-access-token", ACCOUNT)

    monkeypatch.setattr(flow_module.InstalledAppFlow, "run_local_server", local_server)
    monkeypatch.setattr(google_auth, "_verify_login", verify)
    assert google_auth.login(downloaded, ACCOUNT) == GRANT


async def test_google_stdio_discovers_drafts_without_authorizing(tmp_path):
    original = load_settings(
        ROOT / "config.toml", environ={"AXIOM_DATA_DIR": str(tmp_path / "data")}
    )
    assert not next(s for s in original.mcp_servers if s.key == "google").enabled
    google = next(
        s
        for s in load_settings(
            ROOT / "config.toml",
            environ={"AXIOM_GOOGLE_ENABLED": "true", "AXIOM_DATA_DIR": str(tmp_path / "data")},
        ).mcp_servers
        if s.key == "google"
    )
    assert google.args[-2:] == ("--token-file", str(google_token_file(tmp_path / "data")))
    driver = DocumentDriver(
        stages=[
            [
                action(
                    "google",
                    "email_tool",
                    mode="draft",
                    to=ACCOUNT,
                    subject="QA note",
                    body="Ready.",
                )
            ],
            [action("google", "email_tool", mode="search")],
        ]
    )
    async with Runtime.open(configured(tmp_path, google), model_factory=driver.factory) as runtime:
        run = await saved_turn(runtime, await runtime.store.create_chat())
        draft, denied = await native_results(runtime, run)
        assert draft.artifact["structured_content"]["status"] == "local_draft"
        assert denied.status == "error" and "Google is disconnected" in denied.content
        assert set(run.outcome["work_trace"]["mcp_catalog"]) == {
            "mcp-google_email_tool",
            "mcp-google_calendar_tool",
        }
    assert not google_token_file(tmp_path / "data").exists()


async def test_gmail_and_calendar_preserve_evidence_in_axiom(
    tmp_path, monkeypatch, offline_http, refresh_grant
):
    stamp = datetime(2026, 11, 14, 8, 0, tzinfo=UTC)
    mail = EmailMessage()
    mail["Subject"] = "Fixture review"
    mail["From"] = "Project lead <lead@example.org>"
    mail.set_content("The release review starts at 2 PM.")
    mail.add_alternative("<p>Duplicate markup</p>", subtype="html")
    mail.add_attachment("private attachment", filename="notes.txt")
    message_record = {
        "id": "abc",
        "threadId": "xyz",
        "internalDate": str(int(stamp.timestamp()) * 1_000),
    }
    routes, calls = offline_http
    routes["GET", f"{GMAIL}/profile"] = (200, {}, {"emailAddress": ACCOUNT})
    routes["GET", f"{GMAIL}/messages"] = (200, {}, {"messages": [{"id": "abc"}, {"id": "abc"}]})
    mail_responses = [
        {
            **message_record,
            "payload": {
                "headers": [
                    {"name": "fRoM", "value": str(mail["From"])},
                    {"name": "SUBJECT", "value": str(mail["Subject"])},
                ]
            },
        },
        {**message_record, "raw": base64.urlsafe_b64encode(mail.as_bytes()).decode().rstrip("=")},
    ]

    def mail_response(_session, method, url, **kwargs):
        if url == f"{GMAIL}/messages/abc":
            routes["GET", url] = (200, {}, mail_responses.pop(0))
        return request(_session, method, url, **kwargs)

    request = aiohttp.ClientSession.request
    monkeypatch.setattr(aiohttp.ClientSession, "request", mail_response)
    ranges = {
        "start": "2026-11-14T00:00:00+05:30",
        "end": "2026-11-16T00:00:00+05:30",
    }
    routes["GET", CALENDAR] = (
        200,
        {},
        {
            "summary": "Fixture calendar",
            "timeZone": "Asia/Kolkata",
            "nextPageToken": "more",
            "items": [
                {
                    "id": "holiday",
                    "summary": "Holiday",
                    "start": {"date": "2026-11-14"},
                    "end": {"date": "2026-11-15"},
                },
                {
                    "id": "review",
                    "summary": "Release review",
                    "htmlLink": "https://calendar.google.com/event?eid=review",
                    "start": {"dateTime": "2026-11-15T14:00:00+05:30"},
                    "end": {"dateTime": "2026-11-15T15:00:00+05:30"},
                },
            ],
        },
    )
    token_file = google_token_file(tmp_path / "data")
    GRANT.save(token_file)
    settings = load_settings(ROOT / "config.toml", environ={"AXIOM_GOOGLE_ENABLED": "true"})
    google = next(s for s in settings.mcp_servers if s.key == "google")
    monkeypatch.setattr(mcp, "_transport", lambda _server, _stack: (create_server(token_file), ()))
    driver = DocumentDriver(
        stages=[
            [action("google", "email_tool", mode="search", query="subject:Fixture")],
            [
                action("google", "email_tool", mode="read", message_id="abc"),
                action("google", "calendar_tool", mode="list", **ranges),
            ],
        ]
    )
    async with Runtime.open(configured(tmp_path, google), model_factory=driver.factory) as runtime:
        run = await saved_turn(runtime, await runtime.store.create_chat())
        saved = await native_results(runtime, run)
        search, read = [
            item.artifact["structured_content"]
            for item in saved
            if item.name.endswith("email_tool")
        ]
        calendar = next(
            item.artifact["structured_content"]
            for item in saved
            if item.name.endswith("calendar_tool")
        )
        assert search["messages"][0]["subject"] == "Fixture review"
        assert search["messages"][0]["received_at"] == "2026-11-14T08:00:00+00:00"
        assert search["messages"][0]["url"].endswith("#all/xyz")
        assert read["body"] == "The release review starts at 2 PM."
        assert read["subject"] == search["messages"][0]["subject"]
        assert "attachment" not in read["body"]
        assert calendar["events"][0]["all_day"] and calendar["events"][0]["end"] == "2026-11-15"
        assert calendar["events"][1]["url"].endswith("eid=review")
        assert calendar["next_page_token"] == "more"
        assert all(receipt["status"] == "success" for receipt in receipts(run))
        assert "access-token-value" not in json.dumps(run.outcome)
    assert refresh_grant == [ACCOUNT]
    assert {method for method, _, _ in calls} == {"GET"}
    calendar_params = next(kwargs["params"] for _, url, kwargs in calls if url == CALENDAR)
    assert calendar_params["timeMin"] == ranges["start"]
    assert calendar_params["timeMax"] == ranges["end"]
    assert calendar_params["singleEvents"] == "true"
    assert calendar_params["orderBy"] == "startTime"


async def test_wrong_account_cannot_read_mail_or_calendar(tmp_path, offline_http, refresh_grant):
    routes, calls = offline_http
    routes["GET", f"{GMAIL}/profile"] = (200, {}, {"emailAddress": "someone-else@example.org"})
    token_file = google_token_file(tmp_path)
    GRANT.save(token_file)
    async with Client(create_server(token_file)) as client:
        error = await client.call_tool("calendar_tool", {"mode": "list"}, raise_on_error=False)
    assert error.is_error and "different account" in error.content[0].text
    assert [url for _, url, _ in calls] == [f"{GMAIL}/profile"]
    assert refresh_grant == [ACCOUNT]


async def test_event_draft_validates_dst_and_cannot_commit(tmp_path, offline_http):
    _, calls = offline_http
    params = {
        "mode": "draft",
        "title": "Review",
        "time_zone": "America/New_York",
        "start": "2026-11-01T01:30:00-04:00",
        "end": "2026-11-01T01:30:00-05:00",
        "attendees": [ACCOUNT],
    }
    async with Client(create_server(google_token_file(tmp_path))) as client:
        draft = await client.call_tool("calendar_tool", params)
        bad = await client.call_tool(
            "calendar_tool",
            {**params, "start": "2026-11-01T01:30:00-03:00"},
            raise_on_error=False,
        )
        execute = await client.call_tool("email_tool", {"mode": "send"}, raise_on_error=False)
    assert draft.structured_content["status"] == "local_draft"
    assert draft.structured_content["attendees"] == [ACCOUNT]
    assert bad.is_error and "offsets do not match" in bad.content[0].text
    assert execute.is_error
    assert calls == []
