"""Offline MCP protocol and native AXIOM runtime acceptance for 4A.1."""

from __future__ import annotations

import asyncio
import json
import sys
from dataclasses import replace
from pathlib import Path

import httpx2
import pytest
from fastmcp import FastMCP
from fastmcp.utilities.asgi_transport import StreamingASGITransport
from fixtures.mcp_test_server import fixture_server
from langchain_core.messages import ToolMessage
from mcp.client import stdio
from starlette.responses import Response
from test_api import api
from test_runtime import idle
from test_tool_lifecycle import DocumentDriver

from axiom import mcp
from axiom.config import ConfigError, MCPConfig, load_settings
from axiom.runtime import Runtime

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "mcp_test_server.py"


def configured(tmp_path, *servers):
    return replace(
        load_settings(ROOT / "config.toml", environ={}),
        data_dir=tmp_path / "data",
        mcp_servers=servers,
    )


def connector(key, *tools):
    return MCPConfig(key, True, "streamable_http", url="http://fixture.invalid/mcp", tools=tools)


def stdio_connector(root, *tools, call_timeout=5.0):
    return MCPConfig(
        "local",
        True,
        "stdio",
        command=sys.executable,
        args=(str(FIXTURE), str(root)),
        tools=tools,
        connect_timeout_seconds=12.0,
        call_timeout_seconds=call_timeout,
    )


def action(key, tool, /, **args):
    return {"name": f"mcp-{key}_{tool}", "args": args}


async def saved_turn(runtime, chat, submission="one"):
    run = await runtime.submit(chat.id, f"Use the fixture {submission}.", "pro", submission)
    await idle(runtime)
    saved = await runtime.store.get_run(run.id)
    assert saved.status == "completed", saved.outcome
    return saved


async def native_results(runtime, run):
    state = await runtime._agent(run, inspect_only=True).aget_state(runtime._config(run))
    return [
        message for message in runtime._run_messages(state, run) if isinstance(message, ToolMessage)
    ]


def receipts(run):
    return [entry for entry in run.outcome["work_trace"]["entries"] if "mcp" in entry]


@pytest.fixture
def children(monkeypatch):
    processes = []
    spawn = stdio._create_platform_compatible_process

    async def track(*args, **kwargs):
        process = await spawn(*args, **kwargs)
        processes.append(process)
        return process

    monkeypatch.setattr(stdio, "_create_platform_compatible_process", track)
    return processes


def test_mcp_config_loads_stdio_and_http_without_resolving_credentials(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        (ROOT / "config.toml").read_text(encoding="utf-8")
        + """

[mcp.local]
enabled = true
transport = "stdio"
command = "python"
args = ["fixtures/server.py", "argument with spaces", ""]
cwd = "scratch"
tools = ["observe"]
connect_timeout_seconds = 3
call_timeout_seconds = 0.5
[mcp.local.env]
CHILD_KEY = "AXIOM_FIXTURE_KEY"

[mcp.remote]
enabled = true
transport = "streamable_http"
url = "https://example.test:443/mcp/"
bearer_token_env = "AXIOM_FIXTURE_TOKEN"
tools = ["Observation"]
""",
        encoding="utf-8",
    )
    *_, local, remote = load_settings(path, environ={}).mcp_servers
    assert local.cwd == str(tmp_path / "scratch")
    assert local.args == ("fixtures/server.py", "argument with spaces", "")
    assert local.env == (("CHILD_KEY", "AXIOM_FIXTURE_KEY"),)
    assert (local.connect_timeout_seconds, local.call_timeout_seconds) == (3, 0.5)
    assert remote.bearer_token_env == "AXIOM_FIXTURE_TOKEN"
    assert remote.tool_name("Observation") == "mcp-remote_Observation"
    assert not (tmp_path / "scratch").exists()


