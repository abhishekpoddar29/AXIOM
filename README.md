<div align="center">

<img src="ui/public/assets/axiom.svg" width="88" height="88" alt="AXIOM Logo" />

# AXIOM

**Your private, local-first AI workspace that remembers your projects, tests code safely before touching your files, and always keeps you in control.**

<p>
  <img src="https://img.shields.io/badge/Runs-Locally%20on%20Your%20PC-22C55E?style=flat-square" alt="Runs Locally" />
  <img src="https://img.shields.io/badge/Safe%20Sandbox-Isolated%20Testing-2496ED?style=flat-square&logo=docker&logoColor=white" alt="Isolated Sandbox" />
  <img src="https://img.shields.io/badge/UI-Dark%20Obsidian%20Workspace-0b1114?style=flat-square&logo=react&logoColor=61DAFB" alt="React Workspace" />
  <img src="https://img.shields.io/badge/Built%20With-Python%203.12%20%2B%20React%2019-38BDF8?style=flat-square" alt="Python + React" />
</p>

<p>
  <a href="#why-axiom">Why AXIOM</a> •
  <a href="#what-axiom-can-do">What It Does</a> •
  <a href="#how-axiom-keeps-you-safe">Safety</a> •
  <a href="#how-it-works">How It Works</a> •
  <a href="#quick-start">Quick Start</a> •
  <a href="#backups-and-windows-tray">Backups &amp; Tray</a> •
  <a href="#whats-next">What's Next</a>
</p>

</div>

---

## Why AXIOM?

Most AI coding tools are easy to demo and hard to trust. They forget decisions you made yesterday, guess whether their edits worked, and ask for wide access to your computer.

**AXIOM is built differently.** It runs right on your own machine, keeps your chats and files on your hard drive, and proves its work before changing anything important:

- **Your files stay safe:** AXIOM only touches the exact folder you pick. When building or editing code, it works on a private copy first, tests everything in an isolated sandbox, and only updates your real files once checks pass and you approve.
- **It actually remembers your projects:** Switch between **Personal** chats and dedicated **Projects** cleanly. Inside any project, AXIOM can search your exact past messages in milliseconds and remember the decisions you already agreed on across different chats.
- **No blind trust:** Every risky action pauses and asks for your click. Every file edit is double-checked after saving so AXIOM never claims something succeeded when it didn't.

> [!NOTE]
> **Privacy & AI Models:** Your chats, project memory, and files live locally on your own PC. When you ask AXIOM a question or use optional web/Google tools, it sends only the prompt and needed context to the AI model provider you configured (DeepSeek by default, or your own API key via BYOK).

---

## What AXIOM Can Do

### Organized Workspace (`Personal` & `Projects`)
- **Clean sidebar separation:** Keep everyday **Personal** chats completely separate from your **Projects**, each with its own folder access, memory, and conversations.
- **Drop images & code right into chat:** Paste screenshots or attach up to 6 images and source files per turn so AXIOM can inspect bugs, designs, or logs directly.
- **Built-in Account & Bring Your Own Key (BYOK):** Check your active mode and paste or switch your own DeepSeek API key directly from the bottom-left **Account** panel — no restarts needed.
- **Live progress & inspectors:** Watch what AXIOM is doing in real time, and open clean side drawers anytime for **Activity**, **Project Memory**, **Live Sandbox**, **Account**, and **System Health**.

### Build, Test & Preview Code Safely
- **Works on a private copy first:** When coding, AXIOM copies your project into a separate workspace so your real files stay untouched while it builds and experiments.
- **Tests automatically in a locked box:** Runs your unit tests, type checks, and builds inside an offline, locked Docker container — never running raw shell commands on your PC.
- **Visual testing & live preview:** For web apps and games, AXIOM can click through the interface in a headless browser, take screenshots to check the visuals, and open an interactive **Live Preview** right inside AXIOM so you can test the app yourself before approving the changes.

### Memory Across Every Chat in a Project
- **Instant history search:** Ask *"What did we decide about pricing last week?"* and AXIOM finds the exact message and shows you the original source.
- **Cross-chat project knowledge:** Remembers confirmed decisions, preferences, constraints, and completed work across all chats in the same project — without letting old summaries override what you actually approved.

### Research, Browser, Desktop & Google Tools *(All Optional)*
Turn on only the extra tools you want:
- **Web, PDF & Financial Research:** Search the web and news, read web pages and PDFs directly (like earnings reports and filings), look up academic papers (arXiv, Elicit, Scite), check weather, and compare official SEC EDGAR company financials.
- **Real Web Browser:** Open pages, fill forms, inspect page errors, and show you screenshots before submitting anything.
- **Windows Desktop Control:** Observe open windows, arrange apps, or automate bounded desktop tasks when you explicitly enable **Windows task** mode.
- **Read-Only Gmail & Calendar:** Search emails, check your schedule, and draft replies locally inside AXIOM — **it can never send emails or modify your calendar.**

