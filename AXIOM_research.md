# AXIOM — research and minimal architecture

**Research date:** 4 November 2026, Asia/Kolkata.  
**Deployment amendment:** 6 November 2026 — user direction adds a maintained AXIOM application container and Docker Compose from Phase 0; the phase guide carries the implementation details.  
**Project status (17 December 2026):** Phases 0–7 are complete and tested, including Phase 4A–4C MCP/browser/Windows/web/Google tools, Phase 5 source-backed LangMem derived memory, Phase 6 Docker candidate coding + 3-layer verification + Live Sandbox Inspector + safe nested directory creation, and Phase 7 Gradio removal, model-level image/text attachments, `#0b1114` Liquid Glass Obsidian IDE UI with single-line agent work streaming buffer, Memory & System drawers, WAL-safe backup/restore CLI, Windows Startup Tray, and daily-use acceptance tests. Next planned milestone: **Phase 8 (AXIOM Cloud Beta — Option A)** in [Axiom_deployment_beta.md](Axiom_deployment_beta.md). See [operations](docs/operations.md) and [acceptance](docs/acceptance.md).
**Purpose:** preserve AARHA's useful capabilities while replacing its competing execution paths with maintained components and a small amount of application code.

### Current project position

| State | Phases | Summary |
|---|---|---|
| Complete and tested | 0–7 | Full local-first AXIOM core: React `#0b1114` Liquid Glass Obsidian IDE UI (legacy Gradio retired), model-level image/text attachments, scoped project files with safe nested folder creation, exact FTS5 history, MCP/browser/Windows/web/Google tools, LangMem derived memory + Memory Inspector, Phase 6 Docker 3-layer verification + Live Sandbox Inspector, WAL-safe backup/restore CLI, Windows Startup Tray, and daily-use acceptance suite. |
| Next (planned) | 8 | AXIOM Cloud Beta (Option A — Fly.io per-user microVMs, E2B Firecracker sandboxes, Google OAuth 2.0, optional `axiom-bridge` companion). See [Axiom_deployment_beta.md](Axiom_deployment_beta.md). |

This is the current delivery status. The historical research notes below describe what had or had not been verified when the research was first written; they do not override later implementation and acceptance evidence.

## 1. The decision

Build AXIOM as a Windows-first, local-first assistant using **Gradio + the self-hosted DeepAgents SDK + LiteLLM + SQLite + configured MCP servers**. Maintain its portable core in a **Linux application container through Docker Compose from Phase 0**. Use **LangMem's functional extractor** for derived memory after its acceptance checks. Use **separate Docker containers for portable generated-code execution**. Keep the existing AARHA repository and its data intact as references.

The functional architecture remains familiar: interface → agent → provider/tools/memory → actual outcomes. Its implementation changes substantially. DeepAgents becomes the actual runtime, rather than an inner loop wrapped by another planner, engineering graph and checkpoint bridge.

AXIOM's own code should primarily connect these components and implement project-specific facts: which project is active, what the user accepted, which action actually happened, and what remains unfinished. Those responsibilities are not supplied automatically by an agent library.

### Decision summary

| Area | AXIOM decision | Reason |
|---|---|---|
| Interface | One local Gradio `Blocks` application | Chat, selectors, approvals and downloads without a separate frontend build |
| Application deployment | Maintained AXIOM image and Docker Compose from Phase 0 | Reproducible Linux dependencies, persistent data volume and local-only published UI |
| Reasoning | One directly checkpointed DeepAgents graph | Retire custom Plan/Act/Observe/Replan and specialist reasoning graphs |
| Provider | LiteLLM through maintained `langchain-litellm` | Preserve provider flexibility while retiring bespoke message conversion |
| Model selection | Flash/Pro dropdown, captured per submitted run | Same DeepSeek key; safe switching between completed turns |
| Working state | Official `AsyncSqliteSaver` | Restart and interrupt continuity without an outer state bridge |
| Exact history | Small SQLite message/outcome archive with FTS5 | Retrieve actual sources even when extraction is delayed |
| Derived memory | LangMem candidates → one source-aware commit → official `AsyncSqliteStore` | Reuse extraction/storage and preserve accepted-versus-proposed meaning |
| Tools | SDK tools plus current LangChain MCP integration | One harness tool surface; server-owned schemas |
| Windows | Windows-MCP in its own environment | Reuse desktop controls without imposing its Python version on AXIOM |
| Browser | Playwright MCP with an AXIOM-owned browser profile | Reuse browser automation and interactive application checks |
| Code execution | Local Docker; small backend adapter | Test generated code without executing it directly on the host |
| MXC | Deferred | Current capabilities need host-specific validation; Docker covers the initial portable-code requirement |
| E2B | Optional later backend | Supported integration, but hosted execution has additional usage costs |
| Voice | Later input/output adapter | Preserve the direction without putting speech infrastructure on the initial path |

These are adoption decisions, not statements that all integrations have passed runtime tests.

The application container and generated-code sandbox have different roles. Phase 0 builds/runs the former; Phase 6 adds the latter through an explicitly verified trusted Docker-control connector. The default application container has no Docker socket. Windows-MCP remains on the signed-in Windows host, reached through a configured MCP transport. Project roots require explicit host-to-container mount mappings, and the data directory persists in a named volume. Earlier Windows dependency solves remain dated evidence; Linux image compatibility requires new Phase 0 verification. See [AXIOM_Phase.md](AXIOM_Phase.md).

### Capability coverage

The intention is to preserve the product direction, not discard useful functionality just because its old implementation was large.

| AARHA functionality | AXIOM placement |
|---|---|---|---|
| Conversation, reasoning, clarification and project work | Main DeepAgents harness; ordinary clarification or an SDK interruption when continuation must pause |
| Engineering and application creation | Coding skill, candidate workspace, Docker checks and browser acceptance |
| Remember older discussions and build outcomes | Exact SQLite history plus source-backed project records |
| Desktop and browser interaction | Selected Windows-MCP and Playwright tools |
| Clock, research, weather, email/calendar preparation and later authorized commits | Existing useful callable tools or configured MCP servers; advertise only operations actually connected |
| Progress, errors, usage and tool diagnostics | SDK events and local run/outcome records, exposed in a simple Gradio panel |
| Background work and concurrent conversations | Application-owned tasks with separate checkpoint threads; no timed detachment graph |
| Response style/personality | A small prompt/configuration, without a separate personality engine |
| Voice, startup/tray convenience and unattended schedules | Later adapters; explicitly outside the initial acceptance gate |

Selected API/domain handlers can be adopted without copying Jarvis/AARHA's routing framework. A prepared email is different from a sent email, and an unavailable integration must remain visibly unavailable.

## 2. What was read and what takes precedence

The local documents contain useful research and several mutually superseded decisions. They cannot all be copied as one consistent specification.

Local evidence links point to the retained AARHA checkout. They are research references, not dependencies that AXIOM should import.

| Local reference | Useful information carried into AXIOM | Change or correction |
|---|---|---|
| AARHA architecture and design documents | Unified reasoning, provider separation, OS access, continuity, secrets handled by tools, SQLite for transactional state | Its Qt/WebSocket/custom-loop topology is replaced. Its old MXC containment claim and LanceDB-only memory sketch are not current implementation facts. |
| AARHA implementation and reuse assessments | Real execution results, credential separation, cancellation/restart considerations, exact-history access, and separation of memory from execution evidence | Planner-only memory access, fixed retry policies and separate approval queues are not copied. |
| AARHA memory, OS, coordinator, and staged-coding research | Candidate-only extraction, source correction/deletion, Windows sidecars, browser profile separation, target identity, readback and recovery | Custom graph/publisher architecture, LAYA routing and speculative MXC tiers are not required for AXIOM's first build. |
| AARHA architecture-boundary and code-audit documents | Dependency ownership and implementation/planning distinctions; duplicated routes, stale approvals, premature completion and removal dependencies | These describe AARHA. Their failures become acceptance scenarios, not an obligatory AXIOM module layout. |

