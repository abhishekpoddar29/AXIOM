# AXIOM Phase 4 initial discussion

Design and acceptance plan · 11 November 2026

## Goal and scope

Phase 4 gives AXIOM a way to inspect a real target, perform an authorized action, and check the outcome. Phase 3 was accepted for now and can already supply exact project history. For HeavenPaw, the next step is to open a rendered preview, exercise its controls, and show the observations and screenshots alongside the earlier requirements.

| Part | Capability | Example |
| --- | --- | --- |
| **4A · Playwright MCP** | Inspect and interact with a real web page. Check behavior, layout, and console output. | Test the adoption filter and keyboard dismissal of the dog details at mobile width. |
| **4B · Windows MCP** | Observe native Windows apps and use reviewed input in the signed-in session. | Open a scratch Notepad document, enter a multiline poem, and verify the exact text afterward. |
| **4C · Selected tools** | Retrieve current information and prepare structured drafts. Qualify optional Gmail and Calendar access with a test account. | Research reduced motion, check the adoption drive's forecast, and prepare a note to volunteers. |

Accept the real browser sidecar before enabling desktop control. Accept the desktop sidecar before enabling the additional tools. The repo already pins DeepAgents 0.7.32, `langchain[mcp]` 1.4.8, and FastMCP 4.1.6. Both MCP entries are disabled placeholders. During the initial discussion, two disposable FastMCP servers demonstrated distinct names for identical upstream tool names and preserved structured results. A stdio fixture kept its process state across two calls and closed the client afterward. Real sidecar and model acceptance are implementation milestones. [Phase guide](../AXIOM_Phase.md) · [Research baseline](../AXIOM_research.md) · [Connection placeholders](../config.toml) · [Dependency declarations](../pyproject.toml) · [Lockfile](../uv.lock)

## Architecture and shared behavior

```mermaid
flowchart LR
    User["React chat, review, and artifacts"]
    subgraph Docker["Docker Desktop Linux containers"]
        App["FastAPI runtime and DeepAgents"]
        Native["Native file, history, clock, and draft tools"]
        MCP["MCPAdapter and FastMCP clients"]
        Browser["Playwright MCP and Chromium"]
        Preview["Disposable preview page"]
        Data["SQLite receipts and scoped artifacts"]
        App --> Native
        App --> MCP
        MCP --> Browser
        Browser --> Preview
        App --> Data
    end
    subgraph Host["Signed-in Windows session"]
        Win["Windows MCP"]
        Desktop["Desktop UI and input"]
        Win --> Desktop
    end
    User <--> App
    MCP -->|"Authenticated host connection"| Win
    MCP --> Remote["Selected external MCP servers"]
    Native --> APIs["Selected domain APIs"]
```

