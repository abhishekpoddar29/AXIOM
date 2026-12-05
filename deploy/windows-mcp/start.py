"""Launch AXIOM's scoped Windows MCP profile in the current session."""

from __future__ import annotations

import os
import re
import secrets
import subprocess
import sys
from pathlib import Path

from dotenv import dotenv_values, set_key

TOKEN_ENV = "AXIOM_WINDOWS_MCP_TOKEN"


def main() -> int:
    if sys.platform != "win32":
        raise SystemExit("Run the Windows MCP host in your signed-in Windows session.")
    profile = Path(__file__).resolve().with_name("host.toml")
    env_file = profile.parents[2] / ".env"
    saved = dotenv_values(env_file)
    token = os.environ.get(TOKEN_ENV, saved.get(TOKEN_ENV) or "")
    if not token and TOKEN_ENV not in os.environ:
        token = secrets.token_urlsafe(32)
        set_key(env_file, TOKEN_ENV, token, quote_mode="never")
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", token):
        raise SystemExit(f"{TOKEN_ENV} must contain a URL-safe token of 32 to 256 characters.")
    if token == os.environ.get("AXIOM_WINDOWS_TOKEN", saved.get("AXIOM_WINDOWS_TOKEN")):
        raise SystemExit("Use a separate token for Windows MCP and the Windows file connector.")

    # Keep the host profile independent of other Windows MCP configurations and AXIOM secrets.
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.upper().startswith(("AXIOM_", "WINDOWS_MCP_", "DEEPSEEK_"))
    }
    env.update(
        WINDOWS_MCP_AUTH_KEY=token,
        ANONYMIZED_TELEMETRY="false",
        PYTHONPATH=str(profile.parents[2] / "src"),
    )
    return subprocess.call(
        [
            "uv",
            "tool",
            "run",
            "--python",
            "3.14",
            "--from",
            "windows-mcp==0.8.8",
            "python",
            "-m",
            "axiom.windows_desktop_host",
            "serve",
            "--config",
            str(profile),
        ],
        env=env,
    )


if __name__ == "__main__":
    raise SystemExit(main())
