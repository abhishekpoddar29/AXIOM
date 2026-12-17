# AXIOM Cloud Beta — Option-A Deployment & Architecture Blueprint

**Status:** Architectural Plan (Pre-Implementation)  
**Target Release:** AXIOM Cloud Beta (10–100+ concurrent invite/early-access users)  
**Deployment Model:** **Option A — Single-Tenant Per-User MicroVMs** (Fly.io Machines + E2B Firecracker Sandboxes + Google OAuth 2.0 + Optional `axiom-bridge` Windows Companion)  
**Core Invariant:** **Zero regressions to Local AXIOM.** Every cloud capability is strictly opt-in behind `AXIOM_DEPLOYMENT_MODE=local|cloud` and clean Python protocols, so local Windows + Docker Desktop runs remain 100% unchanged.

---

## 1. Plain-English Overview (For Your First Production Deployment)

Today, AXIOM is a **single-user local workstation agent**. It assumes:
1. Only **you** are on `http://127.0.0.1:7860` (no login, no user separation).
2. Only **one Python process** owns the SQLite database (`DataDirectoryLease` locks `.runtime.lock`).
3. Your PC runs Docker locally (`sandbox_runner.py` on port `8789`) and hosts your project folders (`windows_files.py` on port `8788`).

If you exposed port `7860` to the public internet today, anyone could read everyone else's chats, drain your DeepSeek API key, and run code on your host machine.

### Why Option A (Per-User Isolated MicroVMs) Is the Right First Deployment
Instead of rewriting AXIOM's entire database layer from SQLite to PostgreSQL + Redis + Kubernetes before validating demand, **Option A** puts a tiny **Auth & Routing Gateway** in front of **one private AXIOM container (Fly Machine) per user**:

* **Your existing AXIOM core stays ~95% intact:** SQLite (`AsyncSqliteSaver`, `AsyncSqliteStore`, FTS5, LangMem), durable checkpoints, SHA-256 verification, and the React UI work almost unchanged.
* **Strongest tenant isolation possible:** User A's database, chats, files, and LangMem knowledge live on User A's private encrypted volume inside User A's private Firecracker VM. A missing SQL `WHERE user_id = ?` bug cannot leak data between users because **their databases are physically separate**.
* **Auto-sleep economics:** When a user closes their browser, Fly.io automatically stops their Machine after ~5 minutes of idle time (`$0` CPU/RAM billing while stopped) and wakes it in ~1–2 seconds when they come back.
* **Real isolated code execution:** Instead of Docker-in-Docker (unsafe and awkward on cloud VMs), AXIOM's sandbox client talks to **E2B Firecracker microVMs** using your E2B API key, preserving your exact 3-layer verification (L1 logic/build, L2 Playwright GUI + keyframes, L3 Live Preview).
* **Hybrid superpower:** Cloud users need zero local install (they use browser Git/ZIP workspaces + E2B), while Windows power users can optionally install a lightweight **`axiom-bridge`** companion to attach local Windows folders and `Windows-MCP` over a secure outbound tunnel.

---

## 2. Derived Option-A System Architecture

```mermaid
flowchart TD
    Browser["User Browser (React SPA)"]
    WinPC["Optional User Windows PC<br/>axiom-bridge Companion<br/>(windows_files.py + Windows-MCP)"]

    subgraph Edge["Fly.io Edge (TLS / HTTPS / WSS)"]
        Gateway["axiom-gateway (Tiny Stateless FastAPI App)<br/>• Google OAuth 2.0 (PKCE + state)<br/>• Invite Allowlist & User->Machine Registry<br/>• Signs HttpOnly axiom_session Cookie<br/>• Issues fly-replay to User's Machine"]
    end

    subgraph Tenants["Fly.io App: axiom-tenants (Per-User Private MicroVMs)"]
        VM1["User A Machine (AXIOM Cloud Runtime)<br/>Pinned: AXIOM_TENANT_SUB=sub_A<br/>• Verifies cookie.sub == AXIOM_TENANT_SUB<br/>• FastAPI + DeepAgents + LangMem + Quotas<br/>• Cloud Workspaces (/data/projects/)"]
        Vol1[("User A 1 GB NVMe Volume<br/>/data/axiom.sqlite3<br/>/data/projects/<br/>/data/google/credentials.enc")]
        VM2["User B Machine (Auto-Stopped when Idle)<br/>Pinned: AXIOM_TENANT_SUB=sub_B"]
        Vol2[("User B 1 GB NVMe Volume")]
    end

    subgraph External["External Services"]
        Google["Google OAuth 2.0 & Workspace APIs<br/>(Login + Opt-In Drive/Calendar/Gmail)"]
        LLM["LiteLLM Provider<br/>(Hosted DeepSeek w/ Quota OR User BYOK)"]
        E2B["E2B Cloud (Firecracker MicroVMs)<br/>• Template: axiom-check-python<br/>• Template: axiom-check-web (2 GiB RAM)<br/>• Live Preview: https://port-id.e2b.app"]
    end

    Browser -->|"HTTPS + SSE (/api/v1/*)"| Gateway
    Gateway -->|"fly-replay: app=axiom-tenants;instance=id"| VM1
    Gateway -.->|"fly-replay (auto-starts VM)"| VM2
    VM1 --- Vol1
    VM2 --- Vol2

    Gateway <-->|"OAuth Login (openid email profile)"| Google
    VM1 <-->|"Opt-In Workspace OAuth (encrypted token)"| Google
    VM1 <-->|"ChatLiteLLM (per-user budget)"| LLM
    VM1 <-->|"E2BSandboxClient (tar + SHA-256 + streaming)"| E2B
    Browser -.->|"Isolated Preview iframe (*.e2b.app)"| E2B
    WinPC -.->|"Outbound WSS + Device Token (no open ports)"| Gateway
    Gateway -.->|"fly-replay WSS"| VM1
```

