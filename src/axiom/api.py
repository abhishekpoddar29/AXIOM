"""Local HTTP commands and event projections for the React chat client."""

from __future__ import annotations

import asyncio
import hmac
import json
import os
import sqlite3
import tempfile
from collections.abc import AsyncIterator, Awaitable
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

import aiohttp
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from axiom import __version__
from axiom.browser import SCREENSHOT_MIME
from axiom.config import Settings, byok_key_file, mask_api_key, resolve_api_key
from axiom.records import Chat, Run
from axiom.runtime import IncompatibleRunError, Runtime
from axiom.storage import ConflictError, StorageError
from axiom.workspace import WorkspaceError

_SAFE_IMAGE_ATTACHMENT_MIMES = frozenset({"image/png", "image/jpeg", "image/webp", "image/gif"})


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _ProjectBody(_Body):
    name: str
    mount_id: str | None = None
    folder: str = ""


class _ChatBody(_Body):
    title: str = "New chat"
    project_id: str | None = None


class _WorkspaceBody(_Body):
    mount_id: str | None = None
    folder: str | None = None
    mode: Literal["discussion", "readonly", "edit", "review"]
    expected_revision: int = Field(ge=0, strict=True)


class _AttachmentBody(_Body):
    name: str = Field(min_length=1, max_length=120)
    kind: Literal["image", "text"]
    mime_type: str = Field(default="text/plain", max_length=80)
    data_b64: str | None = None
    content: str | None = None


class _MessageBody(_Body):
    text: str = ""
    model_key: str
    submission_id: str = Field(min_length=1)
    windows_task: bool = Field(default=False, strict=True)
    attachments: list[_AttachmentBody] = Field(default_factory=list, max_length=6)


class _SourceBody(_Body):
    revision: int = Field(ge=1, strict=True)
    replacement: str | None


class _DecisionBody(_Body):
    review_token: str = Field(min_length=1)
    decision_id: str = Field(min_length=1)
    decisions: dict[str, dict]


class _ByokBody(_Body):
    api_key: str = Field(min_length=12, max_length=256)


LOCAL_SESSION_COOKIE = "axiom_session"
LOCAL_TOKEN_ENV = "AXIOM_LOCAL_TOKEN"


def expected_local_token() -> str:
    return os.environ.get(LOCAL_TOKEN_ENV, "").strip()


def _has_valid_local_token(request: Request, expected: str) -> bool:
    cookie = request.cookies.get(LOCAL_SESSION_COOKIE, "")
    if cookie and hmac.compare_digest(cookie, expected):
        return True
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        provided = auth[7:].strip()
        if provided and hmac.compare_digest(provided, expected):
            return True
    return False


def _local_request(request: Request) -> None:
    """Keep the loopback workspace API out of cross-origin pages and unauthorized local processes."""
    if request.url.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise HTTPException(403, "Use AXIOM's local address.")
    origin = request.headers.get("origin")
    if origin is not None and origin != f"{request.url.scheme}://{request.url.netloc}":
        raise HTTPException(403, "Use the AXIOM page to access this workspace.")
    if request.method not in {"GET", "HEAD"} and request.headers.get("sec-fetch-site") in {
        "cross-site",
        "same-site",
    }:
        raise HTTPException(403, "Use the AXIOM page to change this workspace.")
    expected = expected_local_token()
    if expected and not _has_valid_local_token(request, expected):
        raise HTTPException(
            401,
            "Local session authentication required. Open AXIOM via the link printed by `axiom up`.",
        )


def _require_json(request: Request) -> None:
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/json":
        raise HTTPException(415, "Send a JSON request.")


def _runtime(request: Request) -> Runtime:
    runtime = getattr(request.app.state, "runtime", None)
    if runtime is None:
        raise HTTPException(503, "AXIOM is not ready.")
    return runtime


