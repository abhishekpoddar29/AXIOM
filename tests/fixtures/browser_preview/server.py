"""Serve the preview and keep a disposable count for each chat's demo form."""

import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock
from uuid import uuid4

_PAGE = Path(__file__).with_name("index.html").read_bytes()
_SESSION = re.compile(r"/session/([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})/(submissions)?")
_VERSION = uuid4().hex
_COUNTS: dict[str, int] = {}
_LOCK = Lock()


class PreviewHandler(BaseHTTPRequestHandler):
    def reply(self, status: int, mime: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def count(self, status: int, count: int) -> None:
        body = json.dumps({"count": count, "version": _VERSION}).encode()
        self.reply(status, "application/json", body)

    def do_GET(self) -> None:
        session = _SESSION.fullmatch(self.path)
        if self.path in {"/", "/index.html"} or (session and session[2] is None):
            self.reply(200, "text/html; charset=utf-8", _PAGE)
        elif session:
            with _LOCK:
                count = _COUNTS.get(session[1], 0)
            self.count(200, count)
        else:
            self.send_error(404)

    def do_POST(self) -> None:
        session = _SESSION.fullmatch(self.path)
        if not session or session[2] != "submissions":
            self.send_error(404)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 1024:
                raise ValueError
            body = json.loads(self.rfile.read(length))
            if (
                not isinstance(body, dict)
                or type(body.get("expected")) is not int
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 .'-]{0,59}", body.get("name", ""))
                or not re.fullmatch(r"[A-Za-z0-9._+-]{1,48}@example\.test", body.get("email", ""))
            ):
                raise ValueError
        except (ValueError, TypeError):
            self.send_error(400)
            return
        with _LOCK:
            count = _COUNTS.get(session[1], 0)
            committed = body.get("version") == _VERSION and body["expected"] == count
            if committed:
                count += 1
                _COUNTS[session[1]] = count
        self.count(200 if committed else 409, count)


if __name__ == "__main__":
    with ThreadingHTTPServer(("0.0.0.0", 8080), PreviewHandler) as server:
        server.serve_forever()
