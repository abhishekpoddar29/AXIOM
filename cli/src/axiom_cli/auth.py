"""OAuth 2.0 PKCE loopback login and SSH device-flow client for AXIOM Gateway."""

from __future__ import annotations

import base64
import hashlib
import os
import secrets
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

from axiom_cli import __version__

_SUCCESS_HTML = b"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8" /><title>AXIOM Signed In</title>
<style>
  body { margin: 0; min-height: 100vh; display: grid; place-items: center;
         background: #0b1114; color: #e6f0f5; font: 15px/1.6 Inter, system-ui, sans-serif; }
  main { padding: 28px; border-radius: 14px; border: 1px solid rgba(148,210,235,.22);
         background: #10191f; text-align: center; max-width: 420px; }
  h1 { margin: 0 0 8px; color: #38bdf8; font-size: 20px; }
  p { margin: 0; color: #9db6c4; }
</style></head>
<body><main><h1>AXIOM Connected</h1><p>You can close this tab and return to your terminal.</p></main></body>
</html>"""


class LoginError(RuntimeError):
    """Raised when CLI authentication cannot be completed."""


def generate_pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def is_headless_session() -> bool:
    return bool(
        os.environ.get("SSH_CLIENT")
        or os.environ.get("SSH_CONNECTION")
        or os.environ.get("CODESPACES")
    )


def login_pkce(
    gateway_url: str,
    *,
    timeout_seconds: float = 180.0,
    open_browser: bool = True,
    on_url=None,
) -> dict[str, Any]:
    """Run Authorization Code + PKCE against the AXIOM Gateway using a 127.0.0.1 callback."""
    verifier, challenge = generate_pkce()
    expected_state = secrets.token_urlsafe(24)
    result: dict[str, str | None] = {"code": None, "state": None, "error": None}
    received = threading.Event()

    class _CallbackHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path != "/callback":
                self.send_response(404)
                self.end_headers()
                return
            qs = parse_qs(parsed.query)
            result["code"] = (qs.get("code") or [None])[0]
            result["state"] = (qs.get("state") or [None])[0]
            result["error"] = (qs.get("error") or [None])[0]
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(_SUCCESS_HTML)
            received.set()

        def log_message(self, format: str, *args: object) -> None:
            return None

    server = HTTPServer(("127.0.0.1", 0), _CallbackHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        redirect_uri = f"http://127.0.0.1:{port}/callback"
        login_url = f"{gateway_url.rstrip('/')}/auth/cli?" + urlencode(
            {
                "redirect_uri": redirect_uri,
                "code_challenge": challenge,
                "state": expected_state,
            }
        )
        if on_url:
            on_url(login_url)
        if open_browser:
            webbrowser.open(login_url)
        if not received.wait(timeout=timeout_seconds):
            raise LoginError("Timed out waiting for browser sign-in. Try `axiom login` again.")
    finally:
        server.shutdown()
        server.server_close()

    if result["error"]:
        raise LoginError(f"Sign-in was declined: {result['error']}")
    if result["state"] != expected_state:
        raise LoginError("Sign-in state mismatch. Please retry `axiom login`.")
    if not result["code"]:
        raise LoginError("No authorization code was returned by the gateway.")

    with httpx.Client(timeout=20.0) as client:
        resp = client.post(
            f"{gateway_url.rstrip('/')}/auth/token",
            headers={"X-Axiom-Client-Version": __version__},
            json={"code": result["code"], "code_verifier": verifier},
        )
    if resp.status_code != 200:
        detail = _error_detail(resp)
        raise LoginError(f"Could not complete sign-in ({resp.status_code}): {detail}")
    return resp.json()


def login_device_flow(gateway_url: str, *, on_prompt=None) -> dict[str, Any]:
    """Run headless device-code login for SSH/remote terminals."""
    base = gateway_url.rstrip("/")
    with httpx.Client(timeout=20.0) as client:
        start = client.post(f"{base}/auth/device", headers={"X-Axiom-Client-Version": __version__})
        if start.status_code != 200:
            raise LoginError(f"Could not start device login ({start.status_code}).")
        info = start.json()
        if on_prompt:
            on_prompt(info["verification_uri"], info["user_code"])
        interval = max(2, int(info.get("interval", 3)))
        deadline = time.monotonic() + float(info.get("expires_in", 600))
        while time.monotonic() < deadline:
            time.sleep(interval)
            poll = client.post(
                f"{base}/auth/device/token",
                headers={"X-Axiom-Client-Version": __version__},
                json={"device_code": info["device_code"]},
            )
            if poll.status_code == 200:
                return poll.json()
            if poll.status_code == 428:
                continue
            raise LoginError(f"Device login expired or failed: {_error_detail(poll)}")
    raise LoginError("Device login timed out. Run `axiom login --device-flow` again.")


def fetch_usage(gateway_url: str, api_key: str) -> dict[str, Any]:
    with httpx.Client(timeout=15.0) as client:
        resp = client.get(
            f"{gateway_url.rstrip('/')}/v1/me/usage",
            headers={
                "Authorization": f"Bearer {api_key}",
                "X-Axiom-Client-Version": __version__,
            },
        )
    if resp.status_code == 401:
        raise LoginError("Your AXIOM session key is invalid or revoked. Run `axiom login`.")
    if resp.status_code != 200:
        raise LoginError(f"Gateway returned HTTP {resp.status_code}: {_error_detail(resp)}")
    return resp.json()


def revoke_key(gateway_url: str, api_key: str) -> None:
    try:
        with httpx.Client(timeout=10.0) as client:
            client.post(
                f"{gateway_url.rstrip('/')}/auth/revoke",
                headers={"Authorization": f"Bearer {api_key}"},
            )
    except httpx.HTTPError:
        pass


def _error_detail(resp: httpx.Response) -> str:
    try:
        body = resp.json()
        if isinstance(body, dict) and isinstance(body.get("detail"), str):
            return body["detail"]
    except ValueError:
        pass
    return resp.text[:200] or f"HTTP {resp.status_code}"