async def _command[T](operation: Awaitable[T]) -> T:
    try:
        return await operation
    except (ConflictError, IncompatibleRunError, WorkspaceError) as exc:
        raise HTTPException(409, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    except StorageError as exc:
        if str(exc) in {"Chat not found.", "Run not found.", "Project not found.", "Source not found."}:
            raise HTTPException(404, str(exc)) from None
        raise HTTPException(503, "AXIOM could not update its records. Try again.") from None
    except sqlite3.Error:
        raise HTTPException(503, "AXIOM could not update its records. Retry the same operation.") from None
    except OSError:
        raise HTTPException(503, "A required workspace or data file is unavailable.") from None
    except RuntimeError as exc:
        raise HTTPException(503, str(exc) or "AXIOM runtime could not complete the request.") from None


def _pick(row: dict, *keys: str) -> dict:
    return {key: row[key] for key in keys if key in row}


def _chat_view(chat: Chat) -> dict:
    return {"id": chat.id, "title": chat.title, "project_id": chat.project_id}


def _binding_view(binding: dict | None) -> dict | None:
    return (
        _pick(binding, "mount_id", "folder", "host_path", "container_path", "mode", "revision", "revoked", "error")
        if binding
        else None
    )


def _trace_view(trace: dict) -> dict:
    entries = []
    for entry in trace.get("entries", []):
        row = _pick(entry, "id", "kind", "name", "text", "status")
        if receipt := entry.get("mcp"):
            row["tool_call_id"] = entry["tool_call_id"]
            row["mcp"] = _pick(
                receipt, "server", "status", "dispatched", "structured", "truncated", "result_digest",
                "stage", "reason",
            )
        entries.append(row)
    return {
        **_pick(
            trace,
            "id",
            "run_id",
            "status",
            "label",
            "model_label",
            "elapsed_ms",
            "started_at",
            "timing_incomplete",
        ),
        "entries": entries,
    }


def _usage_view(usage: dict) -> dict:
    return _pick(usage, "input_tokens", "output_tokens", "total_tokens")


def _run_view(row: dict, trace: dict) -> dict:
    outcome = row.get("outcome") or {}
    outcome_view = _pick(outcome, "reason", "message", "error_type", "provider_status")
    provider_status = outcome_view.get("provider_status")
    if not outcome_view.get("message"):
        if provider_status == 402:
            outcome_view["message"] = (
                "Daily or monthly AXIOM credit limit reached. Upgrade to AXIOM Pro ($9/mo) "
                "or run `axiom config --byok` for unlimited use."
            )
        elif provider_status == 429:
            outcome_view["message"] = "Rate limit reached. Wait a moment and retry your message."
        elif provider_status == 401:
            outcome_view["message"] = (
                "Provider or AXIOM session key was rejected. Check your key or run `axiom login`."
            )
    return {
        **_pick(row, "id", "status", "model_key", "model_label"),
        "work_trace": trace,
        "usage": _usage_view(row.get("usage", {})),
        "screenshots": row.get("screenshots", []),
        "attachments": row.get("attachments", []),
        "outcome": {
            **outcome_view,
            "workspace_effects": [
                {
                    **_pick(effect, "operation_id", "kind", "status", "path"),
                    "receipt": _pick(
                        effect.get("receipt") or {},
                        "digest",
                        "verified",
                        "saved",
                        "bound",
                        "binding_error",
                        "reference_revision",
                        "deleted",
                        "error",
                    ),
                }
                for effect in outcome.get("workspace_effects", [])
            ],
        },
    }


def _safe_http_url(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    parsed = urlparse(value.strip())
    if parsed.scheme in {"http", "https"} and parsed.hostname:
        return value.strip()
    return None


def _budget_view(raw: object) -> dict | None:
    if not isinstance(raw, dict):
        return None
    used = raw.get("used_usd")
    limit = raw.get("limit_usd")
    if not isinstance(used, (int, float)) or not isinstance(limit, (int, float)) or limit <= 0:
        return None
    used_f = max(0.0, float(used))
    limit_f = float(limit)
    pct = min(100.0, round((used_f / limit_f) * 100.0, 1))
    return {
        "used_usd": round(used_f, 4),
        "limit_usd": round(limit_f, 4),
        "used_credits": round(used_f * 100.0, 1),
        "limit_credits": round(limit_f * 100.0, 1),
        "percent_used": pct,
        "resets_at": raw.get("resets_at") if isinstance(raw.get("resets_at"), str) else None,
    }


async def _fetch_account(settings: Settings) -> dict:
    credential, source = resolve_api_key(settings)
    is_local_byok = source == "BYOK_LOCAL"
    mode = "byok" if is_local_byok else settings.auth_mode
    labels = {"local": "Local Direct", "byok": "BYOK", "hosted": "Hosted"}
    account: dict = {
        "mode": mode,
        "plan": mode,
        "plan_label": labels.get(mode, "Local Direct"),
        "handle": None,
        "email": None,
        "credential_present": bool(credential),
        "byok_configured": is_local_byok,
        "byok_masked": mask_api_key(credential) if is_local_byok else None,
        "api_base": settings.direct_api_base if is_local_byok else settings.api_base,
        "models_allowed": list(settings.models),
        "daily": None,
        "monthly": None,
        "upgrade_url": None,
        "billing_portal_url": None,
        "update": None,
        "gateway_reachable": None,
        "error": None,
    }
    if mode != "hosted" or not settings.gateway_url or not credential:
        return account
    url = f"{settings.gateway_url}/v1/me/usage"
    headers = {
        "Authorization": f"Bearer {credential}",
        "X-Axiom-Client-Version": __version__,
    }
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5.0)) as session:
            async with session.get(url, headers=headers) as response:
                if response.status in {401, 403}:
                    account["gateway_reachable"] = True
                    account["error"] = (
                        "Session key is invalid or revoked. Run `axiom login` to reconnect."
                    )
                    return account
                if response.status != 200:
                    account["gateway_reachable"] = False
                    account["error"] = f"Gateway returned HTTP {response.status}."
                    return account
                payload = await response.json(content_type=None)
    except (aiohttp.ClientError, TimeoutError, OSError, ValueError):
        account["gateway_reachable"] = False
        account["error"] = "Cannot reach the AXIOM gateway right now."
        return account

    account["gateway_reachable"] = True
    if not isinstance(payload, dict):
        return account
    if isinstance(payload.get("plan"), str) and payload["plan"].strip():
        account["plan"] = payload["plan"].strip()
    if isinstance(payload.get("plan_label"), str) and payload["plan_label"].strip():
        account["plan_label"] = payload["plan_label"].strip()
    elif account["plan"] == "free":
        account["plan_label"] = "Free Starter"
    elif account["plan"] == "pro":
        account["plan_label"] = "AXIOM Pro"
    if isinstance(payload.get("handle"), str) and payload["handle"].strip():
        account["handle"] = payload["handle"].strip()[:80]
    if isinstance(payload.get("email"), str) and payload["email"].strip():
        account["email"] = payload["email"].strip()[:160]
    if isinstance(payload.get("models_allowed"), list):
        allowed = [item for item in payload["models_allowed"] if isinstance(item, str) and item.strip()]
        if allowed:
            account["models_allowed"] = allowed
    account["daily"] = _budget_view(payload.get("daily"))
    account["monthly"] = _budget_view(payload.get("monthly"))
    account["upgrade_url"] = _safe_http_url(payload.get("upgrade_url"))
    account["billing_portal_url"] = _safe_http_url(payload.get("billing_portal_url"))
    raw_update = payload.get("update")
    if isinstance(raw_update, dict):
        account["update"] = {
            "available": bool(raw_update.get("available")),
            "latest_tag": (
                raw_update.get("latest_tag")
                if isinstance(raw_update.get("latest_tag"), str)
                else None
            ),
            "min_cli_version": (
                raw_update.get("min_cli_version")
                if isinstance(raw_update.get("min_cli_version"), str)
                else None
            ),
        }
    return account


