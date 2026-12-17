# AXIOM — product definition and implementation phases

**Draft date:** 5 November 2026, Asia/Kolkata.  
**Deployment amendment:** 6 November 2026 — maintain the AXIOM application image and Docker Compose setup from Phase 0.  
**Status (17 December 2026):** Phases 0–7 are complete and tested. Phase 4 covers MCP/browser (4A), Windows MCP (4B), and research/weather/read-only Google tools (4C). Phase 5 delivers source-backed derived project memory (`LangMem` + `AsyncSqliteStore` + coalescing worker + live hardening). Phase 6 delivers the durable `/workspace/` candidate workbench, narrow host Docker runner (`axiom.sandbox_runner`, zero Docker socket in `axiom`), pre-built local check images (`axiom-check-python`, `axiom-check-web`), 3-layer logic + on-demand Playwright virtual-clock GUI + visual verification, the **Live Sandbox Inspector** React UI (real-time NDJSON streaming, terminal, GUI filmstrip, diff, HTTP-verified loopback preview), freshness-checked byte-exact apply, and safe nested directory creation in both `windows_files.py` and `workspace.py`. Phase 7 retires legacy Gradio (removing 13 packages and slimming `app.py`), adds model-level image/text attachments (`attachments.py`), upgrades the React workspace to a `#0b1114` Liquid Glass & Dark Obsidian IDE UI with single-line live agent work streaming buffer, Project Memory Inspector, and System Status drawer, and ships WAL-safe `backup`/`restore` CLI (`backup.py`), the native Windows Startup Tray (`desktop_host.py`), daily-use acceptance tests (`tests/test_daily_use.py`), and operational runbooks. See [Phase 4 acceptance](docs/Phase-4_initial_discussion.md), [Phase 5 implementation](docs/phase-5-implementation.md), [Phase 6 implementation](docs/phase-6-implementation.md), [Operations](docs/operations.md), [Acceptance](docs/acceptance.md), [Run guide](Axiom_run_guide.md), and [Cloud Beta Blueprint](Axiom_deployment_beta.md).
**Architecture baseline:** [AXIOM_research.md](AXIOM_research.md).  
**Reference codebase:** [AARHA](../aarha_local/), retained intact.

This guide turns the architecture research and the subsequent implementation discussion into small, verifiable deliveries. It explains what AXIOM should become, which component owns each responsibility, and how to add capabilities without recreating AARHA's overlapping execution paths.

Current user instructions take precedence. The research document supplies the architecture decisions; this draft supplies the proposed implementation sequence. A necessary change to either should be recorded with its reason and supporting evidence. Drafting a phase does not mark its design accepted, its code implemented, or its behaviour verified.

## Contents