### Request & Authentication Sequence (Closing the `fly-replay` Security Gap)

> [!IMPORTANT]
> **Critical Fly.io Engineering Detail:** When `axiom-gateway` returns a `fly-replay: app=axiom-tenants;instance=<machine_id>` response, Fly Proxy replays the **original browser HTTP request** directly to the target tenant Machine. It does **not** let the gateway inject custom `X-User-Id` headers during a replay.
>
> **How we close this gap cryptographically:**
> 1. The Gateway issues an HMAC/JWT-signed `HttpOnly; Secure; SameSite=Lax` cookie (`axiom_session`) containing `{sub, machine_id, exp}` signed with `AXIOM_SESSION_SECRET`.
> 2. Every Tenant Machine is provisioned with its **own immutable environment variable** `AXIOM_TENANT_SUB=<google_sub>`.
> 3. On **every** HTTP/SSE/WebSocket request, the Tenant Machine independently verifies the cookie signature **and** checks `cookie.sub == AXIOM_TENANT_SUB`. Even if the Gateway had a routing bug, User A's cookie is cryptographically rejected (`403`) by User B's Machine.

```mermaid
sequenceDiagram
    participant U as User Browser
    participant G as axiom-gateway
    participant O as Google OAuth
    participant F as Fly Machines API
    participant T as User's Tenant Machine

    U->>G: GET /auth/login
    G->>U: Redirect to Google (PKCE + state + openid email profile)
    U->>O: User signs in
    O->>G: GET /auth/callback?code=...&state=...
    G->>O: Exchange code + PKCE verifier -> verify ID token (extract sub)
    G->>G: Check beta allowlist (<= 100 testers during closed beta)
    alt First login for this user
        G->>F: Create 1 GB volume + Tenant Machine (AXIOM_TENANT_SUB=sub)
        F-->>G: machine_id
        G->>G: Save (sub -> machine_id, volume_id) in Gateway Registry DB
    end
    G->>U: Set-Cookie: axiom_session (HttpOnly, Secure, SameSite=Lax) -> Redirect /
    U->>G: GET /api/v1/chats (Cookie: axiom_session)
    G->>G: Verify cookie -> lookup machine_id
    G-->>T: fly-replay: app=axiom-tenants;instance=<machine_id>
    T->>T: Verify cookie signature AND cookie.sub == AXIOM_TENANT_SUB
    T-->>U: 200 OK / SSE stream directly via Fly Edge
```

---

## 3. Codebase Inspection & Modular Change Matrix

Inspecting the actual AXIOM repository shows why Option A is remarkably clean: AXIOM's internal boundaries (`SandboxClient`, `WindowsClient`, `Workspace` POSIX mounts, `GoogleAccess`, `Settings`, `Dockerfile`) are already cleanly factored.

