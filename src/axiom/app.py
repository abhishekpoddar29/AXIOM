"""FastAPI application shell serving the React workspace and durable runtime."""

from __future__ import annotations

import hmac
import json
from contextlib import asynccontextmanager
from html import escape
from pathlib import Path
from urllib.parse import urlencode

from fastapi import Depends, FastAPI, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from axiom.api import LOCAL_SESSION_COOKIE, _local_request, expected_local_token
from axiom.config import Settings
from axiom.diagnostics import build_report

_FALLBACK_HEADERS = {
    "Cache-Control": "no-store",
    "X-Frame-Options": "SAMEORIGIN",
    "X-Content-Type-Options": "nosniff",
}


def _fallback_html(title: str, subtitle: str, report: dict) -> str:
    payload = escape(json.dumps(report, indent=2, ensure_ascii=False))
    return f"""<!doctype html>
<html lang="en" class="dark axiom-obsidian">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <meta name="color-scheme" content="dark" />
  <meta name="theme-color" content="#0b1114" />
  <title>{escape(title)}</title>
  <style>
    :root {{ color-scheme: dark; }}
    body {{
      margin: 0; min-height: 100vh; display: grid; place-items: center; padding: 24px;
      background:
        radial-gradient(ellipse 70% 50% at 50% -10%, rgba(56, 189, 248, 0.12), transparent 62%),
        #0b1114;
      color: #e6f0f5;
      font: 14px/1.6 Inter, ui-sans-serif, system-ui, -apple-system, sans-serif;
    }}
    main {{
      width: min(760px, 100%);
      background: linear-gradient(160deg, rgba(20, 31, 38, 0.78), rgba(10, 16, 20, 0.88));
      backdrop-filter: blur(18px) saturate(135%);
      border: 1px solid rgba(148, 210, 235, 0.16);
      box-shadow: inset 0 1px 0 rgba(224, 246, 255, 0.12), 0 24px 64px rgba(0, 0, 0, .55);
      border-radius: 14px; padding: 24px;
    }}
    h1 {{ margin: 0 0 6px; font-size: 18px; letter-spacing: .04em; color: #38bdf8; }}
    p {{ margin: 0 0 16px; color: #8ea9b7; }}
    pre {{
      margin: 0; padding: 14px; overflow: auto; max-height: 60vh; border-radius: 9px;
      background: rgba(6, 10, 13, 0.86); border: 1px solid rgba(148, 210, 235, 0.14); color: #d3e8f2;
      font: 12px/1.55 "Cascadia Code", Consolas, ui-monospace, monospace;
    }}
  </style>
</head>
<body>
  <main>
    <h1>{escape(title)}</h1>
    <p>{escape(subtitle)}</p>
    <pre>{payload}</pre>
  </main>
</body>
</html>"""


def create_app(
    settings: Settings, *, model_factory=None, frontend_dir: Path | None = None
) -> FastAPI:
    """Construct the FastAPI shell now and own runtime resources during server lifespan."""
    report = build_report(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.diagnostics = report
        app.state.runtime = None
        if report["status"] != "ok":
            yield
            return
        from axiom.runtime import Runtime

        # A competing data-directory owner must fail clearly instead of becoming
        # another writer or being hidden as an ordinary degraded capability.
        async with Runtime.open(settings, model_factory=model_factory) as service:
            app.state.runtime = service
            try:
                yield
            finally:
                app.state.runtime = None

    app = FastAPI(title=settings.name, lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.runtime = None
    app.state.diagnostics = report

    @app.get("/healthz")
    async def healthz() -> JSONResponse:
        ready = report["status"] == "ok" and app.state.runtime is not None
        return JSONResponse(
            {"status": "ok" if ready else "failed", "application": settings.name, "phase": 7},
            status_code=200 if ready else 503,
        )

    @app.get("/diagnostics", dependencies=[Depends(_local_request)])
    async def diagnostics() -> dict:
        return report

    def _maybe_exchange_local_token(request: Request) -> Response | None:
        expected = expected_local_token()
        if not expected:
            return None
        provided = (request.query_params.get("token") or "").strip()
        if provided and hmac.compare_digest(provided, expected):
            kept = [(k, v) for k, v in request.query_params.multi_items() if k != "token"]
            target = f"/?{urlencode(kept)}" if kept else "/"
            resp = RedirectResponse(url=target, status_code=303, headers=_FALLBACK_HEADERS)
            resp.set_cookie(
                key=LOCAL_SESSION_COOKIE,
                value=expected,
                httponly=True,
                samesite="strict",
                path="/",
            )
            return resp
        return None

    if report["status"] == "ok":
        from axiom.api import register_api

        register_api(app, settings)

    if report["status"] == "ok" and frontend_dir is not None and (frontend_dir / "index.html").is_file():
        assets_dir = frontend_dir / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=assets_dir), name="ui-assets")

        @app.get("/")
        async def workspace(request: Request) -> Response:
            if exchanged := _maybe_exchange_local_token(request):
                return exchanged
            return FileResponse(
                frontend_dir / "index.html",
                headers=_FALLBACK_HEADERS,
            )

        return app

    if report["status"] != "ok":
        title = f"{settings.name} · Setup Diagnostics"
        subtitle = "Setup needs attention. Review the sanitized local diagnostics below before starting chat."
        status_code = 503
    else:
        title = f"{settings.name} · Frontend Bundle Not Built"
        subtitle = "The AXIOM API is healthy, but ui/dist/index.html was not found. Run `npm --prefix ui run build` and restart."
        status_code = 200

    html = _fallback_html(title, subtitle, report)

    @app.get("/")
    async def fallback_page(request: Request) -> Response:
        if exchanged := _maybe_exchange_local_token(request):
            return exchanged
        return HTMLResponse(html, status_code=status_code, headers=_FALLBACK_HEADERS)

    return app
