"""Private Docker-to-Windows transport for explicitly chosen project folders."""

from __future__ import annotations

import asyncio
import json
from http.client import HTTPConnection, HTTPException
from urllib.parse import urlparse

from axiom.config import WindowsConnectorConfig

WINDOWS_MOUNT_PREFIX = "windows:"
_MAX_RESPONSE_BYTES = 32 * 1024 * 1024


class WindowsConnectorError(OSError):
    """The Windows workspace request could not be established."""


class WindowsClient:
    def __init__(self, config: WindowsConnectorConfig):
        self.endpoint = urlparse(config.url)
        self.token = config.token

    async def request(self, action: str, **body) -> dict | None:
        return await asyncio.to_thread(self._request, action, body)

    def _request(self, action: str, body: dict) -> dict | None:
        connection = HTTPConnection(
            self.endpoint.hostname, self.endpoint.port, timeout=135 if action == "pick" else 30
        )
        try:
            connection.request(
                "POST",
                f"/v1/{action}",
                json.dumps(body).encode("utf-8"),
                {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
            )
            with connection.getresponse() as response:
                status = response.status
                encoded = response.read(_MAX_RESPONSE_BYTES + 1)
        except (OSError, HTTPException) as exc:
            raise WindowsConnectorError(
                "Start the Windows connector on your Windows desktop, then try again."
            ) from exc
        finally:
            connection.close()
        if len(encoded) > _MAX_RESPONSE_BYTES:
            raise WindowsConnectorError("The Windows connector response exceeded its size limit.")
        if status in {401, 403}:
            raise WindowsConnectorError("Check that AXIOM and the connector use the same AXIOM_WINDOWS_TOKEN.")
        try:
            result = json.loads(encoded)
        except (ValueError, UnicodeError) as exc:
            raise WindowsConnectorError("The Windows connector returned an invalid response.") from exc
        if status != 200:
            detail = result.get("detail") if isinstance(result, dict) else None
            raise WindowsConnectorError(
                detail if isinstance(detail, str) else "The Windows connector rejected the request."
            )
        if result is not None and not isinstance(result, dict):
            raise WindowsConnectorError("The Windows connector returned an invalid response.")
        return result