1. [What AXIOM is](#1-what-axiom-is)
2. [What completion means](#2-what-completion-means)
3. [Component ownership and integration](#3-component-ownership-and-integration)
4. [Shared identities, data and execution rules](#4-shared-identities-data-and-execution-rules)
5. [Phase overview and dependencies](#5-phase-overview-and-dependencies)
6. [Phase 0 — package and compatibility proof](#6-phase-0--package-and-compatibility-proof)
7. [Phase 1 — durable project chat](#7-phase-1--durable-project-chat)
8. [Phase 2 — project files, ordinary saves and approvals](#8-phase-2--project-files-ordinary-saves-and-approvals)
9. [Phase 3 — exact project history and source lifecycle](#9-phase-3--exact-project-history-and-source-lifecycle)
10. [Phase 4 — MCP, browser and desktop capabilities](#10-phase-4--mcp-browser-and-desktop-capabilities)
11. [Phase 5 — source-backed derived memory](#11-phase-5--source-backed-derived-memory)
12. [Phase 6 — candidate coding, Docker checks and application](#12-phase-6--candidate-coding-docker-checks-and-application)
13. [Phase 7 — daily-use acceptance and selected extensions](#13-phase-7--daily-use-acceptance-and-selected-extensions)
14. [AARHA reuse map](#14-aarha-reuse-map)
15. [Instructions for implementation agents](#15-instructions-for-implementation-agents)
16. [Acceptance scenarios and evidence](#16-acceptance-scenarios-and-evidence)
17. [Sources and verification limits](#17-sources-and-verification-limits)

## 1. What AXIOM is

AXIOM is a Windows-first, local-first assistant for conversation, continuing project work, documents, browser and desktop tasks, and building or modifying applications.

Its application, history, project records and selected execution environments run locally. Reasoning uses the configured model API. Local-first therefore describes ownership of the application and data; the model receives the messages, files and tool evidence deliberately supplied to it.

The main stack is:

- **Gradio Blocks:** the local interface.
- **Self-hosted DeepAgents SDK:** the main reasoning and tool-execution loop.
- **ChatLiteLLM and LiteLLM:** the maintained model/provider integration.
- **SQLite:** application records, exact history, SDK checkpoints and the official long-term store.
- **Configured MCP servers:** external capabilities, initially Playwright MCP and Windows-MCP.
- **LangMem functional extraction:** proposed memory changes, accepted through AXIOM's source-aware commit function.
- **Docker Compose:** maintain and run the AXIOM application container from Phase 0.
- **Separate Docker sandboxes:** contained execution of portable generated code against a private project candidate in Phase 6.

AXIOM's own code connects these components and owns facts that libraries cannot infer reliably: which project is selected, which run was submitted, what access was selected, what the user accepted, what actually happened and what remains unfinished.

The intended improvement over AARHA is clear ownership. One SDK runtime reasons and calls tools. One application run service owns invocation lifecycle. Exact sources support memory. Actual tool results and readback support completion claims.

### Terms used in this guide

| Term | Simple meaning |
|---|---|
| Modular monolith | One application with separate Python modules and explicit responsibilities. |
| Component interface | The small set of operations another module is allowed to call. |
| Dependency injection | Supplying a dependency through setup or function arguments instead of constructing it secretly inside a component. |
| Composition root | The startup code that constructs components and connects them. |
| Vertical slice | A small feature that works from the interface through execution and back to a durable result. |
| Checkpoint | Saved SDK execution state for one thread. |
| Exact archive | AXIOM-owned source messages and observed outcomes, retained independently of working-context compaction. |
| Derived memory | Convenient knowledge extracted from sources, with status and evidence links. |
| Interrupt | A real paused SDK execution waiting for a review decision or required input. |
| Idempotent operation | An operation whose repeated handling does not create a duplicate effect. |
| Candidate workspace | A private project copy used for coding and checks before application to the original. |
| Digest | A hash identifying particular file bytes or a defined set of project contents. |
| Readback | Inspecting the actual target after an operation to verify its result. |

## 2. What completion means

### 2.1 Core capabilities

After the core phases pass their acceptance gates, AXIOM should support the following behaviours.

| Capability | What the user can do | How AXIOM delivers it |
|---|---|---|
| Conversation and clarification | Discuss ideas, ask questions and clarify work naturally. | One DeepAgents loop using the selected model and current task context. |
| Persistent project chats | Return to a chat after restart and continue the same project. | Stable application identities, SDK checkpoints and exact message records. |
| Model selection | Choose Flash or Pro for a new run while preserving completed conversation history. | Configured model choices captured per run; compatibility handling for metadata and images. |
| Project continuity | Retrieve an earlier accepted choice from this chat or another chat in the same project. | Scoped exact-history tools and source-backed project knowledge. |
| Ordinary documents | Save, read, revise and use a Markdown/text file as a project reference. | SDK filesystem tools, selected project access, readback and a recorded reference binding. |
| Browser work | Inspect pages, perform authorized browser interactions and check generated applications. | Persistent Playwright MCP connections with an AXIOM-owned profile and explicit ownership. |
| Desktop work | Observe and operate supported Windows applications. | Windows-MCP in a separate environment; shared foreground desktop coordination. |
| Application work | Create or modify a project, check it and apply the identified changes. | Candidate files, Docker execution, browser acceptance where relevant, freshness checks and readback. |
| Approvals and cancellation | Review a real pending action, reject it, stop work and recover honestly. | SDK interrupts plus application-owned task cancellation and effect reconciliation. |
| Background continuity | Navigate away while a local task continues, then reconnect to its status. | Application-owned tasks; durable records reconstruct the view. Process exit still stops execution. |
| Diagnostics | See progress, errors, selected model, usage, artifacts and unfinished work. | A small presentation of SDK events and application outcome records. |

These are target capabilities. An unavailable integration must appear unavailable, and an unverified feature must remain labelled unverified.

### 2.2 Selected extensions

Research/search, clock, weather and useful domain handlers can be connected during Phase 4 when their tools and credentials are available. Email/calendar preparation can produce drafts or event proposals. Sending a message or creating a remote event requires a real connected commit operation and the applicable authorization; a draft is not a completed external action.

Voice, tray/startup convenience, unattended scheduling, additional providers and alternate execution backends are Phase 7 extensions. Each can be selected individually. Their absence does not prevent the earlier core from being accepted.

MXC, E2B, graph databases and alternative agent harnesses remain deferred unless a demonstrated requirement justifies them. Historical AARHA conversation import is a separate explicit migration task.

### 2.3 Product qualities that count as completion

The core is complete when the intended workflows work with the real selected integrations and recover truthfully from interruption. A passing unit-test count, a successful dependency solve, a model's final sentence or a checked todo item is insufficient evidence on its own.

Useful acceptance examples are deliberately small: save the discussed reference; retry its unfinished save; recall the user's accepted database choice; resume the actual approval; inspect the real page; apply the exact candidate that passed checks.

## 3. Component ownership and integration

### 3.1 Independent modules in one application

Keep responsibilities independent through ordinary Python modules, upstream interfaces and explicit setup. Start with one AXIOM application process in its maintained Linux container. Use separate processes where they already serve a purpose: Windows-host capabilities, MCP sidecars and generated-code containment.

Do not create a service, event bus, repository class or generic plugin framework for every responsibility. A function is an adequate interface when it expresses the real operation clearly.

| Component and initial file | Owns | How it works and connects | Boundary to preserve |
|---|---|---|---|
| Composition/interface: `app.py` | Startup, lifespan, Gradio controls and presentation. | Constructs resources once, injects them, and displays run-service/SDK projections. | UI handlers do not become the only owner of active work or durable state. |
| Run service: `runtime.py` | Invocation ownership, captured run selection, cancellation, resume and reconciliation. | Builds/selects the SDK graph through one factory; exposes start, cancel, resume and status/stream operations. | It starts and observes reasoning; it does not implement another planner. |
| Models: `models.py` | Model configuration and ChatLiteLLM construction. | Returns the upstream model from validated, captured options. | No bespoke message serializer unless a demonstrated integration gap requires a focused fix. |
| Configuration: `config.py` | Validated non-secret defaults, environment references and data paths. | Loads once and passes settings into components. | Imports do not start connections or disclose secrets. |
| Application records: `records.py` and `storage.py` | Project/chat/run identities, exact sources, effects and small schema migrations. | Uses AXIOM-owned SQLite tables and short transactions. | It does not mirror the SDK's private state or write private upstream tables. |
| Working checkpoints: official saver | SDK messages, continuation, scratch, compaction and pending interrupts. | Passed directly to DeepAgents as the checkpointer. | One checkpoint authority; no inner/outer state bridge. |
| Workspace: `workspace.py` | Selected roots, backend mapping, reference binding, candidate/apply evidence. | Composes upstream filesystem backends and adds only application-specific operations. | SDK file permissions do not constrain unrelated MCP or shell tools. |
| Exact retrieval: `memory.py` | Scoped search, exact read, timeline and source validation. | Queries AXIOM sources and later validated knowledge using runtime-controlled namespaces. | A source ID or model-supplied query cannot widen scope. |
| Derived memory: `memory.py` initially | Candidate extraction, validation, publication and durable catch-up. | Calls LangMem's functional extractor; commits through official `AsyncSqliteStore`. | One publication owner; extraction is outside final-response delivery. |
| External tools: `mcp.py` | Connection configuration, discovery, sessions and owned shutdown. | Uses the maintained LangChain/FastMCP integration and connection group. | Server schemas are authoritative; no competing handwritten catalog. |
| Code checks: `sandbox.py` | Owned Docker lifecycle, candidate synchronization, command/check evidence. | Receives a candidate revision and returns observed results tied to that revision. | It does not own planning, project permissions or a second writable project copy. |
| Skills: `skills/project-work/SKILL.md` | Small instructions for project work using actual available tools. | Loaded through the SDK's skills support. | Skills guide the loop; they do not grant access or establish an effect. |

The source files above are proposed homes, not a requirement to create empty modules immediately. Split a file only when a responsibility becomes independently useful.

### 3.2 Request and memory flow

```mermaid
flowchart TD
    U["User"] <--> UI["Gradio interface"]
    UI <--> R["Application run service"]
    R <--> A["One DeepAgents graph"]
    A --> M["Configured ChatLiteLLM model"]
    A <--> C["Official SQLite saver"]
    A --> F["SDK project filesystem"]
    A --> T["Configured MCP tools"]
    A --> D["Candidate and Docker checks"]
    A --> H["Scoped history and knowledge tools"]
    R --> S["Exact messages and actual outcomes"]
    H --> S
    S --> E["Background LangMem candidates"]
    E --> V["Source-aware commit"]
    V --> K["Official SQLite store"]
    H --> K
```

### 3.3 What to establish early, and what to postpone

Establish project identity, run identity, captured selections, exact sources, one graph owner and outcome meaning before adding many capabilities. These facts are shared by every later feature.

Postpone optional extraction, embeddings, UI polish, voice and generic extensibility until their inputs and real need exist. The application container exists from Phase 0; browser integration and generated-code sandboxes develop later once their required interfaces are stable.

### 3.4 Container deployment from the beginning

The default portable core runs as the `axiom` Compose service. Phase 0 maintains its `Dockerfile`, `compose.yaml` and locked dependencies, and adds a minimal diagnostic entry point. Phase 1 extends that same entry point into durable chat. Keep one default application instance; do not create an unnecessary database service for SQLite.

- **Application image:** pinned Python 3.12 Linux base and AXIOM's own lock. Rebuild it as dependencies/code change. The earlier Windows-only dependency solve does not prove Linux wheel/import compatibility.
- **Data:** a named volume mounts the whole AXIOM data directory, initially `/data`, including SQLite/WAL/SHM, managed artifacts and later candidates. Container replacement must retain it; volume deletion is a separate destructive operation.
- **UI networking:** listen on `0.0.0.0` inside the container and publish the configured UI port only on host `127.0.0.1`. Keep Gradio sharing, analytics and Gradio MCP-server exposure disabled.
- **Project files:** explicitly configure Windows-host root to Linux mount mappings. Initial UI selection is among configured mounted roots; a typed Windows path cannot create a container mount. Keep source, runtime data and selected user projects distinct.
- **Windows desktop:** Windows-MCP remains on the signed-in Windows host. The core connects through a configured reachable MCP transport; it cannot launch Windows desktop control as a Linux stdio subprocess. Verify listener binding, host reachability and access controls in Phase 4.
- **Browser:** a later managed Playwright process/service has its own profile and connection lifetime. Choose addresses reachable from that process; container `localhost` addresses itself.
- **Generated-code execution:** keep later check containers separate from the application container. Phase 0 gives the app no Docker socket or privileged Docker-in-Docker setup. Phase 6 must verify an explicit trusted Docker-control connector, preferably a narrow host/sidecar runner, before creating check containers.

Compose owns deployment and resource lifecycle. It does not become another agent orchestrator. A native Windows development run may be used for targeted host checks, but container build/tests remain the default portable-core acceptance path.

## 4. Shared identities, data and execution rules

### 4.1 Keep identities distinct

| Identity | Meaning | Important rule |
|---|---|---|
| `project_id` | Stable project UUID. | A project name/root change does not silently merge or create project identity. |
| `chat_id` | User-visible conversation and archive identity. | Remains stable if its SDK execution thread must be rebuilt. |
| `thread_id` | SDK checkpoint-thread identity. | One mutating invocation at a time; its mapping to a chat is persisted. |
| `run_id` | One submitted request and its pause/resume lifecycle. | Approval resumes the recorded run; retry is related to retained unfinished work, not accidental replay. |
| `source_id` | Exact message, file-reference revision or useful operation/check source. | It is a reference, never an access credential. |
| `operation_id` | A concrete attempted effect/check. | Link to run/tool-call identity and target evidence; use tool idempotency where supported. |
| Candidate ID/revision | A private workspace and identified contents. | Check and application evidence must refer to the actual revision. |

Initially one chat can use one SDK thread. An explicit new thread may be needed after source deletion, incompatible image/provider history or a checkpoint-format change. Preserve the chat/archive identity and record the transition; never silently discard an unfinished tool cycle.

### 4.2 Minimal application records

Use ordinary dataclasses, Pydantic models where validation helps, and existing upstream types. Introduce only records the application actually needs:

- **Project/chat records:** stable identity, selected root, membership, current execution-thread mapping and reference binding.
- **Run selection:** model ID/options, project/chat/thread, task mode, selected access and relevant configuration/skill/schema identity. Capture before invocation.
- **Exact source:** stable ID, ordered location, role/type, exact content or managed artifact revision reference, digest, revision and lifecycle state. An old file-source ID resolves to retained revision bytes/content or an explicit unavailable-source result; today's changed file is a different observation.
- **Operation/outcome:** target, useful input/output evidence, observed status, known effects, checks, uncertainty and unfinished work.
- **Extraction progress, added in Phase 5:** source range/revisions, model/options, schema version, saved candidate batch and publication progress.

Do not create an application-wide contracts hierarchy. Do not convert native LangChain messages through a second custom wire format merely to call the model. Keep provider continuation metadata where required; do not promote private reasoning into project knowledge.

### 4.3 Core execution invariants

1. Persist a submitted user message and captured run selection before invoking the SDK.
2. Treat streamed text as provisional. Persist final content/outcome before displaying terminal completion.
3. Keep one mutating invocation per checkpoint thread. Initially queue additional same-chat submissions; explicit live steering can be added later if needed. Do not resume an approval by starting an unrelated new submission.
4. Store actual pending actions in the SDK checkpoint. The application keeps identity and display projections, not an independent approval queue.
5. Failed/cancelled work preserves known effects and unfinished work. Stopping cannot reverse a completed effect.
6. After an action/result-recording crash gap, inspect the real target or report an unknown outcome. A checkpoint alone does not give exactly-once external execution.
7. Runtime-controlled context supplies project and access scope to tools and delegated work. Historical text and reference files do not grant new permission. Captured access cannot restore revoked access; recheck current revocation, binding and target validity before resumed effects.
8. Make ordinary saves available under the selected access policy across natural follow-ups. Avoid keyword/regex gates for capability availability.
9. Keep SDK scratch, project originals and coding candidates in stable, distinct namespaces. Persist mappings needed on resume.
10. Capture enough graph/configuration/prompt/skill identity to check resume compatibility after an upgrade. Application schema migrations and upstream checkpoint compatibility are separate matters.

### 4.4 SQLite ownership

Start with `axiom.sqlite3` under the application data directory (`/data` in Compose), mounted as a persistent named volume outside the source/image layers. Persist the whole directory so WAL/SHM and managed artifact references stay together. The official saver/store own their tables; `storage.py` owns AXIOM tables, their FTS indexes and an AXIOM-specific schema-version record.

Separate application, saver and store connections do not form one transaction. Use short application transactions, stable IDs and recovery. Do not hold an application SQL write transaction open while awaiting a store write through another connection.

A split into separate SQLite files is acceptable if measured contention requires it. It remains the same initial database engine. Do not add a second database service to solve a problem that has not been observed.

Only one AXIOM process should own a given data directory initially. Detect a second writer instance and fail clearly or direct it to a separate directory; in-memory thread/project locks alone cannot coordinate independent processes.

## 5. Phase overview and dependencies

| Phase | Delivery | Needs | User-visible improvement | Current status |
|---|---|---|---|---|
| 0 | Fresh package, maintained application container/Compose and compatibility proof. | Research baseline, Docker Desktop/Compose and selected released interfaces. | Reproducible local startup, persistent data and verified runtime seams. | Complete and tested |
| 1 | Durable project chat, captured model selection and run ownership. | Phase 0 runtime seam. | Chat streams, survives restart and can be stopped/reconnected. | Complete and tested |
| 2 | Ordinary project files, readback and actual approvals. | Phase 1 identities, saver and outcomes. | Discuss, save, retry and bind a reference reliably. | Complete and tested |
| 3 | Scoped exact history, source correction/deletion and continuity. | Phase 1 archive; integrates Phase 2 file/effect sources. | Recover earlier decisions within the selected project. | Complete and tested |
| 4 | Maintained MCP lifecycle; browser, desktop and selected domain tools. | Phase 1 lifecycle and Phase 2 access/review semantics. | Use connected capabilities with persistent sessions and meaningful failures. | Complete and tested: 4A, 4B, 4C |
| 5 | Source-backed LangMem derivation and restart-safe publication. | Phase 3 source lifecycle and outcome semantics. | Convenient accepted/corrected knowledge without blocking replies. | Next; not started |
| 6 | Candidate editing, Docker checks, browser acceptance and verified application. | Phases 1–2; Phase 4 browser lane for web acceptance. | Build/modify real projects and apply identified checked changes. | Planned |
| 7 | Daily-use qualification and individually selected adapters. | Relevant accepted core lanes. | Dependable operation, setup, inspection and chosen convenience features. | Planned |

Important changes from the research document's coarse ordering:

- Exact archive and source identities move into Phase 1. Phase 3 adds retrieval, rather than trying to reconstruct early sources.
- Docker Compose and the AXIOM application image start in Phase 0; generated-code execution remains a distinct Phase 6 capability.
- Model choice is captured from Phase 1; Phase 2 proves its pending-approval behaviour.
- Phase 4 and Phase 5 can proceed independently once their prerequisites pass.
- Coding does not depend on accepted LangMem extraction. Browser acceptance does not depend on desktop automation.
- Acceptance is continuous. Phase 7 is operational qualification, not the first integration test.

```mermaid
flowchart LR
    P0["0: Compatibility"] --> P1["1: Durable chat"]
    P1 --> P2["2: Files and review"]
    P1 --> P3["3: Exact history"]
    P2 --> P3
    P2 --> P4["4: MCP and browser"]
    P3 --> P5["5: Derived memory"]
    P2 --> P6["6: Candidate and Docker"]
    P4 --> P6
    P5 --> P7["7: Daily-use qualification"]
    P6 --> P7
```

Each phase's file list below distinguishes additions from extensions. They are initial implementation suggestions with comment snippets explaining responsibility. Do not generate future-phase placeholders. Resolve actual dependency versions and public API signatures against the installed, pinned releases.

## 6. Phase 0 — package and compatibility proof

**Implementation update — 6 November 2026:** the package, native model factory, validated configuration, diagnostic Gradio application, locked Python 3.12 image and Docker Compose services are implemented. The local exit gate passed: Windows tests `21 passed, 3 skipped`; Linux-container tests `22 passed, 2 skipped`; lint/format, HTTP health, non-root execution, graceful stop and persistent SDK checkpoint readback after container replacement passed. Two live-provider tests remain not run because no provider credential is configured; the extra Windows skip is the container-only mount check. [Compatibility evidence](docs/compatibility.md) records the adopted APIs, versions, image identities and test boundaries. [Container setup](docs/container-setup.md) supplies the supported commands. The application currently provides diagnostics; Phase 1 implements user chat.

### Why this phase exists

The existing research contains dependency-only solves and source inspection. That is useful evidence, but it does not establish native imports, provider/tool replay, streaming or restart behaviour on a fresh AXIOM installation.

This phase settles the small upstream integration seams before surrounding them with application logic.

### Changes, functionality and improvement

Create a fresh Python package, reproducible dependency lock and maintained Docker Compose application setup. Prove that DeepAgents, ChatLiteLLM and the SQLite saver cooperate inside the actual Linux image. Record both passed and pending checks so later work does not build on an assumed capability.

The result is a runnable AXIOM bootstrap/diagnostic container plus focused integration checks. A minimal Gradio diagnostic entry point provides meaningful startup/health visibility; durable chat arrives in Phase 1.

### Small implementation steps

| Step | Work and way to achieve it | Evidence to retain |
|---|---|---|
| 0.1 | Inspect the AARHA reference paths in Section 14. Select specific regression scenarios and helpers; list what will be replaced by upstream components. | Short reuse/adoption notes. |
| 0.2 | Create `pyproject.toml` and resolve the selected Python 3.12 core for the Linux image. Keep optional memory separate and Windows-MCP on Windows. Build from AXIOM's generated lock. | Lock, base-image identity and actual Linux interpreter/package versions. |
| 0.3 | Add non-secret configuration, explicit runtime secret lookup and the persistent data path. Keep optional servers disabled; document configured project-mount and host-service mappings. | Configuration smoke check without printing secrets. |
| 0.4 | Add `Dockerfile`, `compose.yaml` and `.dockerignore`. Run as a non-root application user, pass explicit runtime secrets, mount persistent data and publish only the host-loopback UI port. Use a real bootstrap/diagnostic entry point. | `docker compose config --quiet`, image build, startup and HTTP/process-health result without a paid model call. |
| 0.5 | Verify actual imports, SQLite FTS5 and saver setup/close inside the application image. Verify the official store import before Phase 5 depends on it; isolate test databases from live data. | Container import/setup results, including platform/native failures. |
| 0.6 | Exercise maintained model conversion with offline fixtures: native tool lists, tool-result IDs, reasoning metadata, streamed argument chunks, malformed/truncated output and cancellation. | Focused protocol tests; distinguish serialization checks from real API behaviour. |
| 0.7 | Use a tiny fake-model SDK graph with a harmless tool and temporary SQLite saver. Pause, close resources, reconstruct and resume using the same thread. | Persist/restart/interrupt test using the actual SDK and saver. |
| 0.8 | Test stop/start, graceful termination and container/image recreation while retaining the same volume. Write/read a test checkpoint across replacement, verify volume permissions, and test an explicit fixture project mount. | Durable checkpoint/data survives replacement; no secret/source data is baked into the image. |
| 0.9 | Document Windows-host MCP reachability, project-path mapping and the later trusted Docker-control seam. Add sidecar Compose services only when their phases implement them. | Clear host/container boundaries and pending integration gates; no pretend Windows desktop capability in Linux. |
| 0.10 | When real-provider testing is undertaken under the applicable session authorization and configured credentials, exercise streamed response, tool loop, second turn and checkpoint replay for the selected models. Inspect usage and errors. | Sanitized live result; otherwise explicitly `not run`. |
| 0.11 | Record exact adopted APIs, pins, known limitations and unresolved gates. Retain useful fixture tests; move the single proven factory seam into the later runtime. | Compatibility note with `passed / failed / not run`. |

Offline progress may continue while a live gate is pending, but provider acceptance cannot be marked passed. A failed seam should produce the smallest focused adapter/configuration change.

### Initial files to add

```text
pyproject.toml                         # Package metadata, selected dependencies, extras and test configuration.
uv.lock                                # Resolver-generated AXIOM lock; never copied from AARHA.
.python-version                        # Selects the Python 3.12 interpreter for local development.
README.md                              # Supported launch, diagnostics and development commands.
.env.example                           # Placeholder secrets and telemetry defaults; contains no real credentials.
.gitignore                             # Excludes secrets, local environments, caches and generated runtime data.
.dockerignore                          # Excludes secrets, local environments, runtime data and unrelated files from builds.
Dockerfile                             # Locked Python application image, non-root execution and real launch command.
compose.yaml                           # AXIOM service, persistent data volume, host-loopback port and health/lifecycle settings.
config.toml                            # Non-secret defaults, model choices and initially disabled MCP records.
src/axiom/__init__.py                   # Package identity; importing it starts no resources.
src/axiom/__main__.py                   # Supported bootstrap launch entry, extended into the full app in Phase 1.
src/axiom/app.py                        # Minimal diagnostic Gradio startup/lifespan; Phase 1 adds durable chat.
src/axiom/config.py                     # Validates configuration and resolves paths/environment references.
src/axiom/models.py                     # Constructs the native ChatLiteLLM model from validated settings.
src/axiom/diagnostics.py                # Local import, SQLite FTS5 and data-path probes; exposes no secret values.
tests/conftest.py                       # Temporary data directories and small deterministic fixtures.
tests/test_bootstrap.py                 # Configuration, model construction, HTTP health and real fixture-mount checks.
tests/test_model_protocol.py            # Native tool/message/reasoning conversion and streaming cases.
tests/test_sdk_integration.py           # Actual SDK/saver pause, close, reconstruct and resume checks.
tests/test_live_provider.py             # Explicitly opt-in Flash/Pro stream, tool and restarted-thread acceptance.
tests/persistence_probe.py              # Fake-model SDK checkpoint write/read across actual container replacement.
tests/fixtures/mounted-project.txt      # Harmless project-mount acceptance input.
docs/compatibility.md                   # Adopted versions, verified interfaces and pending live gates.
docs/container-setup.md                 # Build/start/logs/stop/recreate, data retention and host/container mappings.
```

### Coding guidance

- Refer to AARHA codebase wherever needed: provider fixtures and native smoke scenarios are especially valuable. Do not port tests that require obsolete one-tool-call rejection.
- Revalidate model IDs, capabilities and provider options. Do not convert the research date's advertised context/output capacities into fixed application limits.
- Use ChatLiteLLM's native integration. Source inspection of a converter does not prove a real paid round trip.
- Mock the provider boundary for deterministic cases; keep actual SQLite/SDK integration where those behaviours are under test.
- Use context managers for saver/client resources. Propagate `asyncio.CancelledError`; do not turn it into an ordinary successful tool result.
- Generate the lock with the chosen package tool. Do not hand-edit a pretend resolved dependency set.
- The initial environment should not include every optional voice, cloud sandbox, graph database or Windows sidecar dependency.
- Maintain the image/Compose configuration with every later dependency or launch change. Tests run inside the image with isolated temporary data; do not start a second writer against the live volume.
- Keep real credentials out of build arguments, layers and logs. A health probe checks application liveness/readiness at its current phase, without invoking a paid API or claiming disconnected tools are ready.
- Use an exec-form launch command and appropriate init/signal handling. Test non-root ownership of new/existing volumes and shutdown of SQLite resources.
- Ordinary container replacement retains the named data volume. Document volume removal separately; never use `docker compose down -v` as the normal restart/update procedure.

### Exit gate

Compose configuration validates; the AXIOM image builds, starts, reports its current health and shuts down cleanly. Data/checkpoints survive container recreation on the retained volume. Linux imports and deterministic protocol/SDK checks pass. Every required live-provider check is actually passed or visibly pending. The evidence identifies the image/dependency set, supported launch path and host/container boundaries.

## 7. Phase 1 — durable project chat

**UI refinement — 8 November 2026:** the `#7A1C1C` workspace, project/chat sidebars, optional Activity inspection and separate native collapsible reasoning/work trace are implemented. [UI decisions](docs/ui-decisions.md) distinguish agreed behavior and coded regression evidence from [manual checks assigned to the user](docs/ui-manual-checks.md). No new paid provider acceptance is claimed for this refinement.

**Implementation update — 7 November 2026:** implemented against the [Phase 1 design](docs/phase-1-design.md). Final suites: Windows `61 passed, 3 skipped`; Linux container `60 passed, 4 skipped`. Live provider gates passed separately for Flash and Pro. Actual Gradio browser checks passed project/chat creation, a real Flash turn, reopening the same sources/thread after container replacement and Pro continuation recalling the earlier decision. Stop/Resume, serialized queues, independent chats, both crash gaps, configuration compatibility, native malformed/truncated output and compaction receipt retention passed actual SDK/SQLite fixtures. Skips and limits are recorded in [compatibility evidence](docs/compatibility.md#phase-1-status--7-november-2026). Text-only input and SDK scratch are the current capability; later file access, approvals and integrations retain their owning phases.

### Why this phase exists

Every later capability needs an accountable run, selected project and durable source history. Adding these identities after tools or automatic memory would require unreliable reconstruction and repeated rewiring.

This phase creates the first usable vertical slice: submit, stream, persist, reconnect and continue.

### Changes, functionality and improvement

Add a small Gradio application, one directly checkpointed DeepAgents factory, app-owned run tasks and exact message/outcome storage. Capture model selection now so later approval, delegation, extraction and checks can use the same recorded context.

The user gains durable project chat, Flash/Pro selection between completed turns, Stop and truthful restart recovery.

### Small implementation steps

| Step | Work and way to achieve it | Observable result |
|---|---|---|
| 1.1 | Define minimal project/chat/thread/run/source records from Section 4. Store project identity separately from display name/root. Add AXIOM-owned schema setup and small versioned migrations. | Reopening preserves identity; similarly named projects stay separate. |
| 1.2 | Implement durable submission. Allocate or reuse a submission identity, persist the user source and immutable run selection in one application transaction, then invoke. | Duplicate UI delivery does not create two runs/messages. |
| 1.3 | Build the single agent factory using the native model and official saver. Keep topology stable across normal continuation and resume. Use SDK scratch for internal work. | Consecutive turns continue one intended execution thread. |
| 1.4 | Add per-thread invocation ownership and application-owned task references. Initially queue new same-chat messages; make paused-review handling explicit. | A second submit cannot become a concurrent checkpoint writer. |
| 1.5 | Project the selected SDK streaming surface into a small UI stream. Persist final message, actual outcome and unfinished work before terminal delivery. | Completion is durable; interrupted status and known effects recover. Unfinished streamed text need not survive unless partial-stream storage is deliberately added. |
| 1.6 | Extend the bootstrap Gradio app with chat, selectors, Stop and status/usage. Listen on the container interface, publish only host loopback, disable sharing/analytics/Gradio MCP-server exposure, and reconstruct from durable IDs/state. | Reconnect observes the same run instead of creating another one. |
| 1.7 | Propagate Stop to the task/stream; clean up iterators and record known effects. On startup reconcile interrupted run rows with checkpoints and durable results. | Cancelled/failed work is not reported completed or silently discarded. |
| 1.8 | Prove model switching between completed turns. Capture reasoning options and model capabilities. Handle incompatible image/metadata history explicitly through supported conversion or a new recorded execution thread. | A dropdown change never mutates an already-running run. |
| 1.9 | Store enough configuration/skill/prompt/schema identity to detect incompatible resume after upgrades. Detect a second writer instance for the same data directory. | An old pending run is not silently resumed through incompatible setup. |

### Initial files to add

```text
src/axiom/records.py                    # Small application records; no copy of the SDK AgentState.
src/axiom/storage.py                    # AXIOM schema, projects/chats/runs, exact sources and observed outcomes.
src/axiom/runtime.py                    # One agent factory, task ownership, submission, stream, cancel and resume.
tests/test_runtime.py                  # Duplicate submit, per-thread ownership, cancellation and recovery.
tests/test_storage.py                  # Identity, migrations, exact source persistence and idempotent finalization.
tests/test_app.py                      # Gradio request processing, reconnect, callback scope and stale-response guards.
docs/phase-1-design.md                 # Implementation sequence, ownership and recovery decisions.
README.md                              # Actual setup, local launch, data location and current feature status.
```

**Extend:** `__main__.py`/`app.py` from bootstrap into the supported composition root and Gradio chat; `config.py`, `models.py`, `Dockerfile`/`compose.yaml` and the Phase 0 tests. Update `docs/compatibility.md` with the first real vertical-slice evidence.

### Coding guidance

- Refer to AARHA codebase wherever needed: session continuity and durable checkpoint scenarios are useful. Keep AXIOM's lifecycle small instead of copying `SessionManager` and its full dependency graph.
- Construct resources through `app.py`. Avoid circular imports where storage or models reach into Gradio or construct the runtime.
- Gradio `gr.State` holds temporary selections/display state. It is not restart persistence. Its cancellation setting alone does not guarantee stopping an already-running ordinary function.
- In Compose, listen on `0.0.0.0` inside the container and publish the configured port on host `127.0.0.1`. A deliberate native host run listens on `127.0.0.1` directly. Keep `share=False`, analytics disabled and the pinned equivalent of `mcp_server=False`.
- Keep native provider messages/metadata intact in SDK continuation. Store useful canonical source content separately for history; do not reduce tool messages to assistant prose.
- Use database uniqueness for submission/finalization identities as well as in-memory ownership. Reconnection must remain safe after a process restart.
- Keep final message, terminal outcome and eventual extraction-pending source revision consistent in AXIOM's transaction. The background extractor is added later.
- Store UTC timestamps and render local times appropriately. Keep a reliable per-chat order separate from timestamp comparisons.
- One source archive should remain authoritative for exact messages. Do not introduce parallel transcript files as another mutable source of truth.

### Exit gate

- Real chat streams through the selected provider; its outstanding protocol gates are resolved before claiming provider acceptance.
- Restart reopens the same chat/project, exact sources and compatible SDK continuation.
- Stop reaches the app-owned task. A terminated process leaves truthful interrupted work for reconciliation.
- Duplicate submits/finalization events are idempotent.
- Crash after durable submission but before the first checkpoint, and crash after SDK completion but before application finalization, recover without duplicate user sources, repeated completed tools or a lost durable final result.
- Same-thread writes are serialized; independent chats can progress independently subject to shared-resource constraints.
- Flash/Pro switching preserves supported history; incompatible image/metadata cases are explicit.

### Refer to AARHA

[Native SDK seam](../aarha_local/src/aarha/coordinator/node.py), [native provider](../aarha_local/src/aarha/providers/native_chat.py), [session manager](../aarha_local/src/aarha/daemon/session_manager.py), [session continuity tests](../aarha_local/tests/integration/test_session_continuity.py), [durable checkpoint tests](../aarha_local/tests/integration/test_durable_checkpoints.py).

## 8. Phase 2 — project files, ordinary saves and approvals

### Phase 2 start commands

From the AXIOM directory, start the Windows connector in PowerShell and keep that terminal open:

```powershell
uv run python -m axiom.windows_connector
```

From the same directory in a second PowerShell terminal, build and start AXIOM:

```powershell
docker compose -f compose.yaml -f compose.projects.example.yaml up -d --build --wait axiom
```

**Completed — 10 November 2026.** The user confirmed that the Windows folder-picker workflow works and marked Phase 2 complete. Phase 2 includes guarded SDK file access, native approve/edit/reject controls, save and readback evidence, and durable project references. See the [Phase 2 handoff](docs/phase-2-design.md) and [Windows connector setup](docs/react-workspace.md#choose-a-project-folder).

### Why this phase exists

A simple save should establish the real execution path before coding and desktop tools make it broader. This is also where the recorded SafePaw failure becomes an acceptance scenario.

The phase joins scope, retained task context, actual SDK review, writing, readback and reference binding in one understandable workflow.

### Changes, functionality and improvement

Connect selected project roots through SDK filesystem backends. Add application-specific effect/reference evidence and actual pending-action controls. Preserve unfinished draft/destination/reference intent across retries.

The user can discuss a document, save it, retry an interrupted save, read it back and select it as a governing project reference. Discussion-only work remains in chat.

### Small implementation steps

| Step | Work and way to achieve it | Observable result |
|---|---|---|
| 2.1 | Bind a project UUID to an explicitly configured Windows-host root and its Linux container mount path. Initial selection uses declared project mounts; adding a root updates mount configuration/recreates the service. Record binding revisions/identity. | A selection is durable; entering an arbitrary Windows path cannot expose it inside the container. |
| 2.2 | Compose scratch and real project backends. Use stable `/project/` mapping; internal SDK offloaded content stays outside project files. Persist mappings required on resume. | A file operation has an unambiguous actual destination. |
| 2.3 | Translate the selected discussion/read-only/edit/review mode into available tools and tested SDK filesystem permissions. Validate rule order and unmatched behaviour for the pinned SDK. | Forbidden writes are refused at the supported boundary. |
| 2.4 | Use upstream read/write/edit/search tools. Observe real operations through supported backend/tool hooks and perform readback for claimed effects. Add only narrow reference-binding/apply operations that upstream does not supply. | A saved-file result identifies actual path/content revision. |
| 2.5 | Configure SDK conditional interrupts where review is selected. Render its actual pending calls and bind the decision to run/thread/interrupt identity and expected pending state. | Approve/edit/reject resumes the correct recorded action. |
| 2.6 | Retain an unfinished document's destination, draft/artifact reference and requested binding in minimal task context. A short follow-up continues that work; completed work is not revived as pending. | “Retry the previous step” continues the intended save. |
| 2.7 | After successful readback, update the project-reference binding with an expected revision and source identity. If writing succeeded but binding failed, report the partial result and finish binding after verifying the file. | No false all-or-nothing claim and no unnecessary overwrite on retry. |
| 2.8 | Reconcile restart/cancellation around write, readback and binding. Inspect current target bytes/identity before repeating an uncertain effect. | The system distinguishes saved, verified, bound, failed and unknown. |
| 2.9 | Exercise actual follow-up language, stale/duplicate approvals, existing-file collisions, path/junction cases and readback failures. | SafePaw behaviour is established end to end, not only through scripted tool selection. |

### Initial files to add

```text
src/axiom/workspace.py                  # Root/backend mapping, narrow effect evidence, readback and reference binding.
skills/project-work/SKILL.md            # Real project/file workflow, discussion-only adherence and evidence expectations.
tests/test_documents_and_coding.py      # Starts with ordinary save/retry/reference cases; coding cases arrive in Phase 6.
tests/test_tool_lifecycle.py            # Real interrupts, stale decisions, restart and cancellation around effects.
```

**Extend:** `app.py` for the pending-action view/artifacts; `runtime.py` for SDK resume and retained unfinished work; `storage.py`/`records.py` for operations/reference revisions; `config.py` for selected access. Keep a dedicated UI module optional until `app.py` has a real independent presentation responsibility to split.

### Coding guidance

- Refer to AARHA codebase wherever needed: preserve path identity, freshness, readback, partial-effect and binding-recovery lessons. The whole grant/node/deadline framework is not needed.
- AARHA's Win32 handle guard cannot run unchanged inside Linux. Test actual Docker Desktop mount, case/link/root-identity and replacement behaviour. If a required guarantee needs Windows-native primitives, keep that narrow operation on the Windows-host capability path and verify it separately.
- Check the pinned SDK permission semantics. Current documentation describes first-match rules and default allowance for unmatched operations. A deliberately restricted filesystem policy needs a correctly ordered fallback deny and explicit allowance for intended scratch/skill paths.
- SDK filesystem permissions apply to its filesystem tools. Enforce selected scope independently for custom tools; withhold mixed-capability host shell/MCP tools when enforcing discussion/read-only mode.
- Use SDK HITL instead of a second permission queue. Resume using captured model/access/configuration; changing a dropdown cannot change a pending run.
- Recheck current revocation and project/target binding before an effect resumes. A captured run selection describes the original request; it cannot override a later explicit access revocation.
- Historical “waiting” text is superseded by the actual graph interrupt and operation status. The UI should show current state; it must not infer pending work from assistant prose.
- A final answer can truthfully report incomplete work. It cannot establish a requested save. Record useful effects from tool/backend execution and readback; do not build a generic completion-classifier model call.
- Reference content is project data. Binding a file does not turn every line into a trusted system instruction.
- Preserve actual bytes/encoding where needed. Test UTF-8/BOM, newlines and relevant Windows path behaviour without copying arbitrary old file-size caps.
- Ordinary document saves need no generated-code sandbox or coding verifier. The default application itself requires the maintained Compose runtime.
- Discussion-only means no project/external mutations. Normal local archive/checkpoint persistence and internal SDK scratch are separate application bookkeeping. Artifact downloads expose selected artifacts, not the entire data directory.

### Exit gate

The exact “discuss only”, “save this as safePaw.md”, “retry the previous step”, “save the file” and “use it as the reference” scenarios work under the selected policy. File existence, readback and binding provide evidence. Duplicate/stale reviews cannot execute another action. Restart after a write reconciles the real target.

### Refer to AARHA

[Document save/binding](../aarha_local/src/aarha/brain/nodes/save_document.py), [retained project context](../aarha_local/src/aarha/brain/project_context.py), [project binding persistence](../aarha_local/src/aarha/persistence/project_repository.py), [Windows guard](../aarha_local/src/aarha/workspace/guard.py), [effects/readback](../aarha_local/src/aarha/workspace/effects.py), [document integration tests](../aarha_local/tests/integration/test_project_documents.py), [document resume tests](../aarha_local/tests/unit/brain/test_coordinator_document_resume.py), [workspace effects tests](../aarha_local/tests/integration/test_workspace_effects.py), [recorded SafePaw diagnosis](../aarha_local/tmp/phase10c-md-audit-20261103/findings.md).

## 9. Phase 3 — exact project history and source lifecycle

**Status (6 December 2026): COMPLETE and tested.** Exact project history and its source lifecycle are in place and accepted as the foundation for Phase 5 derived memory.

### Why this phase exists

AXIOM needs dependable access to what was actually said and done before an extractor creates convenient summaries. Exact sources also make acceptance, corrections and later deletion enforceable.

The archive already exists from Phase 1. This phase makes it discoverable and establishes source lifecycle rules.

### Changes, functionality and improvement

Add FTS5-backed search, paged exact reads and chronological timeline tools. Bind access to the selected project/chat. Include useful file/effect/check sources without treating all raw tool payloads as long-term knowledge.

The user can recover an earlier choice after unrelated turns and across chats in the same project. Editing/deleting a source prevents stale reads and prepares the ground for safe background extraction.

### Small implementation steps

| Step | Work and way to achieve it | Observable result |
|---|---|---|
| 3.1 | Add FTS tables/index maintenance for AXIOM-owned exact sources. Backfill the Phase 1 archive through a resumable application migration when necessary. | Early conversations become searchable without regeneration. |
| 3.2 | Implement search, exact read and timeline functions with explicit paging and stable source IDs. Treat search as discovery, then fetch exact evidence. | Results cite actual source content and useful ordering/status. |
| 3.3 | Bind tool closures/context to runtime scope. Recheck scope for search, direct source IDs and page cursors. Keep projectless chats separate. | Guessed IDs/cursors cannot expose another project's records. |
| 3.4 | Add a small current briefing from selected project identity, known unfinished work and current actual outcomes. Expose older history as optional tools to the main agent and supported delegated work. | Greetings need no mandatory history lookup; project work can retrieve context as needed. |
| 3.5 | Define source edits/deletion and explicit corrections/supersession. Keep historical exact messages distinct from current knowledge. Record correction relations and a project invalidation epoch even when the old message's bytes stay unchanged; update source rows and FTS consistently when those rows actually change. | An appended semantic correction supersedes old meaning without pretending the historical source was edited. |
| 3.6 | Invalidate affected active/paused contexts and request cancellation/drain where needed. Check the captured invalidation epoch before further model/tool continuation and finalization; reject late stale content while retaining actual effect evidence. Rebuild through supported APIs or a new recorded thread, deliberately reconciling pending actions. | Both live and resumed work respect deletion/correction; a context transition does not approve an action. |
| 3.7 | Add retrieval validation hooks for source-backed records, ready for Phase 5. Distinguish proposal text, user acceptance and observed outcomes in responses. | PostgreSQL proposed and SQLite accepted remain different facts. |
| 3.8 | Run long/cross-chat, wrong-project, multilingual, missing-source, correction and deletion fixtures; measure retrieval latency and source-correct answers. | Scope/citation quality is measured, not inferred from a search hit. |

### Initial files to add

```text
src/axiom/memory.py                     # Scoped exact search/read/timeline and source validation; LangMem is not required.
tests/test_project_continuity.py        # Long-turn/cross-chat recall, source status, scope and correction/deletion cases.
tests/fixtures/project_history.json     # Small synthetic proposal/acceptance/failure/correction conversation.
```

**Extend:** `storage.py` for FTS/source lifecycle and any backfill; `runtime.py` for optional history tools, compact briefing and context rebuilding; `records.py` only for needed source lifecycle fields; project skill for actual retrieval tools.

### Coding guidance

- Refer to AARHA codebase wherever needed: its history isolation, source-refresh and unavailable-source scenarios carry valuable behaviour. Replace coupled archive/graph/role machinery with scoped queries over AXIOM's own tables.
- A source ID is not authorization. Enforce scope again on exact reads, including reads after a cached search result.
- Keep a user correction distinct from silently rewriting the historical conversation. If source editing is supported, retain a revision or tombstone sufficient to invalidate copied evidence.
- Expose the correction/supersession path through a small source-backed operation/UI as appropriate. The main agent can use it for the user's current correction; test natural correction wording instead of adding another classifier/router. An unrelated appended message advances the archive without invalidating every prior source.
- File-backed evidence must resolve the identified revision. Keep a digest and managed revision content/reference for retained sources; report an unavailable old source rather than substituting the current file.
- Avoid triggers against private saver/store tables. FTS synchronization may use AXIOM-owned triggers or explicit writes against AXIOM-owned source tables.
- FTS5 tokenization is not semantic understanding. Test actual expected project queries, punctuation/code identifiers and relevant languages; keep exact/timeline access available.
- Source-backed accepted decisions require user evidence; “implemented” or “verified” require operation/check evidence. Search ranking or extractor confidence does not establish either.
- Deletion through search is only one layer. Check exact reads, cached tool evidence, resumed checkpoints, offloaded files and later extraction replay.
- This phase must pass with LangMem and embeddings disabled.

### Exit gate

After at least 30 unrelated turns, AXIOM retrieves the exact accepted SQLite choice and its user source. A second chat in that project can retrieve it; another project cannot. Corrections/deletion take precedence immediately, and a resumed context cannot revive invalidated evidence.

### Refer to AARHA

[Scoped history](../aarha_local/src/aarha/memory/history.py), [context responsibilities](../aarha_local/src/aarha/memory/context.py), [conversation context](../aarha_local/src/aarha/memory/conversation_context.py), [shared history tests](../aarha_local/tests/integration/test_shared_project_history.py), [history model-access tests](../aarha_local/tests/unit/brain/test_history_model_access.py).

## 10. Phase 4 — MCP, browser and desktop capabilities

**Status (6 December 2026): COMPLETE and tested.** Phase 4A delivered MCP discovery/lifecycle and Playwright browser observation and interaction; 4B connected Windows MCP with desktop observation, controlled input, ownership/recovery, and the full configured Windows tool catalog; 4C added the selected search, scraping, news, weather, read-only Gmail/Calendar, and DeepAgents research skills. The implementation history, test notes, setup commands, and user-run live acceptance records are in [Phase 4 implementation and acceptance](docs/Phase-4_initial_discussion.md).

### Why this phase exists

External tools have their own connection lifetime, schemas, errors and shared resources. Connecting many servers before establishing those facts would reproduce AARHA's catalog and routing complexity.

This phase connects capabilities through one maintained tool surface, then accepts each real sidecar separately.

### Changes, functionality and improvement

Add a narrow MCP lifecycle module. Connect Playwright for browser work, Windows-MCP for desktop work and selected domain tools when available. Expose only configured, user-enabled capabilities and preserve their useful results/artifacts.

The model can perform connected tasks through its existing reasoning loop. AXIOM can distinguish a tool failure, unavailable server and uncertain external effect.

### Small implementation steps

| Step | Work and way to achieve it | Observable result |
|---|---|---|
| 4.1 | Define validated connection records: ID, command/URL, arguments, working directory, environment references and enabled state. Use actual discovered names/schemas. | One non-secret connection configuration supplies the enabled tool surface. |
| 4.2 | Add `langchain.mcp.MCPAdapter` and the supported FastMCP connection grouping for the pinned releases. Test one harmless in-process server, then a real stdio fixture. | Discovery, invocation and shutdown work without an AARHA gateway import. |
| 4.3 | Assign connection/session ownership. Keep contexts open across related stateful calls; decide which app/run scope owns each browser session and who can resume it. | Consecutive calls use the intended state instead of starting a fresh browser. |
| 4.4 | Preserve model-readable content, structured results, error status and artifact references. Namespace tools through the maintained integration; detect schema changes relevant to pending runs. | The model and UI receive useful evidence without competing schema copies. |
| 4.5 | Apply the selected task/access policy to available external tools and SDK review. Do not rely on a server's read-only annotation to constrain a mixed host shell. | Discussion/read-only mode cannot acquire hidden mutating capabilities. |
| 4.6 | Pin and launch Playwright MCP with its own supported Node environment and dedicated profile. Give a profile an explicit owner; isolate sessions or serialize intended sharing. | Two chats do not accidentally operate the same browser/profile concurrently. |
| 4.7 | Exercise navigate, inspect, interact, screenshot and relevant assertions. Re-observe target identity after pause/reconnect. Route screenshots only to a model that can consume them. | Browser work is stateful and model-capability compatible. |
| 4.8 | Pin Windows-MCP on the Windows host and connect through a configured reachable MCP URL/transport. Verify listener binding, access controls and actual container-to-host handshake. Set telemetry defaults and serialize foreground effects with target/focus rechecks. | Linux never pretends its stdio subprocess can control the signed-in Windows desktop. |
| 4.9 | Connect useful search/clock/weather or preparation handlers individually. Prefer an already connected maintained operation; adapt a narrow AARHA handler only for a real gap. | Only genuinely connected operations are advertised. |
| 4.10 | Test child-process death, shutdown during a call, reconnect, partial results and action/result gaps. Re-observe a possibly completed external effect before retrying. | Core chat stays usable when an optional sidecar is unavailable. |

### Initial files to add

```text
src/axiom/mcp.py                        # Maintained adapter/group setup, discovery, session ownership and shutdown.
tests/fixtures/mcp_test_server.py       # Harmless real protocol fixture with state/failure cases.
tests/test_mcp_integration.py           # Stateful calls, tool output, disconnect, cancellation and cleanup.
tests/test_browser_desktop.py           # Opt-in real sidecar/session/target acceptance; offline fixtures where useful.
```

**Extend:** `config.toml`/`config.py` for server settings; `app.py` for capability status/artifacts; `runtime.py` for enabled tools, review and resource ownership; `test_tool_lifecycle.py` for mixed-tool policy and uncertain effects. Add `langchain[mcp]`/FastMCP to `pyproject.toml` and regenerate `uv.lock` if not already resolved in Phase 0. Record exact sidecar versions/commands in configuration and compatibility evidence.

**Conditional additions:** a small `domain.py` or `desktop.py` only if adapted domain handlers or shared-desktop coordination acquire a real independent responsibility. Keep them ordinary modules, not a second framework. Reproducible sidecar commands/pins can live in configuration and documented setup before a separate packaging file is needed.

### Coding guidance

- Refer to AARHA codebase wherever needed: use connection/cancellation/dead-subprocess tests and useful domain functions. Replace its catalog, gateway and injected policy envelopes with the selected maintained integration.
- The current integration lives in `langchain.mcp`; the older `langchain-mcp-adapters` repository is archived. Verify installed signatures and keep beta API use confined to `mcp.py`.
- Separate environment/processes isolate dependencies and lifecycle. They do not confine Windows host tools to the selected project.
- Do not inherit every parent secret into sidecars. Supply the required system/environment values and explicit credential references for that connection; redact diagnostics.
- Persistent browser state needs ownership even across completed runs. One persistent profile cannot be opened concurrently by independent browser instances.
- A browser Compose sidecar uses a service URL and owned profile volume. For Windows-host endpoints, verify `host.docker.internal` and the actual listener/firewall configuration; container `localhost` is not the Windows host. Record separate browser-reachable and host-preview addresses where needed.
- A paused approval is not proof that its browser target stayed unchanged. Re-observe after waiting and after reconnection.
- On disconnect after an effect, “unknown” is a useful outcome. Do not transparently retry a send, submit or desktop effect as if it were an ordinary read.
- Images are input evidence with model-specific compatibility. Prefer structured observations when appropriate, and make an unsupported visual check explicit.
- Use operation-appropriate transport timeouts and cancellation. Do not copy a blanket short model/task deadline.
- An email/calendar preparation helper returns a draft. Implementing a real commit operation is separate work; the existing draft helper must not be relabelled as sending/creation.

### Exit gate

The configured sidecars negotiate and execute actual calls. Browser state persists across related calls, profile ownership is clear, desktop foreground effects are coordinated, and restart/reconnect rechecks targets. Unavailable/failed/unknown results are distinct. Optional sidecar failures leave unrelated accepted features usable.

### Refer to AARHA

[MCP lifecycle](../aarha_local/src/aarha/tool_gateway/mcp_client.py), [MCP gateway tests](../aarha_local/tests/integration/test_mcp_gateway.py), [domain handlers](../aarha_local/src/aarha/tool_server/tools/domain.py), [domain HTTP support](../aarha_local/src/aarha/tool_server/tools/domain_http.py), [domain tool tests](../aarha_local/tests/unit/tool_server/test_domain_tools.py), [domain MCP tests](../aarha_local/tests/integration/test_domain_mcp.py).

## 11. Phase 5 — source-backed derived memory

**Status (15 December 2026): Complete and verified.** See [Phase 5 implementation](docs/phase-5-implementation.md) for shipped modules, live multi-chat hardening, and verification evidence.

### Why this phase exists

Exact history is trustworthy evidence, but repeated project work also benefits from a small current collection of accepted decisions, preferences and known outcomes. Extraction must preserve those meanings and survive asynchronous publication.

This phase adds convenience over the exact archive. It must not become a condition for delivering an already-completed reply.

### Changes, functionality and improvement

Connect LangMem's functional extractor and official `AsyncSqliteStore`. Add one application commit function, per-project publication ownership and durable extraction progress.

The user gains concise source-backed knowledge across project chats, with proposal/acceptance/correction status and visible pending extraction. Exact retrieval remains available during failure or catch-up.

### Small implementation steps

| Step | Work and way to achieve it | Observable result |
|---|---|---|
| 5.1 | Define a compact knowledge schema: logical record ID, kind/content/status, source IDs/revisions, supersession and creation information. Begin with runtime-controlled project namespaces; apply the separate shared-user rules below when enabling user-wide preferences. | Proposed, accepted, rejected and superseded have explicit meaning and scope. |
| 5.2 | Set up the official store using the pinned package. Verify close/cancel/reopen behaviour together with the saver and application connections. | No custom LangGraph store adapter or extra database service. |
| 5.3 | Build a pure extraction boundary around `create_memory_manager`. Supply exact source text, actual outcome projections and relevant existing records. Test fixture candidates before live semantic quality. | The extractor proposes changes and has no direct publication authority. |
| 5.4 | Add one source-aware commit function. Validate scope, source existence/revision, acceptance attribution and outcome evidence. Reject stale or unsupported candidates. | An assistant proposal cannot become a user-accepted fact without evidence. |
| 5.5 | Add durable per-project pending source range/progress with one in-flight extraction batch per project. Capture model/options, prompt/schema version, source revisions, invalidation epoch and current knowledge-publication baseline when it starts. Run the model outside write locks/SQL transactions. | Dropdown changes cannot mutate an in-flight extraction; reverse-finishing batches cannot overwrite newer knowledge. |
| 5.6 | Persist the exact validated candidate batch and stable IDs before its first store mutation. Serialize publication with corrections/deletion through one per-project commit owner. | Restart repeats the saved batch rather than inventing another partial batch. |
| 5.7 | Write recoverable store versions. Under the commit owner, recheck sources, invalidation epoch and publication baseline; then record batch completion, its monotonic publication sequence and cursor advancement in one short application transaction. Hide incomplete batches from normal reads. | Partial publication is pending rather than falsely complete; completion and cursor cannot diverge. |
| 5.8 | On startup discover pending ranges/batches; replay the same stable versions idempotently, invalidate obsolete batches and preserve explicit corrections/removals. | Crashes/cancellation do not duplicate accepted decisions or revive deleted sources. |
| 5.9 | Add validated knowledge retrieval/current briefing. Resolve current logical versions before source validation; page past incomplete/obsolete/invalid search hits until enough valid results or exhaustion. Fall back to exact history while cleanup is pending. | Corrected/deleted facts disappear immediately and invalid top-ranked hits do not hide valid knowledge indefinitely. |
| 5.10 | Benchmark source-correct recall, false acceptance, latency, tokens, RAM and disk. Add local semantic indexing only if the retrieval fixture shows a worthwhile need. | Embeddings remain optional and their benefit is measured. |

### A concrete publication strategy

The saver, store and application connection do not provide one combined transaction. Use a small durable batch record and stable versioned store keys:

1. Each candidate has a stable logical record ID and a batch ID.
2. The store key identifies both the logical record and batch, so retrying a batch rewrites the same version rather than creating duplicates or overwriting the prior published version.
3. An AXIOM publication record allocates a monotonic sequence per project. After store writes and final checks, publish the completion receipt, sequence and extraction cursor in one application transaction. UUIDs, wall-clock timestamps and search ranking do not determine version order.
4. Normal retrieval selects the newest completed logical version by publication sequence, then validates it. Candidate removals become versioned tombstones. A tombstoned/invalid current version suppresses that logical record; do not fall back to an older accepted version without explicit validated reinstatement.
5. A new version/supersession becomes current only through completed publication. Incomplete writes remain recoverable without replacing the prior published version.
6. Corrections/deletion advance the relevant invalidation fence immediately, even if a historical message remains readable. Retrieval suppresses affected knowledge before cleanup. Recheck that fence and the captured publication baseline before publishing a saved batch.
7. If the same batch is already completed, return its recorded disposition instead of allocating another sequence or publishing again. Later invalidation can suppress its knowledge; replay must not undo that invalidation.

This is a small source/publication boundary, not another generic job engine. If the chosen store offers a simpler proven atomic operation later, replace the workaround deliberately and preserve the same tests.

Separate the append cursor from source/knowledge invalidation. A newly appended unrelated message need not invalidate an earlier captured batch. Edits, deletion and semantic corrections that change current interpretation do. Keep one in-flight batch per project, coalesce newer input behind it, and test continuous chat so conservative checks do not starve extraction forever.

**Shared user preferences:** a shared user namespace is a separate publication target. Give it its own in-flight owner, commit lock, cursor, sequence, baseline and invalidation fence, keyed by the target namespace rather than the originating project. Separate project and user batches; do not promise a transaction across them. Promote only deliberately accepted user-wide preferences under the selected source-sharing policy, and do not expose another project's raw history through the shared record. When enabling this target, test conflicting preference updates from two projects, ordering/replay and private-source handling.

### Initial files to add

```text
tests/test_memory_recovery.py           # Batch replay, partial publication, correction/deletion and cancellation races.
tests/fixtures/memory_candidates.json   # Synthetic valid/invalid candidate batches with exact source identities.
```

**Extend:** `memory.py` for extraction/commit/validated retrieval; `storage.py` for source ranges, saved batches and completion receipts; `records.py` for the needed knowledge/progress records; `app.py`/`runtime.py` for worker lifespan and pending status; `config.py`/`pyproject.toml` for the optional memory extra, with `uv.lock` regenerated for dependency changes.

**Conditional addition:** `src/axiom/memory_worker.py` only if the coalescing/recovery loop becomes independently useful. It owns scheduling/catch-up; `memory.py` keeps extraction/commit semantics. Do not split merely to create layers.

### Coding guidance

- Refer to AARHA codebase wherever needed: saved candidates, revision fences, actual outcome projection and recovery tests are useful. Reuse their invariants without copying the encrypted LanceDB graph manager or foreground handoff.
- Use functional `create_memory_manager`. Do not also introduce a store-owning memory manager or agent tool that bypasses the commit owner.
- An exact source is necessary but does not automatically prove a candidate's meaning. Validate explicit user acceptance and measure real extraction quality, including ambiguous proposals and corrections.
- Keep the same public history/source tools usable when LangMem is disabled or broken.
- A local in-process queue is not durable. The SQLite progress/batch record supplies restart catch-up.
- Never hold an application SQL write transaction while awaiting the model or the store's separate connection. The logical per-project commit lock is different from a database transaction.
- Capture schema/prompt versions. Do not silently replay an old saved batch through a changed interpretation; migrate it or invalidate/re-extract deliberately.
- Stable IDs prevent duplication, but revision checks and serialization prevent an older extractor overwriting newer corrections.
- Embedding setup is lazy and optional. Pin model/dimensions and rebuild indexes after changes. An embedding failure must leave lexical/exact retrieval usable.
- Logical forgetting and forensic removal of bytes from WAL/backups are different promises. Claim only the implemented lifecycle and verify the relevant layer.

### Exit gate

The PostgreSQL-proposed/SQLite-accepted/failed-build fixture produces correct current knowledge with exact evidence. Extraction error does not delay chat delivery. Kill before saved batch, kill after first store write, duplicate replay, cancellation and correction/deletion during extraction recover correctly. No incomplete batch is exposed as complete, and no deleted source returns through catch-up or old context.

### Refer to AARHA

[Memory worker](../aarha_local/src/aarha/memory/worker.py), [summary validation](../aarha_local/src/aarha/memory/summarization.py), [outcome projection](../aarha_local/src/aarha/memory/session.py), [saved-candidate ledger](../aarha_local/src/aarha/persistence/distillation_job_repository.py), [canonical ingestion](../aarha_local/src/aarha/memory/ingestion.py). These are behavioural/recovery references; the official store and LangMem replace substantial implementation.

## 12. Phase 6 — candidate coding, Docker checks and application

**Status (15 December 2026): Complete and verified (Parts 6A, 6B & 6C).** Shipped and live-verified end-to-end (including full Tier-3 TypeScript/Canvas Tetris build, 16/16 unit tests, 23/23 Playwright GUI assertions, Live Sandbox Inspector streaming UI, HTTP-verified loopback preview, verified SHA-256 apply, and safe nested directory creation). See [Phase 6 implementation](docs/phase-6-implementation.md).

### Why this phase exists

Generating source text is only one part of application work. AXIOM must identify the project revision, preserve assets, run relevant checks, inspect behaviour and apply exactly the intended changes without overwriting external edits.

This phase adds coding through the existing main harness. It does not add architect/builder/reviewer graphs or another planner.

### Changes, functionality and improvement

Add a real application-managed durable candidate (`/data/candidates/<candidate_id>/`), a narrow host-side Docker check runner (`axiom.sandbox_runner`, loopback + bearer token, zero Docker socket in `axiom`), a **3-layer verification pipeline** (core build/unit checks, programmatic Playwright GUI/input test harness with virtual-clock precision, and deliberate visual/preview inspection), and freshness-checked application/readback.

The user can build or modify a project (including interactive web apps and real-time `<canvas>` games), run real compilers/tests and deterministic GUI harnesses inside isolated containers without touching the host desktop, inspect keyframe screenshots and check receipts bound to the exact candidate digest, and apply verified changes safely. An unavailable coding executor leaves chat, history, derived memory, MCP, and ordinary saves usable while the AXIOM application container remains running.

### Locked 3-layer verification and GUI automation boundaries (14 December 2026)

AXIOM separates the **LLM brain** (planning, writing code/tests, diagnosing failures, inspecting keyframe screenshots) from **fast programmatic execution hands** (inside isolated Docker containers):

| Layer | What runs | Precision & location | Key boundary |
|---|---|---|---|
| **Layer 1 · Logic & Build** | `tsc --noEmit`, `npm run build`, `vitest`, `pytest`, `ruff`, etc. | `<1 ms` / tick inside isolated check container | Runs against the verified tar-streamed `candidate_digest`; offline (`--network none`) by default unless explicit `deps` mode is selected. |
| **Layer 2 · Automated GUI & Input Harness (on-demand)** | Programmatic headless Playwright script written/run by AXIOM against the candidate build (`page.clock.install()` + `fastForward(ms)`, real keyboard/mouse/blur/viewport input, DOM/HUD/`localStorage` assertions, zero-console-error checks, `<canvas>` pixel diffs) | `1–16 ms` deterministic virtual-clock precision inside check container | **Invoked only when the project has GUI/web/interactive features to test** (CLI/backend/library projects stop at Layer 1). Produces pass/fail receipts and bounded keyframe PNG artifacts tied to `candidate_digest`. For native Python/SDL GUI apps (`pygame`), uses headless `SDL_VIDEODRIVER=dummy` + scripted events + PNG frames. |
| **Layer 3 · Visual & Exploratory Review** | Existing Playwright MCP (Phase 4A) hitting an isolated preview endpoint and/or Flash vision reviewing Layer 2 keyframe PNGs | Seconds (deliberate, human-reviewable) | Catches layout clipping, overlap, contrast, and broken assets that code assertions miss; screenshots attach to the owning chat turn with SHA-256 digests. |

**Explicitly excluded boundary — Windows-MCP & 50 ms vision loops:**
- **Do not use Windows-MCP** to drive web/game GUI tests. LLM vision-action round trips take ~1.5–5 seconds per step (incompatible with 50 ms real-time input loops), Windows UI Automation is blind to `<canvas>` internals, and physical desktop takeover blocks the user's PC and flakes on OS focus changes. Windows-MCP remains strictly for human-speed desktop workflows.
- **No raw Docker socket in `axiom`:** The host runner (`127.0.0.1:8789`, `AXIOM_SANDBOX_TOKEN`) accepts only narrow lifecycle/check operations on AXIOM-labeled containers (`io.axiom.managed=true`, `io.axiom.candidate=<id>`), enforcing `--pull never`, `--cap-drop ALL`, `--security-opt no-new-privileges=true`, `--read-only`, CPU/memory/PID caps, non-root execution, zero host mounts, and zero secret inheritance (`DEEPSEEK_API_KEY`, OAuth grants, connector tokens).

### Small implementation steps

| Step | Work and way to achieve it | Observable result |
|---|---|---|
| 6.0 | Add the narrow host-side trusted Docker runner (`axiom.sandbox_runner` on `127.0.0.1:8789`, bearer auth `AXIOM_SANDBOX_TOKEN`, reached from Compose via `host.docker.internal:8789`) exposing only preflight, create, tar-sync/exec, preview-start/stop, and owned cleanup. Keep raw daemon access out of `axiom`. | Core requests isolated checks without a Docker socket in `axiom` or fragile host bind mounts. |
| 6.1 | Create/open a real private candidate under `/data/candidates/<candidate_id>/` from the selected project scope (mount or `windows_connector`). Persist original root/identity, candidate location, base input manifest, candidate ID/revision and work mode. | Restart reconstructs the same original/candidate mapping. |
| 6.2 | Keep `/project/` mapped to original files (read-only during active candidate coding) and `/workspace/` to candidate editing via `CompositeBackend`. Restore mappings before resumed tools execute. | A path already in checkpoint history never silently changes its meaning. |
| 6.3 | Define a byte-based change manifest (`src/axiom/snapshot.py`): create, update and explicit delete; include binary assets and expected absence for new paths; exclude `.git`, `node_modules`, `.venv`, `dist`, and secret files (`.env*`, `*.key`, `*.pem`). | New files, edits, deletions and preserved image bytes are represented deterministically by SHA-256. |
| 6.4 | Let native SDK file tools edit `/workspace/`. Recompute `candidate_digest` and invalidate stale check evidence whenever candidate inputs change. | The candidate directory is the single writable source during coding. |
| 6.5 | Stream the candidate tar archive into an owned hardened Docker container and verify the transferred input manifest/digest before commands run. | The container actually contains the exact revision named in check evidence. |
| 6.6 | Execute Layer 1 build/unit commands (`tsc`, `vitest`, `pytest`, `npm run build`); capture exit status, bounded stdout/stderr, durations and environment identity. Make `offline` vs `deps` network mode explicit. | Checks run the project's real toolchain with zero leaked credentials or arbitrary language whitelists. |
| 6.7 | Inspect tracked source changes caused by commands (e.g., formatters/generators). Export/reconcile them into `/data/candidates/<candidate_id>/`, compute the settled revision, and require checks against that settled digest before apply. | A check receipt for older bytes is never stamped onto modified source. |
| 6.8 | Implement Layer 2 + Layer 3 GUI verification: run programmatic headless Playwright scripts (with `page.clock`, keyboard/mouse/blur input, console/page-error checks, `<canvas>` pixel diffs, and keyframe PNG export) inside the check container, plus an optional loopback/internal preview route for deliberate Playwright MCP / Flash visual inspection tied to `candidate_digest`. | Interactive web apps and `<canvas>` games (such as Tetris) are verified end-to-end at millisecond precision without Windows-MCP or host desktop contention. |
| 6.9 | Freeze the complete checked candidate/change set for application. Preflight original root/identity, unmodified relevant baseline inputs, target preconditions and expected absence of new paths. | External host edits, deletions and new-file collisions block unsafe overwrite and require reconciliation/rechecks. |
| 6.10 | Apply identified creates/updates/deletes through the existing `Workspace` boundary (honouring `review` HITL when configured). Recheck preconditions at each effect, record per-path progress and read back bytes/absence. Compare the resulting relevant manifest with the checked candidate revision. | Applied host files match the checked candidate; partial effects remain honest and visible. |
| 6.11 | Recover after failures between application and recording/readback. Inspect each uncertain target before continuation. Clean up only containers/candidates carrying verified AXIOM ownership labels. | Restart never blindly reapplies an unknown write or deletes unrelated containers/files. |
| 6.12 | Run real small-project acceptance: a coding fixture (binary asset + explicit delete + source-mutating command + host-edit collision + partial apply) AND a web/canvas GUI fixture (TypeScript build + Playwright `page.clock` input/canvas test + keyframe screenshot). | The complete 3-layer coding + GUI verification + apply path is proven with real Docker and Chromium. |

### Concrete workspace and check rules

- **One writable source:** SDK tools edit the application-managed durable candidate outside the check container. The trusted executor receives an identified snapshot for checks; returned source changes are reconciled into that candidate.
- **Stable namespaces:** original and candidate are distinct. An ordinary document save explicitly selects its real destination; it does not inherit whichever backend coding used last.
- **Defined digest:** hash file bytes together with normalized relative paths and relevant entry types. A file's encoding, presence/absence and asset bytes matter. Keep the manifest definition stable and version it if changed.
- **Defined inputs:** include source/config/assets that influence the check. Separate dependencies/cache/build outputs so they neither disappear accidentally nor make a source digest nondeterministic.
- **Command mutations:** if a formatter, generator or test changes tracked source, reconcile and recheck the resulting revision. Keep old results as historical evidence, not current acceptance.
- **Fresh original:** check unmodified but relevant baseline inputs as well as edited targets. A host config change can invalidate a candidate even when its edited file did not change.
- **Expected absence:** a file created externally at a new candidate destination is a collision. Preserve it and reconcile; do not treat “new in candidate” as permission to overwrite.
- **Explicit deletion:** a delete is an intended change with an expected original identity/hash. Confirm absence after application. Never infer deletion from an accidental transfer omission.
- **Checked resulting project:** application uses the complete checked change set. Applying a subset requires constructing and checking that resulting candidate first. Final relevant-manifest comparison accompanies per-path readback.
- **Partial application:** individual writes may use supported safe replacement primitives, but a multi-file operation is not automatically atomic. Report applied paths, failed paths and uncertainty.

### Initial files to add (2-part delivery: 6A foundation + 6B runtime/GUI/apply)

**Baseline:** Phase 5 is committed to git before Phase 6 edits begin. Pre-built local check images (`docker/Dockerfile.check-python` and `docker/Dockerfile.check-web`) are included so `--pull never` and `--network none` work reproducibly.

```text
# Part 6A — Standalone Snapshot, Host Docker Runner & Check Images (zero runtime/chat impact)
docker/Dockerfile.check-python          # Pre-built local Python 3.12 + pytest + ruff check image.
docker/Dockerfile.check-web             # Pre-built local Node 22 + Playwright + Chromium check image.
src/axiom/snapshot.py                   # Deterministic byte manifests, tar pack/unpack, exclusions & digest checks.
src/axiom/sandbox_runner.py             # Narrow loopback host HTTP runner executing hardened Docker CLI calls.
src/axiom/sandbox.py                    # Async client for preflight, tar-sync/exec, keyframe collection & preview.
tests/fixtures/coding_project/          # Small synthetic project with source, test command, GUI test & real asset bytes.
tests/test_sandbox.py                   # Offline + opt-in Docker tests for manifests, runner, hardening, GUI & cleanup.

# Part 6B — Candidate Workspace, SQLite Receipts, Runtime Tools, Apply & Acceptance
# (Extends existing modules cleanly without disrupting Phases 0–5)
```

**Part 6B extends:** `records.py`/`storage.py` (additive schema migration for `axiom_candidates` and `axiom_candidate_checks`); `workspace.py` (`/workspace/` route in `CompositeBackend`, base freshness preflight, explicit delete, per-path verified apply & readback); `config.py`/`compose.yaml`/`.env.example` (`SandboxRunnerConfig` URL/token, gracefully disabled if unset); `runtime.py` (5 narrow candidate tools, review HITL on `apply_candidate`, checkpoint hash safety); `skills/project-work/SKILL.md` (coding + conditional Layer 2 GUI workflow); `tests/test_documents_and_coding.py` (end-to-end integration + recovery).

Do not create a folder full of empty sandbox providers. E2B or a fully in-container SDK backend would be a later deliberate replacement/extension with its own acceptance.

### Coding guidance

- Refer to AARHA codebase wherever needed: its Docker subprocess transport, ownership labels, deterministic snapshots, base checks and partial-effect tests provide a substantial starting point.
- Adapt helpers to AXIOM's small records/errors. Do not import AARHA's grant-bound `SandboxManager` or entire engineering contracts.
- Existing AARHA staging is primarily text patch/write logic. Byte-safe candidate transfer/application and explicit deletion need their own verified path.
- Run Docker through argument arrays without a host shell. A shell inside the intended container can execute project commands; it is not a host-shell escape.
- A container candidate path such as `/data/candidates/...` is not automatically a sibling-container bind source: Docker resolves binds on the daemon host. Use verified snapshot/byte transfer or deliberately mapped shared storage.
- Do not silently mount the Docker socket into AXIOM to make checks work. A trusted engine connector has broad authority that must be explicit, restricted at its operation interface and separately verified.
- Do not inherit model keys into generated-code containers, mount the user's home, or mount the Docker socket. Supply only selected project inputs and required execution configuration.
- Fixed `network=none` from old code is not a universal recipe: dependency installation and a reachable preview require a deliberate supported setup. Bind a published preview port to loopback and document its actual network behaviour.
- Use container ownership/identity checks before cleanup. A name match alone is not adequate ownership.
- Normalize/validate exported paths, links and entry types. Initial input-copy verification compares exact manifest membership. Post-command export allows legitimate creates/deletes within the selected transfer scope and builds a new manifest; it must not reject every newly generated source merely because it was absent initially.
- Preserve images and other binary input assets. SDK text editing does not provide general binary editing; use an appropriate explicit operation when that is genuinely required.
- Reuse the harness for edit/check/repair iteration. Keep SDK compaction and optional upstream todo support; todos remain planning records.
- Start with actual relevant project checks and browser interactions. Do not substitute an arbitrary test coverage percentage or a file-extension whitelist for acceptance.

### Exit gate

A real fixture and a useful small landing page pass checks/browser inspection through the verified executor and reachable preview route. Applied bytes/deletions match the checked candidate. External changes, collisions, binary assets and partial/crash recovery are covered. Coding-executor failure leaves chat/document functionality available in the running application container.

### Refer to AARHA

[Docker transport/lifecycle](../aarha_local/src/aarha/sandbox/docker.py), [snapshot manifests](../aarha_local/src/aarha/sandbox/snapshot.py), [existing manager capability limits](../aarha_local/src/aarha/sandbox/manager.py), [coding reference](../aarha_local/src/aarha/coordinator/coding.py), [workspace effects](../aarha_local/src/aarha/workspace/effects.py), [snapshot tests](../aarha_local/tests/unit/sandbox/test_snapshot.py), [Docker tests](../aarha_local/tests/unit/sandbox/test_docker.py), [coding freshness/recovery tests](../aarha_local/tests/unit/brain/test_coordinator_coding.py), [real Docker coding tests](../aarha_local/tests/integration/test_coordinator_coding_docker.py).

## 13. Phase 7 — daily-use acceptance and selected extensions

**Status (17 December 2026): Complete and verified.** Delivered across Parts 7A (full Gradio removal and FastAPI shell slimming), 7B (model-level image/text attachments, `/api/v1/system/status`, `#0b1114` Liquid Glass Obsidian IDE UI, single-line live agent work streaming buffer, Memory & System Inspectors), and 7C (WAL-safe `backup`/`restore` CLI, native Windows Startup Tray host, `tests/test_daily_use.py`, [operations.md](docs/operations.md), and [acceptance.md](docs/acceptance.md)).

### Why this phase exists

An individually working feature still needs usable setup, resource handling, inspection and recovery during ordinary use. This phase qualifies the accepted core and adds convenience only through the existing interfaces.

Optional adapters are selected separately. They do not delay declaring the already-accepted core usable.

### Changes, functionality and improvement

Document reproducible local setup, make capability/pending/error states understandable, measure behaviour under normal use, and accept a clean-machine-style startup/restart workflow.

Then add selected voice, startup/tray, schedule or integration features individually. Each adapter submits to or observes the same run service and uses the same identities/access/evidence.

### Small implementation steps

| Step | Work and way to achieve it | Observable result |
|---|---|---|
| 7.1 | Consolidate actual install/run/configuration instructions, data locations and sidecar prerequisites. Verify from a fresh AXIOM environment without AARHA runtime imports. | Setup can be followed without undocumented local state. |
| 7.2 | Present current model/capability status, real pending reviews, useful usage/errors, artifacts and unfinished work. Keep technical diagnostics in an appropriate panel. | Users can tell connected, working, failed, pending and unverified apart. |
| 7.3 | Exercise routine long chats, parallel chats, resource conflicts, app/tab close, Stop, process kill, sidecar loss and restart with saver/store/archive active. | Recovery and resource ownership remain consistent across the full core. |
| 7.4 | Measure first-token/final latency, source-correct recall, false acceptance/success claims, provider calls/tokens, RAM, disk and actual task completion. Fix demonstrated bottlenecks. | Improvements have recorded evidence rather than guessed benefits. |
| 7.5 | Verify schema/graph/configuration upgrade behaviour and supported backup/restore procedures. Use a consistent SQLite backup/closed-resource procedure; account for WAL and managed artifact references. | A restore does not point to missing artifacts or incompatible pending state silently. |
| 7.6 | Select one desired extension and implement it as an adapter through the existing runtime. Complete its own end-to-end acceptance before starting another. | Convenience features add capability without another run/planning authority. |

### Extension examples and implementation boundaries

| Selected extension | How to implement it | Acceptance to add |
|---|---|---|
| Voice | Transcription produces user input; speech consumes selected output. Keep voice state separate from reasoning state. | Cancel recording/playback, handle transcription errors and preserve the existing action authorization rules. |
| Startup/tray | A small host launches/stops/observes the same app process and selected loopback interface. | One data-directory owner, clear shutdown, no duplicate daemon/session state. |
| Schedules | Persist an intended trigger and submit a captured task through the run service; show its source and effective access. | Restart-safe triggering, duplicate prevention, timezone behaviour and explicit handling when review/user input is required. |
| Extra provider | Supply another native compatible model configuration and protocol fixture. | Tools, streaming, usage, metadata and checkpoint-history compatibility. |
| Email/calendar commit | Connect an actual authenticated send/create operation separately from draft preparation. | Target/account identity, applicable review, actual remote result and uncertain-outcome reconciliation. |
| Memory inspection | Present exact sources and current validated records with status/correction/deletion operations. | Scope enforcement, clear evidence, immediate invalidation and no second memory writer. |
| AARHA historical import | Use its existing read/export path and an explicit import preserving source identity/status. | Read-only source access, no live DB copying, deduplication and no promotion of old requests into current authorization. |

### Initial files to add

```text
docs/operations.md                     # Actual startup/shutdown, capability setup, data, backup and recovery procedures.
docs/acceptance.md                     # Consolidated evidence for real core workflows and remaining limitations.
tests/test_daily_use.py                # Focused mixed lifecycle/resource/restart scenarios that add coverage.
```

**Extend:** the README, existing feature tests and current modules for actual demonstrated needs.

**Create only when selected:** `src/axiom/voice.py`, `src/axiom/desktop_host.py`, `src/axiom/schedules.py` or `src/axiom/import_history.py`. Each filename represents one concrete adapter, not a promise to implement every extension.

### Coding guidance

- Refer to AARHA codebase wherever needed for host supervision, domain preparation and accepted recovery scenarios. Do not bring its React/WebSocket/Qt stack into the base application merely to obtain startup convenience.
- Do not add a second API daemon unless a demonstrated consumer needs that boundary.
- Scheduled work uses the same review/access rules and outcome evidence as interactive work. An unattended trigger cannot answer a required human approval.
- A library upgrade is its own compatibility change. Record the changed lock/configuration and rerun the affected protocol/resume tests.
- Pruning checkpoints must not silently prune the exact archive or its sources. Keep deletion and retention policies explicit.
- Optimize measured costs. Avoid adding broad caches, alternate stores or background services before evidence justifies them.

### Exit gate

The agreed core scenarios pass on the actual selected provider, filesystem, browser/desktop sidecars and Docker setup. Setup/recovery instructions match observed behaviour. Each selected optional extension has its own accepted result; unselected work stays explicitly deferred.

## 14. AARHA reuse map

**Refer to AARHA codebase wherever needed because much of the core behaviour is already implemented.** The unit of reuse should be a useful function, primitive or regression scenario with understood dependencies. Verify current callers before copying.

The reference root for the links below is the retained sibling checkout `../aarha_local/`. If that checkout moves, update the links; it must not become an installed AXIOM runtime dependency.

| Area | References | Carry forward | Adapt or replace |
|---|---|---|---|
| Provider protocol | [native_chat.py](../aarha_local/src/aarha/providers/native_chat.py), [provider tests](../aarha_local/tests/unit/providers/test_native_chat.py), [live smoke](../aarha_local/tests/integration/test_native_provider_smoke.py) | Tool/result pairing, reasoning continuation, truncation, cancellation and useful usage/error evidence. | Bespoke serialization, disabled streaming, multiple-call rejection and old timeout wrappers. |
| Runtime and continuity | [coordinator](../aarha_local/src/aarha/coordinator/node.py), [session manager](../aarha_local/src/aarha/daemon/session_manager.py), [continuity tests](../aarha_local/tests/integration/test_session_continuity.py) | Durable identities, app-owned tasks, unfinished work and recovery scenarios. | Outer planner graph, captured private SDK state, role/budget machinery and foreground extraction dependency. |
| Save and reference | [save_document.py](../aarha_local/src/aarha/brain/nodes/save_document.py), [project_context.py](../aarha_local/src/aarha/brain/project_context.py), [project_repository.py](../aarha_local/src/aarha/persistence/project_repository.py) | Draft/destination continuity, collision handling, expected-revision binding, verified readback and restart after partial effects. | Document intent regex gates, metadata choreography, fixed draft limits and special outer save node. |
| Windows filesystem | [guard.py](../aarha_local/src/aarha/workspace/guard.py), [effects.py](../aarha_local/src/aarha/workspace/effects.py), [effects tests](../aarha_local/tests/integration/test_workspace_effects.py) | Required root/path identity, junction checks, base freshness, readback and uncertain effects. | Entire grant/role/deadline service; old NTFS assumptions and size restrictions need deliberate review. |
| Exact history | [history.py](../aarha_local/src/aarha/memory/history.py), [history tests](../aarha_local/tests/integration/test_shared_project_history.py) | Scope, direct-source validation, correction/deletion, paging and stale cached-source tests. | Coupled AgentState/repository/embedding/graph implementation and lookup quotas. |
| Memory recovery | [worker.py](../aarha_local/src/aarha/memory/worker.py), [summarization.py](../aarha_local/src/aarha/memory/summarization.py), [saved candidates](../aarha_local/src/aarha/persistence/distillation_job_repository.py) | Exact saved batches, source revisions, actual outcomes and publication recovery invariants. | Whole memory manager, encrypted LanceDB format, graph publisher and foreground summary delivery. |
| MCP | [mcp_client.py](../aarha_local/src/aarha/tool_gateway/mcp_client.py), [gateway tests](../aarha_local/tests/integration/test_mcp_gateway.py) | Stateful lifetime, discovery, cancellation/cleanup and child-death scenarios. | Competing catalogs, policy-envelope translation and old adapter lifecycle. |
| Domain tools | [domain.py](../aarha_local/src/aarha/tool_server/tools/domain.py), [domain_http.py](../aarha_local/src/aarha/tool_server/tools/domain_http.py) | Useful narrow search/weather/page-read functions and pure preparation logic. | Dispatcher/contracts/settings coupling; email/calendar preparation does not implement remote commit. |
| Docker | [docker.py](../aarha_local/src/aarha/sandbox/docker.py), [Docker tests](../aarha_local/tests/unit/sandbox/test_docker.py) | Subprocess handling, input-copy verification, owned identity checks and cleanup. | Grant-bound manager, fixed offline/executable policies and results that only name the initial snapshot after source mutation. |
| File snapshots | [snapshot.py](../aarha_local/src/aarha/sandbox/snapshot.py), [snapshot tests](../aarha_local/tests/unit/sandbox/test_snapshot.py) | Deterministic manifests/digests, binary copy and exported-content verification. | In-memory patch overlay; AXIOM snapshots an actual candidate directory. |
| Coding/application | [coding.py](../aarha_local/src/aarha/coordinator/coding.py), [coding tests](../aarha_local/tests/unit/brain/test_coordinator_coding.py), [real Docker tests](../aarha_local/tests/integration/test_coordinator_coding_docker.py) | Stale base/input detection, new-file collision, changed-candidate invalidation, partial apply and receipt survival. | Text-only staging assumptions, language whitelist, legacy engineering graph; add deletion/byte-safe application and browser preview. |
| Project instructions | [project_skill.py](../aarha_local/src/aarha/coordinator/project_skill.py) | Useful user-workflow lessons and evidence expectations. | Old tool names, states, grants and routing rules. |

Important reuse limits:

- Windows-MCP, Playwright MCP and LangMem are selected replacements; their AXIOM wiring still needs acceptance.
- Existing AARHA Docker integration does not supply the complete browser preview or post-command source reconciliation required here.
- Existing file execution logic contains useful checks, but its surrounding policy/framework is not automatically needed.
- Existing AARHA data may use its own encrypted serialization. Preserve it and use its supported export path for any separately requested migration.
- Preserve AARHA's source, configuration, lock and live data. This plan creates AXIOM independently; it does not authorize deleting or modifying AARHA.

## 15. Instructions for implementation agents

### 15.1 Start a phase from evidence

1. Read current user direction, this phase's prerequisites, the research baseline and applicable repository instructions.
2. Inspect the relevant AARHA source and tests listed above. Trace imports before selecting a reusable unit.
3. Inspect the exact installed public SDK/model/MCP interfaces. Avoid implementing from an unverified method name in an old example.
4. Identify a small vertical slice and its expected observable result. Mark unresolved live gates explicitly.
5. Implement that slice, run relevant checks, inspect the actual target/result and then continue to the next small step.
6. Record changes, evidence, limitations and unfinished work. Distinguish proposed, implemented and verified.

### 15.2 Dependency and coding rules

- Prefer native upstream interfaces. Do not put a new translation layer around every library type.
- Give one owner to every mutable fact: SDK checkpoints, application runs/sources, project files and memory publication each have an identified owner.
- Keep resource creation in lifespan/setup; package imports should not start tasks, servers, model calls or file writes.
- Pass immutable project/run context into tool factories and delegated work. Do not put a mutable global “current project/model” behind all chats.
- Validate configuration at the boundary; keep secrets on the Python side and out of browser state, logs, sidecars and containers that do not need them.
- Keep transaction boundaries short and cancellation-aware. Do not swallow cancellation or hold SQLite write locks while awaiting network/store work.
- Prefer stable IDs, expected revisions and readback over assumptions that a process checkpoint makes an external action exactly once.
- Build APIs for actual operations, such as start/resume or apply/readback. Avoid speculative base classes, factories and repositories for every future feature.
- Split modules when ownership becomes independently useful; keep the purpose of each new file explainable in one sentence.
- Add the relevant skill instructions against the actual tool surface. Do not use prompts as a substitute for enforced access or verified effects.
- Retain SDK context compaction/offloading; add optional upstream todo middleware only when useful. Do not add another generic summarizer/planner.
- Preserve native multiple tool calls and matching results. Serialize conflicting effects according to actual resource ownership.
- Use supported progressive tool discovery if the connected catalog becomes large; do not create another model routing call by default.

### 15.3 Mechanisms deliberately excluded

Do not recreate required per-turn call/token/tool quotas, arbitrary selected-file caps, blanket short task deadlines, repeated metadata-first approval dialogs, keyword-dependent save availability, a one-tool-only protocol rule, fixed small language checkers or mandatory extraction before final reply.

Actual provider capacities, operation-appropriate transport behaviour, cancellation, chosen access, API costs and correct file effects remain real. Exposing upstream settings/limitations and optional user spending preferences is compatible with a simple runtime.

### 15.4 Verification and reporting

Use the smallest meaningful checks for the change: deterministic protocol/unit cases, actual SDK/SQLite integration, then real provider/sidecar/Docker acceptance where required. A skipped live case is not a passed case.

Tests should challenge observable behaviour, especially wrong scope, stale state, interruption and ordinary follow-up wording. Avoid tests that merely mirror every implementation branch.

Keep acceptance evidence outside the application source files, for example in the relevant `docs/compatibility.md` or `docs/acceptance.md` section. Include:

```text
Scenario:      # The user's request or failure condition.
Environment:   # Commit, relevant package/model/server versions and non-secret mode.
Expected:      # The actual effect, persisted state or explicit incomplete outcome.
Observed:      # Readback, exit status, source IDs, checkpoint state or target observation.
Status:        # Passed, failed, not run or blocked, with the reason.
Limitations:   # Anything this check did not establish.
```

Record durations/calls/tokens when useful; do not turn an acceptance fixture's bounded size into a compulsory production conversation limit.

## 16. Acceptance scenarios and evidence

### 16.1 Persistent regression scenarios

These scenarios grow with their owning phase and remain after it. Use real model-directed follow-ups as well as deterministic tool fixtures: AARHA's scripted happy paths passed while ordinary live wording failed.

| Scenario | First owner | Required evidence |
|---|---|---|
| Native multi-tool/reasoning continuation | 0, completed in 1 | Correct call/result IDs and required metadata after second turn and restart. |
| Compose build/recreate | 0, extended in 1 | Real image starts/health-checks/stops; retained volume preserves SQLite checkpoint/data across replacement. |
| Submit/reconnect twice | 1 | One intended run/source; no concurrent checkpoint writer or duplicate final message. |
| Restart a chat | 1 | Same chat/project/source identities and compatible continuation; interrupted work remains explicit. |
| Stop active work | 1, extended later | Cancellation reaches the actual task; known effects survive and uncertainty is truthful. |
| Switch Flash/Pro | 1, extended in 2/4 | Completed-turn continuity; pending action keeps original model; incompatible image inputs handled explicitly. |
| Discuss only | 2, extended in 4/6 | Zero file/coding/host effects through available tools and tested adherence. |
| Save discussed SafePaw reference | 2 | Actual file content read back and binding revision recorded. |
| Retry previous unfinished save | 2 | Retained draft/destination/reference intent; no unrelated historical request is executed. |
| Approval then model says waiting | 2 | Actual pending state/result supersedes stale text; no invented approval card. |
| Duplicate/stale approval | 2 | It cannot execute a different pending action or repeat a committed effect. |
| Crash after write, before record/binding | 2 | Inspect target, preserve saved work, complete missing record/binding without blind overwrite. |
| Decision after 30 unrelated turns | 3 | Accepted SQLite choice and exact user source recovered, with proposal distinguished. |
| Another chat/project | 3 | Same-project recall works; foreign search/read/cursors remain inaccessible. |
| Correct/delete a source | 3, extended in 5 | Invalid text does not return from FTS, exact read, derived records, cached evidence or resumed context. |
| Browser state across calls | 4 | Navigate/inspect/interact use intended session; independent profile ownership is maintained. |
| Desktop input contention | 4 | Foreground ownership is serialized and target/focus is rechecked after waiting. |
| Sidecar disconnect during effect | 4 | Unavailable/failed/unknown are distinct; target observation precedes a consequential retry. |
| LangMem failure/kill/replay | 5 | Exact retrieval/reply remain usable; same saved batch resumes without duplicates or invalid sources. |
| Correction during extraction | 5 | Revision/publication/read checks prevent the older batch from restoring the corrected fact. |
| Binary asset and deletion | 6 | Asset bytes survive; intended delete is absent after apply; unrelated files are preserved. |
| Check changes source | 6 | Export/reconcile and current-revision checks precede application. |
| Host changes during candidate checks | 6 | Stale edited or relevant input bases trigger reconciliation; new external paths are not overwritten. |
| Partial multi-file apply | 6 | Per-path actual outcomes and readback survive cancellation/restart. |
| Real landing page | 6 | Actual supplied assets, relevant command results, browser interactions/screenshots and applied-byte evidence. |
| Fresh setup and ordinary daily recovery | 7 | Documented launch/data/resource behaviour matches real observations. |

### 16.2 Current implementation status — 15 December 2026

| Phase | Planning status | AXIOM implementation/acceptance status |
|---|---|---|
| 0 | Implemented against this guide. | Complete and tested; see [evidence](docs/compatibility.md). |
| 1 | Implemented against this guide and [design](docs/phase-1-design.md). | Complete and tested for durable chat, providers, restart/reconnect, and model switching; see [evidence](docs/compatibility.md#phase-1-status--7-november-2026). |
| 2 | Implemented against this guide and [design](docs/phase-2-design.md). | Complete and tested; user verified the Windows folder workflow (extended in Dec 2026 with safe nested directory creation). |
| 3 | Implemented against this guide. | Complete and tested; scoped exact history and source lifecycle verified. |
| 4 | Implemented against this guide and [Phase 4 acceptance record](docs/Phase-4_initial_discussion.md). | Complete and tested across 4A MCP/browser, 4B Windows MCP, and 4C domain tools and research skills. |
| 5 | Implemented against this guide and [Phase 5 record](docs/phase-5-implementation.md). | Complete and tested offline (67 tests) and live across multi-chat builds, including post-live hardening. |
| 6 | Implemented against this guide and [Phase 6 record](docs/phase-6-implementation.md). | Complete and verified across Parts 6A, 6B, and 6C: offline + live Docker tests passing, Live Sandbox Inspector UI + HTTP-verified loopback preview + full live Tier-3 Tetris build/test/apply confirmed. |
| 7 | Implemented against this guide, [operations](docs/operations.md), and [acceptance](docs/acceptance.md). | Complete and verified across Parts 7A, 7B, and 7C: legacy Gradio retired, model-level image/text attachments, `#0b1114` Liquid Glass Obsidian IDE UI + streaming buffer + Memory/System drawers, WAL-safe `backup`/`restore` CLI, native Windows Startup Tray (`desktop_host.py`), and `tests/test_daily_use.py` passing. |

Statuses through Phase 4 reflect the user's completion and testing confirmation and the implementation records linked above. Existing AARHA tests/results are references, not AXIOM passes.

## 17. Sources and verification limits

### 17.1 Local sources

- [AXIOM research and architecture](AXIOM_research.md): the design baseline, dependency-only research and explicit remaining gates.
- [AARHA architecture audit, 3 November](../aarha_local/AARHA_OS_DOCS/aarha_arch_3-11-26.md): source ownership, duplicated paths and concrete simplification lessons.
- [SafePaw Markdown diagnosis](../aarha_local/tmp/phase10c-md-audit-20261103/findings.md): wording, approval, retry and false-completion failure evidence.
- The concrete code/test links in each phase and Section 14: reusable units and behavioural regression references.

### 17.2 Primary upstream references

These references support the selected seams. Verify signatures and behaviour against the installed pinned release when implementing.

| Topic | Primary reference and planning relevance |
|---|---|
| DeepAgents construction | [Customization](https://docs.langchain.com/oss/python/deepagents/customization): connect the native model, tools, backend, saver and store through the supported factory. |
| SDK context and files | [Backends](https://docs.langchain.com/oss/python/deepagents/backends) and [context engineering](https://docs.langchain.com/oss/python/deepagents/context-engineering): separate scratch/project routes and reuse context management. |
| Filesystem enforcement | [Permissions](https://docs.langchain.com/oss/python/deepagents/permissions): confirm rule ordering, unmatched behaviour and the boundary covered by SDK file permissions. |
| Review and restart | [Human-in-the-loop](https://docs.langchain.com/oss/python/deepagents/human-in-the-loop) and [interrupt semantics](https://docs.langchain.com/oss/python/langgraph/interrupts): durable pause/resume, same thread and repeated-node/effect considerations. |
| Checkpoint versus knowledge | [Persistence](https://docs.langchain.com/oss/python/langgraph/persistence): thread checkpoint and cross-thread store responsibilities. |
| Official SQLite components | [SQLite package](https://pypi.org/project/langgraph-checkpoint-sqlite/) and [async store source](https://github.com/langchain-ai/langgraph/blob/main/libs/checkpoint-sqlite/langgraph/store/sqlite/aio.py): use supplied saver/store instead of inventing an adapter. |
| Maintained provider | [ChatLiteLLM integration](https://docs.langchain.com/oss/python/integrations/chat/litellm) and [0.11.2 release source](https://raw.githubusercontent.com/langchain-ai/langchain-litellm/langchain-litellm%3D%3D0.11.2/langchain_litellm/chat_models/litellm.py): native message/tool/reasoning conversion; release source inspection remains different from live acceptance. |
| Provider reasoning contract | [DeepSeek thinking mode](https://api-docs.deepseek.com/guides/thinking_mode/): replay requirements for tool-enabled thinking conversations. |
| Current MCP integration | [LangChain MCP](https://docs.langchain.com/oss/python/langchain/mcp) and [connections](https://docs.langchain.com/oss/python/langchain/mcp/connections): maintained adapter, beta API, connection lifetime and grouping. |
| Browser and desktop sidecars | [Playwright MCP](https://github.com/microsoft/playwright-mcp) and [Windows-MCP](https://github.com/CursorTouch/Windows-MCP): pinned setup, profile/environment ownership and actual capabilities. |
| Candidate extraction | [LangMem functional extraction](https://langchain-ai.github.io/langmem/guides/extract_semantic_memories/) and [reflection implementation](https://github.com/langchain-ai/langmem/blob/main/src/langmem/reflection.py): candidate changes without automatic database ownership; an in-process queue is not restart persistence. |
| FTS source consistency | [SQLite FTS5](https://www.sqlite.org/fts5.html): application-owned indexing and update/delete consistency. |
| UI state and cancellation | [Gradio state guide source](https://raw.githubusercontent.com/gradio-app/gradio/main/guides/03_building-with-blocks/03_state-in-blocks.md), [queuing source](https://raw.githubusercontent.com/gradio-app/gradio/main/guides/04_additional-features/01_queuing.md) and [events implementation](https://github.com/gradio-app/gradio/blob/main/gradio/events.py): UI state/queueing are separate from application run durability. |
| Execution environments | [DeepAgents sandboxes](https://docs.langchain.com/oss/python/deepagents/sandboxes): interfaces do not provision AXIOM's Docker setup automatically. |
| Application deployment | [Docker Compose](https://docs.docker.com/compose/gettingstarted/), [volumes](https://docs.docker.com/engine/storage/volumes/), [networking](https://docs.docker.com/desktop/features/networking/networking-how-tos/), [bind mounts](https://docs.docker.com/engine/storage/bind-mounts/) and [daemon access](https://docs.docker.com/engine/security/protect-access/): application lifecycle/data, explicit host mappings and privileged execution boundaries. |

### 17.3 What this draft does and does not verify

This draft was prepared from the local research document, the implementation discussion, selected read-only AARHA source/test inspection and primary upstream documentation/source checks. Its proposed file lists and steps are design instructions.

Drafting alone did not certify a new AXIOM installation, a real model round trip, sidecar handshake, Docker execution, extraction benchmark or operating-system effect. The subsequent Phase 0/1 implementations and measured results are recorded separately in [compatibility evidence](docs/compatibility.md). No AARHA live data migration was performed.

Earlier source inspection identified SQLite store cancellation/publication and deletion reports. Treat [batch/cancellation issue 8590](https://github.com/langchain-ai/langgraph/issues/8590) and [deletion issue 9362](https://github.com/langchain-ai/langgraph/issues/9362) as reasons for targeted installed-version tests, not proof that every release has the reported symptoms.

The implementation standard is a request that can be followed from Gradio into one DeepAgents loop, through an actual operation and back to durable evidence. Each phase should make that path more useful while keeping its ownership understandable.

