"""Local compatibility probes shared by the bootstrap UI and doctor command."""

from __future__ import annotations

import importlib
import os
import platform
import sqlite3
import tempfile
from contextlib import closing
from importlib import metadata

from axiom import __version__
from axiom.config import Settings, resolve_api_key

CORE_MODULES = {
    "deepagents": "deepagents",
    "fastapi": "fastapi",
    "langchain": "langchain",
    "langchain-core": "langchain_core",
    "langchain-litellm": "langchain_litellm",
    "litellm": "litellm",
    "langgraph": "langgraph",
    "langgraph-checkpoint-sqlite": "langgraph.checkpoint.sqlite.aio",
    "fastmcp": "fastmcp",
    "mcp": "mcp",
}


def build_report(settings: Settings) -> dict:
    """Probe local imports/storage only. Never call a provider or connect an MCP server."""
    packages = {}
    for distribution, module in CORE_MODULES.items():
        try:
            importlib.import_module(module)
            packages[distribution] = {"version": metadata.version(distribution), "status": "passed"}
        except Exception as exc:
            packages[distribution] = {"status": "failed", "error": type(exc).__name__}
    checks = {}
    for name, module in {
        "official_sqlite_store": "langgraph.store.sqlite.aio",
        "maintained_mcp_adapter": "langchain.mcp",
    }.items():
        try:
            importlib.import_module(module)
            checks[name] = {"status": "passed"}
        except Exception as exc:
            checks[name] = {"status": "failed", "error": type(exc).__name__}
    try:
        with closing(sqlite3.connect(":memory:")) as connection:
            connection.execute("CREATE VIRTUAL TABLE phase0_fts USING fts5(content)")
            connection.execute("INSERT INTO phase0_fts(content) VALUES ('AXIOM compatibility')")
            found = connection.execute(
                "SELECT count(*) FROM phase0_fts WHERE phase0_fts MATCH 'compatibility'"
            ).fetchone()[0]
            if found != 1:
                raise RuntimeError("FTS5 round-trip failed.")
        checks["sqlite_fts5"] = {"status": "passed", "sqlite_version": sqlite3.sqlite_version}
    except Exception as exc:
        checks["sqlite_fts5"] = {"status": "failed", "error": type(exc).__name__}
    try:
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=settings.data_dir) as stream:
            stream.write(b"axiom-phase0")
            stream.flush()
            os.fsync(stream.fileno())
            stream.seek(0)
            if stream.read() != b"axiom-phase0":
                raise RuntimeError("Data directory readback failed.")
        checks["data_directory"] = {"status": "passed", "path": str(settings.data_dir)}
    except OSError as exc:
        checks["data_directory"] = {"status": "failed", "error": type(exc).__name__}
    healthy = all(row["status"] == "passed" for row in [*packages.values(), *checks.values()])
    try:
        importlib.import_module("langmem")
        langmem_available = True
    except Exception:
        langmem_available = False
    if not langmem_available:
        derived_memory_status = "extra_not_installed"
    elif settings.memory.enabled:
        derived_memory_status = "enabled"
    else:
        derived_memory_status = "available_disabled"
    credential, credential_env = resolve_api_key(settings)
    return {
        "application": settings.name,
        "version": __version__,
        "phase": 7,
        "status": "ok" if healthy else "failed",
        "python": platform.python_version(),
        "platform": platform.system(),
        "packages": packages,
        "checks": checks,
        "models": [
            {
                "key": model.key,
                "label": model.label,
                "model": model.model,
                "supports_vision": model.supports_vision,
            }
            for model in settings.models.values()
        ],
        "credential": {
            "environment_variable": credential_env,
            "present": bool(credential),
            "mode": settings.auth_mode,
        },
        "live_provider_acceptance": "not_checked_by_diagnostics",
        "mcp": [
            {"name": item.key, "configured_enabled": item.enabled, "status": "not_connected"}
            for item in settings.mcp_servers
        ],
        "features": {
            "diagnostics": "available",
            "chat": "available_with_provider_key",
            "project_editing": "available_with_configured_mount_and_access",
            "project_review": "native_sdk_interrupts",
            "history": "available",
            "connected_tools": "available_when_configured",
            "derived_memory": derived_memory_status,
            "generated_code_execution": (
                "available_when_configured" if settings.sandbox is not None else "disabled"
            ),
            "windows_connector": (
                "configured" if settings.windows_connector is not None else "disabled"
            ),
        },
    }