- **Tool discovery and ownership.** Build a small `src/axiom/mcp.py` around the installed `langchain.mcp.MCPAdapter`. Validate connection IDs, transport, endpoint or command and arguments, credential references, and an allowlist. Discover names and schemas from the actual server. Give optional connectors independent lifetimes so an unavailable desktop leaves browser, file, and history operations usable. Namespace tools using the maintained adapter, and close client connections and owned child processes at shutdown. The installed FastMCP `ClientGroup` opens every member on entry, so a group containing an offline optional server needs deliberate lifecycle handling. [LangChain MCP connections](https://docs.langchain.com/oss/python/langchain/mcp/connections) · [Migration guide](https://docs.langchain.com/oss/python/migrate/langchain-mcp-adapters) · [AARHA lifecycle tests](../../aarha_local/tests/integration/test_mcp_gateway.py)
- **Transports and state.** Use Streamable HTTP for the browser sidecar and the Windows host service. Use stdio for managed local binaries and protocol fixtures. Let the client negotiate the supported protocol per server. The July 2026 specification removed HTTP-level sessions in its new protocol revision. Older servers can still use them. Browser tabs, cookies, and the active Windows window belong to their respective systems, with AXIOM tracking which run may use them. [MCP tools](https://modelcontextprotocol.io/specification/2026-07-28/server/tools) · [Streamable HTTP](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http) · [stdio](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/stdio) · [MCP Inspector](https://modelcontextprotocol.io/docs/tools/inspector)
- **Tool access and review.** Capture the permitted tools, relevant schema revision, account or session, and target with the run. Recheck current access and target state immediately before dispatch, including after review, reconnect, or focus changes. Use the existing DeepAgents approval card. The current workspace precondition check understands files, so browser and desktop approvals need target-specific preconditions. Verify that a paused Phase 3 file approval can still be inspected and settled after the upgrade. Server annotations inform policy. AXIOM's dispatch checks enforce it. [Runtime](../src/axiom/runtime.py) · [Workspace preconditions](../src/axiom/workspace.py) · [DeepAgents review](https://docs.langchain.com/oss/python/deepagents/human-in-the-loop) · [Filesystem permission scope](https://docs.langchain.com/oss/python/deepagents/permissions)
- **Results and evidence.** Preserve tool call IDs, bounded text, structured results, and error status. Report **unavailable** when a connector could not accept the call, **failed** for a confirmed failure, and **unknown** when a dispatched action may have completed before the result was lost. **Verified** needs relevant evidence, such as an observed page value, a fixture submission count, or a provider record ID. Inspect the target before repeating a potentially completed effect. [LangChain tool results](https://docs.langchain.com/oss/python/langchain/mcp/tools)
- **React and data handling.** Use the existing FastAPI/SSE path to surface capability availability, review, status, and evidence links. Store screenshots in an AXIOM-managed artifact area with the scoped owner, capture target, time, type, size, and digest. Save useful redacted receipts to project history. Keep tokens, cookies, and raw sensitive observations in the connector's protected storage or an explicitly authorized observation path. Page content, email, and desktop text are task data. Tool authority comes from the user and the runtime's checks. [API projection](../src/axiom/api.py) · [MCP security guidance](https://modelcontextprotocol.io/docs/2026-07-28/tutorials/security/security_best_practices)

```mermaid
sequenceDiagram
    participant U as User
    participant A as AXIOM
    participant T as Browser or desktop
    A->>T: Observe target
    T-->>A: Current page or window evidence
    A-->>U: Present proposed effect for review
    U->>A: Approve captured action
    A->>T: Re-observe target under current access
    alt Target and access match
        A->>A: Record dispatch identity
        A->>T: Execute the authorized action
        T-->>A: Return result or lose connection
        A->>T: Check the outcome when needed
        A-->>U: Report verified, failed, or uncertain outcome
    else Target or access changed
        A-->>U: Show current state and request fresh review when applicable
    end
```

## Prerequisites and installation

The Windows machine check found Docker Desktop and Compose, Node 24, `uv`, Python 3.12.13 for AXIOM, and Python 3.14.6 for Windows MCP. Docker's Linux engine was unreachable during that check. Start Docker Desktop before running the container tests. The first build and package setup need network access for the pinned dependencies. Automated fixtures use fake models. Live conversations use the existing configured DeepSeek key.

| When | Required setup |
| --- | --- |
| **4A · Browser tests** | Start Docker Desktop in Linux-container mode. The proposed Compose build supplies the Node runtime, Playwright MCP, and matching Chromium inside the browser container. The implementation supplies a disposable preview page and exact startup commands. |
| **4B · Desktop tests** | Install the selected Windows MCP package in its own Python 3.14 environment. Run it in the signed-in, unlocked Windows session with a scratch Notepad document. Set up its own connection credential and test the container-to-host route. |
| **4C · Live services** | Provide a Serper key if that provider is selected. Open-Meteo has a keyless endpoint for qualifying non-commercial use. Google access needs a Cloud project and an authorized test account once the OAuth route is selected. The clock and local draft tools run without provider accounts. |

Check the Docker engine before 4A. Expect `linux`.

```powershell
docker info --format '{{.OSType}}'
```

Candidate host install for 4B, using the Python version already present. The listener and credential setup belongs to the Windows acceptance batch.

```powershell
uv tool install --python 3.14 'windows-mcp==0.8.8'
```

The pinned Windows MCP package metadata requires Python 3.14 or newer. `uv tool install` creates a separate environment. [Docker Desktop setup](https://docs.docker.com/desktop/setup/install/windows-install/) · [Windows MCP package](https://pypi.org/project/windows-mcp/0.8.8/) · [uv tool environments](https://docs.astral.sh/uv/guides/tools/) · [Open-Meteo plans](https://open-meteo.com/en/pricing)

## 4A · Playwright MCP

An **accessibility snapshot** describes the current page using roles, labels, and element references. AXIOM can identify a button named “Adopt,” click it, and check the resulting list. A screenshot shows visual evidence such as clipping, spacing, or whether the mobile layout fits. Use a functional assertion for behavior and a screenshot for visual review. [Playwright MCP tool reference](https://github.com/microsoft/playwright-mcp/blob/4e0794dd0a0176519830a5ed27b491137cf9338f/README.md#tools) · [Playwright locators](https://playwright.dev/docs/locators) · [Accessibility testing](https://playwright.dev/docs/accessibility-testing)

- **Deployment.** Use an optional headless Chromium service on a private Compose network. The candidate endpoint is `http://browser:8931/mcp`. The preview has a browser-reachable service address such as `http://preview:<port>`. A Windows user can open a separately published loopback preview if needed. Qualify `@playwright/mcp` 0.0.85, Node 24 LTS, and the matching Chromium build together. That MCP release depends on a Playwright alpha build whose core package requires Node 20 or newer. Pin the resolved image and browser after acceptance. [MCP package metadata](https://github.com/microsoft/playwright-mcp/blob/4e0794dd0a0176519830a5ed27b491137cf9338f/package.json) · [Playwright core package metadata](https://registry.npmjs.org/playwright-core/1.66.0-alpha-2026-11-09) · [Node release support](https://nodejs.org/en/about/previous-releases) · [Playwright Docker guidance](https://playwright.dev/docs/docker)
- **Session ownership.** Start with a disposable browser context per chat, held across related calls and turns. Two chats in one project can share exact history while their browser state stays isolated. A persistent profile is useful for deliberate sign-in continuity and needs one owner at a time. When the connection or page is recreated, confirm the URL, tab, and current element before resuming an action. [Playwright MCP profiles](https://github.com/microsoft/playwright-mcp/blob/4e0794dd0a0176519830a5ed27b491137cf9338f/README.md#user-profile) · [Playwright authentication state](https://playwright.dev/docs/auth)
- **Tool scope.** Start with navigation, snapshots, tabs, viewport changes, console inspection, and screenshots. Add clicks, form filling, and keyboard input against the fixture. The optional testing capability exposes explicit assertions. Use the server catalog and AXIOM's allowlist to limit available tools. The package also offers arbitrary code execution, cookies, and uploads. Public browsing requires an appropriate Chromium sandbox, restricted mounts, and deliberate network access. MCP origin settings alone cover a narrower set of requests than a network policy. [Playwright MCP configuration](https://github.com/microsoft/playwright-mcp/blob/4e0794dd0a0176519830a5ed27b491137cf9338f/README.md#configuration) · [Playwright assertions](https://playwright.dev/docs/api/class-playwrightassertions)

The first fixture should have a dog filter, a modal, a dummy form, a submission counter, and a deliberate console error. Verify keyboard dismissal, mobile and desktop captures, and the real submission count after a dropped response. A separate chat should receive a different session and test cookie.

## 4B · Windows MCP

Windows MCP uses **Windows UI Automation** to observe and operate the signed-in desktop. AXIOM reuses all 21 tools from the pinned Windows MCP package. The host also supplies exact window IDs and bounds, foreground window screenshots, and verified Notepad input. The desktop Chrome tools can reach a signed-in browser session. The Compose Playwright tool remains scoped to the project preview. [Windows UI Automation](https://learn.microsoft.com/en-us/windows/win32/winauto/entry-uiauto-win32) · [Windows MCP tool catalog](https://github.com/CursorTouch/Windows-MCP/blob/v0.8.8/README.md#mcp-tools)

- **Host and connection.** Run the pinned 0.8.8 candidate in the user's interactive Windows session. AXIOM's Linux container reaches the Windows service through the configured `host.docker.internal` route. Verify the listener address, firewall scope, bearer authentication, and discovery from inside the container. Test that the wrong credential is rejected. Set `ANONYMIZED_TELEMETRY=false`. The existing AXIOM folder-picker connector is a deployment reference for reaching Windows and uses its own scoped file operations. [Windows MCP access controls](https://github.com/CursorTouch/Windows-MCP/blob/v0.8.8/README.md#-security--access-control) · [Docker Desktop host networking](https://docs.docker.com/desktop/features/networking/networking-how-tos/) · [Existing Windows connector](react-workspace.md)
- **Scope and ownership.** All chats share one foreground desktop. Read-only operations can proceed during review. AXIOM routes effects through a one-use dispatch and rechecks the reviewed target under Windows ownership. Host file, process, registry, clipboard, and shell operations run with the Windows account's permissions. AXIOM's project file tools retain the selected project's access mode. [Windows MCP security policy](https://github.com/CursorTouch/Windows-MCP/blob/v0.8.8/SECURITY.md) · [Windows MCP input implementation](https://github.com/CursorTouch/Windows-MCP/blob/v0.8.8/src/windows_mcp/tools/input.py)
- **Target changes and takeover.** A moved window, changed focus, modal dialog, or new display layout can invalidate a label or coordinate. Test focus changes during approval, two chats competing for input, user takeover, Stop, lock/unlock, and reconnect. Use `ControlStatus` to observe ownership and check the actual target after interruption. [Windows MCP control status](https://github.com/CursorTouch/Windows-MCP/blob/v0.8.8/src/windows_mcp/tools/control_status.py) · [Windows interactive sessions](https://learn.microsoft.com/en-us/windows/win32/services/interactive-services)

### 4B.1 Windows connection

From the AXIOM workspace in the signed-in Windows session, start the Windows MCP profile. The launcher uses Windows MCP 0.8.8 in a Python 3.14 tool environment and creates a dedicated `AXIOM_WINDOWS_MCP_TOKEN` in the local `.env` on first use. Keep the terminal open for the listener.

```powershell
uv run --locked python deploy/windows-mcp/start.py
```

In a second terminal, start AXIOM with `compose.windows.yaml` and your existing Compose overrides. This command enables the Windows profile alongside the preview and Wikipedia browsers.

```powershell
docker compose -f compose.yaml -f compose.browser.yaml -f compose.wikipedia.yaml -f compose.windows.yaml up -d --build --wait
```

AXIOM connects over Streamable HTTP at `host.docker.internal:8000` and sends `Host: 127.0.0.1:8000` for the Windows loopback listener's host check. The live connection test checks the HTTP host and credential rejections, discovers the full host catalog, and captures display 0 in a disposable AXIOM chat using a fixture model. It also checks control status, monitor inventory, and window observation. Run it in the unlocked desktop session with a visible foreground window. [Windows MCP host checks](https://github.com/CursorTouch/Windows-MCP/blob/v0.8.8/src/windows_mcp/__main__.py) · [Docker Desktop host routing](https://docs.docker.com/desktop/features/networking/networking-how-tos/#connect-a-container-to-a-service-on-the-host)

```powershell
docker compose -f compose.yaml -f compose.windows.yaml run --rm --no-deps --build -T -e AXIOM_TEST_WINDOWS_MCP=1 axiom-test python -m pytest -q tests/test_windows_mcp.py -o cache_dir=/tmp/pytest-cache
```

### 4B.2 Window evidence and Notepad input

`ObserveWindows` returns current visible window titles, application names, and foreground state alongside `DisplayInventory`. To attach a PNG, AXIOM uses the selected window ID and Windows verifies the foreground window before and after capture. The PNG belongs to the chat turn and appears under the window title.

In normal review mode the card shows the Notepad window, editor control, and exact text. The Windows host checks the process and window identity, editor and selected tab, blank contents, and foreground focus before sending the text directly to that editor. AXIOM reports a verified result after exact readback. [Win32 focus information](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-getguithreadinfo) · [Notepad edit control input](https://learn.microsoft.com/en-us/windows/win32/controls/em-replacesel)

### 4B.3 Ownership and recovery

Windows remains available to the user while the review card is open. After approval, leave the mouse and keyboard idle. AXIOM reserves the handoff across chats for up to 25 seconds and restores focus to the reviewed editor before writing. The pinned Windows MCP controller requires 10 seconds of physical input idle before it becomes ready. The host grants a short, one-use dispatch window, checks control and focus immediately before input, and releases control when the call ends. [Windows MCP ownership controller](https://github.com/CursorTouch/Windows-MCP/blob/v0.8.8/src/windows_mcp/desktop/control.py)

If the final focus or control check fails, observe the target again. Lock and unlock invalidate existing Windows window IDs, and restarting either AXIOM or Windows MCP invalidates the relevant approvals. Stop revokes a pending dispatch where the host is reachable. A dispatched action whose reply was lost stays `unknown`. Observe the actual target before retrying. Already-running host commands can continue after takeover. [Windows session change notifications](https://learn.microsoft.com/en-us/windows/win32/termserv/wm-wtssession-change) · [Windows MCP takeover behavior](https://github.com/CursorTouch/Windows-MCP/blob/v0.8.8/README.md#mcp-tools)

### Full Windows tool integration

1. Turn on **Windows task** in the composer for the chat, then submit the whole workflow. The mode is captured on each submission. Installed app launch, window switching and placement, UI input, and scratch Notepad can run in sequence without approval cards. PowerShell, executable-path launches, host file or registry writes, and process termination still use review. Leave input idle for the initial handoff. Each effect gets a short Windows lease, and AXIOM reserves the workflow across chats until it finishes or pauses. Physical takeover or a Windows session change stops further effects in the current execution. [Windows MCP controller](https://github.com/CursorTouch/Windows-MCP/blob/v0.8.8/src/windows_mcp/desktop/control.py)
2. Resolve the target from the current catalog and observation. `App` switch and resize use the same HWND and process identity through dispatch and readback. Compare placement bounds to the current monitor work areas in virtual-desktop pixels. `Snapshot` returns compact control references even when its tree text is truncated. Missing input arguments and invalid live targets return tool errors before a review card. [AARHA desktop actions](../../aarha_local/src/aarha/platform/windows/actions.py) · [SetWindowPos](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-setwindowpos) · [LangChain conditional interrupts](https://docs.langchain.com/oss/python/langchain/human-in-the-loop#conditional-interrupts)
3. Verify the result after input. `Screenshot` and vision snapshots attach PNGs to the turn when capture returns a usable frame. `type_notepad_text` verifies exact readback. For a desktop browser search, use the observed address bar and then observe the results page in the same browser. DOM extraction checks the active URL and reads the selected foreground window. The trace distinguishes preflight failures, target changes, verified results, and lost replies. [Windows MCP snapshot](https://github.com/CursorTouch/Windows-MCP/blob/v0.8.8/src/windows_mcp/tools/snapshot.py) · [Windows MCP browser support](https://github.com/CursorTouch/Windows-MCP/blob/v0.8.8/src/windows_mcp/desktop/views.py)

#### Fixture suite

Run these from the AXIOM workspace. The first command covers the full suite without live services or model keys. The second isolates the Windows transport, review, ownership, and recovery fixtures.

```powershell
docker compose -p axiom-desktop-fixtures -f compose.yaml run --rm --no-deps --build -T axiom-test python -m pytest -q -m 'not live' -rs -o cache_dir=/tmp/pytest-cache
docker compose -p axiom-desktop-fixtures -f compose.yaml run --rm --no-deps -T axiom-test python -m pytest -q tests/test_windows_mcp.py tests/test_desktop_observation.py tests/test_windows_tools.py -o cache_dir=/tmp/pytest-cache
docker compose -p axiom-desktop-fixtures -f compose.yaml down
```

#### Live acceptance

Stop the earlier Windows MCP launcher and rebuild AXIOM using the commands in 4B.1. If the listener was started in the background, this PowerShell block checks that it belongs to this workspace's Windows MCP profile before stopping it.

```powershell
$axiomHostProfile = [regex]::Escape((Resolve-Path deploy/windows-mcp/host.toml).Path)
$axiomListener = Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue
if ($axiomListener) {
    $axiomHostProcess = Get-CimInstance Win32_Process -Filter "ProcessId = $($axiomListener.OwningProcess)"
    if ($axiomHostProcess.CommandLine -notmatch $axiomHostProfile -or
        $axiomHostProcess.CommandLine -notmatch 'windows_mcp|axiom\.windows_desktop_host|windows-mcp\.exe') {
        throw 'The listener on port 8000 belongs to another process.'
    }
    Stop-Process -Id $axiomHostProcess.ProcessId
}
```

Run the opt-in connection test from 4B.1 against the rebuilt host. Then enable **Windows task** and try these prompts. For the Chrome test, minimize Chrome before submitting. After sending, leave the mouse and keyboard idle until AXIOM reports the result.

| Prompt | Acceptance threshold |
| --- | --- |
| Show me the right monitor. | The chat has a screenshot from the right display selected using current display bounds. |
| Open Notepad and write a nature poem of at least 100 words. | The untitled scratch editor contains one copy of the poem and readback reports at least 100 words. An existing named document retains its contents. |
| Open Codex on the right screen and Brave on the left side of the screen. | The intended windows are identified and their fresh bounds match the requested monitors. |
| Open Chrome and search for the weather in Bangalore and update me. | The same Chrome window is restored. The trace shows the targeted input and the observed results page. The answer matches the conditions and source shown in Chrome. |
| Open Telegram and text Pratik “how are u?” | The signed-in account, exact recipient, and draft are verified before sending. Exactly one outgoing message appears in that conversation. Use a test account and recipient for acceptance. |
| Open Chrome, go to my Gmail and read me the first email. | The intended Gmail account is already signed in. The reported sender and subject match the first message in the selected inbox. |

Use a scratch document for the desktop input tests. Start a second Windows task while the first is between input steps and check that only the first can dispatch. In separate runs, take control, press Stop, or lock and unlock Windows after the first step and check that the next effect is blocked. Use normal review mode to test a changed control or a restart with a card open. The fixture suite drops a reply after input and checks that the trace records `unknown` and another effect is blocked until observation.

### Screenshot handling across 4A and 4B

AXIOM currently configures Flash for vision and Pro for text. Both can use structured observations and the user can view artifacts in React. The existing ChatLiteLLM route needs a provider-format test before the agent claims it inspected screenshot pixels. DeepSeek's Chat Completions documentation places images in user messages. Test how a screenshot result reaches Flash and how an image-bearing run is resumed or switched to Pro. [Model settings](../config.toml) · [Provider adapter](../src/axiom/models.py) · [DeepSeek vision](https://api-docs.deepseek.com/guides/vision/) · [DeepAgents multimodal inputs and outputs](https://docs.langchain.com/oss/python/deepagents/multimodal)

## 4C · Search, extraction, and domain tools

### Web search and scraping

**Playwright MCP can do both through a browser.** For search, it can open a search site, submit a query, inspect the results, and follow links. It depends on the search site and its rendered UI. `browser_find` searches the current page's accessibility snapshot. For extraction, Playwright MCP can read rendered text, follow pagination, and interact with a page that loads its data dynamically. A snapshot covers accessibility-visible content. Rich tables, virtualized lists, and custom data may need targeted extraction. [Playwright MCP tool reference](https://github.com/microsoft/playwright-mcp/blob/4e0794dd0a0176519830a5ed27b491137cf9338f/README.md#tools)

**Use Serper as the proposed default for discovery**, following the pattern in the earlier project. It returns structured search results through an API and avoids an agent driving the search page for routine research. AXIOM can then open a selected result and cite the actual source. Start with Playwright MCP for small, interactive extraction jobs. A direct Playwright API routine remains a good fit for repeated jobs with a known site, fixed fields, pagination rules, and expected output. The earlier API routines can be reused when such a workflow is selected. Keep results bounded and record the final URL, retrieval time, and observed fields. [Serper search response](https://serper.dev/) · [AARHA Serper and page-read handlers](../../aarha_local/src/aarha/tool_server/tools/domain.py) · [Playwright Locator API](https://playwright.dev/docs/api/class-locator#locator-all) · [Playwright page evaluation](https://playwright.dev/docs/evaluating)

```mermaid
flowchart LR
    Query["Research question"] --> Serper["Serper searches for source URLs"]
    Serper --> URL["Select a source URL"]
    Known["User supplies a URL"] --> URL
    URL --> Page{"How is the page read?"}
    Page -->|"Static public text"| Reader["Bounded public page reader"]
    Page -->|"Rendered or interactive"| Browser["Playwright MCP"]
    Reader --> Evidence["Cited content with URL and time"]
    Browser --> Evidence
    Repeat["Repeated site-specific extraction"] --> API["Direct Playwright API routine"]
    API --> Evidence
```

| Capability | Proposed implementation and acceptance |
| --- | --- |
| **Web search** | One Serper connection, enabled when its key is configured. Verify returned links and clear quota or outage errors. Brave Search MCP is the previously discussed alternative if a provider change is warranted. [Serper](https://serper.dev/) · [Brave Search MCP](https://github.com/brave/brave-search-mcp-server) |
| **Public page reading** | Use the bounded AARHA HTTP reader as a logic reference. Check destinations and redirects, bound response text, and report the final URL. Use Playwright for rendering or interaction. [AARHA public HTTP support](../../aarha_local/src/aarha/tool_server/tools/domain_http.py) |
| **Clock** | A native tool returning a timezone-aware ISO timestamp in the configured IANA zone, for example `Asia/Kolkata`. [AARHA clock](../../aarha_local/src/aarha/tool_server/tools/datetime_tool.py) · [Python zoneinfo](https://docs.python.org/3.12/library/zoneinfo.html) |
| **Weather** | Use Open-Meteo geocoding and forecast for qualifying personal use. Resolve ambiguous place names and show time, units, and provenance. AARHA's OpenWeather handler is an option when an existing key is available. [Open-Meteo geocoding](https://open-meteo.com/en/docs/geocoding-api) · [Forecast](https://open-meteo.com/en/docs) · [OpenWeather forecast](https://openweathermap.org/api/forecast5) |
| **Email and calendar preparation** | Native helpers for an email draft and an event proposal. Validate recipients, date, time zone, and end time. Qualify any remote account connection as a distinct opt-in test. [AARHA draft handlers](../../aarha_local/src/aarha/tool_server/tools/domain.py) |
| **Optional developer tools** | Context7 for library documentation and the official GitHub MCP Server for scoped, read-only repository, issue, and PR context. Qualify them after the core tools. [Context7](https://github.com/upstash/context7) · [GitHub MCP server configuration](https://github.com/github/github-mcp-server/blob/main/docs/server-configuration.md) |

### Gmail and Google Calendar

**Google Cloud Console is the setup surface for both approaches.** It enables the selected APIs and manages the OAuth client and consent screen. The self-hosted repository is a server that AXIOM can run. Google's managed route enables separate MCP services in the Cloud project and connects AXIOM to Google's endpoints. Direct REST calls are also possible through narrow AXIOM tools backed by Google OAuth. [Google Workspace MCP setup](https://developers.google.com/workspace/guides/configure-mcp-servers) · [Google OAuth setup](https://developers.google.com/identity/protocols/oauth2/native-app)

| Route | Verified capabilities and setup considerations |
| --- | --- |
| **`ngs/google-mcp-server` v0.8.0** | A self-hosted Go binary using stdio for MCP. The release offers Windows and Linux binaries. It calls Google's APIs with a user-authorized OAuth token and uses a local callback for first-run authorization. The Gmail handler exposes message listing and retrieval, including an all-accounts list tool. The Calendar implementation includes event reads and event mutations. It is a candidate for a single test account with explicit scopes and a narrow tool allowlist. [Repository](https://github.com/ngs/google-mcp-server) · [Release](https://github.com/ngs/google-mcp-server/releases/tag/v0.8.0) · [Transport source](https://github.com/ngs/google-mcp-server/blob/v0.8.0/server/mcp.go) · [Gmail handler](https://github.com/ngs/google-mcp-server/blob/v0.8.0/gmail/multi_account.go) · [Calendar handler](https://github.com/ngs/google-mcp-server/blob/v0.8.0/calendar/multi_handler.go) |
| **Google-hosted MCP** | Gmail and Calendar have separate Streamable HTTP endpoints in the **Workspace Developer Preview**. Enable the base API and the matching MCP API in the Cloud project. Confirm preview and account access. Register AXIOM's OAuth client for its actual callback and select **Use this client for an AI-powered agent**. Google lists 11 November 2026 as the enforcement date for that setting. The published Gmail tools cover thread search and read, drafts, and labels. Calendar supports listing and getting events as well as creating, updating, and deleting them. [Preview eligibility](https://developers.google.com/workspace/preview) · [Gmail setup and tools](https://developers.google.com/workspace/gmail/api/guides/configure-mcp-server) · [Calendar setup and tools](https://developers.google.com/workspace/calendar/api/guides/configure-mcp-server) · [Google release notes](https://developers.google.com/workspace/release-notes) |
| **Direct Google APIs** | A narrow application tool can use a maintained OAuth client and call only the selected Gmail or Calendar operations. This is a practical fallback when Preview access or the community server's tool and authorization surface is unsuitable. The Gmail REST send operation and Calendar event insert provide concrete future commit paths. [Gmail send](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/send) · [Calendar event insert](https://developers.google.com/workspace/calendar/api/v3/reference/events/insert) |

```mermaid
flowchart LR
    Cloud["Google Cloud Console enables APIs and registers OAuth"]
    Consent["User authorizes the selected account and scopes"]
    AX["AXIOM"]
    Managed["Google-hosted Gmail and Calendar MCP"]
    Community["Self-hosted Google MCP over stdio"]
    Direct["Narrow AXIOM API tools"]
    REST["Google Gmail and Calendar APIs"]
    Cloud --> Consent
    Consent --> AX
    AX --> Managed
    AX --> Community
    AX --> Direct
    Community --> REST
    Direct --> REST
```

**Recommended first Google test.** Keep local drafts in the core 4C acceptance. Qualify one Google route with a disposable account and the smallest scopes that cover reading one known test email and listing events on a test calendar. Try the managed route first if the account and project have Preview access. Use a narrow REST integration with maintained OAuth if Preview is unavailable. The community server is a viable test candidate after reviewing its exact OAuth and tool behavior.

The community v0.8.0 OAuth defaults include broad Calendar, Drive, and Gmail modify access even though the Gmail tool surface is primarily reading. Its first-run desktop OAuth path uses a fixed state value. For a real mailbox, qualify a flow with per-request state and PKCE, verify the granted scopes, and scope the tools to the selected account. Server-side service toggles and AXIOM's tool allowlist each address a different layer from the OAuth grant. Use a protected token store and verify refresh, revocation, and account changes. Review Google's data handling requirements before forwarding mailbox content to the configured model. [Community OAuth source](https://github.com/ngs/google-mcp-server/blob/v0.8.0/auth/oauth.go) · [Community configuration](https://github.com/ngs/google-mcp-server/blob/v0.8.0/config/config.go) · [Google Desktop OAuth and PKCE](https://developers.google.com/identity/protocols/oauth2/native-app) · [Gmail scopes](https://developers.google.com/workspace/gmail/api/auth/scopes) · [Calendar scopes](https://developers.google.com/workspace/calendar/api/auth) · [Google Workspace MCP security](https://developers.google.com/workspace/guides/configure-mcp-security)

Treat a **local draft**, **Gmail draft**, **sent message**, and **created calendar event** as distinct outcomes. A remote draft or event has a provider ID. Sending mail and committing events require a separately authorized write path, the intended account and target, and readback after uncertain outcomes. The phase guide covers email/calendar commits as a later extension. [Phase guide](../AXIOM_Phase.md)

## Implementation batches and acceptance gates

| Batch | Implementation | Evidence for acceptance |
| --- | --- | --- |
| **4A.1 · MCP foundation** | Validate config, discover tools, keep connections scoped, and return evidence through the existing runtime. Add in-process and stdio fixtures. | Namespacing, structured results, disconnect, timeout, cancellation, and child shutdown pass. Existing file, history, and approval tests pass. |
| **4A.2 · Browser observation** | Start the pinned Compose browser and a disposable preview. Add navigation, snapshots, console inspection, and screenshot artifacts. | AXIOM opens the fixture and identifies its controls and known console error. The user sees the screenshot in React. This completes the first implementation slice. |
| **4A.3 · Browser interaction** | Add controlled clicks, forms, assertions, session ownership, and target rechecks. | Filter and modal behavior pass. Two chats have independent state. Lost-response testing checks the fixture submission count before any retry. |
| **4B.1 · Windows connection** | Start the pinned host service and test the authenticated route and observed tool catalog from Docker. | A configured call reaches the signed-in session. Wrong credentials fail. Other capabilities stay usable through sidecar downtime. |
| **4B.2 · Desktop observation and input** | Add display and window observations, scoped screenshot handling, and narrow foreground input with review. | AXIOM verifies a known line in the intended Notepad document. |
| **4B.3 · Ownership and recovery** | Coordinate desktop input across chats and recover from takeover, Stop, lock/unlock, restart, and a lost reply. | Fresh approval and target checks protect a scratch Notepad poem. The trace reports any uncertain effect and inspection checks the actual document before retry. |
| **4C.1 · Research tools** | Wire one search provider and public page reading. Reuse Playwright when the selected source requires rendering. | A research answer follows a result to a source and cites observed content. Provider errors remain visible. |
| **4C.2 · Time, weather, and drafts** | Add local clock, weather lookup, and validated email/calendar preparation. | Outputs show appropriate timezones, location, units, provenance, and draft status. |
| **4C.3 · Core acceptance** | Run the regression suite, real sidecar checks, and an opt-in live conversation. | A run recovers a HeavenPaw requirement, checks the preview, attaches evidence, and prepares a QA note. Review, Stop, and reconnect have observable results. |
| **4C · Optional Google qualification** | Choose one route after confirming account eligibility and scopes. Start with a test mailbox and calendar and read-only discovery. | A known message and event can be retrieved from the intended account. Revocation, wrong account, and reconnect are tested. Remote writes have their own acceptance. |

Use protocol tests first to verify the sidecars directly, then run AXIOM with fake model calls to check dispatch and review. The user's browser and desktop tests establish the live target outcomes. Record the exact package/image pins, target, requested action, result, and evidence for each accepted batch. Keep the actual verification commands with that implementation's acceptance notes.

### Phase 4A automated tests

Run these from the AXIOM workspace in PowerShell. The offline suite covers MCP configuration, stdio, timeouts, cancellation, checkpoint recovery, and browser review with fixtures.

```powershell
uv run --no-sync pytest -q -m 'not live'
uv run --no-sync ruff check src tests
npm.cmd --prefix ui run build
```

Start the two fixture services on Docker Desktop's Linux engine.

```powershell
docker compose -f compose.yaml -f compose.browser.yaml up -d --wait browser preview
```

The opt-in Compose file pins the official Playwright MCP `v0.0.85` image by digest. That image bundles Node `26.13.0`, Playwright `1.66.0-alpha-2026-11-09`, and Chromium build `1254`. The browser and preview share an internal network. The browser opens `http://preview:8080/`, which serves the HeavenPaw fixture and logs `AXIOM_PREVIEW_FIXTURE: adoption calendar unavailable`. [Compose setup](../compose.browser.yaml) · [Playwright MCP Docker instructions](https://github.com/microsoft/playwright-mcp/blob/4e0794dd0a0176519830a5ed27b491137cf9338f/README.md#docker)

Run the Phase 4A integration suite with a fixture model and disposable SQLite data. The browser cases use real Chromium. The lost-response case withholds the reply after the actual click, then reopens the preview and reads its counter.

```powershell
docker compose -f compose.yaml -f compose.browser.yaml run --rm --no-deps --build -T -e AXIOM_TEST_BROWSER=1 axiom-test python -m pytest -q tests/test_mcp_integration.py tests/test_browser_observation.py tests/test_browser_interaction.py -o cache_dir=/tmp/pytest-cache
```

### Phase 4A manual acceptance

Start AXIOM with your configured DeepSeek key and open the React chat. [AXIOM on localhost](http://127.0.0.1:7860/)

```powershell
docker compose -f compose.yaml -f compose.browser.yaml up -d --build --wait axiom browser preview
```

1. **Observe in Chat A.** “Open the disposable HeavenPaw preview at `http://preview:8080/`. Read the accessibility snapshot, list the filter and dogs, and quote the browser error. Attach a 1280×800 screenshot.” Check for Maple, Pippin, the seeded console error, and a viewable PNG in the turn.
2. **Interact in Chat A.** “Keep the current browser session. Select Puppies. Assert that Pippin is visible and Maple is absent. Open Pippin details, assert the dialog is visible, then dismiss it with Escape and assert it is absent. Attach a 390×844 screenshot and leave the Puppies filter active.” Check the assertion results in the activity trace.
3. **Check ownership.** In Chat A, ask “Read the active filter, Browser session marker, and Demo submissions counter from the current page.” In a new Chat B in the same project, ask “Open the HeavenPaw preview and read its filter, Browser session marker, and Demo submissions counter.” Chat A retains Puppies and its marker. Chat B starts with All dogs, its own marker, and a count of zero.
4. **Review a form.** “Fill Demo name with `AXIOM Demo` and Demo email with `qa@example.test`. Read back the exact draft and current count, then request approval to submit once. On approval, verify the resulting count.” Reject the first proposal and read the counter in a follow-up turn. Repeat and approve. The count increases by one on approval.
5. **Recheck a stale target.** Use the form prompt again. While the card is pending, restart the browser with the commands below, then approve the old card. Ask AXIOM to reopen the preview and read the counter. Check for an unavailable submission result and the previous count. A new submission needs a fresh observation and approval.

```powershell
docker compose -f compose.yaml -f compose.browser.yaml restart browser
docker compose -f compose.yaml -f compose.browser.yaml up -d --wait browser preview
```

6. **Check an unavailable connector.** Stop `browser` using the same Compose files. Ask “Try to open the disposable preview and report whether the browser is available.” Check the unavailable activity receipt, then send a regular chat or project-history request. Bring the browser back with the `up -d --wait browser preview` command.

The browser context is owned by the chat's current thread. It keeps page state across turns and loses that state when the browser or AXIOM restarts, the thread is retired, or the browser reaches its idle timeout. The preview server keeps each chat's demo counter through browser reconnects. Restarting the preview service resets those counters. Submissions use only fixture data and the browser is scoped to the disposable preview. AXIOM stores each PNG with its page URL, capture time, size, and SHA-256 digest. React displays it in the owning turn. [Browser policy](../src/axiom/browser.py) · [Observation tests](../tests/test_browser_observation.py) · [Interaction tests](../tests/test_browser_interaction.py)

### Live Wikipedia search

Use the optional Wikipedia Compose file to test a real public form. AXIOM exposes `search_wikipedia`, which fills the English Wikipedia search field, verifies its value in a fresh accessibility snapshot, clicks Search, and opens an exact title match when one appears. It reads the article title and its first two section headings and can attach a PNG. Each run owns its browser context. The proxy permits HTTPS connections to `en.wikipedia.org:443`, so images hosted on other domains can be missing. The Chromium seccomp profile is based on Moby's default and adds the namespace and filesystem calls Chromium uses to create its sandbox. [Compose file](../compose.wikipedia.yaml) · [Wikipedia search](https://en.wikipedia.org/wiki/Special:Search) · [Playwright Docker guidance](https://playwright.dev/docs/docker) · [Moby seccomp profile](https://github.com/moby/moby/blob/8ec5ab3/vendor/github.com/moby/profiles/seccomp/default.json)

Start AXIOM with both browser workflows from the workspace in PowerShell.

```powershell
docker compose -f compose.yaml -f compose.browser.yaml -f compose.wikipedia.yaml up -d --build --wait axiom browser preview wikipedia-browser wikipedia-egress
```

Ask AXIOM to search Wikipedia for **Chandrayaan-3**, read back the field, open the matching article, report the first two section headings, and attach a screenshot. Check for the observed field value **Chandrayaan-3**, the headings **History** and **Objectives**, and a viewable PNG. [Chandrayaan-3 article](https://en.wikipedia.org/wiki/Chandrayaan-3)

Run the live smoke test with a deterministic model and disposable AXIOM data.

```powershell
docker compose -f compose.yaml -f compose.browser.yaml -f compose.wikipedia.yaml run --rm --no-deps --build -T -e AXIOM_TEST_WIKIPEDIA=1 axiom-test python -m pytest -q tests/test_wikipedia.py -o cache_dir=/tmp/pytest-cache
```

### Manual acceptance prompts

- **Browser.** “Open the supplied preview at mobile width. Test the adoption filter and close the dog details with Escape. Show the screenshot and report the console error you observed.”
- **Windows.** “In the scratch Notepad window, type ‘AXIOM desktop acceptance’ and verify the text in that same window.” On a repeat, move focus to a different app while the approval is pending and confirm AXIOM requires a fresh target check.
- **Research and drafts.** “Find an official source on reduced motion, open it, and quote the relevant guidance. Then prepare a short QA email draft.” Check the source URL, observed wording, and draft status.
- **Optional Google reads.** “Find the seeded message in the connected test mailbox and show the start time of the seeded event in the test calendar.” Verify the account and both results directly in Google.

## Additional implementation references

- AXIOM's existing deployment and manual checks. [Container setup](container-setup.md) · [React workspace](react-workspace.md) · [Compatibility evidence](compatibility.md) · [Manual UI checks](ui-manual-checks.md)
- AARHA source and tests in the sibling checkout. [MCP client](../../aarha_local/src/aarha/tool_gateway/mcp_client.py) · [MCP gateway integration tests](../../aarha_local/tests/integration/test_mcp_gateway.py) · [Domain tool tests](../../aarha_local/tests/unit/tool_server/test_domain_tools.py) · [Domain MCP tests](../../aarha_local/tests/integration/test_domain_mcp.py)

## Phase 4B implementation history and acceptance

Phase 4B connected AXIOM's DeepAgents runtime to the signed-in Windows desktop. The runtime discovers the tools available for each run, the Windows MCP host observes and acts on the selected target, and the AXIOM chat stores the result and any screenshot. This gives developers a way to open and arrange native apps, work with the desktop browser, and verify outcomes using the same chat that holds their project context. [Windows tool policy](../src/axiom/windows_tools.py) · [MCP runtime](../src/axiom/mcp.py)

### Implementation and iteration

1. **4B.1 · Connect the Windows host.** Pin Windows MCP to 0.8.8 and use Streamable HTTP with its own bearer token. Docker Desktop reaches the host at `host.docker.internal:8000`. AXIOM sends the loopback HTTP `Host` value required by the listener bound to `127.0.0.1:8000`. When the launcher returned `WinError 10048`, the port already had a listener. Identify its owner before restarting the Windows MCP host. [Host launcher](../deploy/windows-mcp/start.py) · [Host profile](../deploy/windows-mcp/host.toml)
2. **4B.2 · Observe and target desktop actions.** Start with display and window inventory, screenshots attached to the owning chat turn, and exact-text input into a blank Notepad document. The initial review bound the window, control, and arguments. The host rechecked focus immediately before input and read the Notepad text back afterward. [Desktop guard](../src/axiom/desktop.py) · [Windows host](../src/axiom/windows_desktop_host.py)
3. **4B.3 · Coordinate ownership and recovery.** All chats share the Windows foreground. AXIOM releases its reservation during review and rechecks the target after acquiring Windows control. Stop, physical takeover, lock or unlock, and a restarted host can interrupt work. A lost reply after dispatch records `unknown`. AXIOM inspects the actual target before another effect, including exact Notepad readback when needed. [Runtime](../src/axiom/runtime.py) · [Ownership and recovery tests](../tests/test_desktop_observation.py)
4. **Wire the full catalog.** The pinned host registered 31 endpoints, including all 21 upstream tools and AXIOM's observation, verification, and dispatch endpoints. The upstream catalog covers apps, snapshots and screenshots, input, waits, display and ownership status, scraping, clipboard, shell, files, processes, notifications, and the registry. The model can use the current discovered tools to work across apps. Each workflow still depends on the controls or content the target exposes. [Windows tool catalog and policy](../src/axiom/windows_tools.py)
5. **Fix the foreground and approval loop.** Approving each click or keystroke brought AXIOM forward, which could invalidate a control captured in another app. The old flow could also pause on incomplete arguments. For example, a Chrome `Type` call supplied a window ID and text but omitted the control label or coordinates. In the updated runtime, invalid actions return a tool error before a review card. `App` switch and resize carry the observed Windows handle and process identity through dispatch and verify the resulting focus or bounds. The system prompt uses the discovered catalog and asks the model to observe the result after input. [Windows action host](../src/axiom/windows_action_host.py) · [MCP preflight and receipts](../src/axiom/mcp.py)
6. **Authorize a workflow at submission.** Select **Windows task** in the composer to allow installed-app launches, placement, UI input, and scratch Notepad in one workflow without intermediate cards. AXIOM reserves the workflow across chats and the host checks the live target for each effect. PowerShell, executable-path launches, and host-level writes still use review. `Snapshot` supplies control references and `Screenshot` attaches pixels. Browser DOM extraction checks the observed URL in the foreground browser. [Composer](../ui/src/Composer.tsx) · [Windows workflow policy](../src/axiom/windows_tools.py)

### What the live checkpoints showed

| Workflow | Observed outcome |
| --- | --- |
| Notepad poem | A live turn opened a scratch editor and verified the full multiline poem by exact readback. [Phase-4-test](http://127.0.0.1:7860/?chat=2ffa7cda-9cb3-44ef-8a9a-25058821e4f5) |
| Chrome weather search | The first input attempt hit a changed-control check. A fresh snapshot identified the search box, and the next attempt submitted the query. The Google results snapshot showed 28 °C, mostly cloudy, and 43% humidity. AXIOM attached a screenshot of the results. [Phase-4B-test](http://127.0.0.1:7860/?chat=74dad8a5-1c69-4f82-b990-fcff85cd9cf3) |
| Telegram placement and blocked click | Telegram reached the right half of the work area at `[960, 0, 1920, 1008]`. The host had been updated while the container and React bundle were still on the earlier build. The earlier client only understood the `executed` receipt, so it could report `unknown` for a resize the updated host verified. The following draft attempt found the chat row, reached a click card, and stopped after dismissal. The old runtime cleared the card's precondition error, leaving the exact reason the Approve button was unavailable unresolved. [Phase-4B-test](http://127.0.0.1:7860/?chat=74dad8a5-1c69-4f82-b990-fcff85cd9cf3) |
| Chrome and Telegram after rebuilding AXIOM | The new client recorded verified Chrome placement and read a search page through DOM extraction. Telegram recovered from a window hidden in the tray, found the intended conversation through its search box, and typed `how r u ?` with `press_enter=false`. A fresh snapshot showed the draft in the correct composer, and the message remained unsent. [4B-test](http://127.0.0.1:7860/?chat=9a80bd85-581b-44e5-a165-4e0f8bb60be9) |
| Gmail in desktop Chrome | AXIOM opened the signed-in inbox in a Chrome tab and later opened a message, confirmed by the message view and its controls. [4B-test](http://127.0.0.1:7860/?chat=9a80bd85-581b-44e5-a165-4e0f8bb60be9) |

The live checkpoints above used the review flow. The single-submission **Windows task** path passed the Chrome fixture from minimized window to search results without intermediate cards. The offline suite recorded 252 passes, including 19 Windows tool tests covering target changes, cross-chat ownership, Stop, lock or takeover, and lost replies. Ruff and the React build passed. The pinned host registered all 31 endpoints. Live acceptance of approval-free runs and sending a Telegram message are separate checks. [Windows tool tests](../tests/test_windows_tools.py)

### Start AXIOM with the Windows integrations

Run these three commands from the AXIOM repository root on the signed-in Windows desktop. Keep the first two PowerShell terminals open.

1. Start the Windows MCP host on port 8000. The launcher uses `AXIOM_WINDOWS_MCP_TOKEN`.

   ```powershell
   uv run --locked python deploy/windows-mcp/start.py
   ```

2. Start the separate Windows folder connector on port 8788. It uses `AXIOM_WINDOWS_TOKEN` for the native folder picker and configured Windows project-file access. [Folder connector setup](react-workspace.md)

   ```powershell
   uv run python -m axiom.windows_connector
   ```

3. Rebuild and start AXIOM in Docker. This command starts the `axiom` service only. The Playwright and Wikipedia services need to be running when their workflows are used. Refresh the chat page after the rebuild and look for **Windows task** in the composer. [AXIOM on localhost](http://127.0.0.1:7860/)

   ```powershell
   docker compose -f compose.yaml -f compose.browser.yaml -f compose.wikipedia.yaml -f compose.windows.yaml up -d --build --no-deps --wait axiom
   ```

## Phase 4C implementation and acceptance

Phase 4C is now implemented with the agreed six-tool inventory.

| Tool | Capability | Requirement |
| --- | --- | --- |
| `web_search_tool` | Serper web search, arXiv records, Elicit paper discovery, Scite DOI tallies | Serper key for web, Elicit key for Elicit |
| `web_scraper_tool` | Public-page reading and comparable annual SEC facts | SEC contact User-Agent for EDGAR |
| `news_tool` | Recent headlines with publisher and displayed date | Serper key |
| `weather_tool` | Open-Meteo current conditions and forecasts | None |
| `email_tool` | Gmail search and read plus local email drafts | Google OAuth grant |
| `calendar_tool` | Calendar event listing plus local event drafts | Google OAuth grant |

### 4C.1 and 4C.2

Public tools are opt-in with `AXIOM_WEB_ENABLED=true`. Results keep source URLs, timestamps, provider metadata, bounded excerpts, and normal MCP receipts. The page reader rejects private or loopback network addresses after resolution, limits redirects and body size, disables cookies, and never executes page scripts. Weather resolves the requested place before returning units and provider timestamps.

### 4C.3 Google reads and local drafts

Google is an opt-in stdio MCP connection. It requests exactly Gmail read-only and Calendar event read-only scopes. It has no Gmail send or modify, Calendar write, Drive, or broad Cloud scope. A host-created refresh grant is mounted read-only into the container. The connector refreshes a short-lived access token when required, verifies the selected Gmail account, redacts credentials in errors and receipts, and returns source evidence through AXIOM's existing runtime.

`email_tool` searches Gmail or reads one message. Its draft mode returns a local draft and never sends or creates a Gmail item. `calendar_tool` lists events within an explicit range or returns a local validated event draft. A sending or event-creation phase needs a separate write scope and effect policy.

Offline fixtures verify malformed grants, account matching, refresh failures, Gmail reads, Calendar ranges, and both local draft contracts. The live mailbox acceptance remains a user-run step after OAuth setup.

### 4C.4 DeepAgents research patterns

Jarvis research and finance graphs are procedures over search, source reading, and evidence reconciliation. AXIOM adopts them as DeepAgents skills instead of duplicating them as graph tools.

`evidence-research` scopes a question, searches primary sources, uses arXiv for preprint records, Elicit when configured, Scite for a known DOI, reads the relevant source text, reconciles conflicts, and cites observed evidence. `financial-research` resolves issuer and period first, verifies currency, units, duration, and filing link, then uses `web_scraper_tool` in `edgar_annual` mode for a comparable filed SEC fact. EDGAR requires `AXIOM_SEC_USER_AGENT` containing an app name and contact email, accepts full-year comparables, chooses the newest filed observation, and stops when same-day facts conflict.

DeepAgents now owns the specialist procedure while MCP supplies guarded observations. Code execution, engineering-team, web-developer, location, music, and self-modifying tools remain outside this inventory.

### Commands

Run from the AXIOM repository root.

```powershell
uv sync --locked --extra google-login
uv run --locked pytest -q tests/test_web_connector.py tests/test_google_connector.py tests/test_research_tools.py
uv run --locked ruff check src tests

uv run --locked python deploy/windows-mcp/start.py
uv run python -m axiom.windows_connector
docker compose -f compose.yaml -f compose.browser.yaml -f compose.wikipedia.yaml -f compose.windows.yaml up -d --build --no-deps --wait axiom
```

For public provider configuration, use `.env` and rebuild AXIOM.

```dotenv
AXIOM_WEB_ENABLED=true
SERPER_API_KEY=
ELICIT_API_KEY=
AXIOM_SEC_USER_AGENT=AXIOM Abhi contact@example.com
```

### Google OAuth access token setup

1. In Google Cloud Console create or select a project, configure the OAuth consent screen, add the test account, enable Gmail API and Google Calendar API, then create a **Desktop app** OAuth client. If offered, enable the AI-powered-agent client setting. Download its client JSON. Keep it outside the repository and chats.
2. Run the command below. It opens the system browser and creates both access and refresh tokens itself. Do not manually copy either token.

```powershell
$env:AXIOM_GOOGLE_AUTH_DIR = "$PWD\.data\google"
New-Item -ItemType Directory -Force $env:AXIOM_GOOGLE_AUTH_DIR | Out-Null
uv run --locked --extra google-login python -m axiom.google_auth login --client-json "C:\path\to\client_secret_desktop.json" --account "you@example.com" --token-file "$env:AXIOM_GOOGLE_AUTH_DIR\credentials.json"
```

3. Set `AXIOM_GOOGLE_ENABLED=true` in `.env` and start the read-only grant overlay.

```powershell
docker compose -f compose.yaml -f compose.google.yaml -f compose.browser.yaml -f compose.wikipedia.yaml -f compose.windows.yaml up -d --build --no-deps --wait axiom
```

4. Use a non-sensitive test mailbox first. Ask AXIOM to list the five newest subjects, read one message by ID, list the next seven days, and prepare email and event drafts. Check that the receipt shows the selected account and that no send or create operation occurred.

Serper is required for general web search and news. Elicit is required only for Elicit. arXiv, Scite, weather, public scraping, DeepAgents skills, and offline checks need no paid API key.
