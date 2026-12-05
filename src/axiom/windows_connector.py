"""Authenticated host-side transport for user-selected Windows project folders."""

from __future__ import annotations

import argparse
import asyncio
import base64
import hmac
import ipaddress
import json
import os
import subprocess
from collections.abc import Awaitable, Callable
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request, Response

from axiom.workspace import WorkspaceError

if TYPE_CHECKING:
    from axiom.windows_files import WindowsFiles

PORT = 8788
PICKER_TIMEOUT = 120
_BODY_TIMEOUT = 10
_REQUEST_LIMIT = 8 * 1024 * 1024
_RESPONSE_LIMIT = 12 * 1024 * 1024
_PRIVATE_NETWORKS = tuple(
    ipaddress.ip_network(address) for address in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)


def _bearer(token: str) -> bytes:
    if not (
        32 <= len(token) <= 256
        and token.isascii()
        and token.isprintable()
        and not any(character.isspace() for character in token)
    ):
        raise ValueError(
            "Set AXIOM_WINDOWS_TOKEN to a secret of 32–256 printable ASCII characters without spaces."
        )
    return f"Bearer {token}".encode("ascii")


def _check_request(request: Request, expected: bytes) -> None:
    if "origin" in request.headers or "sec-fetch-site" in request.headers:
        raise HTTPException(403, "The Windows connector accepts calls from the AXIOM server.")
    authorization = request.headers.getlist("authorization")
    if len(authorization) != 1 or not hmac.compare_digest(authorization[0].encode("latin-1"), expected):
        raise HTTPException(
            401, "Windows connector authentication failed.", headers={"WWW-Authenticate": "Bearer"}
        )
    media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media_type != "application/json":
        raise HTTPException(415, "Send a JSON request to the Windows connector.")


def _reject_constant(value: str) -> None:
    raise ValueError("Non-finite values are not JSON.")


async def _request_body(request: Request) -> dict:
    raw = bytearray()
    try:
        async with asyncio.timeout(_BODY_TIMEOUT):
            async for chunk in request.stream():
                if len(raw) + len(chunk) > _REQUEST_LIMIT:
                    raise HTTPException(413, "The Windows connector request exceeds 8 MiB.")
                raw.extend(chunk)
    except TimeoutError:
        raise HTTPException(408, "The Windows connector request timed out.") from None
    try:
        body = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
    except (ValueError, RecursionError):
        raise HTTPException(422, "Send a valid UTF-8 JSON object.") from None
    if not isinstance(body, dict):
        raise HTTPException(422, "Send a JSON object.")
    return body


async def _pick_windows_folder() -> Path | None:
    script = Path(__file__).with_name("windows_picker.ps1").read_text(encoding="utf-8")
    # Only the bundled program enters PowerShell. The request supplies no path or code.
    command = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    powershell = (
        Path(os.environ.get("SystemRoot", r"C:\Windows"))
        / "System32"
        / "WindowsPowerShell"
        / "v1.0"
        / "powershell.exe"
    )
    environment = {
        key: value
        for key, value in os.environ.items()
        if key.upper() not in {"AXIOM_WINDOWS_TOKEN", "DEEPSEEK_API_KEY"}
    }
    process = await asyncio.create_subprocess_exec(
        str(powershell),
        "-NoLogo",
        "-NoProfile",
        "-NonInteractive",
        "-STA",
        "-EncodedCommand",
        command,
        stdout=asyncio.subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW,
        env=environment,
    )
    try:
        stdout, _ = await asyncio.wait_for(process.communicate(), PICKER_TIMEOUT)
    except (TimeoutError, asyncio.CancelledError):
        with suppress(ProcessLookupError):
            process.kill()
        await process.wait()
        raise
    if process.returncode != 0:
        raise OSError("The Windows folder picker failed.")
    result = json.loads(stdout.decode("utf-8"))
    if result is None:
        return None
    if not isinstance(result, str) or not Path(result).is_absolute():
        raise OSError("The Windows folder picker returned an invalid folder.")
    return Path(result)


def create_app(
    files: WindowsFiles,
    token: str,
    *,
    picker: Callable[[], Awaitable[Path | None]] = _pick_windows_folder,
) -> FastAPI:
    """Serve the connector without exposing credentials or a path-based grant API."""
    expected = _bearer(token)
    picker_lock = asyncio.Lock()
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.post("/v1/{action}")
    async def dispatch(request: Request, action: str) -> Response:
        _check_request(request, expected)
        body = await _request_body(request)
        try:
            if action in {"health", "pick"} and body:
                raise HTTPException(422, "This connector action accepts an empty object.")
            if action == "health":
                result = {"status": "ok"}
            elif action == "pick":
                if picker_lock.locked():
                    raise HTTPException(409, "The Windows folder picker is already open.")
                async with picker_lock:
                    folder = await picker()
                    result = await asyncio.to_thread(files.grant, folder) if folder else None
            else:
                result = await files.dispatch(action, body)
        except WorkspaceError as exc:
            raise HTTPException(409, str(exc)) from None
        except TimeoutError:
            raise HTTPException(408, "The Windows folder picker timed out. Open it again.") from None
        except (OSError, ValueError):
            raise HTTPException(503, "The Windows connector could not complete the request.") from None
        content = json.dumps(result, ensure_ascii=True, separators=(",", ":")).encode("ascii")
        if len(content) > _RESPONSE_LIMIT:
            raise HTTPException(413, "The Windows connector response exceeds 12 MiB.")
        return Response(content, media_type="application/json", headers={"Cache-Control": "no-store"})

    return app


def _bind_address(value: str) -> str:
    try:
        address = ipaddress.ip_address(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Enter an explicit IPv4 loopback or private address.") from exc
    if not isinstance(address, ipaddress.IPv4Address) or not (
        address.is_loopback or any(address in network for network in _PRIVATE_NETWORKS)
    ):
        raise argparse.ArgumentTypeError("Enter an explicit IPv4 loopback or private address.")
    return str(address)


def main() -> None:
    parser = argparse.ArgumentParser(description="Start the AXIOM Windows folder connector.")
    parser.add_argument("--host", type=_bind_address, default="127.0.0.1")
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--state-dir", type=Path)
    options = parser.parse_args()
    if os.name != "nt":
        parser.error("Run the Windows connector on the signed-in Windows host.")
    if not 1 <= options.port <= 65535:
        parser.error("Choose a port from 1 through 65535.")
    load_dotenv(Path.cwd() / ".env", override=False)
    token = os.environ.get("AXIOM_WINDOWS_TOKEN", "")
    try:
        _bearer(token)
    except ValueError as exc:
        parser.error(str(exc))

    import uvicorn

    from axiom.windows_files import WindowsFiles

    local_data = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    files = WindowsFiles(options.state_dir or local_data / "AXIOM" / "windows-connector")
    uvicorn.run(
        create_app(files, token),
        host=options.host,
        port=options.port,
        workers=1,
        access_log=False,
        proxy_headers=False,
        timeout_graceful_shutdown=5,
    )


if __name__ == "__main__":
    main()
