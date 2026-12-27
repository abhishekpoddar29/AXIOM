# AXIOM Workspace (`axiom-workspace`)

**Your workspace, your data, your rules.**

**AXIOM** is a private, local-first AI engineering workspace that runs on your own machine (Windows, macOS, and Linux). It separates **Personal** chats from **Projects**, remembers confirmed decisions locally across conversations, and tests every code edit inside an **offline Docker sandbox** before touching a single real file.

- **Website & Setup Guide:** https://axiom-workspace.abhiramos5829.workers.dev/
- **Documentation:** https://axiom-workspace.abhiramos5829.workers.dev/docs.html
- **Source Code (AGPL-3.0 Core):** https://github.com/abhishekpoddar29/AXIOM

---

## Quick Start (3 Commands)

**Prerequisites:** [Docker Desktop](https://www.docker.com/products/docker-desktop/) (running) and [`uv`](https://docs.astral.sh/uv/getting-started/installation/). No git clone, no manual Docker builds, and no plaintext `.env` files.

```bash
# 1. Install the AXIOM CLI once
uv tool install axiom-workspace

# 2. Sign in once with GitHub (saves your key securely in OS Keyring)
axiom login

# 3. Launch AXIOM locally with full capabilities at http://127.0.0.1:7860
axiom up --full
```

**Want to use your own DeepSeek API key ($0 forever, unlimited)?**
Skip `axiom login` and run:

```bash
axiom config --byok
axiom up --full
```

---

## What AXIOM Builds & Includes

- **Clean `Personal` & `Projects` Separation:** Keep everyday chats strictly separated from project workspaces — each project has its own folder lock, chat history, and scoped memory.
- **3-Layer Offline Code & UI Verification (`axiom up --full`):**
  1. **L1 Build & Unit Tests** inside a disposable, offline (`--network none`), read-only container (`axiom-check-python`).
  2. **L2 Headless UI Verification** via Playwright screenshots (`axiom-check-web`).
  3. **L3 Interactive Live Preview** right inside AXIOM so you can inspect the running app yourself before clicking **Approve**.
- **Native Folder Boundaries:** Auto-starts a hardened loopback Windows folder picker on Windows, or attach folders directly on any OS with `axiom up --full --project ./my-app`.
- **Fast Local Cross-Chat Memory:** Instant SQLite FTS5 full-text search with source citations plus evidence-guarded LangMem project memory — stored 100% on your hard drive.
- **Attachments & Public Research:** Drop screenshots or source files right into chat, and read public web pages, PDFs, SEC EDGAR filings, and weather with zero extra API keys.

---

## Security Enforced in Code (Not Just Prompts)

- **Zero raw host shell:** AXIOM cannot run destructive commands like `rm -rf` on your PC.
- **Hardened container runtime:** Runs as non-root (`10001:10001`) with `--read-only`, `--cap-drop ALL`, `no-new-privileges:true`, and **no Docker socket mounted**.
- **Secrets blocked in code:** `.git`, `.env`, SSH keys, and key/certificate files are blocked even inside attached project folders.
- **Candidate-copy + readback verification:** Real project files stay untouched until checks pass and you explicitly approve; written files are verified on disk.
- **OS Keyring storage & zero prompt logging:** Session keys and BYOK keys are stored in your OS Keyring (never passed on CLI `argv` or plaintext `.env`), and AXIOM's optional hosted gateway logs zero prompts.

---

## Everyday CLI Commands

```bash
axiom up --full                 # Full capabilities: Python + Playwright sandboxes, folder picker, web/PDF tools
axiom up                        # Faster lightweight start (Python sandbox + Windows folder picker)
axiom up --full --project ./app # Attach a local project folder directly (macOS / Linux / Windows)
axiom status                    # Check container, Sandbox Runner, and Windows Picker health
axiom usage                     # View live daily & monthly hosted credits
axiom config --byok             # Save your own DeepSeek API key (unlimited, $0)
axiom config --hosted           # Switch back to hosted AXIOM credits
axiom update                    # Pull the latest prebuilt AXIOM Docker images
axiom down                      # Stop AXIOM cleanly (all chats & local memory stay preserved)
axiom logout                    # Revoke your hosted session key and clear local credentials
```

Upgrade the CLI anytime:

```bash
uv tool upgrade axiom-workspace --refresh
```

---

## Plans & BYOK

| Tier | Cost | Included Compute | Models |
| :--- | :--- | :--- | :--- |
| **Free Starter** *(Wave 1 Beta)* | **$0** | 10 credits/day · 150 credits/month | DeepSeek Flash Vision & Reasoning |
| **AXIOM Pro** *(Wave 2)* | **$9/mo** | 500 credits/month (burst up to 60/day) | DeepSeek Pro + Flash Vision |
| **BYOK** | **$0 forever** | **Unlimited** *(your own DeepSeek key)* | All configured models |

---

## License

The `axiom-workspace` CLI package is MIT-licensed. The AXIOM core workspace runtime (`abhishekpoddar29/AXIOM`) is licensed under **GNU AGPL-3.0** (commercial/enterprise licenses available via `abhiramos5829@gmail.com`).
