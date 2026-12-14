# AXIOM — Complete Running & Operations Guide (Windows PowerShell)

Everything you need to set up, start, verify, and troubleshoot AXIOM locally (Phases 0–6: Core + React UI + Exact History + Browser/Wikipedia/Web/Google/Windows MCP + Phase 5 LangMem Derived Memory + Phase 6 Docker Candidate Sandbox).

> **Shell note:** All commands below are written for **Windows PowerShell 5.1** from the repository root (`C:\Users\abhir\Desktop\projects\AXIOM`). Ensure **Docker Desktop** (Linux containers) is running before starting Compose or sandbox commands.

---

## 1. Quick Daily Startup (Full Stack — 4 Terminals)

Once one-time setup (Section 2) is done, starting the full AXIOM stack takes 4 short commands:

### Terminal 1 — Windows MCP Host (Desktop automation & "Windows task" button)
```powershell
cd C:\Users\abhir\Desktop\projects\AXIOM
uv run --locked python deploy/windows-mcp/start.py
```

### Terminal 2 — Windows Folder Connector (Native Windows folder picker & project file access)
```powershell
cd C:\Users\abhir\Desktop\projects\AXIOM
uv run --no-sync python -m axiom.windows_connector --host 127.0.0.1 --port 8788
```

### Terminal 3 — Phase 6 Host Sandbox Runner (Isolated Docker builds, tests & Playwright GUI checks)
```powershell
cd C:\Users\abhir\Desktop\projects\AXIOM
uv run --no-sync python -m axiom.sandbox_runner --host 127.0.0.1 --port 8789
```

### Terminal 4 — Start AXIOM & MCP Containers (Docker Compose)
```powershell
cd C:\Users\abhir\Desktop\projects\AXIOM
$env:AXIOM_GOOGLE_AUTH_DIR = "$env:LOCALAPPDATA\AXIOM\google"
docker compose -f compose.yaml -f compose.browser.yaml -f compose.wikipedia.yaml -f compose.windows.yaml -f compose.google.yaml up -d --build --wait axiom browser preview wikipedia-browser wikipedia-egress
```

