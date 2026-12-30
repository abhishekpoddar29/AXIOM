"""Tests for model-level file/image attachments and live system status API."""

from __future__ import annotations

import base64
import struct
import zlib
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import HumanMessage
from test_runtime import Driver

from axiom.app import create_app
from axiom.config import load_settings

ROOT = Path(__file__).resolve().parents[1]


def _tiny_png() -> bytes:
    """Create a valid 1x1 PNG image without external libraries."""
    sig = b"\x89PNG\r\n\x1a\n"

    def chunk(kind: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(kind + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    idat = zlib.compress(b"\x00\x00\x00\x00")
    return sig + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


@pytest.fixture
def settings(tmp_path: Path):
    return replace(
        load_settings(ROOT / "config.toml", environ={"AXIOM_DATA_DIR": str(tmp_path / "data")}),
        project_mounts=(),
    )


def _headers() -> dict[str, str]:
    return {"Origin": "http://127.0.0.1:7860", "Content-Type": "application/json"}


def test_text_and_image_attachments_reach_model_and_serve_cleanly(settings):
    driver = Driver()
    app = create_app(settings, model_factory=driver.factory)
    png_bytes = _tiny_png()
    png_b64 = base64.b64encode(png_bytes).decode("ascii")

    with TestClient(app, base_url="http://127.0.0.1:7860") as client:
        ws = client.get("/api/v1/workspace").json()
        models = {m["key"]: m for m in ws["models"]}
        assert models["flash"]["supports_vision"] is True
        assert models["pro"]["supports_vision"] is False

        chat = client.post("/api/v1/chats", json={"title": "Attach test"}, headers=_headers()).json()
        chat_id = chat["id"]

        # Reject image on non-vision model cleanly with 422.
        bad = client.post(
            f"/api/v1/chats/{chat_id}/messages",
            json={
                "text": "Check this screenshot",
                "model_key": "pro",
                "submission_id": str(uuid4()),
                "attachments": [
                    {
                        "name": "shot.png",
                        "kind": "image",
                        "mime_type": "image/png",
                        "data_b64": png_b64,
                    }
                ],
            },
            headers=_headers(),
        )
        assert bad.status_code == 422
        assert "vision" in bad.json()["detail"].lower()

        # Reject fake image bytes with wrong magic header.
        spoof = client.post(
            f"/api/v1/chats/{chat_id}/messages",
            json={
                "text": "Fake png",
                "model_key": "flash",
                "submission_id": str(uuid4()),
                "attachments": [
                    {
                        "name": "fake.png",
                        "kind": "image",
                        "mime_type": "image/png",
                        "data_b64": base64.b64encode(b"not a real png").decode("ascii"),
                    }
                ],
            },
            headers=_headers(),
        )
        assert spoof.status_code == 422

        # Submit both a valid PNG image and a text code file to vision-capable flash model.
        ok = client.post(
            f"/api/v1/chats/{chat_id}/messages",
            json={
                "text": "Review the screenshot and config",
                "model_key": "flash",
                "submission_id": str(uuid4()),
                "attachments": [
                    {
                        "name": "ui.png",
                        "kind": "image",
                        "mime_type": "image/png",
                        "data_b64": png_b64,
                    },
                    {
                        "name": "app.py",
                        "kind": "text",
                        "mime_type": "text/x-python",
                        "content": "print('hello axiom')\n",
                    },
                ],
            },
            headers=_headers(),
        )
        assert ok.status_code == 202

        # Wait for the background worker to complete the run.
        import time

        snap = None
        for _ in range(80):
            snap = client.get(f"/api/v1/chats/{chat_id}").json()
            if snap["runs"] and snap["runs"][0]["status"] == "completed":
                break
            time.sleep(0.05)
        assert snap is not None
        assert snap["runs"][0]["status"] == "completed"
        atts = snap["runs"][0]["attachments"]
        assert len(atts) == 2
        img_att = next(a for a in atts if a["kind"] == "image")
        txt_att = next(a for a in atts if a["kind"] == "text")
        assert img_att["name"] == "ui.png"
        assert txt_att["name"] == "app.py"

        # Serve image attachment safely over API.
        served = client.get(f"/api/v1/chats/{chat_id}/attachments/{img_att['id']}")
        assert served.status_code == 200
        assert served.content == png_bytes
        assert served.headers["content-type"] == "image/png"
        assert served.headers["x-content-type-options"] == "nosniff"
        assert served.headers["content-security-policy"] == "default-src 'none'; sandbox"

        # Text attachment must always be stored and served as sandboxed text/plain attachment.
        assert txt_att["mime_type"] == "text/plain"
        served_txt = client.get(f"/api/v1/chats/{chat_id}/attachments/{txt_att['id']}")
        assert served_txt.status_code == 200
        assert served_txt.headers["content-type"].startswith("text/plain")
        assert served_txt.headers["content-disposition"] == 'attachment; filename="app.py"'
        assert served_txt.headers["content-security-policy"] == "default-src 'none'; sandbox"
        assert served_txt.headers["x-content-type-options"] == "nosniff"

        # Untrusted text/html or image/svg+xml MIME claims on text attachments cannot trigger XSS.
        xss_attempt = client.post(
            f"/api/v1/chats/{chat_id}/messages",
            json={
                "text": "Check this snippet",
                "model_key": "flash",
                "submission_id": str(uuid4()),
                "attachments": [
                    {
                        "name": "page.html",
                        "kind": "text",
                        "mime_type": "text/html",
                        "content": "<script>alert(1)</script>",
                    }
                ],
            },
            headers=_headers(),
        )
        assert xss_attempt.status_code == 202
        for _ in range(80):
            snap2 = client.get(f"/api/v1/chats/{chat_id}").json()
            if len(snap2["runs"]) >= 2 and snap2["runs"][1]["status"] == "completed":
                break
            time.sleep(0.05)
        html_att = snap2["runs"][1]["attachments"][0]
        assert html_att["mime_type"] == "text/plain"
        served_html = client.get(f"/api/v1/chats/{chat_id}/attachments/{html_att['id']}")
        assert served_html.status_code == 200
        assert served_html.headers["content-type"].startswith("text/plain")
        assert "attachment" in served_html.headers["content-disposition"]
        assert served_html.headers["content-security-policy"] == "default-src 'none'; sandbox"

        # Verify model actually received multimodal blocks (text + image_url) with attached code.
        assert driver.calls
        human_msgs = [m for m in driver.calls[0].messages if isinstance(m, HumanMessage)]
        assert human_msgs
        content = human_msgs[-1].content
        assert isinstance(content, list)
        text_part = next(b["text"] for b in content if b["type"] == "text")
        img_part = next(b for b in content if b["type"] == "image_url")
        assert "Review the screenshot and config" in text_part
        assert '<attached_file name="app.py"' in text_part
        assert "print('hello axiom')" in text_part
        assert img_part["image_url"]["url"].startswith("data:image/png;base64,")

        # Deleting the chat purges persisted attachment files from disk.
        att_dir = settings.data_dir / "attachments" / chat_id
        assert att_dir.exists()
        deleted = client.delete(f"/api/v1/chats/{chat_id}", headers=_headers())
        assert deleted.status_code == 204
        assert not att_dir.exists()


def test_system_status_endpoint_reports_capabilities(settings):
    driver = Driver()
    app = create_app(settings, model_factory=driver.factory)
    with TestClient(app, base_url="http://127.0.0.1:7860") as client:
        res = client.get("/api/v1/system/status")
        assert res.status_code == 200
        body = res.json()
        assert body["diagnostics"]["status"] == "ok"
        assert body["diagnostics"]["phase"] == 7
        assert body["sandbox"]["configured"] is False
        assert body["windows_connector"]["configured"] is False
        assert isinstance(body["mcp_servers"], list)
        assert body["active_runs"] == 0