def _review_view(review: dict | None) -> dict | None:
    if review is None:
        return None
    return {
        **_pick(
            review,
            "run_id",
            "review_token",
            "captured_model_label",
            "mode",
            "mount_id",
            "binding_revision",
            "can_decide",
            "can_reject",
            "disabled_reason",
        ),
        **(
            {"browser_target": _pick(review["browser_target"], "page_url", "before_count")}
            if review.get("browser_target")
            else {}
        ),
        **(
            {"desktop_target": _pick(
                review["desktop_target"], "app", "window_title", "control", "handoff_seconds"
            )}
            if review.get("desktop_target")
            else {}
        ),
        "interrupts": [
            {
                "id": interrupt["id"],
                "action_requests": [
                    _pick(action, "name", "args", "description")
                    for action in interrupt["action_requests"]
                ],
                "review_configs": [
                    _pick(config, "action_name", "allowed_decisions")
                    for config in interrupt["review_configs"]
                ],
            }
            for interrupt in review["interrupts"]
        ],
    }


async def _chat(runtime: Runtime, chat_id: str) -> Chat:
    chat = await runtime.store.get_chat(chat_id)
    if chat is None:
        raise HTTPException(404, "Chat not found.")
    return chat


async def _run(runtime: Runtime, chat_id: str, run_id: str) -> Run:
    await _chat(runtime, chat_id)
    run = await runtime.store.get_run(run_id)
    if run is None or run.chat_id != chat_id:
        raise HTTPException(404, "Run not found in this chat.")
    return run


