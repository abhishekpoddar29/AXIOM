# AXIOM Operations & Daily-Use Runbook

**Applies to:** AXIOM v0.1.0 (Phases 0–7 Complete, Local-First Windows + Docker Setup)  
**Canonical UI:** React (`ui/dist`) served directly by FastAPI on `http://127.0.0.1:7860` (legacy Gradio removed in Phase 7A).

---

## 1. Prerequisites & Clean-Machine Setup

* **Windows 10/11** with **Docker Desktop** (Linux containers)
* **Python 3.12** + **`uv`** (`uv sync --extra memory`)
* **Node.js 22+** (only needed when rebuilding `ui/` locally)
* Configured `.env` (copied from `.env.example`, never committed) containing:
  * `DEEPSEEK_API_KEY` (required for live model turns)
  * `AXIOM_WINDOWS_TOKEN` (32-byte random hex for the Windows Folder Connector)
  * `AXIOM_SANDBOX_TOKEN` (32-byte random hex for the Phase 6 Docker Sandbox Runner)
  * `AXIOM_WINDOWS_MCP_TOKEN` (optional, if using Windows-MCP)

### Build Pre-Approved Local Sandbox Images (One-Time)
```powershell
cd C:\Users\abhir\Desktop\projects\AXIOM
docker build -f docker/Dockerfile.check-python -t axiom-check-python .
docker build -f docker/Dockerfile.check-web -t axiom-check-web .
```

### Build React Frontend Bundle (When Running Natively Without Docker)
```powershell
npm.cmd --prefix ui ci
npm.cmd --prefix ui run build
```

---

## 2. Starting & Stopping AXIOM

### Mode A — Recommended Docker + Host Sidecars (Full Capabilities)
Keep each required host sidecar open in its own PowerShell terminal:

```powershell
# Terminal 1 — Windows Folder Connector (127.0.0.1:8788)
cd C:\Users\abhir\Desktop\projects\AXIOM
uv run python -m axiom.windows_connector

# Terminal 2 — Hardened Docker Sandbox Runner (127.0.0.1:8789)
cd C:\Users\abhir\Desktop\projects\AXIOM
uv run python -m axiom.sandbox_runner

# Terminal 3 (Optional) — Windows-MCP Host Server (127.0.0.1:8000)
# Launch your pinned Windows-MCP server with AXIOM_WINDOWS_MCP_TOKEN

# Terminal 4 — Start AXIOM Runtime Container
cd C:\Users\abhir\Desktop\projects\AXIOM
docker compose -f compose.yaml -f compose.windows.yaml up -d --build --wait axiom
```

Stop cleanly:
```powershell
docker compose -f compose.yaml -f compose.windows.yaml down
```

### Mode B — Native Local Mode with Windows Startup Tray (`Phase 7.6`)
For direct local usage (no Docker Compose container for the app itself):

```powershell
# Launch the Windows system tray host (starts AXIOM and puts an icon in the taskbar)
uv run python -m axiom tray

# Optional: register AXIOM Tray in Windows Startup folder (reversible, zero registry edits)
uv run python -m axiom tray --install-startup

# Remove from Windows Startup folder
uv run python -m axiom tray --remove-startup
```

Tray controls:
* **Left-click icon:** Opens `http://127.0.0.1:7860` in your default browser.
* **Right-click icon:** View live `/healthz` status, **Start / Stop / Restart AXIOM**, toggle **Start with Windows**, or **Exit Tray & Stop AXIOM** (gracefully flushes SQLite WAL).

---

## 3. Health & Diagnostics

```powershell
# Offline setup check (never calls live LLM APIs or opens MCP connections)
uv run python -m axiom doctor --json
```

In the web UI, click the **System** icon in the top-right inspector rail (or **System & Diagnostics** in the sidebar footer) to inspect live:
* Runtime phase, version, Python/OS, and API credential presence
* Docker Sandbox Runner reachability and local check image digests
* Windows Folder Connector, LangMem Derived Memory, and MCP server inventory
* Full sanitized `/diagnostics` JSON

---

## 4. Data Directory Layout

Inside `AXIOM_DATA_DIR` (Docker volume `axiom_data` mounted at `/data`, or `%LOCALAPPDATA%\AXIOM` natively):

| Path | Owner | Purpose |
| :--- | :--- | :--- |
| `axiom.sqlite3` (+ `-wal`/`-shm`) | `Store`, `AsyncSqliteSaver`, `AsyncSqliteStore` | Projects, chats, runs, FTS5 exact archive, LangGraph checkpoints, LangMem knowledge, screenshots, candidate receipts |
| `.runtime.lock` | `DataDirectoryLease` | Exclusive OS file lock ensuring only one AXIOM writer owns the directory |
| `attachments/<chat_id>/` | `attachments.py` | Verified user-uploaded images and text/code files (purged on chat/project delete) |
| `candidates/<candidate_id>/` | `workspace.py` | Active isolated coding workspaces prior to verified apply |
| `google/credentials.json` | `google_auth.py` | Local read-only Google OAuth grant (**excluded from backups by default**) |

---

## 5. WAL-Safe Backup & Verified Restore

AXIOM's backup command uses SQLite's **Online Backup API**, so you can safely create a consistent snapshot even while AXIOM is running in WAL mode. Backups exclude local Google credentials by default and include a SHA-256 `manifest.json` for every file.

### Create a Backup
```powershell
# Native data directory
uv run python -m axiom backup .\backups\axiom-2026-12-17.tar.gz

# Include local Google OAuth credentials (store securely!)
uv run python -m axiom backup .\backups\axiom-full.tar.gz --include-credentials --json

# From Docker Compose volume
docker compose exec axiom python -m axiom backup /tmp/axiom-backup.tar.gz
docker compose cp axiom:/tmp/axiom-backup.tar.gz .\backups\axiom-backup.tar.gz
```

### Restore a Backup
> [!IMPORTANT]
> Stop AXIOM first. `restore` acquires `DataDirectoryLease` and refuses to overwrite a live running instance.

```powershell
# Restore into an empty data directory
uv run python -m axiom restore .\backups\axiom-2026-12-17.tar.gz

# Replace an existing stopped database explicitly
uv run python -m axiom restore .\backups\axiom-2026-12-17.tar.gz --force --json
```

Restore checks:
1. Validates archive safety (no symlinks, hardlinks, absolute paths, or `..` traversal).
2. Verifies every file's byte size and SHA-256 digest against `manifest.json`.
3. Runs `PRAGMA integrity_check` on the staged SQLite database before swapping.
4. Cleans any stale `-wal`/`-shm` sidecars before replacing `axiom.sqlite3` and managed artifact folders.

---

## 6. Recovery & Troubleshooting

* **`Another AXIOM process owns this data directory`**: Another AXIOM instance is still holding `.runtime.lock`. Stop the running container/tray process before starting a new one or running `restore`.
* **Sidecar offline (`Sandbox runner unavailable` / `Windows connector unavailable`)**: Core chat, FTS5 history, LangMem memory, and attachments continue working normally; restart `axiom.sandbox_runner` or `axiom.windows_connector` and refresh the System Status drawer.
* **Interrupted run after sudden crash or power loss**: On restart, `Runtime._recover()` reconciles unfinished runs cleanly; use the **Resume** button in the composer (or submit a follow-up) to continue safely without duplicating already-applied file effects.
* **Stale browser icon or assets after rebuild**: Hard-refresh (`Ctrl+Shift+R`) after rebuilding `docker compose ... up -d --build --wait axiom`.
