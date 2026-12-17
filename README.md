# AXIOM

**A local-first AI workspace for developers that can reason across project chats, use connected tools, and show evidence of what it did.**

AXIOM combines a React workspace and Python/FastAPI runtime with DeepAgents on LangGraph for reasoning and tool use. LiteLLM connects the runtime to its configured model provider (DeepSeek Flash/Pro in the checked-in configuration). SQLite stores projects, chats, searchable exact history through FTS5, graph checkpoints, and source-backed derived project memory via LangMem + `AsyncSqliteStore`. Docker Compose runs the portable application; optional MCP servers and narrow loopback host runners connect it to browser, Windows desktop, research, productivity, and isolated Docker code-execution capabilities.

> AXIOM sends prompts and relevant tool data to the configured LLM provider. When enabled, external MCP providers also receive the requests needed for their service. “Local-first” describes deployment and data ownership; it does not mean no information ever leaves the machine.

## What AXIOM can do

- **Continue project conversations with grounded memory (Phases 1, 3 & 5).** Search exact project history via SQLite FTS5, inspect verbatim source messages and outcomes, resume checkpointed work after restarts, and carry accepted decisions, rejected options, constraints, and verified outcomes across chats in the same project through asynchronous LangMem + `AsyncSqliteStore` extraction with source-revision fences.
- **Work safely with local & Windows project files (Phase 2).** Select any local or Windows folder via the native folder picker, set its access mode (`discussion`, `readonly`, `review`, `edit`), create nested subfolders safely, make reviewable edits, and verify every write/delete through SHA-256 readback.
- **Build, test, and visually verify code in isolated Docker sandboxes (Phase 6).** Open a durable private candidate workbench (`/workspace/`) while `/project/` stays untouched, stream SHA-256-verified snapshots through a narrow loopback host runner (`axiom.sandbox_runner`, zero Docker socket in `axiom`) into hardened `--read-only` / `--network none` containers, run Layer 1 builds & unit tests (`pytest`, `ruff`, `tsc`, `vite build`), run on-demand Layer 2 deterministic Playwright GUI/canvas tests (`page.clock.runFor(ms)`) with keyframe capture, watch live backend progress/terminal/GUI frames/diffs/interactive `<iframe>` preview in the **Live Sandbox Inspector**, and apply verified changes only after host freshness checks and SHA-256 readback.
- **Use a real browser (Phase 4A).** The Playwright MCP integration can navigate pages, inspect content, interact with forms, and attach screenshots. AXIOM also includes a scoped Wikipedia search workflow.
- **Operate the Windows desktop (Phase 4B).** Windows MCP tools can observe displays and windows, launch or arrange apps, inspect UI state, and perform controlled input. Workflows are coordinated because all chats share one foreground desktop.
- **Research with connected information tools (Phase 4C).** Search the web and news, read public pages, check weather, search arXiv/Elicit, inspect Scite citation tallies, and compare annual facts from SEC EDGAR filings.
- **Connect Google tools when configured (Phase 4C).** Gmail and Calendar operations are read-only; email and event drafts are prepared locally in AXIOM and are not sent or created remotely.

Example requests include:

- “Open a candidate workspace, add Tier-3 features to my TypeScript game, run `npm test`, `tsc`, `vite build`, and a Playwright GUI test, start a live preview so I can play it, then apply the verified changes.”
- “What decisions are still pending in this project? Check project knowledge and cite the exact sources.”
- “Open Notepad, write a short poem about nature, then read it back to verify the text.”
- “Search the web for the official Python `zoneinfo` documentation, open it, and cite the relevant passage.”
- “Compare Apple's revenue for two fiscal years using SEC filings. Show the exact periods, currency, filing links, and calculation.”
- “Search Gmail for messages from the last week and prepare a reply draft. Do not send it.”
- “Open the browser, fill out the preview form with this test data, and show me a screenshot before submitting.”

Availability depends on which optional integrations are enabled and configured. AXIOM reports unavailable tools rather than treating them as connected.

## How actions are kept in scope

AXIOM exposes only configured MCP tools and scopes project access to selected folders. Reviewable actions bind approval to the run and checkpoint that requested it, then recheck authority and target state before dispatch. Windows workflows can use the **Windows task** option shown below for a single user-authorized desktop workflow. This removes intermediate human-in-the-loop (HIL) approval cards for supported app launches, window operations, and UI input; it does not grant unrestricted system access. Shell commands, executable-path launches, host changes, and other separately reviewed operations still require review. Windows target and foreground checks continue during the task.

