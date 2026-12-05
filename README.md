# AXIOM

**A local-first AI workspace for developers that can reason across project chats, use connected tools, and show evidence of what it did.**

AXIOM combines a React workspace and Python/FastAPI runtime with DeepAgents on LangGraph for reasoning and tool use. LiteLLM connects the runtime to its configured model provider (DeepSeek Flash/Pro in the checked-in configuration). SQLite stores projects, chats, searchable exact history through FTS5, and graph checkpoints. Docker Compose runs the portable application; optional MCP servers connect it to browser, Windows desktop, research, and productivity capabilities.

> AXIOM sends prompts and relevant tool data to the configured LLM provider. When enabled, external MCP providers also receive the requests needed for their service. “Local-first” describes deployment and data ownership; it does not mean no information ever leaves the machine.

## What AXIOM can do

- **Continue project conversations.** Search exact project history, inspect source messages and outcomes, and resume checkpointed work after a restart.
- **Work with project files.** Select a folder, set its access mode, make reviewable edits, and verify writes through readback.
- **Use a real browser.** The Playwright MCP integration can navigate pages, inspect content, interact with forms, and attach screenshots. AXIOM also includes a scoped Wikipedia search workflow.
- **Operate the Windows desktop.** Windows MCP tools can observe displays and windows, launch or arrange apps, inspect UI state, and perform controlled input. Workflows are coordinated because all chats share one foreground desktop.
- **Research with connected information tools.** Search the web and news, read public pages, check weather, search arXiv/Elicit, inspect Scite citation tallies, and compare annual facts from SEC EDGAR filings.
- **Connect Google tools when configured.** Gmail and Calendar operations are read-only; email and event drafts are prepared locally in AXIOM and are not sent or created remotely.

Example requests include:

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

- Windows 10/11
- Git
- Docker Desktop using Linux containers and Docker Compose
- `uv` for the Windows MCP host tools
- An LLM provider API key for live chat (offline tests and basic diagnostics do not require one)

### 1. Clone and configure

```powershell
git clone https://github.com/abhishekpoddar29/AXIOM.git
cd AXIOM
Copy-Item .env.example .env
```

Edit the private `.env` file and set `DEEPSEEK_API_KEY` for the configured DeepSeek models. Never commit `.env`, OAuth grants, Windows MCP tokens, or provider keys. `.env.example` contains blank placeholders only.

Build and start the core application:

```powershell
docker compose config --quiet
docker compose up -d --build --wait axiom
```

Open [http://127.0.0.1:7860](http://127.0.0.1:7860). The default Compose setup publishes AXIOM on the local machine only. Browser, Wikipedia, Windows, Google, and project folder integrations are opt-in.

### 2. Start Windows MCP services

Windows MCP runs on the signed-in Windows session, outside the Linux application container. Open two additional PowerShell terminals at the repository root and leave both running.

Terminal 1 starts the Windows MCP host:

```powershell
uv run --locked python deploy/windows-mcp/start.py
```

Terminal 2 starts AXIOM’s Windows workspace connector:

```powershell
uv run python -m axiom.windows_connector
```

These services use separate tokens generated/configured in the private `.env` file. Do not publish those values.

### 3. Enable Windows MCP in Docker

Rebuild/recreate AXIOM with the Windows MCP overlay:

```powershell
docker compose -f compose.yaml -f compose.windows.yaml up -d --build --no-deps --wait axiom
```

Refresh the AXIOM page. Select **Windows task** in the composer only when authorizing an interactive desktop workflow that should run without intermediate HIL cards for supported actions. The checkbox is shown in the screenshot above. Without this option, applicable Windows effects use review cards. Both paths keep target checks; PowerShell and host-level operations still go through their own review policy.

### Optional integrations

Add the corresponding Compose files when starting AXIOM:

```powershell
# Managed Playwright browser and disposable preview
docker compose -f compose.yaml -f compose.browser.yaml up -d --build --wait axiom browser preview

# Wikipedia search workflow
docker compose -f compose.yaml -f compose.wikipedia.yaml up -d --build --wait axiom wikipedia-browser wikipedia-egress

# Google OAuth grant mounted read-only (complete OAuth setup first)
docker compose -f compose.yaml -f compose.google.yaml up -d --build --wait axiom
```

Web search/news, public-page reading, weather, research sources, and Google OAuth are documented in [Phase 4 setup](docs/Phase-4_initial_discussion.md#phase-4c-implementation-and-acceptance). Configure only providers you intend to use. For project folder mounts, add a host-specific Compose override and matching project entries in `config.toml`; do not publish personal folder paths.

## Development and checks

```powershell
uv sync --locked
npm.cmd --prefix ui ci
npm.cmd --prefix ui run build
uv run --locked pytest -q
uv run --locked ruff check src tests
docker compose --profile test run --build --rm axiom-test
```

These automated checks do not replace live acceptance of provider-backed or Windows workflows. See [the documentation](docs/Phase-4_initial_discussion.md) for setup, boundaries, and manual acceptance prompts.

## Security and data

- Provider keys and connector tokens belong in a private, ignored `.env` file or the documented local credential store.
- `.env.example` is a template and must contain no live credentials.
- SQLite and managed artifacts are stored in the retained `axiom_data` Docker volume.
- The application binds its published port to host loopback by default.
- Project folders are mounted only when explicitly configured.
- External model and MCP providers process the data required by the selected request. Review their policies and do not send data you are not authorized to share.
- Windows task mode authorizes a bounded user-requested workflow; supervise it and do not treat it as unrestricted or risk-free automation.

## Project status

AXIOM is actively developed. The repository includes local chat, project files and approvals, exact searchable history, browser and Windows MCP integrations, and optional research and productivity tools. Derived long-term memory and generated-code execution remain later development work. Provider OAuth or desktop capability code does not by itself mean the corresponding account/host is configured or live-tested on every machine.
