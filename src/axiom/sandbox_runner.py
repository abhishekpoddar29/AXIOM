"""Narrow loopback host runner executing hardened Docker checks for AXIOM Phase 6.

Security model (mirrors windows_connector.py):
- Runs on the host loopback (127.0.0.1:8789) with bearer token AXIOM_SANDBOX_TOKEN.
- The main AXIOM container never mounts /var/run/docker.sock.
- Calls `docker` strictly via argument arrays (never a host shell) with a stripped environment.
- Operates only on pre-approved local images (--pull never) and containers carrying
  verified ownership labels (io.axiom.managed=true, io.axiom.candidate=<id>).
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import hmac
import ipaddress
import json
import os
import re
import struct
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import StreamingResponse

from axiom.snapshot import SnapshotError, SnapshotManifest, read_tar_files, verify_exact_tar

PORT = 8789
DEFAULT_ALLOWED_IMAGES = frozenset({"axiom-check-python", "axiom-check-web"})
MANAGED_LABEL = "io.axiom.managed"
CANDIDATE_LABEL = "io.axiom.candidate"
IMAGE_LABEL = "io.axiom.image"
KEYFRAMES_DIR = "/tmp/axiom-keyframes"
MAX_KEYFRAMES = 12
MAX_KEYFRAME_BYTES = 2 * 1024 * 1024
MAX_DEPS_PACKAGES = 20
MAX_DEPS_ARCHIVE_BYTES = 128 * 1024 * 1024
MAX_PREVIEW_REQ_BYTES = 8 * 1024 * 1024
MAX_PREVIEW_RESP_BYTES = 16 * 1024 * 1024

_BODY_TIMEOUT = 30.0
_REQUEST_LIMIT = 36 * 1024 * 1024
_RESPONSE_LIMIT = 36 * 1024 * 1024
_CONTAINER_ID_RE = re.compile(r"^[a-f0-9]{12,64}$")
_CANDIDATE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_PY_PKG_RE = re.compile(
    r"^([A-Za-z0-9](?:[A-Za-z0-9._-]{0,126}[A-Za-z0-9])?)"
    r"(?:(==|>=|<=|~=|!=|>|<)([A-Za-z0-9._*+-]{1,64}))?$"
)
_NODE_PKG_RE = re.compile(
    r"^((?:@[a-z0-9][a-z0-9._-]{0,63}/)?[a-z0-9][a-z0-9._-]{0,127})"
    r"(?:@([0-9A-Za-z._^~-]{1,64}))?$"
)
_PREVIEW_CSP = (
    "default-src 'self' 'unsafe-inline' 'unsafe-eval' data: blob:; "
    "img-src 'self' data: blob:; "
    "style-src 'self' 'unsafe-inline' data:; "
    "script-src 'self' 'unsafe-inline' 'unsafe-eval' blob:; "
    "connect-src 'self'; "
    "frame-ancestors 'self' http://127.0.0.1:* http://localhost:*"
)
_HOP_BY_HOP_HEADERS = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
        "content-length",
    }
)
# Compact stdlib framed HTTP-over-stdio relays executed inside `--network none` containers so
# live previews connect strictly to the container's internal 127.0.0.1 loopback with zero eth0.
_PY_STDIO_RELAY = r"""
import base64, http.client, json, struct, sys
port = int(sys.argv[1])
rin, rout = sys.stdin.buffer, sys.stdout.buffer
def read_exact(n):
    buf = bytearray()
    while len(buf) < n:
        chunk = rin.read(n - len(buf))
        if not chunk:
            return None
        buf.extend(chunk)
    return bytes(buf)
while True:
    hdr = read_exact(4)
    if not hdr:
        break
    length = struct.unpack('>I', hdr)[0]
    raw = read_exact(length)
    if raw is None:
        break
    try:
        req = json.loads(raw.decode('utf-8'))
        conn = http.client.HTTPConnection('127.0.0.1', port, timeout=10)
        headers = {k: v for k, v in (req.get('headers') or {}).items() if k.lower() != 'host'}
        headers['Host'] = f'127.0.0.1:{port}'
        body = base64.b64decode(req.get('body_b64') or '')
        conn.request(req.get('method', 'GET'), req.get('path', '/'), body=body if body else None, headers=headers)
        resp = conn.getresponse()
        data = resp.read(16 * 1024 * 1024 + 1)
        conn.close()
        if len(data) > 16 * 1024 * 1024:
            out = {'status': 502, 'reason': 'Response Too Large', 'headers': [['Content-Type', 'text/plain']], 'body_b64': base64.b64encode(b'Preview response exceeds 16 MiB.').decode('ascii')}
        else:
            out = {'status': resp.status, 'reason': resp.reason, 'headers': [[k, v] for k, v in resp.getheaders()], 'body_b64': base64.b64encode(data).decode('ascii')}
    except Exception as exc:
        out = {'error': f'{type(exc).__name__}: {exc}'}
    encoded = json.dumps(out, separators=(',', ':')).encode('utf-8')
    rout.write(struct.pack('>I', len(encoded)) + encoded)
    rout.flush()