---

## What You Can Ask AXIOM

- *"Build a new feature in my app, run the tests and build, take screenshots of the UI, start a live preview so I can try it, and only apply the changes once I approve."*
- *"What decisions are still open in this project? Show me the exact messages where we discussed them."*
- *"Read this company's latest earnings PDF and compare its last two fiscal years of revenue from SEC filings."*
- *"Search recent papers on topic X, read the actual pages, and summarize the main disagreements with links."*
- *"Open this preview site in the browser, fill out the test form, and show me a screenshot before clicking submit."*
- *"Check my emails from the last week and write a polite reply draft — do not send it."*

---

## How AXIOM Keeps You Safe

Safety in AXIOM is enforced in code — not just by asking the AI to "be careful":

| Safety Rule | What It Means for You |
| :--- | :--- |
| **No raw terminal on your PC** | AXIOM cannot run destructive shell commands like `rm -rf` on your project folder or system. |
| **Locked to the folder you pick** | You choose each project's access level: **Discussion only**, **Read-only**, **Review before every change**, or **Edit**. AXIOM cannot escape outside that folder or follow sneaky shortcuts/symlinks. |
| **Private files are off-limits** | Even inside a project folder, AXIOM is blocked from reading or editing `.git`, `.env` files, SSH keys, and password/key files. |
| **You approve changes first** | In **Review** mode (and for sensitive desktop actions), AXIOM pauses and shows you an approval card. Nothing happens until you click **Approve**. |
| **Double-checks every edit** | Every file change is verified right after writing so AXIOM only reports what actually happened. |
| **Offline code testing** | Code builds and tests run in disposable, offline, read-only containers with no access to your host machine or secrets. |
| **Safe Google & zero tracking** | Gmail/Calendar access is strictly read-only (drafts stay local), and telemetry/tracking are turned off by default. |

### Controlling Your Windows Desktop (`Windows task`)

If you turn on optional Windows desktop tools, the chat bar shows a **Windows task** button:

<div align="center">
  <img src="docs/images/axiom-windows-task.png" alt="AXIOM chat bar highlighting the optional Windows task button" width="96%" />
</div>

> [!IMPORTANT]
> Only turn on **Windows task** when you want AXIOM to click and type on your live Windows screen for that one request — and always watch it while it runs. Even with **Windows task** on, dangerous system tools (like PowerShell, Registry, or host file changes) **still pause and ask for your manual approval**. If you move your mouse or press a key to take back control, AXIOM stops automatically.

---

## How It Works

```mermaid
flowchart LR
    You["Your Browser<br/>AXIOM Dark Obsidian UI<br/>(127.0.0.1:7860)"]
    App["AXIOM App (Local Container)<br/>• Personal & Project Chats<br/>• Local Memory & History<br/>• Approval Checkpoints"]
    AI["Your AI Model<br/>(DeepSeek or Your Own Key)"]
    Files["Your Selected Folder<br/>(Locked & Verified Access)"]
    Sandbox["Temporary Offline Sandbox<br/>(Tests Code & Shows Preview<br/>Before Touching Your Files)"]
    Tools["Optional Tools<br/>(Web/PDF • Browser •<br/>Read-Only Gmail • Desktop)"]

    You <--> App
    App <--> AI
    App <-->|"Only the folder you pick"| Files
    App <-->|"Tests on a private copy"| Sandbox
    App <-->|"Only what you enable"| Tools
```

---

## Quick Start