![AXIOM chat composer with the Windows task option highlighted](docs/images/axiom-windows-task-annotated.png)

The highlighted **Windows task** checkbox authorizes the requested interactive Windows workflow at submission. Use it only when you intend AXIOM to operate the real signed-in desktop. It can open or rearrange applications and enter text into them. Review the request before submitting, supervise the workflow, and leave it unchecked for ordinary chat or when you want per-action review. This option is not an OS security boundary and it does not approve unrelated shell or host operations.

## Run AXIOM on your PC

### Prerequisites

- Windows 10/11 (PowerShell 5.1)
- Git
- Docker Desktop using Linux containers and Docker Compose
- `uv` (Python 3.12 toolchain for host connectors, sandbox runner, and tests)
- Node.js 20+ (only if rebuilding the React UI in `ui/`)
- An LLM provider API key (`DEEPSEEK_API_KEY`) for live chat (offline tests and diagnostics do not require one)

### 1. Clone, install host environment, and configure `.env`

```powershell
git clone https://github.com/abhishekpoddar29/AXIOM.git
cd AXIOM
uv sync --locked --extra memory
Copy-Item .env.example .env
```

Edit `.env` and set `DEEPSEEK_API_KEY` (plus optional Phase 4C keys if used). Generate unique 64-character local tokens for the Windows folder connector (`AXIOM_WINDOWS_TOKEN`) and the Phase 6 sandbox runner (`AXIOM_SANDBOX_TOKEN`):

```powershell
$winToken = .venv\Scripts\python.exe -c "import secrets; print(secrets.token_hex(32))"
"AXIOM_WINDOWS_TOKEN=$winToken" | Add-Content -Path .env -Encoding utf8

$sbToken = .venv\Scripts\python.exe -c "import secrets; print(secrets.token_hex(32))"
"AXIOM_SANDBOX_TOKEN=$sbToken" | Add-Content -Path .env -Encoding utf8
```

*(Never commit `.env`, OAuth grants, connector tokens, or provider keys. `AXIOM_WINDOWS_MCP_TOKEN` is generated automatically in `.env` the first time you run `deploy/windows-mcp/start.py`.)*

### 2. Build the Phase 6 local Docker check images (one-time)

Phase 6 check containers enforce `--pull never` and `--network none` by default, so build both local images once:

```powershell
docker build -f docker/Dockerfile.check-python -t axiom-check-python .
docker build -f docker/Dockerfile.check-web -t axiom-check-web .
```

### 3. Start host sidecar services (keep these PowerShell terminals open)

Open up to three host terminals at the repository root for the integrations you want active:

**Terminal 1 — Windows MCP host (port `8000`, enables Windows desktop tools & **Windows task** button):**
```powershell
uv run --locked python deploy/windows-mcp/start.py
```

**Terminal 2 — Windows folder connector (port `8788`, native Windows folder picker & project file access):**
```powershell
uv run --no-sync python -m axiom.windows_connector --host 127.0.0.1 --port 8788
```

**Terminal 3 — Phase 6 host sandbox runner (port `8789`, isolated Docker checks, Playwright GUI & Live Preview):**
```powershell
uv run --no-sync python -m axiom.sandbox_runner --host 127.0.0.1 --port 8789
```

### 4. Start AXIOM with Docker Compose

**Core only (chat + exact history + Phase 5 memory + Phase 6 sandbox if Terminal 3 is running):**
```powershell
docker compose config --quiet
docker compose up -d --build --wait axiom
```

**Full stack (Core + Browser MCP + Wikipedia + Windows MCP + Google):**
```powershell
$env:AXIOM_GOOGLE_AUTH_DIR = "$env:LOCALAPPDATA\AXIOM\google"
docker compose -f compose.yaml -f compose.browser.yaml -f compose.wikipedia.yaml -f compose.windows.yaml -f compose.google.yaml up -d --build --wait axiom browser preview wikipedia-browser wikipedia-egress
```