""".strip()

_NODE_STDIO_RELAY = r"""
const http = require('http');
const port = parseInt(process.argv[1], 10);
let buf = Buffer.alloc(0);
let processing = false;
const queue = [];
function send(obj) {
  const data = Buffer.from(JSON.stringify(obj), 'utf8');
  const hdr = Buffer.alloc(4);
  hdr.writeUInt32BE(data.length, 0);
  process.stdout.write(Buffer.concat([hdr, data]));
}
function handleNext() {
  if (processing || queue.length === 0) return;
  processing = true;
  const raw = queue.shift();
  let reqObj;
  try { reqObj = JSON.parse(raw.toString('utf8')); }
  catch (e) { send({ error: String(e) }); processing = false; handleNext(); return; }
  const headers = {};
  for (const [k, v] of Object.entries(reqObj.headers || {})) {
    if (k.toLowerCase() !== 'host') headers[k] = v;
  }
  headers['Host'] = '127.0.0.1:' + port;
  const body = reqObj.body_b64 ? Buffer.from(reqObj.body_b64, 'base64') : Buffer.alloc(0);
  const req = http.request({ host: '127.0.0.1', port, method: reqObj.method || 'GET', path: reqObj.path || '/', headers, timeout: 10000 }, (res) => {
    const chunks = [];
    let total = 0;
    res.on('data', (c) => { total += c.length; if (total <= 16 * 1024 * 1024 + 1) chunks.push(c); });
    res.on('end', () => {
      if (total > 16 * 1024 * 1024) {
        send({ status: 502, reason: 'Response Too Large', headers: [['Content-Type', 'text/plain']], body_b64: Buffer.from('Preview response exceeds 16 MiB.').toString('base64') });
      } else {
        const hdrs = [];
        for (let i = 0; i < res.rawHeaders.length; i += 2) hdrs.push([res.rawHeaders[i], res.rawHeaders[i + 1]]);
        send({ status: res.statusCode || 200, reason: res.statusMessage || 'OK', headers: hdrs, body_b64: Buffer.concat(chunks).toString('base64') });
      }
      processing = false; handleNext();
    });
  });
  req.on('error', (e) => { send({ error: String(e) }); processing = false; handleNext(); });
  req.on('timeout', () => { req.destroy(new Error('timeout')); });
  if (body.length) req.write(body);
  req.end();
}
process.stdin.on('data', (chunk) => {
  buf = Buffer.concat([buf, chunk]);
  while (buf.length >= 4) {
    const len = buf.readUInt32BE(0);
    if (buf.length < 4 + len) break;
    queue.push(buf.subarray(4, 4 + len));
    buf = buf.subarray(4 + len);
    handleNext();
  }
});
""".strip()
_CONTROL_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|[^\x09\x0a\x0d\x20-\x7e\u00a0-\uffff]")
_SAFE_ENV_KEYS = frozenset(
    {
        "DOCKER_CONFIG",
        "DOCKER_CONTEXT",
        "DOCKER_HOST",
        "HOME",
        "PATH",
        "SYSTEMROOT",
        "TEMP",
        "TMP",
        "USERPROFILE",
        "WINDIR",
    }
)
_PRIVATE_NETWORKS = tuple(
    ipaddress.ip_network(addr) for addr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)
_TAR_EXPORT_EXCLUDES = (
    "--exclude=./.git",
    "--exclude=./.hg",
    "--exclude=./.svn",
    "--exclude=./.cache",
    "--exclude=./.mypy_cache",
    "--exclude=./.pytest_cache",
    "--exclude=./.ruff_cache",
    "--exclude=./.tox",
    "--exclude=./.venv",
    "--exclude=./__pycache__",
    "--exclude=./build",
    "--exclude=./coverage",
    "--exclude=./dist",
    "--exclude=./node_modules",
    "--exclude=./target",
    "--exclude=./venv",
)


class RunnerError(RuntimeError):
    """Structured error raised by the host sandbox runner."""

    def __init__(self, message: str, *, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True, slots=True)
class ProcessResult:
    returncode: int | None
    stdout: bytes
    stderr: bytes
    timed_out: bool = False
    truncated: bool = False


def _bearer(token: str) -> bytes:
    if not (
        32 <= len(token) <= 256
        and token.isascii()
        and token.isprintable()
        and not any(ch.isspace() for ch in token)
    ):
        raise ValueError(
            "Set AXIOM_SANDBOX_TOKEN to a secret of 32-256 printable ASCII characters without spaces."
        )
    return f"Bearer {token}".encode("ascii")


def _clean_text(raw: bytes, limit: int = 64_000) -> str:
    text = raw[:limit].decode("utf-8", errors="replace")
    return _CONTROL_RE.sub("?", text)


_ECOSYSTEM_ALIASES: dict[str, str] = {
    "python": "python",
    "py": "python",
    "pypi": "python",
    "pip": "python",
    "node": "node",
    "nodejs": "node",
    "npm": "node",
    "js": "node",
    "javascript": "node",
    "ts": "node",
    "typescript": "node",
}


def normalize_ecosystem(ecosystem: str) -> str:
    """Normalize ecosystem names/aliases ('pypi' -> 'python', 'npm' -> 'node')."""
    eco = _ECOSYSTEM_ALIASES.get(str(ecosystem or "").strip().lower(), "")
    if not eco:
        raise RunnerError("ecosystem must be 'python' or 'node'.", status_code=422)
    return eco


def parse_and_validate_packages(ecosystem: str, packages: list[str]) -> list[tuple[str, str]]:
    """Strictly validate registry package specifiers; reject URLs, flags, paths, and shell chars."""
    eco = normalize_ecosystem(ecosystem)
    if not isinstance(packages, list) or not (1 <= len(packages) <= MAX_DEPS_PACKAGES):
        raise RunnerError(
            f"Provide between 1 and {MAX_DEPS_PACKAGES} package specifiers.", status_code=422
        )
    pattern = _PY_PKG_RE if eco == "python" else _NODE_PKG_RE
    parsed: list[tuple[str, str]] = []
    seen: set[str] = set()
    for raw in packages:
        if not isinstance(raw, str):
            raise RunnerError("Every package specifier must be a string.", status_code=422)
        spec = raw.strip()
        if not spec or spec.startswith("-") or ".." in spec or "://" in spec or "\\" in spec:
            raise RunnerError(
                f"Rejected unsafe package specifier {raw!r}: only official registry names/versions are allowed.",
                status_code=422,
            )
        match = pattern.fullmatch(spec)
        if not match:
            raise RunnerError(
                f"Invalid {eco} package specifier {raw!r}. Direct URLs, git refs, local paths, and flags are blocked.",
                status_code=422,
            )
        name = match.group(1)
        norm = name.lower()
        if norm not in seen:
            seen.add(norm)
            parsed.append((name, spec))
    return parsed


def _http_json(url: str, *, payload: dict[str, Any] | None = None, timeout: float = 6.0) -> tuple[int, Any]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"User-Agent": "AXIOM-Sandbox-Verifier/0.1", "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(2 * 1024 * 1024)
            return resp.status, json.loads(raw.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, None


def _parse_iso_age_days(raw_ts: str | None) -> int | None:
    if not isinstance(raw_ts, str) or not raw_ts.strip():
        return None
    try:
        dt = datetime.fromisoformat(raw_ts.strip().replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return max(0, (datetime.now(UTC) - dt).days)
    except ValueError:
        return None


def verify_packages_online(
    ecosystem: str, parsed: list[tuple[str, str]], *, timeout: float = 6.0
) -> dict[str, Any]:
    """Verify packages against OSV.dev malware/CVE advisories and official PyPI/npm metadata."""
    osv_eco = "PyPI" if ecosystem == "python" else "npm"
    results: list[dict[str, Any]] = []
    blocked_reasons: list[str] = []

    # 1. Batch query OSV.dev (OpenSSF malware MAL-* advisories + CVEs).
    osv_map: list[list[str]] = [[] for _ in parsed]
    try:
        osv_status, osv_body = _http_json(
            "https://api.osv.dev/v1/querybatch",
            payload={
                "queries": [
                    {"package": {"name": name, "ecosystem": osv_eco}} for name, _ in parsed
                ]
            },
            timeout=timeout,
        )
        if osv_status != 200 or not isinstance(osv_body, dict):
            raise RuntimeError(f"OSV returned HTTP {osv_status}")
        raw_results = osv_body.get("results") or []
        for idx, entry in enumerate(raw_results[: len(parsed)]):
            vulns = entry.get("vulns") if isinstance(entry, dict) else None
            if isinstance(vulns, list):
                osv_map[idx] = [
                    str(v.get("id")) for v in vulns if isinstance(v, dict) and v.get("id")
                ]
    except Exception as exc:
        msg = f"Package malware/CVE check via OSV.dev failed ({type(exc).__name__}); refusing unverified download."
        return {
            "ecosystem": ecosystem,
            "verified": False,
            "blocked": True,
            "blocked_reasons": [msg],
            "packages": [
                {"name": name, "spec": spec, "blocked": True, "reason": msg}
                for name, spec in parsed
            ],
        }

    # 2. Check official registry existence and age per package.
    for idx, (name, spec) in enumerate(parsed):
        ids = osv_map[idx]
        malware_ids = [vid for vid in ids if vid.upper().startswith("MAL-")]
        advisories = [vid for vid in ids if not vid.upper().startswith("MAL-")][:5]
        pkg_blocked = False
        pkg_reason = ""
        age_days: int | None = None
        new_pkg_warning = False

        if malware_ids:
            pkg_blocked = True
            pkg_reason = f"Blocked: flagged as known malware by OpenSSF/OSV ({', '.join(malware_ids[:3])})."
            blocked_reasons.append(f"{name}: {pkg_reason}")
        else:
            quoted = urllib.parse.quote(name, safe="@/")
            reg_url = (
                f"https://pypi.org/pypi/{quoted}/json"
                if ecosystem == "python"
                else f"https://registry.npmjs.org/{quoted}"
            )
            try:
                reg_status, reg_body = _http_json(reg_url, timeout=timeout)
                if reg_status == 404 or not isinstance(reg_body, dict):
                    pkg_blocked = True
                    pkg_reason = f"Package {name!r} does not exist on the official {osv_eco} registry."
                    blocked_reasons.append(f"{name}: {pkg_reason}")
                else:
                    if ecosystem == "python":
                        timestamps = [
                            f.get("upload_time_iso_8601")
                            for rel_files in (reg_body.get("releases") or {}).values()
                            if isinstance(rel_files, list)
                            for f in rel_files
                            if isinstance(f, dict) and f.get("upload_time_iso_8601")
                        ]
                        earliest = min(timestamps) if timestamps else None
                        age_days = _parse_iso_age_days(earliest)
                    else:
                        created = (reg_body.get("time") or {}).get("created")
                        age_days = _parse_iso_age_days(created)
                    if age_days is not None and age_days < 14:
                        new_pkg_warning = True
            except Exception as exc:
                pkg_blocked = True
                pkg_reason = f"Official {osv_eco} registry verification failed ({type(exc).__name__})."
                blocked_reasons.append(f"{name}: {pkg_reason}")

        results.append(
            {
                "name": name,
                "spec": spec,
                "registry": osv_eco,
                "blocked": pkg_blocked,
                "reason": pkg_reason or None,
                "malware_ids": malware_ids[:3],
                "advisories": advisories,
                "age_days": age_days,
                "new_package_warning": new_pkg_warning,
            }
        )

    return {
        "ecosystem": ecosystem,
        "verified": not blocked_reasons,
        "blocked": bool(blocked_reasons),
        "blocked_reasons": blocked_reasons,
        "packages": results,
    }


class _PreviewProxy:
    """Host loopback HTTP server tunneling into a `--network none` container over stdio."""

    def __init__(
        self,
        *,
        open_relay: Callable[[], Awaitable[asyncio.subprocess.Process]],
        preview_port: int,
    ) -> None:
        self._open_relay = open_relay
        self._preview_port = preview_port
        self._server: asyncio.AbstractServer | None = None
        self._relay: asyncio.subprocess.Process | None = None
        self._lock = asyncio.Lock()
        self.host_port: int = 0

    async def start(self) -> int:
        self._server = await asyncio.start_server(self._handle_client, "127.0.0.1", 0)
        sock = self._server.sockets[0]
        self.host_port = int(sock.getsockname()[1])
        return self.host_port

    async def _ensure_relay(self) -> asyncio.subprocess.Process:
        if self._relay is None or self._relay.returncode is not None:
            self._relay = await self._open_relay()
        return self._relay

    async def _reset_relay(self) -> None:
        proc = self._relay
        self._relay = None
        if proc is not None:
            if proc.returncode is None:
                with suppress(ProcessLookupError):
                    proc.kill()
            with suppress(Exception):
                await asyncio.wait_for(proc.wait(), timeout=2.0)

    async def forward(
        self, method: str, path: str, headers: dict[str, str], body: bytes
    ) -> dict[str, Any]:
        payload = json.dumps(
            {
                "method": method,
                "path": path,
                "headers": headers,
                "body_b64": base64.b64encode(body).decode("ascii") if body else "",
            },
            separators=(",", ":"),
        ).encode("utf-8")
        frame = struct.pack(">I", len(payload)) + payload
        async with self._lock:
            last_err = "Preview tunnel closed."
            for attempt in range(2):
                proc = await self._ensure_relay()
                if proc.stdin is None or proc.stdout is None:
                    await self._reset_relay()
                    continue
                try:
                    proc.stdin.write(frame)
                    await asyncio.wait_for(proc.stdin.drain(), timeout=5.0)
                    hdr = await asyncio.wait_for(proc.stdout.readexactly(4), timeout=12.0)
                    resp_len = struct.unpack(">I", hdr)[0]
                    if resp_len > MAX_PREVIEW_RESP_BYTES * 2:
                        await self._reset_relay()
                        return {"error": "Preview relay frame exceeded limit."}
                    raw = await asyncio.wait_for(proc.stdout.readexactly(resp_len), timeout=12.0)
                    return json.loads(raw.decode("utf-8"))
                except (asyncio.IncompleteReadError, BrokenPipeError, ConnectionResetError, TimeoutError, ValueError, OSError) as exc:
                    last_err = f"{type(exc).__name__}"
                    await self._reset_relay()
                    if attempt == 0:
                        continue
            return {"error": last_err}

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=10.0)
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, TimeoutError, OSError):
            writer.close()
            with suppress(Exception):
                await writer.wait_closed()
            return
        try:
            lines = head[:-4].decode("latin-1").split("\r\n")
            if not lines:
                return
            parts = lines[0].split(" ", 2)
            if len(parts) < 2:
                return
            method, target_path = parts[0].upper(), parts[1]
            req_headers: dict[str, str] = {}
            content_length = 0
            for line in lines[1:]:
                if ":" not in line:
                    continue
                k, v = line.split(":", 1)
                kl = k.strip().lower()
                val = v.strip()
                if kl == "content-length":
                    try:
                        content_length = max(0, int(val))
                    except ValueError:
                        content_length = 0
                if kl not in _HOP_BY_HOP_HEADERS:
                    req_headers[k.strip()] = val
            if content_length > MAX_PREVIEW_REQ_BYTES:
                self._write_simple(writer, 413, "Payload Too Large", b"Preview request too large.")
                await writer.drain()
                return
            req_body = (
                await asyncio.wait_for(reader.readexactly(content_length), timeout=10.0)
                if content_length > 0
                else b""
            )
            res = await self.forward(method, target_path, req_headers, req_body)
            if "error" in res:
                self._write_simple(
                    writer, 502, "Bad Gateway", f"Preview unreachable: {res['error']}".encode()
                )
                await writer.drain()
                return
            status = int(res.get("status", 200))
            reason = str(res.get("reason", "OK")).replace("\r", "").replace("\n", "")
            body_bytes = base64.b64decode(res.get("body_b64") or "")
            out_headers: list[tuple[str, str]] = []
            content_type = ""
            has_nosniff = False
            for pair in res.get("headers") or []:
                if not isinstance(pair, list) or len(pair) != 2:
                    continue
                hk, hv = str(pair[0]), str(pair[1]).replace("\r", "").replace("\n", "")
                hl = hk.lower()
                if hl in _HOP_BY_HOP_HEADERS or hl == "content-security-policy":
                    continue
                if hl == "content-type":
                    content_type = hv.lower()
                if hl == "x-content-type-options":
                    has_nosniff = True
                out_headers.append((hk, hv))
            if not has_nosniff:
                out_headers.append(("X-Content-Type-Options", "nosniff"))
            if content_type.startswith("text/html"):
                out_headers.append(("Content-Security-Policy", _PREVIEW_CSP))
            out_headers.append(("Content-Length", str(len(body_bytes))))
            out_headers.append(("Connection", "close"))
            header_blob = "".join(f"{k}: {v}\r\n" for k, v in out_headers)
            writer.write(f"HTTP/1.1 {status} {reason}\r\n{header_blob}\r\n".encode("latin-1"))
            if method != "HEAD" and body_bytes:
                writer.write(body_bytes)
            await writer.drain()
        except Exception:
            with suppress(Exception):
                self._write_simple(writer, 502, "Bad Gateway", b"Preview tunnel error.")
                await writer.drain()
        finally:
            writer.close()
            with suppress(Exception):
                await writer.wait_closed()

    @staticmethod
    def _write_simple(writer: asyncio.StreamWriter, status: int, reason: str, body: bytes) -> None:
        writer.write(
            (
                f"HTTP/1.1 {status} {reason}\r\n"
                "Content-Type: text/plain; charset=utf-8\r\n"
                "X-Content-Type-Options: nosniff\r\n"
                f"Content-Length: {len(body)}\r\n"
                "Connection: close\r\n\r\n"
            ).encode("latin-1")
            + body
        )

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            with suppress(Exception):
                await self._server.wait_closed()
            self._server = None
        await self._reset_relay()


class DockerCLI:
    """Bounded async Docker CLI transport; never invokes a host shell or leaks secrets."""

    def __init__(self, binary: str = "docker") -> None:
        self._binary = binary

    def _safe_env(self) -> dict[str, str]:
        return {key: value for key, value in os.environ.items() if key.upper() in _SAFE_ENV_KEYS}

    async def open_exec_pipe(
        self, container_id: str, *arguments: str
    ) -> asyncio.subprocess.Process:
        try:
            return await asyncio.create_subprocess_exec(
                self._binary,
                "container",
                "exec",
                "-i",
                "--workdir",
                "/workspace",
                container_id,
                *arguments,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                env=self._safe_env(),
                creationflags=0x08000000 if os.name == "nt" else 0,
            )
        except OSError as exc:
            raise RunnerError(
                f"Docker CLI unavailable: {type(exc).__name__}.", status_code=503
            ) from exc

    async def run(
        self,
        *arguments: str,
        input_data: bytes | None = None,
        timeout: float = 30.0,
        output_limit: int = 4 * 1024 * 1024,
        check: bool = True,
        on_chunk: Callable[[str, bytes], Awaitable[None]] | None = None,
    ) -> ProcessResult:
        environment = self._safe_env()
        try:
            process = await asyncio.create_subprocess_exec(
                self._binary,
                *arguments,
                stdin=(
                    asyncio.subprocess.PIPE
                    if input_data is not None
                    else asyncio.subprocess.DEVNULL
                ),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=environment,
                creationflags=0x08000000 if os.name == "nt" else 0,
            )
        except OSError as exc:
            raise RunnerError(
                f"Docker CLI unavailable: {type(exc).__name__}.", status_code=503
            ) from exc

        chunks = [bytearray(), bytearray()]
        seen = 0
        lock = asyncio.Lock()
        exceeded = asyncio.Event()

        async def drain(stream: asyncio.StreamReader | None, idx: int) -> None:
            nonlocal seen
            if stream is None:
                return
            stream_name = "stdout" if idx == 0 else "stderr"
            while block := await stream.read(4096 if on_chunk is not None else 16_384):
                emit_slice = b""
                async with lock:
                    remaining = max(0, output_limit - seen)
                    if remaining:
                        emit_slice = block[:remaining]
                        chunks[idx].extend(emit_slice)
                    seen += len(block)
                    if seen > output_limit:
                        exceeded.set()
                        return
                if on_chunk is not None and emit_slice:
                    with suppress(Exception):
                        await on_chunk(stream_name, emit_slice)

        async def feed() -> None:
            if process.stdin is None or input_data is None:
                return
            with suppress(BrokenPipeError, ConnectionResetError):
                process.stdin.write(input_data)
                await process.stdin.drain()
                process.stdin.close()
                await process.stdin.wait_closed()

        tasks = [
            asyncio.create_task(drain(process.stdout, 0)),
            asyncio.create_task(drain(process.stderr, 1)),
            asyncio.create_task(feed()),
        ]
        timed_out = False
        truncated = False
        try:
            async with asyncio.timeout(timeout):
                await asyncio.gather(*tasks)
                if exceeded.is_set():
                    truncated = True
                    if process.returncode is None:
                        process.kill()
                await process.wait()
        except TimeoutError:
            timed_out = True
        except asyncio.CancelledError:
            if process.returncode is None:
                with suppress(ProcessLookupError):
                    process.kill()
                await process.wait()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        finally:
            if (timed_out or truncated) and process.returncode is None:
                with suppress(ProcessLookupError):
                    process.kill()
                await process.wait()
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

        result = ProcessResult(
            returncode=process.returncode,
            stdout=bytes(chunks[0]),
            stderr=bytes(chunks[1]),
            timed_out=timed_out,
            truncated=truncated,
        )
        if check and (timed_out or truncated or process.returncode != 0):
            detail = _clean_text(result.stderr, 400).strip() or f"exit={result.returncode}"
            stage = arguments[0] if arguments else "docker"
            raise RunnerError(
                f"Docker {stage} failed ({detail}).",
                status_code=504 if timed_out else 503,
            )
        return result


class SandboxRunner:
    """Narrow Docker lifecycle & check service operating only on AXIOM-labeled containers."""

    def __init__(
        self,
        cli: DockerCLI | None = None,
        *,
        allowed_images: frozenset[str] = DEFAULT_ALLOWED_IMAGES,
        memory_limit: str = "1024m",
        cpus_limit: str = "2",
        pids_limit: int = 256,
        user: str = "1000:1000",
        allow_deps_fetch: bool | None = None,
        package_verifier: Callable[[str, list[tuple[str, str]]], Awaitable[dict[str, Any]] | dict[str, Any]] | None = None,
        relay_factory: Callable[[str, int], Awaitable[asyncio.subprocess.Process]] | None = None,
        max_containers: int = 8,
        idle_ttl_seconds: float = 1800.0,
    ) -> None:
        self._cli = cli or DockerCLI()
        self._allowed_images = frozenset(allowed_images)
        self._memory_limit = memory_limit
        self._cpus_limit = cpus_limit
        self._pids_limit = pids_limit
        self._user = user
        if allow_deps_fetch is None:
            env_flag = os.environ.get("AXIOM_SANDBOX_ALLOW_DEPS", "1").strip().lower()
            allow_deps_fetch = env_flag not in {"0", "false", "no", "off"}
        self._allow_deps_fetch = bool(allow_deps_fetch)
        self._package_verifier = package_verifier
        self._relay_factory = relay_factory
        self._max_containers = max(1, int(max_containers))
        self._idle_ttl_seconds = max(0.0, float(idle_ttl_seconds))
        self._preview_proxies: dict[str, _PreviewProxy] = {}
        self._container_last_used: dict[str, float] = {}

    def _validate_image(self, image: str) -> str:
        if not isinstance(image, str) or image not in self._allowed_images:
            allowed = ", ".join(sorted(self._allowed_images))
            raise RunnerError(
                f"Image {image!r} is not in the runner allowlist ({allowed}).", status_code=403
            )
        return image

    @staticmethod
    def _validate_candidate_id(candidate_id: str) -> str:
        if not isinstance(candidate_id, str) or not _CANDIDATE_ID_RE.fullmatch(candidate_id):
            raise RunnerError("Invalid candidate_id.", status_code=422)
        return candidate_id

    @staticmethod
    def _validate_container_id(container_id: str) -> str:
        if not isinstance(container_id, str) or not _CONTAINER_ID_RE.fullmatch(container_id):
            raise RunnerError("Invalid container_id.", status_code=422)
        return container_id

    async def _verify_owned(self, container_id: str, candidate_id: str | None = None) -> dict[str, Any]:
        cid = self._validate_container_id(container_id)
        res = await self._cli.run("container", "inspect", cid, timeout=10.0, check=False)
        if res.returncode != 0:
            raise RunnerError(f"Container {cid[:12]} was not found.", status_code=404)
        try:
            payload = json.loads(res.stdout.decode("utf-8"))
        except ValueError as exc:
            raise RunnerError("Could not parse container inspect output.", status_code=503) from exc
        if not isinstance(payload, list) or not payload or not isinstance(payload[0], dict):
            raise RunnerError(f"Container {cid[:12]} metadata missing.", status_code=404)
        info = payload[0]
        labels = (info.get("Config") or {}).get("Labels") or {}
        if labels.get(MANAGED_LABEL) != "true":
            raise RunnerError(
                "Refused: container does not carry AXIOM ownership label.", status_code=403
            )
        if candidate_id is not None and labels.get(CANDIDATE_LABEL) != candidate_id:
            raise RunnerError(
                "Refused: container belongs to a different candidate.", status_code=403
            )
        return info

    async def preflight(self, images: list[str] | None = None) -> dict[str, Any]:
        requested = list(images) if images else sorted(self._allowed_images)
        for img in requested:
            self._validate_image(img)
        try:
            ver_res = await self._cli.run("version", "--format", "{{json .Server}}", timeout=10.0)
            info_res = await self._cli.run("info", "--format", "{{json .}}", timeout=10.0)
            server = json.loads(ver_res.stdout.decode("utf-8"))
            info = json.loads(info_res.stdout.decode("utf-8"))
        except (RunnerError, ValueError):
            return {"available": False, "reason": "docker_unavailable", "images": {}}

        if server.get("Os") != "linux" or info.get("OSType") != "linux":
            return {"available": False, "reason": "unsupported_engine", "images": {}}

        inspected: dict[str, dict[str, Any]] = {}
        for img in requested:
            res = await self._cli.run("image", "inspect", img, timeout=10.0, check=False)
            if res.returncode != 0:
                inspected[img] = {"available": False, "image_id": None}
                continue
            try:
                arr = json.loads(res.stdout.decode("utf-8"))
                image_id = arr[0].get("Id") if isinstance(arr, list) and arr else None
            except ValueError:
                image_id = None
            inspected[img] = {"available": bool(image_id), "image_id": image_id}

        any_ready = any(item["available"] for item in inspected.values())
        return {
            "available": any_ready,
            "reason": "ready" if any_ready else "image_unavailable",
            "images": inspected,
        }

    def build_create_args(
        self,
        *,
        candidate_id: str,
        image: str,
        network_mode: str = "offline",
        preview_port: int | None = None,
    ) -> list[str]:
        cid = self._validate_candidate_id(candidate_id)
        img = self._validate_image(image)
        if network_mode != "offline":
            raise RunnerError(
                "Source-bearing candidate containers are strictly offline (--network none). "
                "Use install_deps for verified 2-phase dependency installation.",
                status_code=403,
            )
        if preview_port is not None and not (1024 <= preview_port <= 65535):
            raise RunnerError("preview_port must be between 1024 and 65535.", status_code=422)

        uid, gid = self._user.split(":", 1)
        # Candidate containers holding /workspace/ source code ALWAYS run with --network none;
        # live previews tunnel over a host stdio loopback relay instead of opening bridge egress.
        args = [
            "container",
            "create",
            "--pull",
            "never",
            "--network",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges=true",
            "--user",
            self._user,
            "--memory",
            self._memory_limit,
            "--memory-swap",
            self._memory_limit,
            "--cpus",
            self._cpus_limit,
            "--pids-limit",
            str(self._pids_limit),
            "--ipc",
            "private",
            "--init",
            "--restart",
            "no",
            "--tmpfs",
            f"/workspace:rw,exec,nosuid,nodev,size=512m,uid={uid},gid={gid},mode=0700",
            "--tmpfs",
            f"/tmp:rw,nosuid,nodev,noexec,size=256m,uid={uid},gid={gid},mode=0700",
            "--tmpfs",
            f"/dev/shm:rw,nosuid,nodev,size=256m,uid={uid},gid={gid}",
            "--workdir",
            "/workspace",
            "--env",
            "HOME=/tmp",
            "--env",
            "CI=1",
            "--env",
            "NO_COLOR=1",
            "--env",
            "AXIOM_PLAYWRIGHT_ARGS=--no-sandbox",
            "--env",
            f"AXIOM_KEYFRAMES_DIR={KEYFRAMES_DIR}",
            "--label",
            f"{MANAGED_LABEL}=true",
            "--label",
            f"{CANDIDATE_LABEL}={cid}",
            "--label",
            f"{IMAGE_LABEL}={img}",
            "--entrypoint",
            "sleep",
            img,
            "infinity",
        ]
        return args

    def build_deps_fetch_args(self, *, candidate_id: str, image: str) -> list[str]:
        """Build a throwaway no-source downloader container (ZERO /workspace/ files mounted)."""
        cid = self._validate_candidate_id(candidate_id)
        img = self._validate_image(image)
        uid, gid = self._user.split(":", 1)
        return [
            "container",
            "create",
            "--pull",
            "never",
            "--network",
            "bridge",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges=true",
            "--user",
            self._user,
            "--memory",
            "512m",
            "--memory-swap",
            "512m",
            "--cpus",
            "1",
            "--pids-limit",
            "128",
            "--ipc",
            "private",
            "--init",
            "--restart",
            "no",
            "--tmpfs",
            f"/deps:rw,nosuid,nodev,noexec,size=256m,uid={uid},gid={gid},mode=0700",
            "--tmpfs",
            f"/tmp:rw,nosuid,nodev,noexec,size=128m,uid={uid},gid={gid},mode=0700",
            "--workdir",
            "/deps",
            "--env",
            "HOME=/tmp",
            "--env",
            "CI=1",
            "--env",
            "PIP_DISABLE_PIP_VERSION_CHECK=1",
            "--label",
            f"{MANAGED_LABEL}=true",
            "--label",
            f"{CANDIDATE_LABEL}={cid}",
            "--label",
            f"{IMAGE_LABEL}={img}",
            "--label",
            "io.axiom.role=deps-fetch",
            "--entrypoint",
            "sleep",
            img,
            "infinity",
        ]

    async def _run_package_verification(
        self, ecosystem: str, parsed: list[tuple[str, str]]
    ) -> dict[str, Any]:
        if self._package_verifier is not None:
            res = self._package_verifier(ecosystem, parsed)
            if asyncio.iscoroutine(res) or isinstance(res, Awaitable):
                return await res
            return res
        return await asyncio.to_thread(verify_packages_online, ecosystem, parsed)

    async def verify_deps(self, body: dict[str, Any]) -> dict[str, Any]:
        ecosystem = normalize_ecosystem(str(body.get("ecosystem", "")))
        packages = body.get("packages")
        parsed = parse_and_validate_packages(ecosystem, packages if isinstance(packages, list) else [])
        if not self._allow_deps_fetch:
            return {
                "ecosystem": ecosystem,
                "verified": False,
                "blocked": True,
                "blocked_reasons": [
                    "Sandbox dependency downloads are disabled by host policy (AXIOM_SANDBOX_ALLOW_DEPS=0)."
                ],
                "packages": [
                    {"name": n, "spec": s, "blocked": True, "reason": "Disabled by host policy."}
                    for n, s in parsed
                ],
            }
        return await self._run_package_verification(ecosystem, parsed)

    async def install_deps(self, body: dict[str, Any]) -> dict[str, Any]:
        """2-Phase Air-Gapped Dependency Bridge: verify & fetch without source code, install offline."""
        if not self._allow_deps_fetch:
            raise RunnerError(
                "Sandbox dependency downloads are disabled by host policy (AXIOM_SANDBOX_ALLOW_DEPS=0).",
                status_code=403,
            )
        container_id = self._validate_container_id(str(body.get("container_id", "")))
        candidate_id = self._validate_candidate_id(str(body.get("candidate_id", "")))
        ecosystem = normalize_ecosystem(str(body.get("ecosystem", "")))
        packages = body.get("packages")
        parsed = parse_and_validate_packages(ecosystem, packages if isinstance(packages, list) else [])
        specs = [spec for _, spec in parsed]

        info = await self._verify_owned(container_id, candidate_id)
        image = str(((info.get("Config") or {}).get("Labels") or {}).get(IMAGE_LABEL) or "")
        if not image:
            image = "axiom-check-python" if ecosystem == "python" else "axiom-check-web"
        image = self._validate_image(image)

        # Gate: OSV.dev malware/CVE scan + official registry check before any download container starts.
        verification = await self._run_package_verification(ecosystem, parsed)
        if verification.get("blocked"):
            reasons = "; ".join(verification.get("blocked_reasons") or ["Package verification failed."])
            raise RunnerError(f"Dependency download blocked by verification gate: {reasons}", status_code=403)

        # Phase 1: Throwaway no-source downloader container (ZERO /workspace/ files, NO install scripts).
        fetch_args = self.build_deps_fetch_args(candidate_id=candidate_id, image=image)
        res = await self._cli.run(*fetch_args, timeout=20.0)
        fetch_cid = res.stdout.decode("ascii", "replace").strip()
        if not _CONTAINER_ID_RE.fullmatch(fetch_cid):
            raise RunnerError("Docker returned an invalid dependency fetcher container ID.", status_code=503)
        try:
            await self._cli.run("container", "start", fetch_cid, timeout=20.0)
            if ecosystem == "python":
                dl_res = await self._cli.run(
                    "container", "exec", "--workdir", "/deps", fetch_cid,
                    "pip", "download", "--only-binary=:all:", "--no-cache-dir",
                    "--dest", "/deps", "--no-input", "--", *specs,
                    timeout=180.0,
                    output_limit=256 * 1024,
                    check=False,
                )
            else:
                dl_res = await self._cli.run(
                    "container", "exec", "--workdir", "/deps", fetch_cid,
                    "npm", "install", "--prefix", "/deps", "--ignore-scripts",
                    "--no-audit", "--no-fund", "--", *specs,
                    timeout=180.0,
                    output_limit=256 * 1024,
                    check=False,
                )
            if dl_res.returncode != 0 or dl_res.timed_out:
                detail = _clean_text(dl_res.stderr or dl_res.stdout, 1000).strip() or f"exit={dl_res.returncode}"
                raise RunnerError(
                    f"No-script artifact fetch failed for {ecosystem} packages ({detail}). "
                    "Only pre-built binary wheels / tarballs without install scripts are permitted.",
                    status_code=422,
                )
            tar_res = await self._cli.run(
                "container", "exec", "--workdir", "/deps", fetch_cid,
                "tar", "-cf", "-", ".",
                timeout=30.0,
                output_limit=MAX_DEPS_ARCHIVE_BYTES,
            )
            deps_tar = tar_res.stdout
            archive_sha256 = hashlib.sha256(deps_tar).hexdigest()
        finally:
            with suppress(Exception):
                await self._cli.run("container", "rm", "-f", fetch_cid, timeout=15.0, check=False)

        # Phase 2: Stream verified artifacts into the `--network none` candidate container and install offline.
        await self._cli.run(
            "container", "exec", container_id, "/bin/sh", "-c",
            "rm -rf /tmp/axiom-deps && mkdir -p /tmp/axiom-deps",
            timeout=15.0,
        )
        await self._cli.run(
            "container", "exec", "-i", container_id,
            "tar", "-xf", "-", "-C", "/tmp/axiom-deps",
            input_data=deps_tar,
            timeout=30.0,
        )
        try:
            if ecosystem == "python":
                await self._cli.run(
                    "container", "exec", "--workdir", "/workspace", container_id,
                    "/bin/sh", "-c",
                    "test -x /workspace/.venv/bin/pip || python3 -m venv /workspace/.venv",
                    timeout=60.0,
                )
                inst_res = await self._cli.run(
                    "container", "exec", "--workdir", "/workspace", container_id,
                    "/workspace/.venv/bin/pip", "install", "--no-index", "--no-cache-dir",
                    "--find-links", "/tmp/axiom-deps", "--no-input", "--", *specs,
                    timeout=180.0,
                    output_limit=256 * 1024,
                    check=False,
                )
            else:
                inst_res = await self._cli.run(
                    "container", "exec", "--workdir", "/workspace", container_id,
                    "/bin/sh", "-c",
                    "mkdir -p /workspace/node_modules && "
                    "if [ -d /tmp/axiom-deps/node_modules ]; then "
                    "cp -a /tmp/axiom-deps/node_modules/. /workspace/node_modules/; "
                    "else npm install --offline --ignore-scripts --no-audit --no-fund --prefix /workspace /tmp/axiom-deps/*.tgz; fi",
                    timeout=180.0,
                    output_limit=256 * 1024,
                    check=False,
                )
        finally:
            with suppress(Exception):
                await self._cli.run(
                    "container", "exec", container_id, "rm", "-rf", "/tmp/axiom-deps",
                    timeout=15.0, check=False,
                )

        return {
            "installed": inst_res.returncode == 0 and not inst_res.timed_out,
            "container_id": container_id,
            "candidate_id": candidate_id,
            "ecosystem": ecosystem,
            "packages": specs,
            "archive_sha256": archive_sha256,
            "verification": verification,
            "exit_code": inst_res.returncode,
            "stdout": _clean_text(inst_res.stdout, 8_000),
            "stderr": _clean_text(inst_res.stderr, 8_000),
        }

    async def reap_idle_containers(self) -> list[str]:
        """Remove tracked sandbox containers that have been idle longer than idle_ttl_seconds."""
        if self._idle_ttl_seconds <= 0:
            return []
        now = time.monotonic()
        reaped: list[str] = []
        for cid, last_used in list(self._container_last_used.items()):
            # Containers hosting an active Live Preview get 2x grace before reaping.
            ttl = self._idle_ttl_seconds * (2.0 if cid in self._preview_proxies else 1.0)
            if now - last_used >= ttl:
                self._container_last_used.pop(cid, None)
                proxy = self._preview_proxies.pop(cid, None)
                if proxy is not None:
                    await proxy.close()
                with suppress(Exception):
                    await self._cli.run("container", "rm", "-f", cid, timeout=15.0, check=False)
                reaped.append(cid)
        return reaped

    async def create(self, body: dict[str, Any]) -> dict[str, Any]:
        await self.reap_idle_containers()
        if len(self._container_last_used) >= self._max_containers:
            # Evict the oldest idle container cleanly rather than leaking unbounded containers.
            oldest = min(self._container_last_used, key=self._container_last_used.__getitem__)
            self._container_last_used.pop(oldest, None)
            proxy = self._preview_proxies.pop(oldest, None)
            if proxy is not None:
                await proxy.close()
            with suppress(Exception):
                await self._cli.run("container", "rm", "-f", oldest, timeout=15.0, check=False)
        candidate_id = self._validate_candidate_id(str(body.get("candidate_id", "")))
        image = self._validate_image(str(body.get("image", "")))
        network_mode = str(body.get("network_mode", "offline"))
        preview_port = body.get("preview_port")
        if preview_port is not None and not isinstance(preview_port, int):
            raise RunnerError("preview_port must be an integer.", status_code=422)

        args = self.build_create_args(
            candidate_id=candidate_id,
            image=image,
            network_mode=network_mode,
            preview_port=preview_port,
        )
        res = await self._cli.run(*args, timeout=20.0)
        container_id = res.stdout.decode("ascii", "replace").strip()
        if not _CONTAINER_ID_RE.fullmatch(container_id):
            raise RunnerError("Docker returned an invalid container ID.", status_code=503)
        try:
            await self._cli.run("container", "start", container_id, timeout=20.0)
            await self._verify_owned(container_id, candidate_id)
        except Exception:
            with suppress(Exception):
                await self._cli.run("container", "rm", "-f", container_id, timeout=15.0, check=False)
            raise
        self._container_last_used[container_id] = time.monotonic()
        return {
            "container_id": container_id,
            "candidate_id": candidate_id,
            "image": image,
            "network_mode": network_mode,
        }

    async def sync_and_exec(
        self,
        body: dict[str, Any],
        *,
        emit: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    ) -> dict[str, Any]:
        async def _send(event: dict[str, Any]) -> None:
            if emit is not None:
                await emit(event)

        container_id = self._validate_container_id(str(body.get("container_id", "")))
        candidate_id = self._validate_candidate_id(str(body.get("candidate_id", "")))
        command = body.get("command")
        if not isinstance(command, str) or not command.strip() or len(command) > 16_000:
            raise RunnerError("command must be a non-empty string under 16 KiB.", status_code=422)

        tar_b64 = body.get("tar_b64")
        raw_manifest = body.get("manifest")
        if not isinstance(tar_b64, str) or not isinstance(raw_manifest, dict):
            raise RunnerError("tar_b64 and manifest are required.", status_code=422)
        try:
            expected_manifest = SnapshotManifest.from_dict(raw_manifest)
            tar_bytes = base64.b64decode(tar_b64.encode("ascii"), validate=True)
        except (SnapshotError, ValueError) as exc:
            raise RunnerError(f"Invalid snapshot payload: {exc}", status_code=422) from exc

        timeout = float(body.get("timeout_seconds", 120.0))
        if not 1.0 <= timeout <= 600.0:
            raise RunnerError("timeout_seconds must be between 1 and 600.", status_code=422)
        preserve_caches = bool(body.get("preserve_caches", True))
        collect_keyframes = bool(body.get("collect_keyframes", False))

        await self._verify_owned(container_id, candidate_id)
        self._container_last_used[container_id] = time.monotonic()
        await _send({"type": "stage", "stage": "clearing", "container_id": container_id})

        # 1. Clear previous tracked files in /workspace (optionally preserving dependency caches)
        #    and prepare clean keyframes directory if requested.
        if preserve_caches:
            clear_cmd = (
                "find /workspace -mindepth 1 -maxdepth 1 "
                "! -name node_modules ! -name .venv -exec rm -rf -- {} +"
            )
        else:
            clear_cmd = "find /workspace -mindepth 1 -maxdepth 1 -exec rm -rf -- {} +"
        if collect_keyframes:
            clear_cmd = f"{clear_cmd} && rm -rf -- {KEYFRAMES_DIR} && mkdir -p {KEYFRAMES_DIR}"
        await self._cli.run(
            "container", "exec", "--workdir", "/workspace", container_id, "/bin/sh", "-c", clear_cmd,
            timeout=20.0,
        )

        # 2. Stream snapshot tar into /workspace.
        await _send(
            {
                "type": "stage",
                "stage": "tar_streaming",
                "archive_bytes": len(tar_bytes),
                "file_count": len(expected_manifest.files),
            }
        )
        await self._cli.run(
            "container", "exec", "-i", "--workdir", "/workspace", container_id,
            "tar", "-xf", "-", "-C", "/workspace",
            input_data=tar_bytes,
            timeout=30.0,
        )

        # 3. Export back and verify SHA-256 manifest before running the command.
        await _send(
            {
                "type": "stage",
                "stage": "verifying_digest",
                "expected_digest": expected_manifest.digest,
            }
        )
        pre_export = await self._cli.run(
            "container", "exec", "--workdir", "/workspace", container_id,
            "tar", *_TAR_EXPORT_EXCLUDES, "-cf", "-", ".",
            timeout=30.0,
            output_limit=28 * 1024 * 1024,
        )
        try:
            verify_exact_tar(pre_export.stdout, expected_manifest)
        except SnapshotError as exc:
            raise RunnerError(str(exc), status_code=409) from exc
        await _send(
            {
                "type": "stage",
                "stage": "digest_verified",
                "verified_digest": expected_manifest.digest,
            }
        )

        # 4. Execute the check command inside the hardened container (streaming logs & live frames).
        await _send({"type": "stage", "stage": "executing", "command": command})
        started = time.monotonic()

        async def _on_chunk(stream_name: str, data: bytes) -> None:
            text = _clean_text(data, 16_000)
            if text:
                await _send({"type": "log", "stream": stream_name, "text": text})

        stop_poll = asyncio.Event()
        seen_frames: dict[str, str] = {}

        async def _poll_keyframes() -> None:
            while not stop_poll.is_set() and len(seen_frames) < MAX_KEYFRAMES:
                try:
                    await asyncio.wait_for(stop_poll.wait(), timeout=0.45)
                    break
                except TimeoutError:
                    pass
                ls_res = await self._cli.run(
                    "container", "exec", container_id, "/bin/sh", "-c",
                    f"ls -1 {KEYFRAMES_DIR} 2>/dev/null || true",
                    timeout=5.0,
                    check=False,
                )
                if ls_res.returncode != 0 or not ls_res.stdout:
                    continue
                for raw_name in sorted(ls_res.stdout.decode("utf-8", "replace").splitlines()):
                    name = Path(raw_name.strip()).name
                    if (
                        not name
                        or not name.lower().endswith(".png")
                        or name in seen_frames
                        or len(seen_frames) >= MAX_KEYFRAMES
                    ):
                        continue
                    cat_res = await self._cli.run(
                        "container", "exec", container_id, "cat", f"{KEYFRAMES_DIR}/{name}",
                        timeout=5.0,
                        output_limit=MAX_KEYFRAME_BYTES + 1,
                        check=False,
                    )
                    data = cat_res.stdout
                    if (
                        cat_res.returncode == 0
                        and not cat_res.truncated
                        and 8 < len(data) <= MAX_KEYFRAME_BYTES
                        and data.startswith(b"\x89PNG\r\n\x1a\n")
                        and b"IEND" in data[-16:]
                    ):
                        sha = hashlib.sha256(data).hexdigest()
                        seen_frames[name] = sha
                        await _send(
                            {
                                "type": "frame",
                                "name": name,
                                "sha256": sha,
                                "data_b64": base64.b64encode(data).decode("ascii"),
                            }
                        )

        poll_task = (
            asyncio.create_task(_poll_keyframes())
            if (emit is not None and collect_keyframes)
            else None
        )
        try:
            exec_res = await self._cli.run(
                "container", "exec", "--workdir", "/workspace", container_id,
                "/bin/sh", "-lc", command,
                timeout=timeout,
                output_limit=256 * 1024,
                check=False,
                on_chunk=_on_chunk if emit is not None else None,
            )
        finally:
            stop_poll.set()
            if poll_task is not None:
                with suppress(Exception):
                    await poll_task
        duration_ms = int((time.monotonic() - started) * 1000)

        # 5. Export post-command tracked source so caller can reconcile mutations.
        await _send({"type": "stage", "stage": "reconciling", "exit_code": exec_res.returncode})
        post_export = await self._cli.run(
            "container", "exec", "--workdir", "/workspace", container_id,
            "tar", *_TAR_EXPORT_EXCLUDES, "-cf", "-", ".",
            timeout=30.0,
            output_limit=28 * 1024 * 1024,
            check=False,
        )
        exported_tar_b64 = (
            base64.b64encode(post_export.stdout).decode("ascii")
            if post_export.returncode == 0
            else ""
        )

        # 6. Collect bounded PNG keyframes when Layer 2 GUI verification requested them.
        keyframes: list[dict[str, str]] = []
        if collect_keyframes:
            kf_res = await self._cli.run(
                "container", "exec", container_id,
                "/bin/sh", "-c",
                f"test -d {KEYFRAMES_DIR} && tar -C {KEYFRAMES_DIR} -cf - . || true",
                timeout=15.0,
                output_limit=(MAX_KEYFRAMES + 1) * MAX_KEYFRAME_BYTES,
                check=False,
            )
            if kf_res.returncode == 0 and kf_res.stdout:
                with suppress(SnapshotError):
                    extracted = read_tar_files(
                        kf_res.stdout,
                        max_files=MAX_KEYFRAMES * 2,
                        max_bytes=MAX_KEYFRAMES * MAX_KEYFRAME_BYTES,
                    )
                    for rel, data in sorted(extracted.items()):
                        if not rel.lower().endswith(".png") or len(data) > MAX_KEYFRAME_BYTES:
                            continue
                        if len(keyframes) >= MAX_KEYFRAMES:
                            break
                        name = Path(rel).name
                        sha = hashlib.sha256(data).hexdigest()
                        b64 = base64.b64encode(data).decode("ascii")
                        keyframes.append({"name": name, "sha256": sha, "data_b64": b64})
                        if name not in seen_frames:
                            seen_frames[name] = sha
                            await _send(
                                {"type": "frame", "name": name, "sha256": sha, "data_b64": b64}
                            )

        return {
            "container_id": container_id,
            "verified_digest": expected_manifest.digest,
            "exit_code": exec_res.returncode,
            "passed": (
                exec_res.returncode == 0 and not exec_res.timed_out and not exec_res.truncated
            ),
            "stdout": _clean_text(exec_res.stdout),
            "stderr": _clean_text(exec_res.stderr),
            "timed_out": exec_res.timed_out,
            "truncated": exec_res.truncated,
            "duration_ms": duration_ms,
            "exported_tar_b64": exported_tar_b64,
            "keyframes": keyframes,
        }

    async def preview_start(self, body: dict[str, Any]) -> dict[str, Any]:
        container_id = self._validate_container_id(str(body.get("container_id", "")))
        candidate_id = self._validate_candidate_id(str(body.get("candidate_id", "")))
        command = body.get("command")
        port = body.get("port")
        raw_path = body.get("path", "/")
        if not isinstance(command, str) or not command.strip():
            raise RunnerError("Preview command must be a non-empty string.", status_code=422)
        if not isinstance(port, int) or not (1024 <= port <= 65535):
            raise RunnerError("Preview port must be between 1024 and 65535.", status_code=422)
        if not isinstance(raw_path, str) or any(ch.isspace() or ord(ch) < 32 for ch in raw_path):
            raise RunnerError("Preview path must be a valid URL path without whitespace.", status_code=422)
        preview_path = raw_path if raw_path.startswith("/") else f"/{raw_path}"

        await self._verify_owned(container_id, candidate_id)
        self._container_last_used[container_id] = time.monotonic()

        # Stop any earlier preview process & host tunnel, then launch detached with PID file
        # inside the strictly `--network none` container.
        await self.preview_stop({"container_id": container_id, "candidate_id": candidate_id})
        await self._cli.run(
            "container", "exec", "-d", "--workdir", "/workspace", container_id,
            "/bin/sh", "-c",
            'echo $$ > /tmp/axiom-preview.pid; exec /bin/sh -lc "$1" >/tmp/axiom-preview.log 2>&1',
            "_",
            command,
            timeout=10.0,
        )

        async def _open_relay() -> asyncio.subprocess.Process:
            if self._relay_factory is not None:
                return await self._relay_factory(container_id, port)
            return await self._cli.open_exec_pipe(
                container_id,
                "/bin/sh",
                "-c",
                'if command -v python3 >/dev/null 2>&1; then exec python3 -u -c "$1" "$3"; '
                'else exec node -e "$2" "$3"; fi',
                "_",
                _PY_STDIO_RELAY,
                _NODE_STDIO_RELAY,
                str(port),
            )

        proxy = _PreviewProxy(open_relay=_open_relay, preview_port=port)
        host_port = await proxy.start()
        self._preview_proxies[container_id] = proxy

        # Probe readiness through the stdio loopback tunnel until the server returns HTTP.
        ready_timeout = float(body.get("ready_timeout_seconds", 15.0))
        deadline = time.monotonic() + min(max(ready_timeout, 0.5), 45.0)
        reachable = False
        while time.monotonic() < deadline:
            res = await proxy.forward("GET", preview_path, {}, b"")
            if "error" not in res and isinstance(res.get("status"), int):
                reachable = True
                break
            await asyncio.sleep(0.3)

        suffix = "" if preview_path == "/" else preview_path
        payload: dict[str, Any] = {
            "container_id": container_id,
            "host_port": host_port,
            "path": preview_path,
            "reachable": reachable,
            "network_mode": "offline",
            "host_url": f"http://127.0.0.1:{host_port}{suffix}",
            "container_url": f"http://host.docker.internal:{host_port}{suffix}",
        }
        if not reachable:
            payload["hint"] = (
                "Preview server did not return an HTTP response inside the offline container. "
                f"Ensure it listens on port {port} (127.0.0.1 or 0.0.0.0) and serves {preview_path}."
            )
        return payload

    async def preview_stop(self, body: dict[str, Any]) -> dict[str, Any]:
        container_id = self._validate_container_id(str(body.get("container_id", "")))
        candidate_id = body.get("candidate_id")
        if candidate_id is not None:
            candidate_id = self._validate_candidate_id(str(candidate_id))
        await self._verify_owned(container_id, candidate_id)
        proxy = self._preview_proxies.pop(container_id, None)
        if proxy is not None:
            await proxy.close()
        await self._cli.run(
            "container", "exec", container_id, "/bin/sh", "-c",
            "if [ -f /tmp/axiom-preview.pid ]; then kill $(cat /tmp/axiom-preview.pid) 2>/dev/null || true; rm -f /tmp/axiom-preview.pid; fi",
            timeout=10.0,
            check=False,
        )
        return {"stopped": True, "container_id": container_id}

    async def cleanup(self, body: dict[str, Any]) -> dict[str, Any]:
        container_id = self._validate_container_id(str(body.get("container_id", "")))
        candidate_id = body.get("candidate_id")
        if candidate_id is not None:
            candidate_id = self._validate_candidate_id(str(candidate_id))
        self._container_last_used.pop(container_id, None)
        proxy = self._preview_proxies.pop(container_id, None)
        if proxy is not None:
            await proxy.close()
        try:
            await self._verify_owned(container_id, candidate_id)
        except RunnerError as exc:
            if exc.status_code == 404:
                return {"removed": False, "container_id": container_id, "reason": "not_found"}
            raise
        await self._cli.run("container", "rm", "-f", container_id, timeout=15.0)
        return {"removed": True, "container_id": container_id}

    async def cleanup_all(self) -> dict[str, Any]:
        """Remove all AXIOM-managed sandbox containers and close active preview tunnels."""
        await self.close_all_previews()
        self._container_last_used.clear()
        res = await self._cli.run(
            "ps", "-aq", "--filter", f"label={MANAGED_LABEL}=true",
            timeout=15.0,
            check=False,
        )
        ids = [
            line.strip()
            for line in res.stdout.decode("ascii", "replace").splitlines()
            if _CONTAINER_ID_RE.fullmatch(line.strip())
        ]
        if ids:
            await self._cli.run("container", "rm", "-f", *ids, timeout=20.0, check=False)
        return {"removed_count": len(ids), "removed_ids": ids}

    async def close_all_previews(self) -> None:
        for cid in list(self._preview_proxies):
            proxy = self._preview_proxies.pop(cid, None)
            if proxy is not None:
                await proxy.close()


def _check_request(request: Request, expected: bytes) -> None:
    if "origin" in request.headers or "sec-fetch-site" in request.headers:
        raise HTTPException(403, "The sandbox runner accepts calls only from the AXIOM server.")
    auth = request.headers.getlist("authorization")
    if len(auth) != 1 or not hmac.compare_digest(auth[0].encode("latin-1"), expected):
        raise HTTPException(
            401, "Sandbox runner authentication failed.", headers={"WWW-Authenticate": "Bearer"}
        )
    media = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media != "application/json":
        raise HTTPException(415, "Send a JSON request to the sandbox runner.")


async def _read_json(request: Request) -> dict[str, Any]:
    raw = bytearray()
    try:
        async with asyncio.timeout(_BODY_TIMEOUT):
            async for chunk in request.stream():
                if len(raw) + len(chunk) > _REQUEST_LIMIT:
                    raise HTTPException(413, "Sandbox runner request exceeds limit.")
                raw.extend(chunk)
    except TimeoutError:
        raise HTTPException(408, "Sandbox runner request timed out.") from None
    try:
        body = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        raise HTTPException(422, "Send a valid UTF-8 JSON object.") from None
    if not isinstance(body, dict):
        raise HTTPException(422, "Send a JSON object.")
    return body


def create_app(runner: SandboxRunner, token: str) -> FastAPI:
    """Create the loopback FastAPI app for the narrow AXIOM sandbox runner."""
    expected = _bearer(token)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        try:
            yield
        finally:
            await runner.close_all_previews()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.post("/v1/sync_and_exec_stream")
    async def stream_exec(request: Request) -> StreamingResponse:
        _check_request(request, expected)
        body = await _read_json(request)

        async def generate() -> AsyncIterator[bytes]:
            queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()

            async def emit(event: dict[str, Any]) -> None:
                await queue.put(event)

            async def worker() -> None:
                try:
                    data = await runner.sync_and_exec(body, emit=emit)
                    await queue.put({"type": "result", "data": data})
                except RunnerError as exc:
                    await queue.put(
                        {"type": "error", "detail": str(exc), "status_code": exc.status_code}
                    )
                except Exception as exc:
                    await queue.put(
                        {"type": "error", "detail": f"Sandbox stream error: {type(exc).__name__}", "status_code": 503}
                    )
                finally:
                    await queue.put(None)

            task = asyncio.create_task(worker())
            try:
                while True:
                    item = await queue.get()
                    if item is None:
                        break
                    yield (json.dumps(item, ensure_ascii=True, separators=(",", ":")) + "\n").encode(
                        "ascii"
                    )
            finally:
                if not task.done():
                    task.cancel()
                    with suppress(asyncio.CancelledError):
                        await task

        return StreamingResponse(
            generate(),
            media_type="application/x-ndjson",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    @app.post("/v1/{action}")
    async def dispatch(request: Request, action: str) -> Response:
        _check_request(request, expected)
        body = await _read_json(request)
        try:
            if action == "health":
                result: dict[str, Any] = {"status": "ok"}
            elif action == "preflight":
                images = body.get("images")
                if images is not None and (
                    not isinstance(images, list) or not all(isinstance(x, str) for x in images)
                ):
                    raise RunnerError("images must be a list of strings.", status_code=422)
                result = await runner.preflight(images)
            elif action == "create":
                result = await runner.create(body)
            elif action == "sync_and_exec":
                result = await runner.sync_and_exec(body)
            elif action == "preview_start":
                result = await runner.preview_start(body)
            elif action == "preview_stop":
                result = await runner.preview_stop(body)
            elif action == "verify_deps":
                result = await runner.verify_deps(body)
            elif action == "install_deps":
                result = await runner.install_deps(body)
            elif action == "cleanup":
                result = await runner.cleanup(body)
            elif action == "cleanup_all":
                result = await runner.cleanup_all()
            else:
                raise HTTPException(404, f"Unknown sandbox runner action: {action}.")
        except RunnerError as exc:
            raise HTTPException(exc.status_code, str(exc)) from None

        payload = json.dumps(result, ensure_ascii=True, separators=(",", ":")).encode("ascii")
        if len(payload) > _RESPONSE_LIMIT:
            raise HTTPException(413, "Sandbox runner response exceeds limit.")
        return Response(payload, media_type="application/json", headers={"Cache-Control": "no-store"})

    return app


def _bind_address(value: str) -> str:
    try:
        addr = ipaddress.ip_address(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Enter an explicit IPv4 loopback or private address.") from exc
    if not isinstance(addr, ipaddress.IPv4Address) or not (
        addr.is_loopback or any(addr in net for net in _PRIVATE_NETWORKS)
    ):
        raise argparse.ArgumentTypeError("Enter an explicit IPv4 loopback or private address.")
    return str(addr)


def main() -> None:
    parser = argparse.ArgumentParser(description="Start the AXIOM Phase 6 host sandbox runner.")
    parser.add_argument("--host", type=_bind_address, default="127.0.0.1")
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument(
        "--allow-image",
        action="append",
        dest="images",
        help="Local Docker image name allowed for --pull never execution (repeatable).",
    )
    options = parser.parse_args()
    if not 1 <= options.port <= 65535:
        parser.error("Choose a port from 1 through 65535.")
    load_dotenv(Path.cwd() / ".env", override=False)
    token = os.environ.get("AXIOM_SANDBOX_TOKEN", "")
    try:
        _bearer(token)
    except ValueError as exc:
        parser.error(str(exc))

    extra_env = [
        item.strip()
        for item in os.environ.get("AXIOM_SANDBOX_IMAGES", "").split(",")
        if item.strip()
    ]
    allowed = set(DEFAULT_ALLOWED_IMAGES) | set(extra_env) | set(options.images or ())

    import uvicorn

    runner = SandboxRunner(allowed_images=frozenset(allowed))
    uvicorn.run(
        create_app(runner, token),
        host=options.host,
        port=options.port,
        workers=1,
        access_log=False,
        proxy_headers=False,
        timeout_graceful_shutdown=5,
    )


if __name__ == "__main__":
    main()
