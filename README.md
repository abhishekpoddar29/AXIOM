<div align="center">

<p>
  <img src="ui/public/assets/axiom.svg" width="88" height="88" align="absmiddle" alt="AXIOM Logo" />
  &nbsp;&nbsp;
</p>

# AXIOM

**Your workspace, your data, your rules.**

*A private, local-first AI engineering workspace that remembers your projects, tests every code change in an offline Docker sandbox before touching your files, and installs in three commands.*

<p>
  <a href="https://axiom-workspace.abhiramos5829.workers.dev/"><strong>Website &amp; Setup Guide</strong></a> •
  <a href="https://pypi.org/project/axiom-workspace/"><strong>PyPI (<code>axiom-workspace</code>)</strong></a> •
  <a href="#quick-start-3-commands"><strong>Quick Start</strong></a> •
  <a href="#how-axiom-keeps-you-safe"><strong>Safety</strong></a> •
  <a href="#plans--byok"><strong>Free &amp; BYOK</strong></a> •
  <a href="#license--commercial-use"><strong>License</strong></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-AGPL--3.0-F59E0B?style=flat-square&logo=gnu&logoColor=white" align="absmiddle" alt="License: AGPL-3.0" /></a>
</p>

<p>
  <img src="https://img.shields.io/badge/Status-Beta%20Live-38BDF8?style=flat-square" alt="Beta Live" />
  <img src="https://img.shields.io/badge/Runs-100%25%20Locally-22C55E?style=flat-square" alt="Runs Locally" />
  <img src="https://img.shields.io/badge/Sandbox-Offline%20Docker-2496ED?style=flat-square&logo=docker&logoColor=white" alt="Offline Docker Sandbox" />
  <img src="https://img.shields.io/badge/PyPI-axiom--workspace-0b1114?style=flat-square&logo=pypi&logoColor=38BDF8" alt="PyPI Package" />
</p>

</div>

---

## Quick Start (3 Commands)