Precedence for AXIOM is: current user direction → decisions in this document → verified released interfaces → historical research as background. Future implementation findings may require a documented adjustment. An old document saying a component is “locked” does not override the decision to simplify.

## 3. The AARHA lessons to retain

The inspected AARHA architecture contained approximately 45,072 production Python lines across 217 files. Size alone does not establish waste. The important failure was overlapping ownership: legacy and native orchestration, several tool catalog filters, special document routing, and approval state translated between layers.

In the recorded SafePaw conversation, permissions were approved, but the agent selected a coding route and returned a draft without writing it. Other turns failed on a short provider deadline, an invalid history query and rejection of multiple tool calls. The logs did not establish an OS write-denial or dead MCP transport.

AXIOM must preserve the useful distinctions without preserving their entire implementation:

- Accepted design, implemented code and verified behaviour are different facts.
- A tool result or readback establishes an effect; an assistant's completion sentence does not.
- “Discuss only” keeps the work in chat. Retrieving an older build request does not authorize executing it today.
- A project has a stable ID and a selected root. Similar names do not merge projects.
- Restart recovery must retain the active task and report uncertain effects honestly.

## 4. High-level AXIOM architecture

```mermaid
flowchart TD
    User["User"] <--> UI["Local Gradio interface"]
    UI <--> Runtime["Small session and run service"]
    Runtime <--> Agent["DeepAgents SDK: one reasoning and tool loop"]
    Agent --> Models["ChatLiteLLM and selected model"]
    Models --> API["DeepSeek API using one server-side key"]
    Agent --> Native["SDK filesystem, skills and working context"]
    Agent --> MCP["Maintained MCP adapter and connection group"]
    MCP --> Windows["Windows-MCP sidecar"]
    MCP --> Browser["Playwright MCP sidecar"]
    MCP --> Other["Other configured MCP servers"]
    Agent --> Code["Candidate workspace and Docker execution"]
    Agent <--> Memory["Project memory and exact-history tools"]
    Runtime <--> SQL["Local SQLite: app records, checkpoints and store"]
    Memory <--> SQL
    Agent <--> SQL
    Runtime --> Derive["Background LangMem candidate extraction"]
    Derive --> Memory
    Native --> Files["Selected local project files"]
    Code --> Files
```

Local-first means local application, state and selected execution. It does not mean offline reasoning: the configured API receives the messages, retrieved evidence and tool content sent to it. A local embedding option avoids a separate embedding API, but does not remove reasoning API usage.

## 5. Low-level ownership and request flow

```mermaid
flowchart TD
    Submit["Gradio submit: text, project, thread and model choice"] --> Snapshot["Persist immutable run selection"]
    Snapshot --> Context["Current task, selected access and small project briefing"]
    Context --> Factory["One agent factory"]
    Factory --> Graph["DeepAgents graph with direct SQLite saver"]
    Graph --> Model["Native model messages and tool calls"]
    Model --> Next{"Next result"}
    Next -->|tool| Review{"Selected policy requires review?"}
    Review -->|yes| Pause["SDK interrupt persisted in the same checkpoint"]
    Pause --> Card["Gradio shows actual pending calls"]
    Card --> Resume["Approve, edit or reject against the same run"]
    Resume --> Graph
    Review -->|no| Execute["SDK or MCP tool executor"]
    Execute --> Result["Actual result, error or uncertain outcome"]
    Result --> Record["Record useful operation evidence"]
    Record --> Graph
    Next -->|final answer| Persist["Persist exact reply and terminal outcome"]
    Persist --> Deliver["Deliver final reply and artifacts"]
    Persist --> Dirty["Mark project extraction revision pending"]
    Dirty --> Extract["Background memory extraction"]
    Graph -. "tokens and action progress" .-> UI["Gradio display"]
```

Each box is a responsibility, not a required class or package. The session service does not plan or replan. It starts/stops runs, binds their identities, exposes pending interrupts and connects streams to Gradio.

Use one mutating invocation per checkpoint thread. Independent chats may work independently; two tasks changing the same project need explicit coordination or distinct candidate copies. Gradio's handler queue is not a substitute for thread ownership.

The application owns the live task independently of a browser view. Navigating away or reconnecting reads its state; pressing Stop requests cancellation. A new message in an already-running thread is queued or explicitly steers that task, rather than starting a concurrent writer to its checkpoint. Another conversation uses its own thread. This preserves useful background behaviour without AARHA's timeout-triggered detachment and second approval queue.

Persist the submitted user message before invocation. Streaming tokens are provisional presentation. Persist the final message/outcome before declaring the turn complete. A failed or cancelled run retains any known effects and unfinished work.

## 6. DeepAgents implementation decision

