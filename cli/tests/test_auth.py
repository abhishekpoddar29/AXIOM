"""Tests for PKCE OAuth loopback login, device flow, and gateway usage calls."""

from __future__ import annotations

import base64
import hashlib
import threading
import urllib.request
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from axiom_cli import auth


def test_generate_pkce_s256() -> None:
    verifier, challenge = auth.generate_pkce()
    assert len(verifier) >= 43
    expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    assert challenge == expected


def test_login_pkce_loopback_exchanges_code(monkeypatch: pytest.MonkeyPatch) -> None:
    captured_token_body: dict[str, str] = {}

    class _FakeResponse:
        status_code = 200
        text = ""

        def json(self):
            return {
                "virtual_key": "axm_live_abc123",
                "handle": "devuser",
                "email": "dev@example.com",
                "plan": "free",
            }

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, headers=None, json=None):
            assert url.endswith("/auth/token")
            captured_token_body.update(json or {})
            return _FakeResponse()

    monkeypatch.setattr(httpx, "Client", _FakeClient)

    def _simulate_browser(login_url: str) -> None:
        qs = parse_qs(urlparse(login_url).query)
        redirect_uri = qs["redirect_uri"][0]
        state = qs["state"][0]

        def _hit():
            with urllib.request.urlopen(f"{redirect_uri}?code=test-code-42&state={state}", timeout=5) as resp:
                assert resp.status == 200

        threading.Thread(target=_hit, daemon=True).start()

    result = auth.login_pkce(
        "https://axiom-gateway.fly.dev",
        timeout_seconds=10.0,
        open_browser=False,
        on_url=_simulate_browser,
    )
    assert result["virtual_key"] == "axm_live_abc123"
    assert captured_token_body["code"] == "test-code-42"
    assert len(captured_token_body["code_verifier"]) >= 43


def test_login_pkce_rejects_state_mismatch() -> None:
    def _simulate_bad_state(login_url: str) -> None:
        redirect_uri = parse_qs(urlparse(login_url).query)["redirect_uri"][0]

        def _hit():
            with urllib.request.urlopen(f"{redirect_uri}?code=abc&state=wrong-state", timeout=5) as resp:
                assert resp.status == 200

        threading.Thread(target=_hit, daemon=True).start()

    with pytest.raises(auth.LoginError, match="state mismatch"):
        auth.login_pkce(
            "https://axiom-gateway.fly.dev",
            timeout_seconds=10.0,
            open_browser=False,
            on_url=_simulate_bad_state,
        )


def test_login_device_flow_polls_until_ready(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = {"poll": 0}

    class _Resp:
        def __init__(self, status: int, body: dict):
            self.status_code = status
            self._body = body
            self.text = str(body)

        def json(self):
            return self._body

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, headers=None, json=None):
            if url.endswith("/auth/device"):
                return _Resp(
                    200,
                    {
                        "device_code": "dev-123",
                        "user_code": "AXM-9999",
                        "verification_uri": "https://axiom-gateway.fly.dev/auth/device/verify",
                        "interval": 1,
                        "expires_in": 60,
                    },
                )
            calls["poll"] += 1
            if calls["poll"] == 1:
                return _Resp(428, {"detail": "authorization_pending"})
            return _Resp(200, {"virtual_key": "axm_live_device_ok", "handle": "sshuser", "plan": "free"})

    monkeypatch.setattr(httpx, "Client", _FakeClient)
    monkeypatch.setattr(auth.time, "sleep", lambda _s: None)

    prompted: list[tuple[str, str]] = []
    res = auth.login_device_flow(
        "https://axiom-gateway.fly.dev",
        on_prompt=lambda uri, code: prompted.append((uri, code)),
    )
    assert prompted == [("https://axiom-gateway.fly.dev/auth/device/verify", "AXM-9999")]
    assert res["virtual_key"] == "axm_live_device_ok"
