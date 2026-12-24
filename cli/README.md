# AXIOM Workspace CLI (`axiom-workspace`)

Launch **AXIOM** — your private, local-first AI engineering workspace — in two commands on Windows, macOS, and Linux.

## Prerequisites
- **Docker Desktop** running
- **[`uv`](https://docs.astral.sh/uv/)** installed

## Quick Start

```powershell
# 1. Install once
uv tool install axiom-workspace

# 2. Sign in once (GitHub OAuth -> saves virtual key in OS Keyring)
axiom login

# 3. Launch AXIOM locally at http://127.0.0.1:7860
axiom up
```

## Everyday Commands

```powershell
axiom up --full                 # Full capability: Python + Web/Playwright sandboxes, folder picker, web/PDF & weather
axiom up --project ./my-app     # Attach a folder directly (macOS / Linux / CLI shortcut)
axiom up --with-web-sandbox     # Pre-pull Node + Playwright check sandbox upfront
axiom usage                     # View daily & monthly credits and active plan
axiom upgrade                   # Open AXIOM Pro ($9/mo) checkout
axiom config --byok             # Use your own DeepSeek API key (unlimited, $0)
axiom config --hosted           # Switch back to hosted AXIOM credits
axiom status                    # Check container & local helper health
axiom down                      # Stop AXIOM & local helpers cleanly
axiom update                    # Pull latest AXIOM images
axiom logout                    # Revoke and remove saved virtual key
```

All your source code, project memory, and Docker code-testing sandboxes stay **100% local on your machine**.
