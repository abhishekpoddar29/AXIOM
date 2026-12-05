# Phase 1: durable project chat

Design date: 7 November 2026, Asia/Kolkata. This implements Section 7 of
[the phase guide](../AXIOM_Phase.md) against the existing locked Phase 0 stack.
Implementation and acceptance completed on the same date. [Compatibility evidence](compatibility.md#phase-1-status--7-november-2026) records the final host/container suites and actual browser/provider/recreation checks.

UI refinement, 8 November 2026: the burgundy workspace and separate collapsible
provider reasoning/work trace are implemented. [UI decisions](ui-decisions.md)
record the agreed design and coded checks. Final visual and container acceptance
are assigned to the user in [the manual checklist](ui-manual-checks.md); this does
not change the historical Phase 1 provider acceptance above.

## Scope and ownership

The delivery is text chat with stable projects/chats, captured Flash/Pro selection,
streaming, reconnect, Stop and explicit recovery. Project files, MCP connections,
source search, derived memory and generated-code execution retain their later phases.

| Module | Responsibility |
|---|---|
| `records.py` | Small project/chat/run/source records, without an SDK state mirror. |
| `storage.py` | Versioned AXIOM tables, atomic submission/results and a process lease. |
| `runtime.py` | One DeepAgents factory, queued per-chat tasks, stream projection and recovery. |
| `app.py` | Resource lifespan and Gradio controls that observe the run service. |
| `models.py` | Native model construction using validated settings. |

The official `AsyncSqliteSaver` owns its own tables in `axiom.sqlite3`; AXIOM uses
separate connections and `axiom_` tables. App transactions are short and never await
model execution. An OS-held file lease rejects another application writer using the
same data directory. The lock file is retained; releasing the descriptor releases
ownership even after process failure.

## Implementation sequence

1. Add identities, schema setup, exact sources and database uniqueness. Prove duplicate
   submissions and result finalization are idempotent before connecting the model.
2. Connect the existing native model to one SDK graph and official saver. Use
   checkpointed `StateBackend` scratch; no user-project or host execution backend.
3. Persist a user source and immutable selection, then enqueue one app-owned task per
   chat. Independent chats may progress concurrently. A second same-chat request waits.
4. Project native SDK message/update streams into provisional display text. Retain
   native messages and protocol reasoning in the SDK; archive exact useful content and
   observed tool results separately. Persist the result before showing completion.
5. Add selectors, text input, next-run model choice, Stop, Resume and status/usage.
   A short polling callback reads runtime views; a browser handler never owns the model
   task. A durable chat URL reconnects the page to the same conversation.
6. Reconcile both crash gaps, then test the complete application in the Linux image
   and rebuild the maintained Compose service while retaining its volume.

## Execution and recovery rules

- Each submission has a client submission ID, immutable run ID and deterministic user
  message/source ID. Repeated delivery of the same ID returns the original run;
  changing its payload is a conflict.
- Capture model ID/options/capabilities, provider endpoint and credential-variable
  name, project/chat identity, discussion/scratch access and graph/prompt/schema/package
  identity. Never persist a credential in that selection.
- Use native `HumanMessage(id=user_source_id)` and SDK configuration metadata to
  attribute checkpoints to a run. An earlier completed checkpoint cannot complete a
  newer submission that has not reached the SDK.
- A completed compatible checkpoint awaiting application finalization is archived
  without invoking the model or tools again. A committed submission without a
  checkpoint can be invoked once using its existing source identity.
- Work interrupted inside the graph remains explicitly unfinished. Stop cancels the
  actual invocation, closes/drains stream cleanup, records known checkpoint results
  and leaves an interrupted run with a cancellation reason. Resume continues that
  captured run; later queued requests wait rather than overwrite its unfinished cycle.
- A genuine SDK review interrupt is reported as paused; Phase 1 does not invent an
  approval decision. The corresponding controls belong to Phase 2.
- Startup never automatically retries uncertain in-flight effects. It recovers a
  durable completed result, starts genuinely queued work, or exposes an interrupted
  run for explicit continuation. Changed execution identity blocks incompatible resume.
- Flash/Pro selection affects the next submitted run. Active and resumed work uses
  its captured selection. Phase 1 accepts text only and explicitly refuses incompatible
  image or provider history rather than silently dropping it.
- Render queued requests and replies grouped by their run, retaining separate durable
  source order. Polling must preserve the next-run model selector and must not repaint
  another selected chat with a delayed response.
- Archive completed intermediate tool turns before compaction. Keep the terminal
  assistant source and final run outcome in one transaction. Native request controls
  use LiteLLM's supported `extra_body` for effort so the provider receives the selected value.
- Browser-projected selectors are validated against durable records in callbacks;
  initial Gradio dropdown choices are not the authority for project/chat membership.

## Verification

Use deterministic models with actual SDK graphs and SQLite for queue ownership,
cross-chat concurrency, cancellation, compatibility, duplicate submission/results and
the two crash gaps. Use actual Gradio/FastAPI lifespan for startup, reconnect and
resource cleanup. Test the process lease with an independent process and test the
maintained container with isolated data. Keep real provider acceptance separate from
these checks; a skipped or failed live gate remains visible.

Refer to AARHA's session-continuity and durable-checkpoint scenarios and its narrow
runtime lease implementation. Preserve their useful behaviour without importing its
SessionManager, custom state envelopes, encryption framework or second agent loop.