async def _snapshot(runtime: Runtime, chat_id: str) -> dict:
    view = await _command(runtime.view(chat_id, include_live=False))
    chat = await _chat(runtime, chat_id)
    return {
        **_pick(
            view, "chat_id", "message_run_ids", "status", "active_run_id", "resume_run_id", "can_resume"
        ),
        "chat": _chat_view(chat),
        "messages": [_pick(message, "role", "content", "source_id", "revision") for message in view["messages"]],
        "runs": [_run_view(row, _trace_view(row["work_trace"])) for row in view["runs"]],
        "project_binding": _binding_view(view.get("project_binding")),
        "pending_review": _review_view(view.get("pending_review")),
        "usage": _usage_view(view.get("usage", {})),
        "memory_status": view.get("memory_status"),
        "sandbox": view.get("sandbox"),
    }


def _event(name: str, payload: dict) -> str:
    return f"event: {name}\ndata: {json.dumps(payload, ensure_ascii=True, separators=(',', ':'))}\n\n"


async def _events(runtime: Runtime, chat_id: str) -> AsyncIterator[str]:
    # Register before the snapshot so a command racing initial connection is observed.
    with runtime.subscribe(chat_id) as pending:
        update = "snapshot"
        active_run_id = None
        while True:
            if update == "snapshot":
                try:
                    snapshot = await _snapshot(runtime, chat_id)
                except HTTPException as exc:
                    if exc.status_code != 404:
                        raise
                    yield _event("deleted", {})
                    return
                active_run_id = snapshot.get("active_run_id")
                yield _event("snapshot", snapshot)
            live = runtime.live_update(chat_id)
            if live is not None and live["run_id"] == active_run_id:
                live_payload = {
                    "run_id": live["run_id"],
                    "text": live["text"],
                    "work_trace": _trace_view(live["work_trace"]),
                }
                if live.get("sandbox") is not None:
                    live_payload["sandbox"] = live["sandbox"]
                yield _event("live", live_payload)
            while True:
                try:
                    update = await asyncio.wait_for(pending.get(), timeout=15)
                    break
                except TimeoutError:
                    yield ": keep-alive\n\n"
            if update == "live":
                await asyncio.sleep(0.08)
                if not pending.empty():
                    update = pending.get_nowait()


def _ack(run: Run) -> dict:
    return {"run_id": run.id, "status": run.status}


