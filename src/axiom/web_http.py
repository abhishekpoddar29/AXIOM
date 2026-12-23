"""Bounded HTTP for the public information MCP tools."""

from __future__ import annotations

import ipaddress
import json
import socket
from collections.abc import Mapping
from urllib.parse import urlsplit, urlunsplit

import aiohttp
from fastmcp.exceptions import ToolError

HTTP_TIMEOUT = aiohttp.ClientTimeout(total=10)
# Leave room under the MCP runtime's 8,000-character structured result limit.
RESULT_BUDGET = 7_500
MAX_URL_LENGTH = 2_048


def _is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.scope_id or ip.is_site_local or ip.sixtofour:
            return False
        ip = ip.ipv4_mapped or ip
    return ip.is_global and not ip.is_multicast and not ip.is_reserved


def public_url(value: str) -> str:
    """Check URL syntax. The socket factory checks the resolved address separately."""
    try:
        if len(value) > MAX_URL_LENGTH or any(
            char == "\\" or char.isspace() or not char.isprintable() for char in value
        ):
            raise ValueError
        url = urlsplit(value)
        if url.scheme not in {"http", "https"} or url.hostname is None or "@" in url.netloc:
            raise ValueError
        default_port = 443 if url.scheme == "https" else 80
        if url.port not in {None, default_port}:
            raise ValueError
        host = url.hostname.encode("idna").decode("ascii").rstrip(".").lower()
        try:
            public = _is_public(host)
        except ValueError:
            public = "." in host and not host.endswith(
                (".localhost", ".local", ".internal", ".home", ".lan", ".test")
            )
        if not public:
            raise ValueError
        authority = f"[{host}]" if ":" in host else host
        normalized = urlunsplit((url.scheme, authority, url.path or "/", url.query, ""))
        if len(normalized) > MAX_URL_LENGTH:
            raise ValueError
        return normalized
    except (ValueError, UnicodeError):
        raise ToolError(
            "Use a public HTTP(S) URL on its standard port, without credentials."
        ) from None


def public_socket(addr_info) -> socket.socket:
    """Validate the exact resolved address aiohttp will connect to."""
    family, kind, protocol, _, address = addr_info
    if not _is_public(address[0]):
        raise ToolError("The page resolved to a non-public network address.")
    return socket.socket(family, kind, protocol)


async def read_prefix(response: aiohttp.ClientResponse, limit: int) -> tuple[bytes, bool]:
    data = bytearray()
    async for chunk in response.content.iter_chunked(16_384):
        remaining = limit - len(data)
        data.extend(chunk[:remaining])
        if len(chunk) > remaining:
            return bytes(data), True
    return bytes(data), False


async def request_json(
    session: aiohttp.ClientSession,
    provider: str,
    method: str,
    url: str,
    *,
    headers: Mapping[str, str] | None = None,
    max_bytes: int = 512 * 1_024,
    **kwargs,
) -> dict:
    """Call a fixed provider endpoint without forwarding credentials on redirects."""
    data = await request_bytes(
        session, provider, method, url, headers=headers, max_bytes=max_bytes, **kwargs
    )
    try:
        payload = json.loads(data)
    except (ValueError, RecursionError):
        payload = None
    if not isinstance(payload, dict) or payload.get("error"):
        raise ToolError(f"{provider} returned an invalid response.")
    return payload


async def request_bytes(
    session: aiohttp.ClientSession,
    provider: str,
    method: str,
    url: str,
    *,
    headers: Mapping[str, str] | None = None,
    max_bytes: int = 512 * 1_024,
    **kwargs,
) -> bytes:
    try:
        async with session.request(
            method, url, headers=headers, allow_redirects=False, **kwargs
        ) as response:
            if response.status in {401, 403}:
                detail = (
                    " Check the provider credential."
                    if headers and ("Authorization" in headers or "X-API-KEY" in headers)
                    else ""
                )
                raise ToolError(f"{provider} denied access.{detail}")
            if response.status == 429:
                raise ToolError(f"{provider} reached a rate or quota limit.")
            if not 200 <= response.status < 300:
                raise ToolError(f"{provider} returned HTTP {response.status}.")
            data, too_large = await read_prefix(response, max_bytes)
    except TimeoutError:
        raise ToolError(f"{provider} did not respond before the deadline.") from None
    except aiohttp.ClientError:
        raise ToolError(f"Could not reach {provider}.") from None
    if too_large:
        raise ToolError(f"{provider} returned more data than the tool can read.")
    return data


def json_size(value) -> int:
    return len(json.dumps(value, separators=(",", ":")))


def text_prefix(text: str, budget: int) -> str:
    """Take a prefix that fits an ASCII-encoded JSON string budget."""
    low, high = 0, min(len(text), max(0, budget))
    while low < high:
        end = (low + high + 1) // 2
        if json_size(text[:end]) - 2 <= budget:
            low = end
        else:
            high = end - 1
    return text[:low]