Use the **SDK hosted by AXIOM**, rather than Managed Deep Agents or a paid LangSmith deployment. It already supplies a model/tool loop, filesystem context, compaction, skills and optional delegation. These capabilities replace application machinery. [SDK overview](https://docs.langchain.com/oss/python/deepagents/overview)

Pass the supported LangChain model, available tools, project backend, saver and store directly to `create_deep_agent`. Keep one compiled graph topology across normal turns and restart/resume. Do not attach an outer reasoning graph or copy private SDK state into a second `AgentState`. [Customization interface](https://docs.langchain.com/oss/python/deepagents/customization)

Use small skills for coding, browser work and project continuity. Skills package instructions and references; they are not separate specialist graphs. Main-agent and delegated work receive the same immutable project/task context and appropriate history tools. A subagent may use the selected model and available tools without becoming a second top-level authority. [Skills](https://docs.langchain.com/oss/python/deepagents/skills), [subagents](https://docs.langchain.com/oss/python/deepagents/subagents)

Version 0.7.0 removed the default todo middleware. Add upstream `TodoListMiddleware` if a task list is useful; do not write a custom planner to restore it. A completed todo remains a planning record, not proof that a file changed or a test passed. [DeepAgents changelog](https://github.com/langchain-ai/deepagents/blob/main/libs/deepagents/CHANGELOG.md)

### Context management

Use SDK compaction/offloading for the working thread. Start a turn with current instructions, project identity, selected permissions, recent actual outcomes and a small project summary. Older material remains searchable/readable when relevant; it is not injected wholesale into every call. This access is optional, including for subagents. [Context engineering](https://docs.langchain.com/oss/python/deepagents/context-engineering)

Keep scratch/offloaded outputs separate from the real project using upstream backend composition. Scratch is temporary working context; the exact archive and project records are durable evidence. Do not add a second generic summarizer around SDK context management. [Backend composition](https://docs.langchain.com/oss/python/deepagents/backends)

Model context capacity still exists. Use the selected model's verified profile and measure SDK token estimation/compaction with ChatLiteLLM. Do not carry AARHA's independent 48,000-token ceiling or assume an advertised 1M window makes every large prompt economical. SDK recursion defaults and provider transport behaviour must be made visible during implementation; removing AARHA quotas does not make upstream libraries infinite. [Model integration](https://docs.langchain.com/oss/python/deepagents/models)

## 7. Provider layer and runtime model switching

Keep LiteLLM's provider-normalization role. Replace AARHA's bespoke native chat/message adapter with the maintained `langchain-litellm` integration if its protocol tests pass. This is reuse of the provider approach, not migration of old role clients, single-tool-call rejection or timeout wrappers. [ChatLiteLLM integration](https://docs.langchain.com/oss/python/integrations/chat/litellm), [published integration package](https://pypi.org/project/langchain-litellm/0.11.2/)

### Current DeepSeek choices

Verified from DeepSeek's official documentation on the research date:

| Dropdown label | API model ID | LiteLLM model ID | Advertised relevant capability |
|---|---|---|---|
| DeepSeek Flash | `deepseek-flash` | `deepseek/deepseek-flash` | Tools, thinking, streaming and vision |
| DeepSeek Pro | `deepseek-v4-pro` | `deepseek/deepseek-v4-pro` | Tools, thinking and streaming; no vision |

The current backing versions are V4.1-Flash-1017 and V4-Pro-0813. Both advertise a 1M context window and up to 384K output. These are provider capacities, not recommended default reply lengths. One `DEEPSEEK_API_KEY` and `https://api.deepseek.com` serve both. Model identifiers and capabilities must remain data/configuration because providers can change them. [DeepSeek model documentation](https://api-docs.deepseek.com/quick_start/pricing/), [LiteLLM DeepSeek connector](https://docs.litellm.ai/docs/providers/deepseek)

### Switching semantics

```mermaid
sequenceDiagram
    participant U as User
    participant G as Gradio
    participant R as Run service
    participant A as DeepAgents
    participant C as SQLite checkpoint
    U->>G: Select Flash and submit
    G->>R: Snapshot Flash for this run
    R->>A: Create or select graph with Flash
    A->>C: Persist pending approval
    U->>G: Change dropdown to Pro
    Note over G,R: Pro is the next-run preference
    U->>G: Approve pending Flash action
    G->>R: Resume recorded run
    R->>A: Resume with Flash and original context
    A->>C: Complete run
    U->>G: Submit next request
    G->>R: Snapshot Pro
    R->>A: Continue completed thread with Pro
```

Persist the run's model, reasoning settings, project, task mode and access selection. The dropdown must not mutate a global shared model or change an already-running/paused run. Delegation and compaction use the captured run model unless a different choice is deliberately configured.

Switching between completed Flash/Pro turns should retain the conversation and project. Preserve complete native messages, tool IDs and metadata. Test this before claiming continuity. A switch involving incompatible provider metadata or vision inputs needs explicit conversion or a new execution thread seeded from canonical history; it must not silently corrupt an unfinished tool cycle. Pro cannot directly consume Flash's image inputs unchanged.

DeepSeek's current thinking protocol requires replaying `reasoning_content` from prior assistant turns when tools are supplied. The published ChatLiteLLM source preserves this metadata in regular and streaming conversions. Source inspection is promising, but a paid multi-step tool round trip and checkpoint replay are still required. Provider reasoning metadata serves protocol continuation; it is not accepted project knowledge. [Thinking-mode requirements](https://api-docs.deepseek.com/guides/thinking_mode/), [integration source](https://github.com/langchain-ai/langchain-litellm/blob/main/langchain_litellm/chat_models/litellm.py)

### Small implementation sketch

This illustrates the intended seam. It has not been run against the paid API; `tools`, `backend`, `saver`, `store` and task context come from application setup.

```python
import os

from deepagents import create_deep_agent
from langchain_litellm import ChatLiteLLM

MODELS = {
    "DeepSeek Flash": "deepseek/deepseek-flash",
    "DeepSeek Pro": "deepseek/deepseek-v4-pro",
}

def build_agent(run, *, tools, backend, saver, store, interrupt_on):
    model = ChatLiteLLM(
        model=MODELS[run.model_label],
        api_key=os.environ["DEEPSEEK_API_KEY"],
        api_base="https://api.deepseek.com",
        model_kwargs=dict(run.provider_options),
    )
    return create_deep_agent(
        model=model,
        tools=tools,
        backend=backend,
        checkpointer=saver,
        store=store,
        interrupt_on=interrupt_on,
        system_prompt=run.instructions,
        skills=run.skill_paths,
    )
```

`run.provider_options` contains validated, captured settings such as thinking mode and reasoning effort. Credentials are supplied separately. Model construction alone is not a provider implementation. Acceptance must cover native multi-tool messages, streamed arguments, errors, reasoning continuation, usage accounting, compaction and restart.

## 8. Gradio interface and application lifecycle

Use `Blocks` for a chat area, message input, model dropdown, project/chat selectors, Stop, a pending-action panel and artifact downloads. It accommodates interrupts more clearly than hiding approval inside chat text. No React/Vite build, PySide shell, separate WebSocket protocol or independently deployed daemon is needed initially. [Chat components](https://gradio.app/docs/gradio/chatinterface)

Use async handlers/generators to project SDK progress into the UI. Start with the stable streaming surface supported by the pinned graph; adopt the newer typed event-streaming API only if it reduces adapter code after verification. Keep one presentation adapter rather than supporting both indefinitely. [Streaming outputs](https://gradio.app/guides/streaming-outputs), [SDK streaming](https://docs.langchain.com/oss/python/deepagents/streaming)

`gr.State` holds temporary selected IDs and display state. SQLite owns persistent threads, project membership, run selections and pending checkpoints. Gradio browser history/localStorage is not execution recovery. On reload, reconstruct the view from stored records and actual graph state. [Gradio state](https://gradio.app/guides/state-in-blocks)

Gradio supplies queueing. Keep only a small per-thread execution owner in application code. Stop must propagate cancellation and close the active stream. Cancellation cannot undo a completed write or forcibly stop every synchronous function; record completed and uncertain effects. [Queueing](https://gradio.app/guides/queuing), [event cancellation](https://github.com/gradio-app/gradio/blob/main/gradio/events.py)

Construct `gr.Blocks(analytics_enabled=False)`. In Compose, listen on `server_name="0.0.0.0"` inside the container and publish its UI port only on host `127.0.0.1`; a deliberate native host run listens directly on `127.0.0.1`. Keep `share=False` and `mcp_server=False`. Consuming external MCP tools does not require exposing Gradio functions as a server. Credentials stay on the Python side; downloads expose selected artifacts. [Launch implementation](https://github.com/gradio-app/gradio/blob/main/gradio/blocks.py)

This is a local web interface, not a native tray application. Closing its browser tab need not stop Python work if the process/task remains active. Process exit stops execution; restart restores checkpointed work subject to effect reconciliation. Always-on startup, unattended scheduling, tray controls and voice can be added later when needed.

## 9. Memory architecture

### 9.1 Chosen components

Use SQLite as the only initial database engine:

| Data | Owner | Why it exists |
|---|---|---|
| Working thread/checkpoints | Official `AsyncSqliteSaver` | Native graph continuation, interrupts, scratch and compaction state |
| Exact messages and useful operation outcomes | Small application tables and FTS5 | Evidence survives working-context compaction and extraction failures |
| Source-backed project knowledge and preferences | Official `AsyncSqliteStore` | Namespaced cross-chat records without another database service |
| Extraction progress | Application source revision/cursor | Restart-safe catch-up without a generic custom job framework |
| Project source | Actual project directory | Current files remain authoritative for their present contents |

The official SQLite package already supplies both saver and store, including optional semantic indexing. A custom LangGraph store adapter is unnecessary simply to persist memory locally. [SQLite store source](https://github.com/langchain-ai/langgraph/blob/main/libs/checkpoint-sqlite/langgraph/store/sqlite/aio.py), [package metadata](https://github.com/langchain-ai/langgraph/blob/main/libs/checkpoint-sqlite/pyproject.toml)

Use a local `axiom.sqlite3` under AXIOM's data directory (`/data` in Compose), persisting the whole directory in a named volume, including WAL/SHM and managed artifacts. Leave library-owned tables to their libraries. Separate saver/store/application connections do not form one atomic transaction. Use idempotent writes/source revisions for recovery. A split into separate SQLite files is permissible if contention requires it; it does not justify another storage engine.

### 9.2 High- and low-level memory flow

```mermaid
flowchart TD
    Agent["DeepAgents working thread"] <--> Checkpoint["Official SQLite saver"]
    Agent --> Search["Optional history search and source reads"]
    Search --> Exact["SQLite exact messages and outcomes with FTS5"]
    Search --> Knowledge["Official SQLite store: project knowledge"]
    Agent --> Final["Persist final exchange and actual outcomes"]
    Final --> Exact
    Final --> Reply["Deliver reply"]
    Final --> Dirty["Project source revision beyond extraction cursor"]
    Dirty --> Worker["One background LangMem extractor"]
    Worker --> Proposed["Typed candidate changes"]
    Proposed --> Check["Validate sources, scope and acceptance"]
    Check --> Knowledge
    Check --> Advance["Advance durable extraction cursor"]
    Advance --> Dirty
```

LangMem's functional `create_memory_manager` produces candidate changes. AXIOM chooses what is committed. Its direct manage-memory tool does not independently know whether a design was accepted or which source proves it. Therefore authoritative project decisions use the functional API and one small commit boundary. [Functional extraction](https://langchain-ai.github.io/langmem/guides/extract_semantic_memories/), [memory tools](https://langchain-ai.github.io/langmem/guides/memory_tools/)

### 9.3 The record meaning

Use a compact project record with fields such as:

```text
id, kind, content, status, source_ids,
supersedes_id, source_revision, created_at
```

The runtime-controlled namespace supplies project identity. Distinguish proposed, accepted, rejected and superseded decisions. A user's acceptance links to its user-message source. “Implemented” and “verified” link to operation/check outcomes, not the extractor's confidence.

Store explicit discussion, decisions and observable results. Do not build a long-term graph of private model reasoning. Provider continuation metadata may remain in working checkpoints where required by the API, but it does not establish project facts.

For example: an assistant proposes PostgreSQL; the user chooses SQLite; a later build fails. The current record is an accepted SQLite decision and an unsuccessful build outcome. AXIOM must not remember PostgreSQL as accepted or the build as complete.

History tools offer search, exact read and timeline. Results include source IDs, status and useful timestamps. FTS5 supports exact-history discovery; the application owns its index and synchronizes edits/deletions. Do not attach triggers to private upstream checkpoint/store tables. [SQLite FTS5](https://www.sqlite.org/fts5.html)

### 9.4 Scope and optional access

```text
("axiom", "projects", project_uuid, "knowledge")
("axiom", "users", local_user_uuid, "preferences")
```

Projects are selected explicitly and persisted. Same-project chats can search their shared history. Projectless chats remain separate. The model supplies a query/source ID, not an arbitrary project ID that grants access.

Every working main/subagent factory receives scoped memory tools. It can answer a greeting without searching, or fetch a decision discussed 30 turns earlier. Extractor calls receive the relevant exact source batch and existing records; they do not need desktop tools. Instructions loaded through `memory=` are curated instructions, not the whole conversational archive. [DeepAgents memory](https://docs.langchain.com/oss/python/deepagents/memory)

### 9.5 Background extraction and recovery

Persist the completed exchange/outcome and mark its source revision pending in the application transaction before final delivery. A background worker coalesces new material per project and invokes LangMem. Save the exact validated candidate batch in the extraction-progress record **before** applying its first change. Restart replays that same batch with stable IDs, rather than asking the model to invent another batch after partial publication. Advance the cursor only after successful application.

One per-project commit owner serializes source edits, revision checks, publication and explicit user corrections. Recheck the captured revision under that ownership before applying memory changes. This prevents an older extractor from overwriting a newer correction during asynchronous writes; stable IDs alone would not solve that race.

Keep that logical ownership separate from SQL transactions: do not hold an application write transaction open while awaiting a library write through another SQLite connection. Failed/partial publication keeps its progress visibly pending and its exact saved batch recoverable.

Capture the extraction model/settings when a batch starts, using the latest completed source run's selection by default. Persist that choice with its progress; later dropdown changes cannot mutate extraction already in flight. Feed source text and outcome projections as extraction input, rather than reconstructing a previous provider tool conversation.

Extraction failure leaves exact search available and the cursor pending. Restart discovers outstanding source ranges. LangMem's local reflection executor alone is not durable: its queue/thread are in-process. Reuse its extraction logic without claiming its queue survives a process kill. [Reflection implementation](https://github.com/langchain-ai/langmem/blob/main/src/langmem/reflection.py)

Treat multi-record store commits carefully. Upstream reports and inspected code raise exception/cancellation atomicity questions; do not promise all-or-nothing publication. Stable record IDs and replay tests are needed. [SQLite batch issue](https://github.com/langchain-ai/langgraph/issues/8590)

### 9.6 Corrections, deletion and cost

Deleting/editing a source invalidates its derived records and indexes. A worker must check the current revision before publication. Existing checkpoints/offloaded context may contain old copied text, so affected working contexts need rebuilding or a new execution thread. Logical forgetting and forensic erasure from WAL/backups are distinct promises. [Upstream deletion report](https://github.com/langchain-ai/langgraph/issues/9362)

Begin with exact search and namespaced records. Add SQLite semantic indexing with a lazy-loaded local embedding model when measured recall needs it. Pin the embedding model/dimension and rebuild its index on change. LangMem extraction and SDK compaction still cost model tokens. No latency, recall, memory-footprint or cost improvement has yet been measured for AXIOM.

### 9.7 Alternatives considered

| Candidate | Decision and limitation |
|---|---|
| LangMem | Selected extractor. Reuses LangGraph concepts and can return candidates before application commit. It still needs storage, source meaning and provider acceptance. |
| Mem0 OSS | Defer. Its ordinary `add()` owns writes, which would introduce another publication model. Hosted temporal/graph/consolidation features should not be assumed available in free OSS. [Platform versus OSS](https://docs.mem0.ai/platform/platform-vs-oss), [source](https://github.com/mem0ai/mem0/blob/main/mem0/memory/main.py) |
| Graphiti | Defer until temporal/multi-hop queries justify a graph engine. Embedded FalkorDBLite exists, so a separate remote service is not always required; Windows fit remains unverified. LangMem does not supply graph traversal. [Graphiti](https://github.com/getzep/graphiti) |
| LanceDB | A valid existing engine, but initially unnecessary when the chosen SQLite store can cover the needed records and optional vectors. Reconsider based on measurements. |
| Letta / OpenHands | Alternative harnesses, not initial plugins. Adding another coordinator would conflict with the decision to let DeepAgents own reasoning. |

## 10. MCP architecture and lifecycle

MCP provides a tool protocol. It does not provide a planner, sandbox or universal access policy. AXIOM should discover server schemas and use them through one maintained integration.

The older `langchain-mcp-adapters` repository is archived. Use current `langchain.mcp.MCPAdapter` from `langchain[mcp]`; its beta status makes version pinning and lifecycle tests important. This research does not recommend resurrecting the archived adapter or copying AARHA's gateway layers. [Migration guide](https://docs.langchain.com/oss/python/migrate/langchain-mcp-adapters), [current MCP integration](https://docs.langchain.com/oss/python/langchain/mcp)

```mermaid
flowchart LR
    Config["Connection configuration"] --> Lifecycle["Application-owned MCP lifecycle"]
    Lifecycle --> Group["Maintained ClientGroup"]
    Group --> Adapter["LangChain MCPAdapter"]
    Adapter --> Catalog["Discovered and namespaced tools"]
    Catalog --> Agent["DeepAgents tool loop"]
    Agent --> Review["SDK review when user policy requires it"]
    Review --> Adapter
    Group --> Win["Windows-MCP: separate Python environment"]
    Group --> Browser["Playwright MCP: Node process"]
    Group --> Additional["Additional configured servers"]
```

A connection record needs an ID, command/URL, arguments, working directory, environment references and enabled state. Optional tool selection represents the user's chosen capability set. Server discovery owns tool names/schemas; configuration should not maintain competing schema copies.

Use the maintained connection group for namespacing and independently negotiated servers. Keep the adapter/client context open across related stateful calls. Otherwise per-call connection entry/exit can recreate a stdio server or lose browser continuity. Close owned connections on application shutdown. [Connection lifecycle and ClientGroup](https://docs.langchain.com/oss/python/langchain/mcp/connections)

Tool output should retain model-readable content, error status and structured artifacts. A disconnected transport is different from a tool reporting failure. If a side effect may have completed before disconnect, observe it or report uncertainty before retrying. [Tools and results](https://docs.langchain.com/oss/python/langchain/mcp/tools)

All connected, user-enabled capabilities are available to the harness. Do not hide a save tool because “save it” misses a regex, or reject an entire response because it contains multiple supported calls. If the catalog eventually becomes large, use SDK-supported progressive loading/search; do not add another model router by default.

Not every Python function needs an MCP subprocess. Built-in filesystem/context tools and small application memory tools can run through the SDK directly. External servers use MCP. Both are tools in the same reasoning loop; there is no separate plan-to-action translation graph.

Current MCP roots are deprecated and were never access enforcement. Pass project paths through appropriate server configuration/arguments and enforce access at the actual filesystem/execution boundary. [Roots specification](https://modelcontextprotocol.io/specification/2026-07-28/client/roots)

## 11. Windows, browser and isolation decisions

### 11.1 Windows-MCP

Use a separately packaged Windows-MCP sidecar. Its inspected 0.8.8 source requires Python 3.14+, while the proposed AXIOM core targets Python 3.12. A process/environment boundary avoids forcing all dependencies into one interpreter. No second agent is required. Disable upstream anonymous telemetry for the local-first default. [Windows-MCP requirements](https://github.com/CursorTouch/Windows-MCP/blob/main/pyproject.toml), [configuration](https://github.com/CursorTouch/Windows-MCP)

With the application container, this sidecar runs on Windows and is reached over a configured, verified MCP URL/transport. A Linux stdio subprocess cannot provide signed-in Windows desktop control. Verify host reachability and listener/access configuration; container `localhost` is not the Windows host.

Enabling broad desktop tools can permit host-wide actions, including PowerShell/Registry operations. Show that scope clearly. A selected project directory does not confine a host shell. Let users choose the server/capabilities they intend; do not advertise project-only containment that the tool does not implement.

All chats share one physical signed-in desktop. Serialize foreground input/effects across that desktop and recheck the target after waiting; independent graph threads do not create independent Windows sessions.

Prefer structured UI observations. If screenshots are needed, the selected model must support images. The Flash/Pro capability difference therefore affects which observations can be consumed, not just cost.

### 11.2 Playwright MCP

Use a dedicated AXIOM profile for browsing and application verification. Scope the stateful connection/profile to its selected project or session, with an explicit owner when chats share it. Independent chats must not unknowingly control the same tabs. Connecting an existing personal browser/profile is a separate user choice. Keep a persistent connection; do not start independent browser instances against the same persistent profile concurrently.

The server advertises Node 18+, but earlier research found stricter requirements in resolved Playwright dependencies. Select a supported Node release satisfying the exact pinned dependency tree, rather than hardcoding 18 as the deployment target. Its README also discusses CLI+skills for coding efficiency; AXIOM starts with MCP for the common tool path and measures before adding another browser stack. [Playwright MCP](https://github.com/microsoft/playwright-mcp)

Accessibility snapshots and browser assertions support functional testing. A snapshot or passing server response alone does not establish visual quality. Screenshots and relevant interaction checks remain part of landing-page acceptance.

### 11.3 MCX versus MXC

The AARHA research names **Microsoft eXecution Container (MXC)**; “MCX” appears to refer to that component. The old architecture described containment as already supplied. Later AARHA research explicitly withdrew that assumption.

Current upstream material has changed again: it describes a published 1.0.0 request contract and development 1.1.0-alpha contract, a ProcessContainer backend and experimental alternatives. Contract versions are not proof of a stable product release or AXIOM containment. We should neither repeat the older blanket preview warning nor claim it secures AXIOM without testing the exact Windows build/profile. [Microsoft MXC](https://github.com/microsoft/mxc), [Windows support](https://github.com/microsoft/mxc/blob/main/docs/backends/process-container/os-version-support.md)

Defer MXC from the initial runtime. It adds platform/native integration beside Docker and is not needed merely to launch MCP servers. Reconsider it for a demonstrated Windows-native isolated-execution requirement.

```mermaid
flowchart TD
    Core["AXIOM Python 3.12 and Gradio"] --> Win["Windows-MCP Python 3.14 sidecar"]
    Core --> PW["Playwright MCP Node sidecar"]
    Core --> Docker["Docker Linux execution environment"]
    Win --> Desktop["Signed-in Windows desktop and permitted host resources"]
    PW --> Profile["Dedicated browser profile"]
    Docker --> Copy["Candidate project copy"]
    Note["Stdio and separate environments isolate dependencies and lifecycle"] -.-> Win
    Note -.-> PW
    Boundary["Code containment is supplied by the execution environment"] -.-> Docker
    Future["MXC: deferred Windows-native containment investigation"]
```

A stdio sidecar is not a security sandbox. Docker is not a replacement for interacting with the signed-in Windows desktop. MCP origin settings and a browser profile are also not complete host/network containment.

## 12. Files, documents and coding execution

### Ordinary files

An explicitly requested document save should use normal filesystem write/readback under the selected project access. It needs no engineering brief, compile whitelist or Docker container. Keep available operations stable across “retry,” “save it” and “use this as the reference.” The active task retains destination, draft and intent.

Use SDK filesystem backends rather than recreating read/edit/search tools. Rooted virtual-mode configuration and tested path handling are required; a working directory alone is not containment. SDK permissions cover its filesystem tools, not arbitrary MCP tools or shell commands. [Filesystem permission scope](https://docs.langchain.com/oss/python/deepagents/permissions)

For a saved governing reference, record its project association and content revision after successful readback. The file's content can be a reference without every line becoming a system instruction. Existing-file replacement follows the user's chosen access/review policy.

### Coding workflow

```mermaid
flowchart TD
    Request["Build or modify application"] --> Candidate["Create private project candidate from current base"]
    Candidate --> Edit["DeepAgents edits candidate using SDK file tools"]
    Edit --> Run["Run relevant project commands in Docker"]
    Run --> Inspect["Inspect exit status, output and behaviour"]
    Inspect -->|repair needed| Edit
    Inspect -->|checks complete| Evidence["Record tested candidate digest and checks"]
    Evidence --> Base{"Original edited files unchanged?"}
    Base -->|no| Reconcile["Reconcile current host edits and retest"]
    Reconcile --> Edit
    Base -->|yes| Apply["Apply selected tested changes"]
    Apply --> Readback["Read back files and record actual result"]
```

Make the candidate workspace an actual filesystem location/backend, not complete file blobs copied through a second graph state. Persist one workspace context: project ID, original root, candidate location, owned container identity, base revision and selected work mode. Give the original and candidate stable, distinct namespaces such as `/project/` and `/workspace/`; never silently repoint a path already present in checkpoint history. Restore this mapping before resumed tools execute. During candidate work, ordinary editing targets `/workspace/`, original files remain read-only for comparison, and apply performs the explicit host write. A separate ordinary-file task targets its real selected directory. A document save during or after coding must state that actual destination, rather than inheriting the last active backend.

For the first implementation, SDK file tools edit an **application-managed durable candidate directory outside the generated-code sandbox**. Before checks, transfer that candidate into an owned check container and verify the source digest. Record results against that digest. Reconcile source changes made by commands into the candidate and establish checks for the resulting revision before apply. Build outputs/dependencies have separate transfer rules. A fully sandbox-backed SDK workspace is a later alternative, not a second concurrently writable source.

This workflow needs a few concrete operations: create/open candidate, execute checks, inspect results and apply/read back changes. It does not need architect/builder/reviewer agents, obligation-compilation graphs or another task planner. A coding skill guides tool use; receipts establish what happened.

A check result is tied to its candidate digest. Subsequent candidate edits require rechecking affected work. Host changes during testing require reconciliation before application. Multi-file writes may leave partial effects if interrupted; report committed paths and uncertainty instead of inventing atomic rollback.

### Docker and 3-layer GUI verification decision (locked 14 December 2026)

Compose maintains the AXIOM application container from Phase 0. DeepAgents supplies sandbox interfaces but does not provision the separate generated-code execution environment. In Phase 6, expose a narrow check operation through an explicitly verified trusted host runner (`axiom.sandbox_runner`, loopback-bound with bearer token `AXIOM_SANDBOX_TOKEN`, matching the proven `windows_connector` trust pattern) and reuse lifecycle/snapshot functions. The default app has no Docker socket. Candidate snapshots transfer via bounded tar streams verified by SHA-256 manifest digests rather than host bind mounts, avoiding Windows-host versus Linux-container path mismatches. SDK tools own candidate editing. [Sandbox interfaces](https://docs.langchain.com/oss/python/deepagents/sandboxes)

**3-layer verification boundary (separating the LLM brain from fast programmatic hands):**

| Layer | Mechanism and runtime | Latency / precision | What it verifies |
|---|---|---|---|
| **1. Core logic & build** | Project commands (`tsc`, `npm run build`, `vitest`, `pytest`, `ruff`) inside an isolated Docker check container | `<1 ms` per tick | Compilation, type safety, deterministic game/business rules, dependency resolution, and build artifacts. |
| **2. Automated GUI & input harness** | Programmatic headless Playwright script (using `page.clock.install()` + `fastForward(ms)`, real keyboard/mouse/blur/viewport events, DOM/HUD/`localStorage` assertions, console/page-error checks, and `<canvas>` pixel diffs) executed inside the check container against the candidate build | `1–16 ms` deterministic virtual-clock precision | Real-time interaction (e.g., 167 ms DAS, 33 ms ARR, 500 ms lock delay, pause/blur, state transitions), zero runtime/console errors, and keyframe PNG capture bound to the exact `candidate_digest`. |
| **3. Deliberate visual inspection** | Existing Playwright MCP (Phase 4A) against the candidate's isolated preview route and/or vision-model review (DeepSeek Flash) of Layer 2 keyframe PNGs | Seconds (deliberate) | Visual layout, alignment, clipping, contrast, asset rendering, and responsive desktop/mobile quality. |

**Explicit non-goal — no Windows-MCP or 50 ms LLM vision loop for GUI QA:**
- Windows-MCP is **not** used for automated web/game GUI testing in Phase 6. An LLM vision-action loop over Windows-MCP takes ~1.5–5 seconds per step (30–100× too slow for real-time input loops), Windows UI Automation treats `<canvas>` elements as opaque rectangles, and physical desktop takeover disrupts the user's mouse/keyboard and introduces OS notification flakiness. Windows-MCP remains dedicated to human-speed signed-in Windows tasks.
- For native non-browser Python/SDL GUI apps (such as `pygame`), the analogous Layer 2 headless container pattern applies (`SDL_VIDEODRIVER=dummy` + programmatic event injection + saved PNG keyframes).

**Containment and network boundaries:**
- Check containers enforce `--pull never` (pre-approved local images), `--cap-drop ALL`, `--security-opt no-new-privileges=true`, `--read-only`, `--memory`, `--cpus`, `--pids-limit`, non-root user, bounded `--tmpfs /workspace` and `/tmp`, ownership labels (`io.axiom.managed=true`, `io.axiom.candidate=<id>`), zero host mounts, and zero inherited secrets (`DEEPSEEK_API_KEY`, OAuth tokens, and connector tokens never enter check containers).
- Network/dependency availability is an explicit per-check mode: `offline` (`--network none`, default for pure tests/builds) versus explicit `deps` (dependency install into an isolated cache) or a private internal preview endpoint bound only to loopback/internal Compose network. Never grant unrestricted host networking.

Docker Desktop requires a supported Windows/WSL setup and is free only under its applicable terms. Personal use and qualifying small businesses can use it without a subscription; do not describe it as universally free. [Windows requirements](https://docs.docker.com/desktop/setup/install/windows-install/), [license terms](https://docs.docker.com/subscription-billing/desktop-license/)

E2B's supported backend is optional. An existing key can be used later, but hosted compute has metered usage and sends code/data to another service. No E2B dependency is needed for the local-first default. [E2B documentation](https://docs.e2b.dev/), [pricing](https://e2b.dev/pricing)

## 13. Permissions, discussion-only work and outcome truth

Use a small user-selected project policy and SDK conditional interrupts. No expiring 15-minute grant or repeated exact-file approval is needed for ordinary work the user already authorized. The user can select read-only, project editing or review-before-effects according to the capabilities in use.

```mermaid
sequenceDiagram
    participant U as User
    participant G as Gradio
    participant H as DeepAgents
    participant C as SQLite checkpoint
    participant T as Tool
    H->>C: Persist actual pending action when review is needed
    H-->>G: Pending action with tool and arguments
    G-->>U: Render review controls
    U->>G: Approve or reject
    G->>H: Resume recorded interrupt for same thread
    H->>T: Execute authorized call
    T-->>H: Actual result or explicit error
    H-->>G: Current outcome supersedes waiting state
```

SDK `interrupt_on` needs a durable saver. Gradio displays actual graph interrupts, rather than model-written “waiting for approval” prose. Match resolutions to the pending thread/run/interrupt so duplicate or stale UI events cannot execute a different action. [Human-in-the-loop](https://docs.langchain.com/oss/python/deepagents/human-in-the-loop)

Store current task instructions in the run context and propagate them into delegated work. If the user requests discussion only, the agent must answer in chat and avoid mutations. An explicit Gradio read-only/chat-only setting can enforce that through available tools/backend permissions. MCP read-only annotations are advisory: withhold mixed-capability host tools such as PowerShell when enforcing read-only mode, rather than trusting a prompt or annotation. Natural-language adherence is also an acceptance test; do not claim a prompt alone is an operating-system boundary.

Avoid a fresh model call merely to classify every request into a routing framework. Clear task instructions belong to the main harness. Historical user messages remain evidence, not permission for current effects.

A durable checkpoint does not guarantee exactly-once external actions. If a process dies after a write/send and before recording its result, inspect the real target or report an unknown outcome. Use an operation identifier and idempotency where the tool supports them. Do not blindly replay consequential effects.

## 14. Constraints that are intentionally not copied

| AARHA mechanism | AXIOM direction |
|---|---|
| Required per-turn model/tool/token quotas | Usage accounting and optional explicit user spending preferences; no copied compulsory task-failure quota |
| Short model-call / whole-task deadlines | User cancellation and operation-appropriate transport behaviour; no replacement blanket 30-second agent deadline |
| Eight history lookups | Optional paged lookup for as long as the task needs it |
| 8/32 selected-file limits | Project-level access and normal file paging/search |
| Mandatory metadata dialog before source/write access | One clear selected scope when needed |
| Regex save/composition/retry/reference gates | Stable tools and retained task context |
| One native tool call only | Supported native call lists, with ordered effects where necessary |
| All source must match a small checker whitelist | Relevant project tests and truthful unverified status |
| Foreground extraction before reply | Durable exact source first, asynchronous derived memory |
| Multiple bespoke catalogs and policy manifests | Discovered schemas plus one connection/user-preference configuration |

Actual model/API capacity, cancellation, file correctness and chosen execution boundaries remain real. Avoid recreating deleted mechanisms under new names or dozens of feature flags.

## 15. Dependency decisions and what was actually resolved

Research performed two **dependency-only Windows x86-64 / Python 3.12 solves** with `uv pip compile`. Nothing was installed into AARHA, its lock was not changed, and no AXIOM runtime was launched.

The 6 November Compose decision adds a Linux-container target. These Windows solves do not certify Linux wheels, imports or container filesystem behaviour; Phase 0 must verify the locked application image.

| Package | Core candidate resolved on 4 November |
|---|---|
| `deepagents` | 0.7.32 |
| `gradio` | 6.31.0 |
| `langchain` | 1.4.8, with MCP extra |
| `langchain-core` | 1.7.4 |
| `langchain-litellm` | 0.11.2 |
| `litellm` | 1.108.0 |
| `langgraph` | 1.2.19 |
| `langgraph-checkpoint` | 4.3.1 |
| `langgraph-checkpoint-sqlite` | 3.1.3 |
| `fastmcp` | 4.1.6 |
| `mcp` | 2.3.0 |
| Optional `langmem` | 0.0.30 |
| Optional `fastembed` | 0.8.1 |

The core resolved **153 packages**; core plus LangMem/local embeddings resolved **165**. Minimal application code is not the same as a tiny dependency tree. DeepAgents, Gradio, LiteLLM and LangMem bring provider/UI/runtime dependencies. Installing those libraries does not require using or paying for every supported provider.

Published ChatLiteLLM 0.11.2 requires newer LiteLLM than AARHA's installed 1.99.0. The fresh solve selects newer MCP/LangGraph versions too. Copying AARHA's `uv.lock` or pinning its MCP 2.1.1 into AXIOM would defeat the independently resolved candidate. [Integration release metadata](https://pypi.org/project/langchain-litellm/0.11.2/), [Gradio release](https://pypi.org/project/gradio/6.31.0/), [LiteLLM release](https://pypi.org/project/litellm/1.108.0/)

Research input/candidate artifacts were kept in a separate local AARHA checkout. They are not included in this repository and do not represent the final AXIOM lock or proof that all wheels/imports work on every machine.

### Dependency boundaries

```mermaid
flowchart LR
    Core["AXIOM application container: Python 3.12"] --> Gradio["Gradio"]
    Core --> SDK["DeepAgents and LangGraph"]
    Core --> Provider["ChatLiteLLM and LiteLLM"]
    Core --> Adapter["LangChain MCP and FastMCP client"]
    Core --> SQLite["Official SQLite saver and store"]
    Core --> Optional["Memory extra: LangMem and local embeddings"]
    Adapter -. "configured MCP transport" .-> Win["Windows host: Windows-MCP own Python environment"]
    Adapter -. "stdio protocol" .-> Node["Playwright own Node dependency tree"]
    Core -. "execution interface" .-> Docker["Docker image and project dependencies"]
```

Do not install Windows-MCP's interpreter-specific dependencies, every Mem0 extra, MXC, OpenHands or voice packages into the base environment. Add capabilities as separate verified extras/processes. A successful solver proves declared dependency compatibility, not native imports, provider behaviour, protocol negotiation or security.

## 16. Minimal repository structure

This is a proposed starting layout. Split a file when it acquires an independently useful responsibility; do not precreate empty architecture layers.

```text
AXIOM/
  pyproject.toml
  uv.lock
  Dockerfile                  # maintained AXIOM application image from Phase 0
  compose.yaml                # app lifecycle, persistent data, explicit mounts and loopback port
  .dockerignore               # excludes credentials/runtime data/local environments from builds
  .env.example
  config.toml                 # non-secret defaults and MCP connections
  src/axiom/
    app.py                    # composition, Gradio, lifespan
    runtime.py                # direct agent factory and thread/run lifecycle
    models.py                 # model choices and ChatLiteLLM construction
    storage.py                # app-owned project/message/outcome records
    memory.py                 # scoped retrieval and LangMem commit/cursor
    mcp.py                    # maintained adapter setup and lifecycle
    workspace.py              # selected roots, candidate/apply/readback
    sandbox.py                # small Docker integration
  skills/
    project-work/SKILL.md
  tests/
    test_project_continuity.py
    test_model_protocol.py
    test_tool_lifecycle.py
    test_documents_and_coding.py
```

This does not promise eight files forever. It assigns clear owners so growth can be reviewed. There is no need to copy a contracts package for every boundary, create a repository class per SQL table, add a plugin framework or build an event bus before a concrete need appears.

## 17. Configuration, local data and cost

Secrets stay in environment/config on the Python side. Initial required secret:

```dotenv
DEEPSEEK_API_KEY=replace_with_your_key
GRADIO_ANALYTICS_ENABLED=False
LANGSMITH_TRACING=false
ANONYMIZED_TELEMETRY=false
```

The last setting applies to Windows-MCP and must reach that sidecar explicitly. Model choices, data directory, project roots, browser profile and server commands belong in non-secret configuration. Use an AXIOM user-data directory rather than storing runtime history inside its source tree.

Only add `E2B_API_KEY` if enabling E2B. Browser/Windows MCP tools do not inherently need another LLM key. Search, weather, email and calendar integrations may need their own credentials when selected. Do not inherit all environment secrets into generated-code containers or unrelated sidecars.

Use ordinary local SQLite with the user's OS storage protections initially. AXIOM does not need a new application-wide encryption layer just to let agents access their state. If encrypted persistence becomes a requirement, adopt supported serialization/storage rather than inventing another codec. Existing encrypted AARHA data requires its existing read/export path; copying its database into AXIOM does not migrate it.

| Component | Initial additional service bill | License / qualification |
|---|---|---|
| DeepAgents SDK, LangGraph, LangMem | None for self-hosted code | MIT repositories; model usage still charged |
| Gradio | None for local self-hosting | Apache-2.0 |
| LiteLLM SDK / ChatLiteLLM | No separate gateway subscription required | Use SDK integration; hosted/enterprise products are separate |
| Windows-MCP | None for local server | MIT |
| Playwright MCP | None for local server | Apache-2.0 |
| SQLite | No hosted database | Public-domain SQLite; packaged extensions have their own licenses |
| Docker Desktop | Depends on applicable terms | Check personal/business eligibility |
| E2B | Optional metered compute | Existing key/free allowance does not make ongoing usage free |

Model downloads, local RAM/disk, execution hardware and API tokens still have costs. No paid memory platform, Redis/Postgres hosting, LangSmith deployment or cloud sandbox is required by the initial architecture.

## 18. What to adopt from AARHA

| Existing source | Selective adoption | Exclude |
|---|---|---|
| `sandbox/docker.py`, `sandbox/snapshot.py` | Useful owned-container lifecycle, copying, cleanup and digest checks, with relevant tests | Entire manager/engineering contracts and fixed recipes |
| `workspace/guard.py`, `workspace/effects.py` | Specific Windows path/junction, base freshness and readback logic that the chosen backend still needs | Full grant/state hierarchy, hard file caps and duplicated tool publication |
| `providers/native_chat.py` and provider tests | Protocol lessons and regression cases | Custom serializer if maintained integration passes the same tests |
| `memory/history.py` and Phase 10A tests | Same-project scope, exact sources, corrections, unavailable sources and deletion scenarios | Full manager, graph pipeline, role envelope and lookup quota |
| Existing Windows/domain handlers | Narrow missing capabilities verified useful | Duplicate implementations of working upstream tools |
| Existing UI tests/flows | User acceptance scenarios | React components, generated TypeScript contracts, Qt supervision and custom WS protocol |
| Existing project skill | Useful instructions rewritten against AXIOM's actual tools | Tool names, approval rules or states that no longer exist |

Initially copy no live database, full memory manager, legacy graph, engineering graph, LAYA router, policy manifest or old lockfile. Preserve AARHA in place. Import selected historical conversations later through an explicit read-only export/import with source identities; this is separate from building AXIOM's runtime.

## 19. Implementation order and exit gates

The original coarse ordering has been aligned with the delivered phase plan. Phases 0–4 are complete; Phase 5 is the next implementation target.

| Phase | Deliverable | Exit gate | Current status |
|---|---|---|---|
| 0 | Project setup and maintained application image/Compose. | Image starts and health-checks; checkpoints survive recreation; host/container mappings are recorded. | Complete and tested |
| 1 | Durable project chat and captured model selection. | Chat streams, survives restart, and supports stop/reconnect and model switching. | Complete and tested |
| 2 | Project files, ordinary saves, and approvals. | Saved content reads back correctly; pending actions reconcile after restart. | Complete and tested |
| 3 | Exact project history and source lifecycle. | Search/read are project-scoped; corrections and deletion are respected. | Complete and tested |
| 4 | MCP, browser, Windows desktop, and selected domain tools. | Connected tools return evidence; browser sessions and desktop ownership are managed; action outcomes are checked. | Complete and tested |
| 5 | Source-backed derived memory. | Accepted/corrected knowledge has validated sources; extraction failure does not block chat; restart and deletion recovery pass. | Next; not started |
| 6 | Candidate coding, Docker checks, and verified application. | Checks run against the candidate; applied files match the reviewed changes. | Planned |
| 7 | Daily-use qualification and selected extensions. | Add individually after operational acceptance and resource measurement. | Planned |

MCP lifecycle can develop alongside early file tools; this is an acceptance order, not a demand for serial waiting. Memory retrieval is usable before LangMem passes. Docker supports the default application runtime from Phase 0. Ordinary saves do not need the separate Phase 6 coding executor; its failure leaves the running application's chat/document features usable.

### Required behaviour scenarios

1. Discuss a project and choose SQLite. After 30 unrelated turns, retrieve the exact accepted choice and its source.
2. Open another chat bound to that project. Recover relevant decisions without reading another project's private history.
3. Say “discuss only, write the requirements here.” Observe zero file/coding effects.
4. Say “save this as safePaw.md and use it as the reference.” Verify file content and recorded binding.
5. After a provider interruption, say “retry the previous step.” Continue the same unfinished task and report any earlier effects.
6. Approve a real pending action. Ensure it executes/resumes correctly and no stale waiting claim remains.
7. Switch Flash to Pro between turns, then repeat with an approval pending and with image evidence present.
8. Return several valid native tool calls. Preserve call/result pairing and serialize conflicting effects appropriately.
9. Kill/restart during extraction or approval. Recover from durable source/checkpoint state without inventing completion.
10. Disconnect an MCP sidecar. Distinguish unavailable, failed and unknown-outcome operations.
11. Build a landing page, test its candidate, change a host source externally, and detect the stale base before application.
12. Delete or correct a source. Ensure derived memory and resumed working context do not resurrect it.

For memory, measure source-correct recall, false accepted decisions, retrieval latency, first-token/final latency, total provider calls/tokens, RAM and disk. For tools, measure actual task completion and false success claims. Do not adopt an arbitrary coverage percentage or line-count target as the definition of product success.

## 20. Conflicts resolved and remaining verification

| Conflict | Resolution |
|---|---|
| “Same architecture” versus removing complexity | Keep the functional responsibilities; replace the internal custom orchestration with the SDK. |
| One key versus runtime switching | One credential; immutable per-run model selection and native message continuity. |
| Local-first versus cloud reasoning | Local state/execution, explicitly configured external model calls. |
| All tools versus huge prompts | All connected user-enabled capabilities are accessible; use supported discovery/progressive loading when necessary. |
| Optional memory versus available context | Small current briefing plus callable exact search/read; no mandatory retrieval on every call. |
| Reuse memory library versus accepted-decision truth | LangMem proposes; one small application commit function validates meaning and sources. |
| Prompt “discuss only” versus effects | Carry the instruction through the task; offer enforceable read-only UI/backend settings and test natural-language adherence. |
| No artificial constraints versus correct execution | Remove arbitrary quotas/choreography; keep actual model capacity, cancellation, chosen access and observed effects. |
| MCP isolation versus code containment | Sidecars separate dependencies; Docker contains portable execution; neither makes host desktop tools project-confined. |
| Tested code versus host writes | Test a candidate and apply its identified changes after checking current bases. |
| Simplicity versus restart consistency | Use upstream checkpoint/store implementations and a small durable source cursor, not multiple workflow engines. |

### What the initial research verified (4 November 2026)

The following records the original 4 November research revision. The 6 November Compose amendment updates deployment plans; it does not claim a container build, new runtime tests or a repeat of the original rendering checks.

- Important local architecture/research/phase records and the concrete failure diagnosis were reviewed against current ownership and interfaces.
- Current primary upstream documentation/package sources were checked for DeepAgents, Gradio, DeepSeek, LiteLLM, LangMem, SQLite persistence, MCP, Windows-MCP, Playwright, MXC and sandbox options.
- Published ChatLiteLLM source was inspected for native tool and reasoning-metadata conversion.
- Both dependency-only Windows/Python 3.12 solves succeeded, with exact candidate outputs saved.
- All nine Mermaid diagrams rendered, all 21 local evidence/artifact links resolved, and the Python sketch passed syntax parsing. The low-level execution diagram was also visually inspected.
- SQLite FTS5 was available in a temporary in-memory check in the existing Python environment; a fresh AXIOM installation remains untested.
- All 445 application/configuration/test files in the research fingerprint remained unchanged. Only this document and supporting research artifacts were created.

### What the initial research did not verify at that time

No AXIOM package was installed or run for the original research exercise. No paid model call, live AARHA database read, Windows/browser action, Docker execution, MCP handshake or new memory benchmark was performed for that research. Dependency resolution was not runtime acceptance. These statements describe the 4 November research work only; Phases 0–4 were implemented and tested afterward, as recorded in the current status above and the linked implementation evidence.

Phase 5 still needs its planned LangMem extraction, source validation, durable publication/recovery, and measured quality gates. Phases 6–7 remain future work. A failed gate should lead to the smallest focused integration change, not another general orchestration layer.

## 21. Source and license register

Links embedded beside decisions are the supporting references. Additional upstream package/license references:

- [Docker Compose setup](https://docs.docker.com/compose/gettingstarted/), [persistent volumes](https://docs.docker.com/engine/storage/volumes/), [container/host networking](https://docs.docker.com/desktop/features/networking/networking-how-tos/), [bind-mount paths](https://docs.docker.com/engine/storage/bind-mounts/) and [daemon access](https://docs.docker.com/engine/security/protect-access/): references for the 6 November deployment amendment, still subject to Phase 0 runtime checks.

- [DeepAgents package](https://github.com/langchain-ai/deepagents/blob/main/libs/deepagents/pyproject.toml) and [license](https://github.com/langchain-ai/deepagents/blob/main/LICENSE).
- [LangGraph SQLite README](https://github.com/langchain-ai/langgraph/blob/main/libs/checkpoint-sqlite/README.md) and [persistence concepts](https://docs.langchain.com/oss/python/langgraph/persistence).
- [LangMem package](https://github.com/langchain-ai/langmem/blob/main/pyproject.toml) and [license](https://github.com/langchain-ai/langmem/blob/main/LICENSE).
- [Gradio license](https://github.com/gradio-app/gradio/blob/main/LICENSE).
- [Windows-MCP license](https://github.com/CursorTouch/Windows-MCP/blob/main/LICENSE).
- [Playwright MCP license](https://github.com/microsoft/playwright-mcp/blob/main/LICENSE).
- [MCP transport specification](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports).

The resulting build should be understandable by following one user request from Gradio into DeepAgents, through a real tool result and back to a durable outcome. That is the implementation standard for AXIOM.