Open AXIOM in your browser: **[http://127.0.0.1:7860](http://127.0.0.1:7860)**

> **Important:** Always keep `-f compose.windows.yaml` in your `docker compose up` command whenever you rebuild AXIOM; running `docker compose up -d --build axiom` with only `compose.yaml` drops the Windows MCP overlay and hides the **Windows task** button in the UI.

---

## 2. One-Time Setup & Configuration

### 2.1 Install Python & UI Dependencies
```powershell
cd C:\Users\abhir\Desktop\projects\AXIOM
uv sync --locked --extra memory
npm.cmd --prefix ui ci
npm.cmd --prefix ui run build
```

### 2.2 Create `.env` and Generate Required Local Tokens
```powershell
Copy-Item .env.example .env
```

Edit `.env` and set your `DEEPSEEK_API_KEY` (plus optional `SERPER_API_KEY`, `ELICIT_API_KEY`, `AXIOM_SEC_USER_AGENT` if using Phase 4C web research).

Generate separate 64-character local tokens for the Windows folder connector and Phase 6 sandbox runner (must be 32–256 printable ASCII chars with no spaces, and each service must use its own unique token):

```powershell
# Generate AXIOM_WINDOWS_TOKEN (for windows_connector on port 8788)
$winToken = .venv\Scripts\python.exe -c "import secrets; print(secrets.token_hex(32))"
"AXIOM_WINDOWS_TOKEN=$winToken" | Add-Content -Path .env -Encoding utf8

# Generate AXIOM_SANDBOX_TOKEN (for sandbox_runner on port 8789)
$sbToken = .venv\Scripts\python.exe -c "import secrets; print(secrets.token_hex(32))"
"AXIOM_SANDBOX_TOKEN=$sbToken" | Add-Content -Path .env -Encoding utf8
```

*(Note: `AXIOM_WINDOWS_MCP_TOKEN` is generated automatically in `.env` the first time you run `deploy/windows-mcp/start.py`.)*

### 2.3 Build Phase 6 Pre-Built Local Docker Check Images (One-Time)
Phase 6 enforces `--pull never` and `--network none` by default, so build both local check images once:

```powershell
cd C:\Users\abhir\Desktop\projects\AXIOM
docker build -f docker/Dockerfile.check-python -t axiom-check-python .
docker build -f docker/Dockerfile.check-web -t axiom-check-web .
```

Verify both images are present:
```powershell
docker images --format "{{.Repository}}:{{.Tag}} ({{.Size}})" | Select-String "axiom-check"
```

### 2.4 Optional — Google Read-Only OAuth Setup (Gmail & Calendar)
Authorize your Google account once on the host (saves credentials under `%LOCALAPPDATA%\AXIOM\google\credentials.json`):

```powershell
uv sync --locked --extra google-login
uv run --no-sync python -m axiom.google_auth login --client-json C:\path\to\client_secret.json --account you@example.com
```

---

## 3. Service & Port Reference

| Component | How It Runs | Port / Address | Purpose |
|---|---|---|---|
| **AXIOM Web UI & API** | Docker Compose (`axiom`) | `http://127.0.0.1:7860` | Main React workspace, FastAPI/SSE, DeepAgents, SQLite, LangMem |
| **Windows MCP Host** | Host PowerShell (`deploy/windows-mcp/start.py`) | `127.0.0.1:8000` | Signed-in Windows desktop observation, apps, UI automation |
| **Windows Folder Connector** | Host PowerShell (`axiom.windows_connector`) | `127.0.0.1:8788` | Native Windows folder picker & authenticated file access |
| **Phase 6 Sandbox Runner** | Host PowerShell (`axiom.sandbox_runner`) | `127.0.0.1:8789` | Hardened Docker execution for Layer 1 builds & Layer 2 Playwright GUI checks |
| **Playwright Browser MCP** | Docker Compose (`browser`, `preview`) | Internal Docker net | Managed browser observation & disposable preview (Phase 4A) |
| **Wikipedia Browser MCP** | Docker Compose (`wikipedia-browser`, `wikipedia-egress`) | Internal Docker net | Scoped English Wikipedia search & screenshot capture |

---

## 4. Modular Docker Compose Profiles

Pick only the overlays you want:

```powershell
# Minimal core only (Chat + Exact History + Phase 5 Memory + Phase 6 Sandbox if Terminal 3 is running)
docker compose up -d --build --wait axiom

# Core + Windows MCP (requires Terminal 1 + Terminal 2)
docker compose -f compose.yaml -f compose.windows.yaml up -d --build --wait axiom

# Core + Browser MCP & disposable preview
docker compose -f compose.yaml -f compose.browser.yaml up -d --build --wait axiom browser preview

# Core + Wikipedia workflow
docker compose -f compose.yaml -f compose.wikipedia.yaml up -d --build --wait axiom wikipedia-browser wikipedia-egress

# Core + Google read-only Gmail/Calendar (requires Step 2.4 OAuth grant)
$env:AXIOM_GOOGLE_AUTH_DIR = "$env:LOCALAPPDATA\AXIOM\google"
docker compose -f compose.yaml -f compose.google.yaml up -d --build --wait axiom

# Full Stack (all overlays combined)
$env:AXIOM_GOOGLE_AUTH_DIR = "$env:LOCALAPPDATA\AXIOM\google"
docker compose -f compose.yaml -f compose.browser.yaml -f compose.wikipedia.yaml -f compose.windows.yaml -f compose.google.yaml up -d --build --wait axiom browser preview wikipedia-browser wikipedia-egress
```

### Fast Rebuild of `axiom` Only (After Code Changes, Preserving All Running Overlays)
```powershell
$env:AXIOM_GOOGLE_AUTH_DIR = "$env:LOCALAPPDATA\AXIOM\google"
docker compose -f compose.yaml -f compose.browser.yaml -f compose.wikipedia.yaml -f compose.windows.yaml -f compose.google.yaml up -d --build --no-deps --wait axiom
```

---

## 5. Inspecting Status, Logs & Shutting Down

```powershell
# Check running containers & health status
docker compose -f compose.yaml -f compose.browser.yaml -f compose.wikipedia.yaml -f compose.windows.yaml ps

# Stream AXIOM server logs
docker compose logs -f --tail 100 axiom

# Check AXIOM health & connected capabilities (non-secret diagnostics)
Invoke-RestMethod http://127.0.0.1:7860/healthz
Invoke-RestMethod http://127.0.0.1:7860/api/v1/diagnostics | ConvertTo-Json -Depth 5

# Stop all Docker Compose services cleanly (preserves persistent axiom_data volume)
docker compose -f compose.yaml -f compose.browser.yaml -f compose.wikipedia.yaml -f compose.windows.yaml down

# List or clean up any leftover AXIOM-managed Phase 6 sandbox containers
docker ps -a --filter "label=io.axiom.managed=true"
docker ps -aq --filter "label=io.axiom.managed=true" | ForEach-Object { docker rm -f $_ }
```

*(Stop host Terminals 1, 2, and 3 with `Ctrl+C`.)*

---

## 6. Testing & Verification Commands

### Lint & Offline Test Suites
```powershell
cd C:\Users\abhir\Desktop\projects\AXIOM

# Ruff linter
.venv\Scripts\ruff.exe check src tests

# Core + Phase 5 + Phase 6 offline regression suite
uv run --no-sync pytest -v tests/test_sandbox.py tests/test_candidate_coding.py tests/test_documents_and_coding.py tests/test_tool_lifecycle.py tests/test_memory_recovery.py tests/test_project_continuity.py tests/test_api.py tests/test_storage.py tests/test_bootstrap.py

# Full offline suite
uv run --no-sync pytest -q --ignore=tests/test_browser_desktop.py
```

### Live Phase 6 Docker Acceptance Test (Requires Docker Desktop + Check Images Built)
Tests real `--pull never` / `--network none` / `--read-only` containers across both `axiom-check-python` (Layer 1 `pytest`) and `axiom-check-web` (native `/workspace` `exec` + Layer 2 virtual-clock Playwright `<canvas>` + 3 PNG keyframes):

```powershell
$env:AXIOM_DOCKER_TESTS="1"
uv run --no-sync pytest -v tests/test_sandbox.py -k test_live_docker
Remove-Item Env:AXIOM_DOCKER_TESTS
```

### Containerized Test Runner (`axiom-test`)
```powershell
docker compose --profile test run --build --rm axiom-test
```

### Rebuild React Frontend (After Any `ui/` Changes)
```powershell
npm.cmd --prefix ui run build
```

---

## 7. Quick Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| **Windows task** button disappeared from UI | `axiom` was restarted without `-f compose.windows.yaml`. | Re-run `docker compose` with `-f compose.windows.yaml` included. |
| `Sandbox runner is not configured` or `Cannot reach sandbox runner` | `AXIOM_SANDBOX_TOKEN` missing from `.env`, or Terminal 3 (`axiom.sandbox_runner`) is not running. | Ensure `AXIOM_SANDBOX_TOKEN` is in `.env`, start Terminal 3, and recreate `axiom` container so it reads `.env`. |
| `Image 'axiom-check-web' is not available` / `image_unavailable` | Pre-built local check images haven't been built yet (`--pull never` blocks auto-pulls). | Run the two `docker build` commands in Section 2.3. |
| `AXIOM_GOOGLE_AUTH_DIR` error on Compose startup | `compose.google.yaml` requires the host env var set in the current shell. | Set `$env:AXIOM_GOOGLE_AUTH_DIR = "$env:LOCALAPPDATA\AXIOM\google"` before `docker compose up`, or omit `-f compose.google.yaml`. |
| Windows folder picker says connector unreachable | Terminal 2 (`axiom.windows_connector`) is not running or `AXIOM_WINDOWS_TOKEN` isn't set. | Start Terminal 2 and verify `AXIOM_WINDOWS_TOKEN` is set in `.env`. |
| `AXIOM_WINDOWS_MCP_TOKEN` conflict | `AXIOM_WINDOWS_MCP_TOKEN` and `AXIOM_WINDOWS_TOKEN` were set to the same value. | Give each a distinct 32–256 character token in `.env`. |