Open **[http://127.0.0.1:7860](http://127.0.0.1:7860)**. The default Compose setup publishes AXIOM on host loopback only. For the full day-to-day commands, individual overlays, logs, cleanup, and troubleshooting, see [Axiom_run_guide.md](Axiom_run_guide.md).

### Optional individual integrations

Combine only the Compose files you need:

```powershell
# Core + Windows MCP (requires Terminal 1 & Terminal 2)
docker compose -f compose.yaml -f compose.windows.yaml up -d --build --no-deps --wait axiom

# Managed Playwright browser and disposable preview
docker compose -f compose.yaml -f compose.browser.yaml up -d --build --wait axiom browser preview

# Wikipedia search workflow
docker compose -f compose.yaml -f compose.wikipedia.yaml up -d --build --wait axiom wikipedia-browser wikipedia-egress

# Google OAuth grant mounted read-only (run `uv run --no-sync python -m axiom.google_auth login ...` first)
$env:AXIOM_GOOGLE_AUTH_DIR = "$env:LOCALAPPDATA\AXIOM\google"
docker compose -f compose.yaml -f compose.google.yaml up -d --build --wait axiom
```

Web search/news, public-page reading, weather, research sources, and Google OAuth are documented in [Phase 4 setup](docs/Phase-4_initial_discussion.md#phase-4c-implementation-and-acceptance). Phase 5 memory and Phase 6 sandbox details live in [docs/phase-5-implementation.md](docs/phase-5-implementation.md) and [docs/phase-6-implementation.md](docs/phase-6-implementation.md).

## Development and checks

```powershell
uv sync --locked --extra memory
npm.cmd --prefix ui ci
npm.cmd --prefix ui run build
.venv\Scripts\ruff.exe check src tests
uv run --no-sync pytest -q --ignore=tests/test_browser_desktop.py
$env:AXIOM_DOCKER_TESTS="1"; uv run --no-sync pytest -v tests/test_sandbox.py -k test_live_docker
docker compose --profile test run --build --rm axiom-test
```

These automated checks do not replace live acceptance of provider-backed or Windows workflows. See [Phase 4 acceptance](docs/Phase-4_initial_discussion.md), [Phase 5 implementation](docs/phase-5-implementation.md), and [Phase 6 implementation](docs/phase-6-implementation.md) for setup, boundaries, and acceptance evidence.

## Security and data

- Provider keys and connector tokens belong in a private, ignored `.env` file or the documented local credential store.
- `.env.example` is a template and must contain no live credentials.
- SQLite (`axiom.sqlite3`), candidate snapshots, and managed artifacts live in the retained `axiom_data` Docker volume (never tracked in git).
- The application binds its published port to host loopback (`127.0.0.1:7860`) by default; the `axiom` container never mounts `/var/run/docker.sock`.
- Project folders are mounted only when explicitly configured or granted via the Windows picker, with symlink/reparse-point/hardlink checks on every read, write, and nested folder creation.
- External model and MCP providers process the data required by the selected request. Review their policies and do not send data you are not authorized to share.
- Windows task mode authorizes a bounded user-requested workflow; supervise it and do not treat it as unrestricted or risk-free automation.

## Operations, Backup & Windows Startup Tray

```powershell
# WAL-safe SQLite + managed artifacts backup (excludes Google OAuth creds by default)
uv run python -m axiom backup .\backups\axiom-snap.tar.gz

# Lease-guarded verified restore (stop AXIOM first; pass --force to replace an existing DB)
uv run python -m axiom restore .\backups\axiom-snap.tar.gz --force

# Native Windows Startup Tray launcher (left-click opens UI, right-click controls server)
uv run python -m axiom tray
uv run python -m axiom tray --install-startup
```

See [docs/operations.md](docs/operations.md) and [docs/acceptance.md](docs/acceptance.md) for the full runbook and verification evidence.

## Project status

**Phases 0–7 are complete and verified (17 December 2026).** AXIOM ships local durable chat, scoped project files with safe nested directory creation and HITL approvals, exact FTS5 history, Phase 4 MCP/browser/Windows/web/Google integrations, Phase 5 source-backed LangMem derived memory, Phase 6 isolated Docker candidate coding with 3-layer verification and the **Live Sandbox Inspector** UI, and **Phase 7**: full Gradio retirement, model-level image/text attachments, `#0b1114` Liquid Glass Dark Obsidian IDE UI (with single-line live agent work streaming buffer, Project Memory Inspector, and System Status drawer), WAL-safe `backup`/`restore` CLI, native Windows Startup Tray (`python -m axiom tray`), and daily-use reliability suite. Next planned milestone: **Phase 8 (AXIOM Cloud Beta — Option A)** in [Axiom_deployment_beta.md](Axiom_deployment_beta.md).
