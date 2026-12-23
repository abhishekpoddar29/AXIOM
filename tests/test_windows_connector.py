"""Exercise the host transport with a fake dialog and no Windows filesystem operations."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from axiom.windows_connector import create_app

TOKEN = "a" * 32
AUTH = {"Authorization": f"Bearer {TOKEN}"}
BASE = "http://127.0.0.1:8788"


class Files:
    def __init__(self):
        self.grants: list[Path] = []

    def grant(self, path: Path) -> dict:
        self.grants.append(path)
        return {
            "grant_id": "selected-folder",
            "host_path": str(path),
            "root_identity": {"device": 1, "inode": 42},
        }

    async def dispatch(self, action: str, body: dict) -> dict:
        return {"action": action, "body": body}


async def test_connector_requires_token_and_disallows_browser_requests():
    async def unavailable():
        pytest.fail("An unauthorized call opened the picker.")

    files = Files()
    app = create_app(files, TOKEN, picker=unavailable)
    async with AsyncClient(transport=ASGITransport(app=app), base_url=BASE) as client:
        absent = await client.post("/v1/pick", json={})
        assert absent.status_code == 401
        assert absent.headers["www-authenticate"] == "Bearer"
        wrong = await client.post("/v1/pick", json={}, headers={"Authorization": "Bearer wrong"})
        assert wrong.status_code == 401
        browser = await client.post("/v1/pick", json={}, headers={**AUTH, "Origin": BASE})
        assert browser.status_code == 403
        assert "access-control-allow-origin" not in browser.headers
        site = await client.post("/v1/pick", json={}, headers={**AUTH, "Sec-Fetch-Site": "same-origin"})
        assert site.status_code == 403
        health = await client.post("/v1/health", json={}, headers=AUTH)
        assert health.json() == {"status": "ok"}
        inspect = await client.post("/v1/inspect", json={"grant_id": "opaque"}, headers=AUTH)
        assert inspect.json() == {"action": "inspect", "body": {"grant_id": "opaque"}}
    assert not files.grants


@pytest.mark.parametrize("cancelled", [False, True])
async def test_picker_only_grants_its_native_result_and_supports_cancel(
    tmp_path: Path, cancelled: bool
):
    selected = tmp_path / "Folder with spaces"
    calls = 0

    async def picker():
        nonlocal calls
        calls += 1
        return None if cancelled else selected

    files = Files()
    app = create_app(files, TOKEN, picker=picker)
    async with AsyncClient(transport=ASGITransport(app=app), base_url=BASE, headers=AUTH) as client:
        supplied = await client.post("/v1/pick", json={"path": "C:/never-grant"})
        assert supplied.status_code == 422
        assert not calls and not files.grants
        chosen = await client.post("/v1/pick", json={})
        assert chosen.status_code == 200
        if cancelled:
            assert chosen.json() is None
            assert not files.grants
        else:
            assert chosen.json() == {
                "grant_id": "selected-folder",
                "host_path": str(selected),
                "root_identity": {"device": 1, "inode": 42},
            }
            assert files.grants == [selected]
    assert calls == 1


async def test_picker_rejects_a_second_open_request():
    opened, release = asyncio.Event(), asyncio.Event()

    async def picker():
        opened.set()
        await release.wait()
        return None

    app = create_app(Files(), TOKEN, picker=picker)
    async with AsyncClient(transport=ASGITransport(app=app), base_url=BASE, headers=AUTH) as client:
        first = asyncio.create_task(client.post("/v1/pick", json={}))
        try:
            await asyncio.wait_for(opened.wait(), timeout=5)
            assert (await client.post("/v1/pick", json={})).status_code == 409
        finally:
            release.set()
            chosen = await first
        assert chosen.status_code == 200
        assert chosen.json() is None