def register_api(app: FastAPI, settings: Settings) -> None:
    router = APIRouter(prefix="/api/v1", dependencies=[Depends(_local_request)])
    json_body = [Depends(_require_json)]

    @router.get("/workspace")
    async def workspace(request: Request) -> dict:
        projects = await _runtime(request).store.list_projects()
        return {
            "projects": [{"id": project.id, "name": project.name} for project in projects],
            "models": [
                {
                    "key": model.key,
                    "label": model.label,
                    "supports_vision": model.supports_vision,
                }
                for model in settings.models.values()
            ],
            "mounts": [
                {
                    "id": mount.id,
                    "host_path": mount.host_path,
                    "container_path": mount.container_path,
                }
                for mount in settings.project_mounts
            ],
            "default_model": settings.default_model,
            "windows_connector": settings.windows_connector is not None,
            "windows_tasks": any(
                server.key == "windows" and server.enabled for server in settings.mcp_servers
            ),
            "memory_enabled": settings.memory.enabled,
            "sandbox_enabled": settings.sandbox is not None,
        }

    @router.get("/system/status")
    async def system_status(request: Request) -> dict:
        runtime = _runtime(request)
        live = await _command(runtime.system_status())
        diagnostics = getattr(request.app.state, "diagnostics", {})
        return {"diagnostics": diagnostics, **live}

    @router.get("/account")
    async def account_status() -> dict:
        return await _fetch_account(settings)

    @router.put("/account/byok", dependencies=json_body)
    async def save_byok_key(body: _ByokBody) -> dict:
        key = body.api_key.strip()
        if not (12 <= len(key) <= 256 and key.isascii() and key.isprintable()) or any(
            ch.isspace() for ch in key
        ):
            raise HTTPException(422, "Enter a valid API key without spaces.")
        path = byok_key_file(settings.data_dir)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=path.parent, mode="w", encoding="ascii", delete=False
            ) as handle:
                tmp = Path(handle.name)
                handle.write(key)
            os.chmod(tmp, 0o600)
            tmp.replace(path)
        finally:
            if tmp is not None:
                tmp.unlink(missing_ok=True)
        return await _fetch_account(settings)

    @router.delete("/account/byok")
    async def clear_byok_key() -> dict:
        byok_key_file(settings.data_dir).unlink(missing_ok=True)
        return await _fetch_account(settings)

    @router.post("/windows/folder-picker", dependencies=json_body)
    async def pick_windows_folder(request: Request, body: _Body) -> dict | None:
        return await _command(_runtime(request).workspace.pick_windows_folder())

    @router.post("/projects", status_code=201, dependencies=json_body)
    async def create_project(request: Request, body: _ProjectBody) -> dict:
        project = await _command(
            _runtime(request).create_project(
                body.name.strip(), mount_id=body.mount_id, folder=body.folder
            )
        )
        return {"id": project.id, "name": project.name}

    @router.get("/folders")
    async def browse_folders(request: Request, mount_id: str, folder: str = "") -> dict:
        return await _command(_runtime(request).workspace.browse(mount_id, folder))

    @router.delete("/projects/{project_id}", status_code=204)
    async def delete_project(request: Request, project_id: str) -> Response:
        await _command(_runtime(request).delete_project(project_id))
        return Response(status_code=204)

    @router.get("/projects/{project_id}/workspace")
    async def read_binding(request: Request, project_id: str) -> dict | None:
        return _binding_view(await _command(_runtime(request).workspace_binding(project_id)))

    @router.get("/projects/{project_id}/memory")
    async def read_project_memory(
        request: Request,
        project_id: str,
        query: str | None = None,
        kind: str | None = None,
        status: str | None = None,
        limit: int = 20,
    ) -> dict:
        runtime = _runtime(request)
        if await runtime.store.get_project(project_id) is None:
            raise HTTPException(404, "Project not found.")
        state = await _command(runtime.memory_status(project_id))
        if runtime.knowledge is None:
            return {"status": state, "items": []}
        chats = await runtime.store.list_chats(project_id)
        if not chats:
            return {"status": state, "items": []}
        scope = await _command(runtime.store.history_scope(chats[0].id))
        page = await _command(
            runtime.knowledge.search(
                scope, query=query, kind=kind, status=status, limit=min(max(limit, 1), 20)
            )
        )
        return {"status": state, "items": page["items"], "next_cursor": page["next_cursor"]}

    @router.patch("/projects/{project_id}/workspace", dependencies=json_body)
    async def configure_binding(
        request: Request, project_id: str, body: _WorkspaceBody
    ) -> dict | None:
        binding = await _command(
            _runtime(request).configure_workspace(
                project_id, body.mount_id, body.mode, body.expected_revision, folder=body.folder
            )
        )
        return _binding_view(binding)

    @router.get("/chats")
    async def list_chats(request: Request, project_id: str | None = None) -> list[dict]:
        runtime = _runtime(request)
        if project_id is not None and await runtime.store.get_project(project_id) is None:
            raise HTTPException(404, "Project not found.")
        return [_chat_view(chat) for chat in await runtime.store.list_chats(project_id)]

    @router.post("/chats", status_code=201, dependencies=json_body)
    async def create_chat(request: Request, body: _ChatBody) -> dict:
        chat = await _command(
            _runtime(request).store.create_chat(body.project_id, body.title.strip() or "New chat")
        )
        return _chat_view(chat)

    @router.get("/chats/{chat_id}")
    async def read_chat(request: Request, chat_id: str) -> dict:
        return await _snapshot(_runtime(request), chat_id)

    @router.get("/chats/{chat_id}/events")
    async def stream_chat(request: Request, chat_id: str) -> StreamingResponse:
        runtime = _runtime(request)
        await _chat(runtime, chat_id)
        return StreamingResponse(
            _events(runtime, chat_id),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    @router.get("/chats/{chat_id}/runs/{run_id}/screenshots/{screenshot_id}")
    async def read_screenshot(
        request: Request, chat_id: str, run_id: str, screenshot_id: str
    ) -> Response:
        runtime = _runtime(request)
        png = await _command(runtime.store.read_screenshot(chat_id, run_id, screenshot_id))
        if png is None:
            raise HTTPException(404, "Screenshot not found in this run.")
        return Response(
            png,
            media_type=SCREENSHOT_MIME,
            headers={
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "Cross-Origin-Resource-Policy": "same-origin",
            },
        )

    @router.get("/chats/{chat_id}/sandbox/frames/{frame_id}")
    async def read_sandbox_frame(
        request: Request, chat_id: str, frame_id: str
    ) -> Response:
        runtime = _runtime(request)
        await _chat(runtime, chat_id)
        png = runtime.read_sandbox_frame(chat_id, frame_id)
        if png is None:
            raise HTTPException(404, "Sandbox frame not found.")
        return Response(
            png,
            media_type=SCREENSHOT_MIME,
            headers={
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "Cross-Origin-Resource-Policy": "same-origin",
            },
        )

    @router.get("/chats/{chat_id}/attachments/{attachment_id}")
    async def read_attachment(
        request: Request, chat_id: str, attachment_id: str
    ) -> Response:
        runtime = _runtime(request)
        await _chat(runtime, chat_id)
        found = await _command(runtime.read_attachment(chat_id, attachment_id))
        if found is None:
            raise HTTPException(404, "Attachment not found in this chat.")
        raw, mime_type, name = found
        headers = {
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Cross-Origin-Resource-Policy": "same-origin",
            "Content-Security-Policy": "default-src 'none'; sandbox",
        }
        if mime_type in _SAFE_IMAGE_ATTACHMENT_MIMES:
            served_mime = mime_type
        else:
            served_mime = "text/plain; charset=utf-8"
            safe_name = "".join(
                ch if (ch.isascii() and ch.isalnum() or ch in "._- ") else "_"
                for ch in (name or "attachment.txt")
            ).strip(" .") or "attachment.txt"
            headers["Content-Disposition"] = f'attachment; filename="{safe_name[:120]}"'
        return Response(raw, media_type=served_mime, headers=headers)

    @router.get("/chats/{chat_id}/sources/{source_id}")
    async def read_source(
        request: Request, chat_id: str, source_id: str, revision: int | None = None,
        cursor: str | None = None,
    ) -> dict:
        runtime = _runtime(request)
        scope = await _command(runtime.store.history_scope(chat_id))
        return await _command(runtime.history.read(scope, source_id, cursor, revision))

    @router.patch("/chats/{chat_id}/sources/{source_id}", status_code=204, dependencies=json_body)
    async def change_source(
        request: Request, chat_id: str, source_id: str, body: _SourceBody
    ) -> Response:
        await _command(_runtime(request).change_history_source(
            chat_id, source_id, body.revision, replacement=body.replacement,
        ))
        return Response(status_code=204)

    @router.post("/chats/{chat_id}/messages", status_code=202, dependencies=json_body)
    async def submit_message(request: Request, chat_id: str, body: _MessageBody) -> dict:
        runtime = _runtime(request)
        return _ack(
            await _command(
                runtime.submit(
                    chat_id,
                    body.text,
                    body.model_key,
                    body.submission_id,
                    windows_task=body.windows_task,
                    attachments=[item.model_dump() for item in body.attachments] or None,
                )
            )
        )

    @router.post("/chats/{chat_id}/runs/{run_id}/stop")
    async def stop_run(request: Request, chat_id: str, run_id: str) -> dict:
        runtime = _runtime(request)
        await _run(runtime, chat_id, run_id)
        return _ack(await _command(runtime.stop(run_id)))

    @router.post("/chats/{chat_id}/runs/{run_id}/resume")
    async def resume_run(request: Request, chat_id: str, run_id: str) -> dict:
        runtime = _runtime(request)
        await _run(runtime, chat_id, run_id)
        return _ack(await _command(runtime.resume(run_id)))

    @router.post("/chats/{chat_id}/runs/{run_id}/decisions", dependencies=json_body)
    async def decide_run(request: Request, chat_id: str, run_id: str, body: _DecisionBody) -> dict:
        runtime = _runtime(request)
        await _run(runtime, chat_id, run_id)
        return _ack(
            await _command(
                runtime.decide(
                    run_id, body.review_token, body.decisions, decision_id=body.decision_id
                )
            )
        )

    @router.post("/chats/{chat_id}/candidate/apply")
    async def apply_chat_candidate(request: Request, chat_id: str) -> dict:
        return await _command(_runtime(request).apply_chat_candidate(chat_id))

    @router.post("/chats/{chat_id}/candidate/discard")
    async def discard_chat_candidate(request: Request, chat_id: str) -> dict:
        return await _command(_runtime(request).discard_chat_candidate(chat_id))

    @router.delete("/chats/{chat_id}", status_code=204)
    async def delete_chat(request: Request, chat_id: str) -> Response:
        await _command(_runtime(request).delete_chat(chat_id))
        return Response(status_code=204)

    app.include_router(router)