### What You Need
- **Windows 10/11** (PowerShell)
- **Docker Desktop** (running Linux containers)
- **Git** and **[`uv`](https://docs.astral.sh/uv/)** (installs Python 3.12 automatically)
- A **DeepSeek API key** (`DEEPSEEK_API_KEY`) for live chat *(or add it right inside AXIOM's **Account → BYOK** panel after launching)*

### 1. Download AXIOM and Set Up `.env`

```powershell
git clone https://github.com/abhishekpoddar29/AXIOM.git
cd AXIOM
uv sync --locked --extra memory
Copy-Item .env.example .env
```

Open `.env` and add your `DEEPSEEK_API_KEY` (and any optional search keys you want). Then run this snippet to generate two random local passwords that let AXIOM talk securely to your folder picker and coding sandbox:

```powershell
$winToken = .venv\Scripts\python.exe -c "import secrets; print(secrets.token_hex(32))"
"AXIOM_WINDOWS_TOKEN=$winToken" | Add-Content -Path .env -Encoding utf8

$sbToken = .venv\Scripts\python.exe -c "import secrets; print(secrets.token_hex(32))"
"AXIOM_SANDBOX_TOKEN=$sbToken" | Add-Content -Path .env -Encoding utf8
```

### 2. Build the Local Coding Sandbox Images *(One-Time)*

```powershell
docker build -f docker/Dockerfile.check-python -t axiom-check-python .
docker build -f docker/Dockerfile.check-web -t axiom-check-web .
```

### 3. Start the Local Helper Services *(Optional — Open Only What You Want)*

Run each helper you want in its own PowerShell window at the `AXIOM` folder:

```powershell
# Helper 1 — Lets you pick Windows folders safely from AXIOM
uv run --no-sync python -m axiom.windows_connector --host 127.0.0.1 --port 8788

# Helper 2 — Runs isolated code tests, UI screenshots, and live previews
uv run --no-sync python -m axiom.sandbox_runner --host 127.0.0.1 --port 8789

# Helper 3 (Optional) — Enables Windows desktop automation
uv run --locked python deploy/windows-mcp/start.py
```

### 4. Start AXIOM

**Standard setup** (Chat, Memory, Projects, Attachments, Sandbox):

```powershell
docker compose up -d --build --wait axiom
```

**Full setup** (Adds Browser, Wikipedia, Windows Desktop, and Read-Only Google):

```powershell
$env:AXIOM_GOOGLE_AUTH_DIR = "$env:LOCALAPPDATA\AXIOM\google"
docker compose -f compose.yaml -f compose.browser.yaml -f compose.wikipedia.yaml -f compose.windows.yaml -f compose.google.yaml up -d --build --wait axiom browser preview wikipedia-browser wikipedia-egress
```

Open **[http://127.0.0.1:7860](http://127.0.0.1:7860)** in your browser — you're ready to go!

<details>
<summary><strong>More Launch Options (Individual Features or Running Without Docker)</strong></summary>

#### Mix only the features you want
```powershell
# Standard + Windows Desktop tools
docker compose -f compose.yaml -f compose.windows.yaml up -d --build --no-deps --wait axiom

# Standard + Managed Web Browser
docker compose -f compose.yaml -f compose.browser.yaml up -d --build --wait axiom browser preview

# Standard + Wikipedia Search
docker compose -f compose.yaml -f compose.wikipedia.yaml up -d --build --wait axiom wikipedia-browser wikipedia-egress

# Standard + Read-Only Gmail & Calendar (sign in once first via `uv run --no-sync python -m axiom.google_auth login`)
$env:AXIOM_GOOGLE_AUTH_DIR = "$env:LOCALAPPDATA\AXIOM\google"
docker compose -f compose.yaml -f compose.google.yaml up -d --build --wait axiom
```

#### Run directly on Windows (without Docker for the main app)
```powershell
npm.cmd --prefix ui ci
npm.cmd --prefix ui run build
uv run python -m axiom serve
```

</details>

---

## Backups and Windows Tray

AXIOM includes simple built-in commands for health checks, backups, and a Windows system tray launcher:

```powershell
# Check if your setup is healthy (does not use your API key)
uv run python -m axiom doctor --json

# Back up all chats, memory, and files safely (excludes saved passwords/keys by default)
uv run python -m axiom backup .\backups\axiom-backup.tar.gz

# Restore from a backup (stop AXIOM first)
uv run python -m axiom restore .\backups\axiom-backup.tar.gz --force

# Run AXIOM from your Windows system tray (left-click opens AXIOM, right-click starts/stops it)
uv run python -m axiom tray
uv run python -m axiom tray --install-startup    # Optional: start automatically with Windows
uv run python -m axiom tray --remove-startup
```

---

## Developer Checks

If you are modifying AXIOM and want to run the code checks and test suite:

```powershell
.venv\Scripts\ruff.exe check src tests
npm.cmd --prefix ui run build
uv run --no-sync pytest -q --ignore=tests/test_browser_desktop.py
docker compose --profile test run --build --rm axiom-test
```

Built-in agent skill guides live in [skills/project-work](skills/project-work/SKILL.md), [skills/evidence-research](skills/evidence-research/SKILL.md), and [skills/financial-research](skills/financial-research/SKILL.md).

---

## What's Next

- [x] **Local-First v1 Complete** — Private chats & projects, cross-chat memory, safe folder editing with approvals, isolated code/UI testing with live preview, attachments, in-UI BYOK, backups, and Windows tray.
- [x] **2-Command Beta Installer (`axiom-workspace`)** — Install AXIOM with `uv tool install axiom-workspace`, sign in once (`axiom login`), and launch with `axiom up` on Windows, macOS, and Linux — zero manual setup, zero cloning, with prebuilt images and optional hosted credits or free BYOK.