**What you need:** [Docker Desktop](https://www.docker.com/products/docker-desktop/) (running) and [`uv`](https://docs.astral.sh/uv/getting-started/installation/). Works on **Windows, macOS, and Linux** — no git clone, no manual builds, and no `.env` files.

```powershell
# 1. Install the AXIOM CLI once
uv tool install axiom-workspace --prerelease=allow

# 2. Sign in once with GitHub (saves your session key securely in OS Keyring)
axiom login

# 3. Launch AXIOM locally with full capabilities at http://127.0.0.1:7860
axiom up --full
```

> [!TIP]
> **Prefer to use your own DeepSeek API key (Unlimited, \$0 forever)?**
> Skip `axiom login` and run `axiom config --byok` followed by `axiom up --full` — or paste your key directly in AXIOM's bottom-left **Account & Usage** panel after launching.

Full setup guide & docs: **[axiom-workspace.abhiramos5829.workers.dev/docs](https://axiom-workspace.abhiramos5829.workers.dev/docs.html)**

---

## Why AXIOM?

Most AI coding tools force an uncomfortable trade-off: either upload your source code to someone else's cloud containers, or run a local agent with unrestricted terminal access where one hallucinated command can break your repo or leak secrets.

**AXIOM is built differently:**

- **Your files never leave your machine:** Your code, chats, local memory, and Docker verification sandboxes run 100% on your own hardware.
- **Every edit proves itself first:** When coding, AXIOM edits a private copy, runs your build, tests, and headless UI checks inside an **offline** Docker container, and pauses for your click before updating a single real file.
- **It actually remembers your projects:** Keep **Personal** chats cleanly separated from **Projects**. Inside any project, AXIOM searches your exact past messages in milliseconds and remembers confirmed decisions across conversations.
- **Zero prompt logging:** When using AXIOM's optional hosted credits, prompts stream straight to DeepSeek without ever being logged or stored.

---

## What AXIOM Can Do

### Organized Local Workspace (`Personal` & `Projects`)
- **Clean sidebar separation:** Keep everyday **Personal** chats completely separate from your **Projects**, each with its own folder boundary, memory, and chat history.
- **Native folder access:** On Windows, pick any folder directly from the UI with the auto-started native Windows folder picker. On macOS/Linux (or as a shortcut on any OS), pass `axiom up --full --project ./my-app`.
- **Drop images & code into chat:** Paste screenshots or attach up to 6 images and source files per turn so AXIOM can inspect bugs, layouts, or logs directly.
- **Built-in Account, Live Credits & BYOK:** Track your daily/monthly credits in the bottom-left **Account** card or plug in your own DeepSeek key anytime without restarting.

### Build, Test & Preview Code Safely
- **Private candidate workspace:** Your real project folder stays untouched while AXIOM drafts and iterates.
- **3-layer offline verification (`axiom up --full`):**
  1. **L1 Build & Unit Tests** inside an offline, read-only container (`axiom-check-python`)
  2. **L2 Headless UI Screenshots** via Playwright (`axiom-check-web`)
  3. **L3 Interactive Live Preview** right inside AXIOM so you can test the app yourself before clicking **Approve**

### Memory, Research & Files
- **Cross-chat project memory:** Recalls confirmed project decisions, constraints, and completed work across chats — backed by instant local search with clickable source links.
- **Public web, PDFs & financial filings (`axiom up --full`):** Read public web pages, PDFs (earnings releases, docs, papers), SEC EDGAR annual comparisons, and weather with zero extra API keys.

---

## How AXIOM Keeps You Safe

Safety in AXIOM is enforced in code — not just by asking the model to "be careful":

| Safety Rule | What It Means for You |
| :--- | :--- |
| **No raw host terminal** | AXIOM cannot run destructive shell commands like `rm -rf` on your PC or project folder. |
| **Locked to the folder you pick** | Choose each project's exact access level: **Discussion only**, **Read-only**, **Review before every change**, or **Edit**. Path traversal and symlink escapes are blocked. |
| **Private files are off-limits** | Even inside an attached folder, AXIOM automatically blocks reading or editing `.git`, `.env` files, SSH keys, and key/certificate files. |
| **Offline sandbox testing** | Builds, tests, and browser checks run inside disposable, offline (`--network none`), read-only containers with zero host secrets. |
| **Explicit approval + readback** | In Review mode, AXIOM pauses for your click and double-checks every written file on disk after saving. |
| **OS Keyring credentials** | Hosted virtual keys and BYOK keys stay in your OS Keyring (never written to plaintext `.env` or passed in process args). |

---

## Everyday CLI Commands

```powershell
axiom up --full                 # Start AXIOM with Python + Web/Playwright sandboxes & public web/PDF tools
axiom up                        # Faster lightweight start (Python sandbox + Windows folder picker)
axiom up --full --project ./app # Attach a local project folder directly from the terminal
axiom status                    # Check container, Sandbox Runner, and Windows Picker health
axiom usage                     # View your live daily & monthly credit usage
axiom config --byok             # Switch to your own DeepSeek API key (unlimited, $0)
axiom config --hosted           # Switch back to hosted AXIOM credits
axiom update                    # Pull the latest prebuilt AXIOM Docker images
axiom down                      # Stop AXIOM cleanly (all chats & local memory stay saved)
axiom logout                    # Revoke your hosted session key and sign out
```

To upgrade the CLI to the latest release:
```powershell
uv tool install axiom-workspace --prerelease=allow --upgrade --refresh
```

---

## Plans & BYOK

| Tier | Cost | Included Compute | Models |
| :--- | :--- | :--- | :--- |
| **Free Starter** *(Wave 1 Invite Beta)* | **\$0** | 10 credits / day · 150 credits / month | DeepSeek Flash Vision & Reasoning |
| **AXIOM Pro** *(Coming in Wave 2)* | **\$9 / mo** | 500 credits / month (burst up to 60 / day) | DeepSeek Pro + Flash Vision |
| **BYOK (Bring Your Own Key)** | **\$0 forever** | **Unlimited** *(your own DeepSeek key)* | All configured models |

See full details on **[Pricing](https://axiom-workspace.abhiramos5829.workers.dev/pricing.html)**, **[Privacy](https://axiom-workspace.abhiramos5829.workers.dev/privacy.html)**, and **[Terms](https://axiom-workspace.abhiramos5829.workers.dev/terms.html)**.

---

## Architecture Overview

```mermaid
flowchart LR
    subgraph Local["01 · Your Machine (100% Local)"]
        UI["AXIOM IDE<br/>127.0.0.1:7860"]
        Mem["SQLite + FTS5<br/>Cross-Chat Memory"]
        Files["Locked Project Folder<br/>No host shell · .git/.env blocked"]
        UI <--> Mem
        UI <--> Files
    end

    subgraph Sandbox["02 · Offline Sandbox (--network none)"]
        Checks["L1 Tests + L2 Playwright UI<br/>+ L3 Live Preview"]
        Gate["Human Approval Gate<br/>+ Byte Readback"]
        Checks --> Gate
    end

    subgraph Wire["03 · Model Wire Only"]
        GW["Thin Gateway / Direct BYOK<br/>Zero Prompt Logging"]
        LLM["DeepSeek Flash & Pro"]
        GW <--> LLM
    end

    Files -->|"Private candidate copy"| Checks
    Gate -->|"Only after you approve"| Files
    UI <-->|"Prompts only"| GW
```

---

<details>
<summary><strong>Run From Source, Backups, Windows Tray &amp; Developer Checks</strong></summary>

### Run Directly From This Repository
```powershell
git clone https://github.com/abhishekpoddar29/AXIOM.git
cd AXIOM
uv sync --locked --extra memory
Copy-Item .env.example .env
# Add DEEPSEEK_API_KEY to .env, then build check images & start:
docker build -f docker/Dockerfile.check-python -t axiom-check-python .
docker build -f docker/Dockerfile.check-web -t axiom-check-web .
docker compose up -d --build --wait axiom
```

### Backups, Health & Windows System Tray
```powershell
uv run python -m axiom doctor --json
uv run python -m axiom backup .\backups\axiom-backup.tar.gz
uv run python -m axiom restore .\backups\axiom-backup.tar.gz --force
uv run python -m axiom tray
```

### Developer Checks
```powershell
.venv\Scripts\ruff.exe check src tests
npm.cmd --prefix ui run build
uv run --no-sync pytest -q --ignore=tests/test_browser_desktop.py
```

Built-in agent skill guides live in [skills/project-work](skills/project-work/SKILL.md), [skills/evidence-research](skills/evidence-research/SKILL.md), and [skills/financial-research](skills/financial-research/SKILL.md).

</details>

---

## License & Commercial Use

Copyright © 2026 **Abhishek Poddar**.

The AXIOM core repository is licensed under the **GNU Affero General Public License v3.0 or later ([AGPL-3.0](LICENSE))**. *(The lightweight `axiom-workspace` CLI installer in `cli/` is MIT-licensed; AXIOM's separate cloud gateway and commercial services remain proprietary and All Rights Reserved.)*

### Standard AGPL-3.0 Terms in Plain English
- **Permitted (Free):** You may inspect the source code, run AXIOM privately on your own machine or internal workstations, and fork or modify it under the terms of AGPL-3.0.
- **Required (Copyleft & Attribution):** If you distribute modified versions of AXIOM **or** host a modified version as a network/cloud service for other users, you **must** make the complete corresponding source code of your entire modified work publicly available under **AGPL-3.0** and preserve all copyright and license notices.
- **Commercial / Enterprise Dual-Licensing:** Organizations that wish to embed AXIOM into proprietary software, deploy modified builds privately without AGPL-3.0 source-disclosure obligations, or obtain enterprise support can request a separate **Commercial License** by contacting **[abhiramos5829@gmail.com](mailto:abhiramos5829@gmail.com)**.
- **No Warranty:** AXIOM is provided *"AS IS"* without warranty of any kind, as detailed in Sections 15–16 of [LICENSE](LICENSE).

> [!WARNING]
> **Strict Open-Core Notice:** Taking this codebase, stripping attribution, repackaging it inside a closed-source product, or operating a modified proprietary hosted/SaaS offering **without either releasing your full source code under AGPL-3.0 or holding a signed Commercial License from the copyright holder is a violation of the GNU AGPL-3.0 license.**

---

<div align="center">
  <p>Built by <a href="https://github.com/abhishekpoddar29">Abhishek Poddar</a> · <a href="https://axiom-workspace.abhiramos5829.workers.dev/">Website</a> · <a href="LICENSE">AGPL-3.0 License</a> · <a href="mailto:abhiramos5829@gmail.com">abhiramos5829@gmail.com</a></p>
</div>