### Existing Codebase Strengths We Reuse Directly
* **[Dockerfile](file:///c:/Users/abhir/Desktop/projects/AXIOM/Dockerfile):** Already multi-stage (builds React `ui/dist`), non-root (`10001:10001`), read-only root friendly, exposes `0.0.0.0:7860`, has `/healthz` and `STOPSIGNAL SIGTERM`.
* **[src/axiom/api.py](file:///c:/Users/abhir/Desktop/projects/AXIOM/src/axiom/api.py):** SSE endpoint already sets `Cache-Control: no-store`, `X-Accel-Buffering: no`, and sends `: keep-alive\n\n` every 15s (ideal for Fly Edge proxy).
* **[src/axiom/sandbox.py](file:///c:/Users/abhir/Desktop/projects/AXIOM/src/axiom/sandbox.py):** Clean 6-method client boundary (`health`, `preflight`, `create_container`, `run_check`, `start_preview`, `stop_preview`, `cleanup_container`).
* **[src/axiom/windows_client.py](file:///c:/Users/abhir/Desktop/projects/AXIOM/src/axiom/windows_client.py):** Only 63 lines with **one** method (`async def request(action, **body)`) — trivial to swap with a WebSocket bridge transport without touching `workspace.py`.
* **[src/axiom/workspace.py](file:///c:/Users/abhir/Desktop/projects/AXIOM/src/axiom/workspace.py):** Already supports POSIX `ProjectMount` directories with `_safe_info()`, `_relative()`, `_PROTECTED` (blocking `.git`, `.env*`, `*.pem`, `*.key`, symlinks, traversal). Cloud projects under `/data/projects/<id>` inherit all of those protections automatically.
* **[ui/src/SandboxDrawer.tsx](file:///c:/Users/abhir/Desktop/projects/AXIOM/ui/src/SandboxDrawer.tsx):** Origin-locked preview URL bar (`next.origin !== base.origin`) **already works with HTTPS `*.e2b.app` preview URLs** — no redesign needed.
* **[src/axiom/_checkpoint_compat.py](file:///c:/Users/abhir/Desktop/projects/AXIOM/src/axiom/_checkpoint_compat.py):** Already protects in-flight LangGraph checkpoints across rolling version upgrades.

### Exact Component & File Change Map (Strictly Independent Modules)

| Component | New Standalone Files (Zero Impact on Local Mode) | Minimal Touchpoints in Existing Files | Local Mode Preserved? |
| :--- | :--- | :--- | :--- |
| **1. Deployment & Auth Guard** | `src/axiom/cloud_auth.py` (cookie HMAC/JWT verification, `AXIOM_TENANT_SUB` check, CSP/security headers) | `src/axiom/config.py` (add `DeploymentConfig`: `mode=local\|cloud`), `src/axiom/api.py` (swap `_local_request` dependency via factory based on `mode`) | **100% untouched** (`mode="local"` default) |
| **2. E2B Sandbox Backend** | `src/axiom/sandbox_e2b.py` (`E2BSandboxClient`), `docker/e2b-python.Dockerfile`, `docker/e2b-web.Dockerfile`, `e2b.python.toml`, `e2b.web.toml` | `src/axiom/sandbox.py` (define `SandboxBackend` `Protocol`), `src/axiom/config.py` (`backend=docker\|e2b`, E2B template IDs), `src/axiom/runtime.py` (factory picks Docker or E2B client), `ui/src/SandboxDrawer.tsx` (generalize error copy from `"loopback"` to `"preview"`) | **100% untouched** (`backend="docker"` default) |
| **3. Cloud Workspaces (Git/ZIP)** | `src/axiom/cloud_workspace.py` (safe ZIP upload/extract, safe HTTPS Git clone, ZIP export) | `src/axiom/api.py` (add `/api/v1/projects/{id}/import-zip`, `/import-git`, `/export-zip` enabled only in `cloud` mode), `ui/src/App.tsx` (show Cloud Project actions when `deployment_mode === "cloud"`) | **100% untouched** |
| **4. Rate Limiting & Quotas / BYOK** | `src/axiom/quotas.py` (daily token budget, E2B compute minutes, active-run lock, encrypted BYOK store) | `src/axiom/runtime.py` (pre-run & pre-sandbox quota check + BYOK key resolution), `src/axiom/storage.py` (optional `axiom_quota_usage` & `axiom_user_secrets` tables — `SCHEMA_VERSION = 10`) | **100% untouched** (quotas disabled in `local` mode) |
| **5. Google Workspace Incremental OAuth** | `src/axiom/google_web_oauth.py` (web connect/callback/disconnect routes + AES-GCM encrypted grant store) | `src/axiom/google_auth.py` (relax `_check_scopes()` to validate enabled subset instead of fixed Gmail+Calendar pair; support encrypted `.enc` file alongside local `.json`), `src/axiom/google_connector.py` (add optional `drive_file_tool` under non-sensitive `drive.file` scope) | **100% untouched** (local CLI grant still works) |
| **6. Auth & Routing Gateway** | `gateway/` (completely separate Fly app: `gateway/main.py`, `gateway/oauth.py`, `gateway/fly_api.py`, `gateway/db.py`, `gateway/Dockerfile`, `gateway/fly.toml`) | **None** in `src/axiom/` | Completely decoupled service |
| **7. Optional Windows Companion** | `src/axiom/bridge_server.py` (`BridgeWindowsClient` + `/api/v1/bridge/ws` + pairing code manager), `bridge/` (`axiom_bridge` lightweight Windows CLI/tray package) | `src/axiom/runtime.py` (use `BridgeWindowsClient` when paired in `cloud` mode), `src/axiom/mcp.py` (relay `mcp.windows` over paired bridge when user toggles `Windows task`) | **100% untouched** |

> [!TIP]
> **Checkpoint Compatibility Rule:** Whenever `runtime.py`, `workspace.py`, or `sandbox.py` changes, preserve prior source SHA-256 constants in [src/axiom/_checkpoint_compat.py](file:///c:/Users/abhir/Desktop/projects/AXIOM/src/axiom/_checkpoint_compat.py) so paused runs continue cleanly after rolling deploys.

---

## 4. Deep-Dive Engineering Design & Gap Resolution

Every gap below is a real failure mode that breaks first-time cloud deployments. Each one is resolved explicitly.

### 4.1 Component A: Google OAuth 2.0 + Google Workspace (Split-Scope Design)

#### The Gap Most First-Time Deployers Hit
Google classifies OAuth scopes into three tiers:
1. **Non-Sensitive:** `openid`, `email`, `profile`, and **`https://www.googleapis.com/auth/drive.file`** (accesses *only* Drive files the user explicitly opens with or creates via AXIOM). **No security audit required.**
2. **Sensitive:** `calendar.events.readonly`. Requires Google OAuth brand/scope verification when moving past 100 users.
3. **Restricted:** `gmail.readonly`, full `drive`. Requires Google OAuth verification **plus** an annual third-party **CASA (Cloud Application Security Assessment)** lab audit (~\$500–\$1,800+/year) and strict compliance with Google's *Limited Use Policy* (no AI training on Workspace data).

Furthermore, in AXIOM's current [google_auth.py](file:///c:/Users/abhir/Desktop/projects/AXIOM/src/axiom/google_auth.py#L110-L115), `_check_scopes()` requires an exact match against *both* Gmail and Calendar simultaneously.

#### The Clean Solution
* **Stage 1 — Login OAuth (Gateway):** Requests **only** `openid email profile` using **Authorization Code + PKCE + CSRF `state`**. Never blocks users, never needs CASA. Identify every user strictly by Google's immutable `sub` claim (never by `email`).
* **Stage 2 — Incremental Workspace Connectors (Inside Tenant Machine):**
  * Users opt in from AXIOM Settings to connect **Google Drive (`drive.file`)**, **Google Calendar (`calendar.events.readonly`)**, and/or **Gmail (`gmail.readonly`)** individually.
  * **During Closed Beta (≤ 100 testers):** Keep the Google Cloud OAuth consent screen in **Testing** mode and add beta tester emails to Google Cloud's Test Users list. Zero CASA fee, zero review wait. Add a clean UI notice explaining that Google expires beta test tokens every **7 days** (one-click reconnect).
  * **At Public Launch (> 100 users):** Keep Login + `drive.file` public immediately (zero CASA); gate Gmail/full Drive behind a "Verified Workspace" release once you complete Google verification + CASA AL1.
* **Encryption at Rest:** Encrypt the stored Google refresh token using AES-256-GCM / Fernet derived from `AXIOM_DATA_ENCRYPTION_KEY` (stored as `/data/google/credentials.enc`, `0600`), never plaintext JSON on cloud disks.

---

### 4.2 Component B: E2B Firecracker Sandbox Backend (`src/axiom/sandbox_e2b.py`)

#### Why E2B Fits AXIOM Better Than Docker-in-Docker
Cloud PaaS containers (like Fly.io Machines) do not safely allow nested Docker sockets, and standard Docker shares the Linux kernel across untrusted code. E2B runs every sandbox inside a dedicated **Firecracker microVM** (hardware-virtualized Linux kernel) and exposes a native async Python SDK (`e2b.AsyncSandbox`).

#### Exact Mapping of AXIOM Phase 6 → E2B
1. **Two Pre-Built Custom E2B Templates:**
   * **`axiom-check-python`** (1 vCPU, 1 GiB RAM): Port of [docker/Dockerfile.check-python](file:///c:/Users/abhir/Desktop/projects/AXIOM/docker/Dockerfile.check-python) (Python 3.12, `pytest`, `ruff`, `mypy`, non-root user).
   * **`axiom-check-web`** (**2 vCPU, 2–4 GiB RAM — mandatory!**): Port of [docker/Dockerfile.check-web](file:///c:/Users/abhir/Desktop/projects/AXIOM/docker/Dockerfile.check-web) (Node 22+, Playwright, Chromium, `/node_modules` symlink for offline ESM resolution).
     * *Gap Closed:* Default E2B sandboxes have only **512 MB RAM**, which causes headless Chromium to silently OOM/hang. Explicitly provisioning **2 GiB+ RAM** in the template eliminates flaky GUI checks.
2. **Exact SHA-256 Verification Contract Preserved:**
   * Pack candidate directory into deterministic tar via existing [snapshot.py](file:///c:/Users/abhir/Desktop/projects/AXIOM/src/axiom/snapshot.py).
   * Upload raw bytes with `await sandbox.files.write("/tmp/input.tar", bundle.archive)`.
   * Run verification + extract inside E2B (`sha256sum /tmp/input.tar`, extract to `/workspace`), verifying `verified_digest == bundle.manifest.digest`.
   * Execute check command via `await sandbox.commands.run(..., on_stdout=..., on_stderr=..., timeout=timeout_seconds)` — pushing live chunks directly into AXIOM's existing `on_event` callback so `SandboxDrawer.tsx` streams logs in real time!
   * Pull `/tmp/axiom-keyframes/*.png` via `await sandbox.files.read(path, format="bytes")`, verify PNG magic bytes + SHA-256, and export settled `/workspace` tar to reconcile mutations back into AXIOM's candidate directory.
3. **Network Isolation (`offline` vs `deps`):**
   * `network_mode="offline"` → `AsyncSandbox.create(template=..., allow_internet_access=False)` (denies `0.0.0.0/0` outbound).
   * `network_mode="deps"` → `AsyncSandbox.create(template=..., allow_internet_access=True, network={"deny_out": ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "100.64.0.0/10"]})` (allows `npm ci` / `pip install` while blocking SSRF to cloud metadata or private RFC1918 networks).
4. **Live Preview & The `traffic_access_token` Iframe Gap:**
   * `host = sandbox.get_host(port)` yields `https://4173-<sandbox-id>.e2b.app` — a separate origin with automatic HTTPS!
   * *Gap Found & Closed:* If you set `network={"allow_public_traffic": False}`, E2B requires the HTTP header `e2b-traffic-access-token` on every request — **which a browser `<iframe>` cannot attach natively**.
   * **Beta Strategy (Clean & Safe):**
     * All **L1/L2 check sandboxes** run with `allow_public_traffic=False` (completely unreachable from the internet).
     * **L3 Live Preview sandboxes** run with `allow_public_traffic=True` (separate `*.e2b.app` origin, unguessable random ID, **zero secrets** ever passed into the sandbox, `allow_internet_access=False` so previewed apps can't phone home, and a hard **10-minute auto-kill** timer).
     * *Optional Post-Beta Hardening:* Add a tiny preview reverse proxy on `*.preview.axiom.dev` that authenticates a preview-scoped cookie and injects `e2b-traffic-access-token` upstream so previews work with `allow_public_traffic=False`.
5. **Protecting Your E2B Hobby Tier Limits (10 Concurrent Sandboxes / \$100 Free Credits):**
   * E2B Hobby caps you at **10 concurrent active sandboxes** and **1-hour continuous runtime**. Paused sandboxes cost **\$0 compute** and **do not count toward concurrency**.
   * **Hard Lifecycle Rules in `E2BSandboxClient`:**
     * Always `await sandbox.kill()` in a `try...finally` block immediately after L1/L2 checks complete (typical check lives 8–20 seconds!).
     * Limit each user to **1 active check + 1 active preview** at a time.
     * Auto-kill previews after **10 minutes idle** (or when `apply_candidate` / `discard_candidate` runs).
     * Enforce a **global active sandbox counter** (via Gateway internal endpoint `/internal/e2b/lease`, capped at **8 of 10** Hobby slots) so concurrent beta testers queue politely instead of hitting E2B `429` errors.

---

### 4.3 Component C: Cloud Workspaces (`src/axiom/cloud_workspace.py`)

In local mode, AXIOM binds Windows folders via `windows_files.py`. In cloud mode, users can work entirely in the browser with **zero local installation** using `/data/projects/<project_id>` on their private 1 GB Fly Volume.

#### Supported Cloud Workspace Actions
1. **Blank Project:** Creates `/data/projects/<project_id>` immediately.
2. **Import ZIP (≤ 8 MB):** Fits safely under Fly Proxy's **10 MB `fly-replay` body limit**.
   * *Security Guards (Zip Slip & Zip Bomb):* Never use `zipfile.extractall()` directly! Stream member-by-member with:
     * Max compressed archive: **8 MB**
     * Max total uncompressed size: **50 MB**
     * Max file count: **2,000 files**
     * Reject symlinks (Unix mode `0o120000`), absolute paths, `..`, and pass every relative path through AXIOM's existing `_relative()` filter (which automatically skips `.env*`, `.git`, `*.pem`, `*.key`, etc.).
3. **Import Git Repo (Public HTTPS or Optional GitHub PAT):**
   * Solves repos larger than 8 MB without hitting `fly-replay`'s 10 MB upload limit!
   * *Security Guards (Git SSRF & Hook RCE):*
     * Strict URL allowlist: `https://github.com/<owner>/<repo>` (and optionally `gitlab.com` / `bitbucket.org`). Reject `file://`, `ssh://`, raw IPs, localhost, and private ranges.
     * Run with locked git flags:
       ```text
       git -c protocol.file.allow=never -c core.symlinks=false -c core.hooksPath=/dev/null clone --depth 1 --no-recurse-submodules <url> <dest>
       ```
     * Enforce post-clone size check (≤ 100 MB) and keep `.git` inaccessible to the LLM via AXIOM's existing `_PROTECTED` set.
4. **Export ZIP:** Streams `/data/projects/<project_id>` back to the user's browser (excluding `node_modules`, `.venv`, `.git`) so users always own their code.

---

### 4.4 Component D: Security Architecture, Threat Model & Rate Limiting

#### Comprehensive Threat Model & Controls

| Threat | How It Happens | Exact Control in Option-A Beta |
| :--- | :--- | :--- |
| **Cross-Tenant Data Leak** | Gateway routing bug or forged cookie tries to access another user's data | Physically separate Fly VMs & volumes + every Tenant Machine verifies `HMAC(axiom_session)` AND `cookie.sub == AXIOM_TENANT_SUB` |
| **Direct Bypass of Gateway** | Attacker discovers `axiom-tenants.fly.dev` directly | `axiom-tenants` has **no public IP** (`internal` Fly private network only — reachable **only** via `fly-replay` from `axiom-gateway`!) |
| **LLM Wallet Drain** | One user or infinite loop burns your DeepSeek API balance | Per-user daily token budget enforced in `quotas.py` before every `runtime.submit()` (e.g. **500k tokens/day** on hosted beta key) + **BYOK** option (AES-GCM encrypted per-user key) for uncapped usage |
| **E2B Quota Exhaustion / Crypto-Mining** | User asks agent to mine crypto or spawn 10 parallel sandboxes | Global Gateway lease cap (max 8 active E2B VMs), max 1 check + 1 preview per user, 120s check timeout, 20 sandbox-min/day cap, `allow_internet_access=False` by default |
| **Session Hijacking / XSS / CSRF** | Malicious preview app or third-party site tries to call AXIOM API | `axiom_session` is `HttpOnly; Secure; SameSite=Lax` pinned to `app.yourdomain.com` (never wildcard domain); previews live on separate `*.e2b.app` origin; strict `Origin`/`Sec-Fetch-Site` check on all non-GET mutations |
| **Prompt Injection in Repo / Web** | Malicious file or web page tries to steal keys or attack host | No API keys (`E2B_API_KEY`, `DEEPSEEK_API_KEY`, Google tokens) are ever mounted in E2B microVMs; candidate writes stay in `/workspace/` until human approves `apply_candidate`; `Windows-MCP` requires explicit UI toggle + local desktop confirmation |
| **Disk Exhaustion on Tenant VM** | Huge build artifacts or uploads fill the 1 GB Fly Volume | Hard project quota (max 150 MB per project, max 500 MB across `/data/projects`), SQLite WAL checkpointing, auto-pruning old sandbox keyframes > 7 days |
| **Auth Brute-Force / Signup Spam** | Bots flood `/auth/login` or try to spawn 1,000 Fly Machines | Gateway enforces per-IP rate limit (20 req/min on `/auth/*`) + **Beta Invite Allowlist** (only approved emails or valid invite codes can trigger Fly Machine provisioning!) |

#### HTTP Security Headers (Set on Gateway & Tenant Responses)
* `Strict-Transport-Security: max-age=31536000; includeSubDomains`
* `X-Content-Type-Options: nosniff`
* `Referrer-Policy: no-referrer`
* `Content-Security-Policy: default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; connect-src 'self'; frame-src https://*.e2b.app; frame-ancestors 'none';`

#### Default Beta Rate Limits (`src/axiom/quotas.py` + `gateway/`)
| Scope | Limit | Enforcement Point |
| :--- | :--- | :--- |
| Auth / Login endpoints | 20 req / min / IP | `axiom-gateway` |
| Active agent runs | 1 concurrent run / user | `Tenant Machine` (`quotas.py`) |
| Chat messages | 40 messages / hour / user | `Tenant Machine` (`quotas.py`) |
| Hosted LLM tokens | 500,000 tokens / day / user *(bypassed if BYOK set)* | `Tenant Machine` (`quotas.py` reading `usage`) |
| E2B sandbox checks | 1 active check + 1 active preview / user; 20 compute-min / day; 120s max / check | `Tenant Machine` + `axiom-gateway` global semaphore (max 8) |
| Live preview lifetime | 10 minutes idle auto-kill | `Tenant Machine` background reaper |

---

### 4.5 Component E: Optional Local Windows Companion (`axiom-bridge`)

Users who only want cloud coding + E2B + Google Workspace **never install anything**. Windows power users who also want AXIOM Cloud to work on local Windows folders and/or `Windows-MCP` install `axiom-bridge`.

#### Why Outbound WebSocket (`wss://`) — Never Port Forwarding
Exposing ports `8788` or `8000` on a user's home router is insecure and fails behind CGNAT/corporate firewalls. Instead, `axiom-bridge` dials **outbound** over TLS to `wss://app.yourdomain.com/api/v1/bridge/ws`.

#### Pairing & Security Lifecycle
1. **Device Pairing (OAuth Device-Flow Style):**
   * User clicks **"Pair Windows PC"** in AXIOM Cloud Settings → Tenant Machine generates a random 8-character code (5-minute TTL, single-use).
   * User runs `axiom-bridge pair --server https://app.yourdomain.com --code XXXX-XXXX` on Windows.
   * Tenant Machine exchanges the code for a **device-scoped, revocable bearer token** (hashed with SHA-256 in SQLite; user can revoke any device with one click in Settings).
   * `axiom-bridge` stores the token securely in **Windows Credential Manager (DPAPI)** — never plaintext on disk.
2. **Zero-Trust Local Enforcement:**
   * `axiom-bridge` wraps AXIOM's **existing** [windows_files.py](file:///c:/Users/abhir/Desktop/projects/AXIOM/src/axiom/windows_files.py) (Win32 `CreateFileW` + `GetFinalPathNameByHandleW` handle pinning; symlinks/junctions fail closed).
   * Cloud requests can **only** reference `grant_id` UUIDs created by the local Windows folder picker dialog on that PC. The cloud server cannot ask for `C:\Users\...` directly.
   * **`Windows-MCP` Double-Lock:** Desktop automation only runs when **both** (a) the user toggled `Windows task` on in the web UI for that turn, **and** (b) the user enabled "Allow Windows-MCP" in their local `axiom-bridge` tray menu (which also provides an instant 1-click **Disconnect / Kill Switch**).
3. **Solving the Fly.io Auto-Stop Cost Trap (Critical Gap Closed!):**
   * *The Trap:* If `axiom-bridge` holds an open `wss://` connection 24/7, Fly Proxy may treat the Tenant Machine as permanently busy and never auto-stop it — increasing your Fly compute bill ~5×.
   * *The Fix (Sleep-Friendly Handshake):*
     * When the Tenant Machine has **no browser SSE clients and no active runs for 4 minutes**, it cleanly closes the bridge WebSocket with code `1000` and reason `"idle_sleep"`.
     * `axiom-bridge` sees `"idle_sleep"` and stops reconnecting automatically (going silent until the user clicks **"Connect Local PC"** in the web UI or clicks **"Reconnect"** in the Windows tray).
     * Result: Fly auto-stops the Machine reliably, keeping idle compute cost at **$0**.

---

### 4.6 Component F: Lean Cloud Image, Cold Starts, Upgrades & Backups

#### 1. Lean Cloud Docker Target (Saves Storage Cost & Cold-Start Time)
In [pyproject.toml](file:///c:/Users/abhir/Desktop/projects/AXIOM/pyproject.toml), `gradio==6.31.0` and `fastembed` (ONNX Runtime) add ~450–600 MB to the container image. Fly.io charges **\$0.15/GB/month for RootFS on stopped machines**, and larger images boot slower.
* **Fix:** Move `gradio` into an optional extra (`legacy-ui`) and add a `cloud-runtime` target in `Dockerfile` (React UI + `langmem` without local ONNX `fastembed`, keeping `semantic_index = false` in cloud beta).
* **Result:** Tenant image drops to ~250–350 MB, RAM stays comfortably under **512–1024 MB**, and Fly cold-starts complete in **~1.5–2.5 seconds**.
* **Cold-Start UX:** When `axiom-gateway` sees a user's Machine is `stopped`, the React UI shows a clean 2-second `"Waking your private AXIOM workspace…"` state instead of a blank spinner.

#### 2. Rolling Upgrades Across All Tenant Machines
Because each user has their own Fly Machine, pushing a new AXIOM release updates:
1. `axiom-gateway` (`fly deploy` — standard single app).
2. `axiom-tenants` Docker image pushed to `registry.fly.io/axiom-tenants:<release-tag>`.
3. **Lazy Upgrade on Login (Zero Downtime, Zero Stampede):** When a user logs in and their Machine is currently `stopped` with an older `image_tag`, `axiom-gateway` calls Fly Machines API `POST /v1/apps/axiom-tenants/machines/{id}` to update its image tag right before starting it! (Plus an admin `scripts/upgrade_tenants.py` CLI for urgent security patches.)
4. AXIOM's [src/axiom/_checkpoint_compat.py](file:///c:/Users/abhir/Desktop/projects/AXIOM/src/axiom/_checkpoint_compat.py) guarantees paused runs resume safely after upgrade.

#### 3. Backups & Observability (First-Time Deployer Safety Net)
* **SQLite Safety:** Fly automatic daily NVMe volume snapshots (first **10 GB/month free**, \$0.08/GB after) + optional **Litestream** continuous SQLite replication to Cloudflare R2 (10 GB free tier) if you want point-in-time recovery.
* **Graceful Shutdown:** Set `kill_timeout = "30s"` in Fly Machine config so AXIOM's `SIGTERM` handler flushes SQLite WAL and saves active checkpoints cleanly before auto-stop.
* **Monitoring:** Free uptime ping (BetterStack / UptimeRobot) on `https://app.yourdomain.com/healthz` + Fly built-in Grafana metrics (CPU/RAM/restart count) + structured JSON logs (`event=quota_hit`, `event=e2b_timeout`, `event=auth_rejected`).

---

## 5. Realistic Monthly Cost Breakdown (Option-A Beta)

Assumptions: 1 GB Fly Volume per user (\$0.15/mo), ~0.35 GB RootFS per stopped Machine (\$0.05/mo), `shared-cpu-1x` 1 GB RAM (~1–2 active hours/user/day with auto-stop), E2B Hobby (\$100 free starter credits), DeepSeek Flash hosted with 500k tokens/day cap (or \$0 LLM cost with BYOK).

| Item | 10 Beta Users | 30 Beta Users | 100 Beta Users |
| :--- | :--- | :--- | :--- |
| **Domain + Cloudflare DNS** | ~\$1/mo (annualized) | ~\$1/mo | ~\$1/mo |
| **Gateway Machine (`axiom-gateway`, 256–512 MB always-on)** | ~\$3–\$4/mo | ~\$4/mo | ~\$4/mo |
| **Tenant Volumes + RootFS (1 GB vol + 0.35 GB rootfs/user)** | ~\$2/mo | ~\$6/mo | ~\$20/mo |
| **Tenant Active Compute (auto-stopped when idle)** | ~\$4–\$8/mo | ~\$12–\$22/mo | ~\$35–\$65/mo |
| **E2B Sandboxes (2 GiB web / 1 GiB py, killed after runs)** | \$0 (within \$100 credits) | \$0–\$15/mo | Upgrade to E2B Pro (~\$150 base + usage) |
| **LLM API (DeepSeek Flash w/ daily cap)** | ~\$5–\$15/mo *(or \$0 BYOK)* | ~\$15–\$40/mo *(or \$0 BYOK)* | BYOK recommended |
| **Estimated Total (excl. optional BYOK LLM)** | **~\$10–\$15/mo** | **~\$23–\$48/mo** | **~\$60–\$90/mo + E2B Pro** |

> [!NOTE]
> **When to move to E2B Pro:** Once you cross ~30–40 *simultaneously active* users who regularly hit the 10-concurrent-sandbox Hobby ceiling, upgrading to E2B Pro unlocks 100+ concurrent sandboxes and 24-hour runtimes. Until then, Hobby + your \$100 credits easily runs your entire initial beta.

---

## 6. Phased Implementation Plan (Zero-Risk Build Sequence)

Build and test **one independent layer at a time**. Local AXIOM must keep passing its entire existing test suite (`ruff` + `pytest`) after every single phase.

### Phase 8A — E2B Sandbox Backend (Test Locally First!)
* **Goal:** Prove AXIOM can build, L1-test, L2-Playwright-test (with keyframes), and L3-Live-Preview Tetris inside **E2B** from your local PC using your E2B API key before touching cloud hosting.
* **Deliverables:**
  1. `docker/e2b-python.Dockerfile` + `docker/e2b-web.Dockerfile` (2 vCPU / 2–4 GiB RAM) + `e2b template build`.
  2. Extract `SandboxBackend` protocol in `src/axiom/sandbox.py`; implement `src/axiom/sandbox_e2b.py` (`E2BSandboxClient`) with `on_stdout`/`on_stderr` streaming, SHA-256 verification, keyframe pull, `allow_internet_access` toggles, private-IP SSRF deny list, and 10-min preview TTL reaper.
  3. Wire `AXIOM_SANDBOX_BACKEND=docker|e2b` in `src/axiom/config.py` and `src/axiom/runtime.py`.
  4. Unit tests (mocked `AsyncSandbox`) + live opt-in E2B test (`AXIOM_E2B_TESTS=1`) verifying L1 + L2 Playwright + L3 `*.e2b.app` preview in `SandboxDrawer.tsx`.

### Phase 8B — Cloud Mode, Cloud Workspaces, Quotas & BYOK
* **Goal:** Make AXIOM run cleanly in `AXIOM_DEPLOYMENT_MODE=cloud` with zero Windows dependencies, safe Git/ZIP projects, tenant cookie pinning, and strict wallet/sandbox guardrails.
* **Deliverables:**
  1. `src/axiom/cloud_auth.py`: Signed `axiom_session` HMAC/JWT verification + `cookie.sub == AXIOM_TENANT_SUB` check + strict `Origin`/`Sec-Fetch-Site` + CSP/security headers.
  2. `src/axiom/cloud_workspace.py`: Safe ZIP upload (≤8 MB / ≤50 MB extracted / zip-slip blocked), safe HTTPS Git clone (`protocol.file.allow=never`, `core.symlinks=false`), and ZIP export over `/data/projects/<project_id>`.
  3. `src/axiom/quotas.py`: SQLite-backed daily token budget, daily E2B compute-minute budget, 1-active-run lock, and AES-GCM encrypted BYOK key settings UI.
  4. Lean `cloud-runtime` Docker target in `Dockerfile` (no `gradio`, no `fastembed`).
  5. Full pytest suite testing cross-tenant cookie rejection, zip-slip/zip-bomb rejection, Git `file://` SSRF rejection, and quota enforcement.

### Phase 8C — Google OAuth 2.0 Gateway & Fly.io Option-A Launch
* **Goal:** Deploy `axiom-gateway` + `axiom-tenants` on Fly.io and onboard your first 10–30 invite-only beta testers on `https://app.yourdomain.com`.
* **Deliverables:**
  1. `gateway/` standalone FastAPI app: Google OAuth 2.0 PKCE login (`openid email profile`), beta invite allowlist, SQLite/Litestream registry (`sub -> machine_id, volume_id, image_tag`), Fly Machines API provisioner + lazy image upgrader, global E2B concurrency lease (`/internal/e2b/lease`), per-IP auth rate limiter, and `fly-replay` router.
  2. `axiom-tenants` Fly app with **no public IP** (private Flycast/internal network only, `auto_stop_machines = "stop"`, `auto_start_machines = true`, `kill_timeout = "30s"`).
  3. End-to-end live staging verification: 2 separate Google test accounts (`User A` & `User B`) verifying isolation, cold-start wake UX, SSE streaming, Tetris build + E2B Playwright keyframes + Live Preview, and auto-stop after 5 minutes idle.

### Phase 8D — Incremental Google Workspace Connectors (Opt-In)
* **Goal:** Let beta users connect Google Drive (`drive.file`), Calendar, and Gmail (for whitelisted beta testers) straight from the AXIOM web UI.
* **Deliverables:**
  1. `src/axiom/google_web_oauth.py` + updated `src/axiom/google_auth.py` (incremental scope checking + AES-GCM encrypted `/data/google/credentials.enc`).
  2. Optional `drive_file_tool` in `src/axiom/google_connector.py` (non-sensitive `drive.file` scope).
  3. Settings panel with Connect / Disconnect buttons and 7-day Testing-mode refresh banner.

### Phase 8E — Optional Local Windows Companion (`axiom-bridge`)
* **Goal:** Let Windows power users attach local PC folders and gated `Windows-MCP` to their AXIOM Cloud instance with zero firewall changes.
* **Deliverables:**
  1. `src/axiom/bridge_server.py`: Device pairing codes (8-char, 5-min TTL), revocable device tokens, `/api/v1/bridge/ws` WebSocket handler, `BridgeWindowsClient` matching `WindowsClient.request(action, **body)`, and `idle_sleep` auto-disconnect before Fly auto-stop.
  2. `bridge/` lightweight Windows CLI (`axiom-bridge pair` / `axiom-bridge run`) storing credentials in Windows Credential Manager (DPAPI), reusing `windows_files.py`, and exposing a local kill switch + `Windows-MCP` opt-in lock.

---

## 7. First-Time Deployer Checklist (Before You Deploy Phase 8C)

Keep this checklist handy when going live for the first time:

1. **Domain & DNS:** Buy a clean domain (e.g. `axiomapp.dev`) on Cloudflare Registrar; point `app.yourdomain.com` to `axiom-gateway` on Fly.io (DNS-only / gray cloud for clean Fly TLS + SSE + WebSockets, or Cloudflare proxied with WebSockets enabled).
2. **Google Cloud Console:**
   * Create a dedicated Production Google Cloud project (separate from local dev).
   * Configure OAuth Consent Screen in **Testing** mode; add authorized redirect URIs `https://app.yourdomain.com/auth/callback` (login) and `https://app.yourdomain.com/api/v1/integrations/google/callback` (Workspace connectors).
   * Add your first beta testers' Gmail addresses under **Test Users**.
3. **E2B Account:**
   * Verify `e2b auth login`, build and publish `axiom-check-python` and `axiom-check-web` (2 GiB RAM) templates, and copy the resulting template IDs + `E2B_API_KEY`.
4. **Fly.io Setup:**
   * Install `flyctl`, create two apps: `axiom-gateway` (public HTTPS) and `axiom-tenants` (internal only, no public IP).
   * Generate strong 32-byte random secrets (`AXIOM_SESSION_SECRET`, `AXIOM_DATA_ENCRYPTION_KEY`, `AXIOM_INTERNAL_TOKEN`) and store them strictly via `fly secrets set` — never in git or Docker images.
5. **Pre-Launch Smoke Test:**
   * Sign in with **two different Google accounts** in two browser profiles.
   * Confirm User A cannot access User B's chats, files, or preview URLs.
   * Confirm daily quota stops a runaway loop cleanly with a clear UI message.
   * Confirm a stopped Tenant Machine wakes cleanly in ~2s and resumes an interrupted chat without losing SQLite state.
   * Confirm Fly auto-stops the Machine ~5 minutes after closing the browser tab.