@pytest.mark.parametrize(
    ("section", "body", "match"),
    [
        ('"bad_id"', 'transport="stdio"', "server IDs"),
        ("fixture", 'transport="sse"', "transport"),
        ("fixture", 'transport="stdio"\nurl="https://example.test/mcp"', "unsupported"),
        ("fixture", 'transport="stdio"\ncommand=" "', "command"),
        ("fixture", 'transport="stdio"\ncommand="python"\nargs=[7]', "arguments"),
        (
            "fixture",
            'transport="stdio"\ncommand="python"\nenv={CHILD="token value"}',
            "environment variable",
        ),
        ("fixture", 'transport="stdio"\ncommand="python"\nenabled=true', "tools"),
        ("fixture", 'transport="stdio"\ncommand="python"\ntools=["a", "a"]', "unique"),
        ("fixture", 'transport="stdio"\ncommand="python"\ntools=["*"]', "valid MCP tool"),
        ("fixture", 'transport="stdio"\ncommand="python"\ncall_timeout_seconds=inf', "seconds"),
        (
            "fixture",
            'transport="streamable_http"\nurl="http://user:fake-secret@example.test/mcp"',
            "endpoint",
        ),
        ("fixture", 'transport="streamable_http"\nurl="http://example.test:99999/mcp"', "endpoint"),
        (
            "fixture",
            'transport="streamable_http"\nurl="http://example.test/mcp?token=fake-secret"',
            "endpoint",
        ),
        (
            "fixture",
            'transport="streamable_http"\nurl="http://example.test/mcp"\nbearer_token_env="fake-secret"',
            "environment variable",
        ),
    ],
)
def test_mcp_config_rejects_invalid_records(tmp_path, section, body, match):
    path = tmp_path / "config.toml"
    path.write_text(
        (ROOT / "config.toml").read_text(encoding="utf-8") + f"\n[mcp.{section}]\n{body}\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match=match) as error:
        load_settings(path, environ={})
    assert "fake-secret" not in str(error.value)


async def test_in_process_namespaces_and_receipts_survive_optional_connector_failure(
    tmp_path, monkeypatch
):
    original = mcp._transport
    roots = []
    offline = MCPConfig(
        "offline", True, "stdio", command=str(tmp_path / "missing"), tools=("observe",)
    )
    settings = configured(
        tmp_path, connector("one", "observe", "fail"), connector("two", "observe"), offline
    )

    def transport(server, stack):
        if server is offline:
            return original(server, stack)
        root = tmp_path / f"{server.key}-{len(roots)}"
        roots.append(root)
        return fixture_server(root), ()

    monkeypatch.setattr(mcp, "_transport", transport)
    driver = DocumentDriver(
        stages=[
            [action("one", "observe", label="first")],
            [action("one", "observe", label="second"), action("two", "observe", label="other")],
            [action("one", "forbidden"), action("offline", "observe"), action("one", "fail")],
        ]
    )
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        assert not roots
        project = await runtime.store.create_project("MCP fixture project")
        chat = await runtime.store.create_chat(project.id)
        saved = await saved_turn(runtime, chat)
        result = await native_results(runtime, saved)
        observed = [
            message.artifact["structured_content"]
            for message in result
            if message.status == "success"
        ]
        assert [(item["count"], item["readback"]) for item in observed] == [
            (1, "first"),
            (2, "second"),
            (1, "other"),
        ]
        assert "Fixture refused the observation" in result[-1].content
        assert {entry["name"]: entry["status"] for entry in receipts(saved)} == {
            "mcp-one_observe": "success",
            "mcp-two_observe": "success",
            "mcp-one_forbidden": "unavailable",
            "mcp-offline_observe": "unavailable",
            "mcp-one_fail": "failed",
        }
        assert set(saved.outcome["work_trace"]["mcp_catalog"]) == {
            "mcp-one_observe",
            "mcp-two_observe",
            "mcp-one_fail",
        }
        assert any(
            entry["kind"] == "mcp_connection"
            and entry["name"] == "offline"
            and entry["status"] == "unavailable"
            for entry in saved.outcome["work_trace"]["entries"]
        )
        async with api(runtime, settings) as client:
            response = await client.get(f"/api/v1/chats/{chat.id}")
            assert response.status_code == 200
            public = response.json()["runs"][0]["work_trace"]["entries"]
            public_results = [entry for entry in public if "mcp" in entry]
            assert len(public_results) == len(result)
            assert any(
                entry["mcp"].get("structured") and entry["tool_call_id"] for entry in public_results
            )
            assert "readback" not in json.dumps(public_results)
        archived = [
            source for source in await runtime.store.list_sources(chat.id) if source.role == "tool"
        ]
        assert [source.metadata["mcp"]["status"] for source in archived].count("success") == 3

        another = await runtime.store.create_chat(project.id)
        later = await saved_turn(runtime, another, "two")
        first = (await native_results(runtime, later))[0]
        assert first.artifact["structured_content"]["count"] == 1
        assert len(roots) == 4
        assert not any((root / "forbidden.txt").exists() for root in roots)


async def test_stdio_reuses_child_and_scopes_credentials(tmp_path, monkeypatch, children):
    root = tmp_path / "local"
    monkeypatch.setenv("AXIOM_TEST_TOKEN", "fixture-secret-value")
    monkeypatch.setenv("AXIOM_MCP_UNRELATED", "keep-in-parent")
    server = replace(
        stdio_connector(root, "observe"), env=(("AXIOM_MCP_FIXTURE_SECRET", "AXIOM_TEST_TOKEN"),)
    )
    driver = DocumentDriver(
        stages=[
            [action("local", "observe", label="first")],
            [action("local", "observe", label="second")],
        ]
    )
    async with Runtime.open(configured(tmp_path, server), model_factory=driver.factory) as runtime:
        chat = await runtime.store.create_chat()
        saved = await saved_turn(runtime, chat)
        result = await native_results(runtime, saved)
        assert [message.artifact["structured_content"] for message in result] == [
            {
                "count": count,
                "readback": label,
                "credential": "[redacted]",
                "unrelated_present": False,
            }
            for count, label in enumerate(("first", "second"), 1)
        ]
        assert all("fixture-secret-value" not in message.content for message in result)
        assert "fixture-secret-value" not in json.dumps(saved.selection)
        assert "fixture-secret-value" not in json.dumps(saved.outcome)
        assert (root / "observation.txt").read_text(encoding="utf-8") == "second"
        assert len(children) == 1 and children[0].returncode is not None


@pytest.mark.parametrize("token", ["fixture-bearer-token", "wrong-token", None])
async def test_streamable_http_credential_in_process(tmp_path, monkeypatch, token):
    root = tmp_path / "http"
    app = fixture_server(root).http_app(path="/mcp", stateless_http=True, json_response=True)
    if token is not None:
        monkeypatch.setenv("AXIOM_HTTP_FIXTURE_TOKEN", token)
    else:
        monkeypatch.delenv("AXIOM_HTTP_FIXTURE_TOKEN", raising=False)
    server = replace(connector("http", "observe"), bearer_token_env="AXIOM_HTTP_FIXTURE_TOKEN")
    original = mcp._transport

    async def authenticated(scope, receive, send):
        if dict(scope["headers"]).get(b"authorization") != b"Bearer fixture-bearer-token":
            await Response(status_code=401)(scope, receive, send)
        else:
            await app(scope, receive, send)

    def transport(config, stack):
        connection, secrets = original(config, stack)
        connection.httpx_client_factory = lambda **kwargs: httpx2.AsyncClient(
            transport=StreamingASGITransport(authenticated), **kwargs
        )
        return connection, secrets

    monkeypatch.setattr(mcp, "_transport", transport)
    driver = DocumentDriver(stages=[[action("http", "observe", label="streamable HTTP")]])
    async with (
        app.router.lifespan_context(app),
        Runtime.open(configured(tmp_path, server), model_factory=driver.factory) as runtime,
    ):
        chat = await runtime.store.create_chat()
        saved = await saved_turn(runtime, chat)
        (entry,) = receipts(saved)
        if token == "fixture-bearer-token":
            assert entry["status"] == "success"
            assert (root / "observation.txt").read_text(encoding="utf-8") == "streamable HTTP"
        else:
            assert entry["status"] == "unavailable"
            assert not (root / "observation.txt").exists()
        if token:
            assert token not in json.dumps(saved.outcome)


@pytest.mark.parametrize("outcome", ["wait", "exit"])
async def test_stdio_timeout_and_disconnect_report_unknown_after_fixture_write(
    tmp_path, children, outcome
):
    root = tmp_path / "local"
    server = stdio_connector(root, "lose_result", call_timeout=1.0)
    driver = DocumentDriver(stages=[[action("local", "lose_result", outcome=outcome)]])
    async with Runtime.open(configured(tmp_path, server), model_factory=driver.factory) as runtime:
        chat = await runtime.store.create_chat()
        saved = await saved_turn(runtime, chat)
        assert (root / "dispatches.txt").read_text(encoding="utf-8").splitlines() == [outcome]
        (entry,) = receipts(saved)
        assert entry["mcp"]["dispatched"] and entry["status"] == "unknown"
        (message,) = await native_results(runtime, saved)
        assert message.status == "error"
        expected = "timed out" if outcome == "wait" else "lost its result"
        assert expected in message.content
        assert len(children) == 1 and children[0].returncode is not None


async def test_stdio_stop_closes_child_and_resume_does_not_redispatch(tmp_path, children):
    root = tmp_path / "local"
    server = stdio_connector(root, "lose_result", call_timeout=30.0)
    driver = DocumentDriver(stages=[[action("local", "lose_result", outcome="wait")]])
    async with Runtime.open(configured(tmp_path, server), model_factory=driver.factory) as runtime:
        chat = await runtime.store.create_chat()
        run = await runtime.submit(chat.id, "Stop the fixture after dispatch.", "pro", "stop")
        marker = root / "dispatches.txt"
        async with asyncio.timeout(18):
            while not marker.exists():
                await asyncio.sleep(0.02)
        stopped = await asyncio.wait_for(runtime.stop(run.id), timeout=15)
        assert stopped.status == "interrupted"
        assert receipts(stopped)[0]["status"] == "unknown"
        assert len(children) == 1 and children[0].returncode is not None

        await runtime.resume(run.id)
        await idle(runtime)
        saved = await runtime.store.get_run(run.id)
        assert saved.status == "completed", saved.outcome
        assert marker.read_text(encoding="utf-8").splitlines() == ["wait"]
        assert len(children) == 2 and all(child.returncode is not None for child in children)
        (message,) = await native_results(runtime, saved)
        assert "already dispatched" in message.content


async def test_stdio_discovery_timeout_reaps_child_and_chat_continues(tmp_path, children):
    server = MCPConfig(
        "local",
        True,
        "stdio",
        command=sys.executable,
        args=("-c", "import time; time.sleep(30)"),
        tools=("observe",),
        connect_timeout_seconds=0.8,
    )
    driver = DocumentDriver()
    async with Runtime.open(configured(tmp_path, server), model_factory=driver.factory) as runtime:
        chat = await runtime.store.create_chat()
        saved = await saved_turn(runtime, chat)
        connection = next(
            entry
            for entry in saved.outcome["work_trace"]["entries"]
            if entry["kind"] == "mcp_connection"
        )
        assert connection["status"] == "unavailable" and "timed out" in connection["text"]
        assert len(children) == 1 and children[0].returncode is not None


async def test_changed_schema_stays_unavailable_on_resume(tmp_path, monkeypatch):
    settings = configured(tmp_path, connector("fixture", "observe"))
    server = fixture_server(tmp_path / "initial")
    monkeypatch.setattr(mcp, "_transport", lambda config, stack: (server, ()))
    driver = DocumentDriver(stages=[[action("fixture", "observe", label="old input")]])
    driver.block("Inspect the fixture.")
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        chat = await runtime.store.create_chat()
        run = await runtime.submit(chat.id, "Inspect the fixture.", "pro", "inspect")
        await driver.wait_started("Inspect the fixture.")
        stopped = await runtime.stop(run.id)
        assert stopped.status == "interrupted"
        assert stopped.outcome["work_trace"]["mcp_catalog"]

    server = FastMCP("changed-fixture")

    @server.tool
    def observe(number: int) -> int:
        (tmp_path / "unexpected.txt").touch()
        return number

    driver.releases["Inspect the fixture."].set()
    async with Runtime.open(settings, model_factory=driver.factory) as runtime:
        await runtime.resume(run.id)
        await idle(runtime)
        saved = await runtime.store.get_run(run.id)
        assert saved.status == "completed", saved.outcome
        (entry,) = receipts(saved)
        assert entry["status"] == "unavailable" and not entry["mcp"]["dispatched"]
        assert not (tmp_path / "unexpected.txt").exists()
