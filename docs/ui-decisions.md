# AXIOM UI/UX decisions and implementation checklist

The [React workspace handoff](react-workspace.md) covers the replacement of the
Gradio presentation. The visual and interaction requirements below guided the
port. The Gradio implementation and checks describe the earlier UI.

Status: implementation complete, 8 November 2026. The coded regression tests are checked separately from visual acceptance. Final browser, responsive-layout and container acceptance belong to the user, as requested. See [the manual checklist](ui-manual-checks.md).

## Agreed product decisions

- [x] Keep Gradio and the existing application-owned DeepAgents runtime.
- [x] Use **#7A1C1C** as the primary accent, replacing the earlier cyan proposal.
- [x] Use related burgundy, warm charcoal, muted rose and off-white colors. Keep body text easy to read; reserve monospace for short technical labels.
- [x] Give the interface a polished, technical appearance through layout, contrast, restrained gradients, borders and spacing.
- [x] Place project selection and the current project's chats in a collapsible left sidebar.
- [x] Make the conversation the main workspace, with a compact project/chat header and a composer below it.
- [x] Place **Model for the next message** beside the composer. Active, queued and resumed runs retain their captured model.
- [x] Put inspection details in an optional right **Activity** sidebar. Start it closed.
- [x] Move project/chat creation fields and advanced diagnostics out of the main reading flow.
- [x] Display a collapsible **work trace**, containing provider-exposed reasoning and observed agent/tool activity. This is separate from the final answer.
- [x] Show the work row immediately after submission is accepted. While queued it says Queued; once executing it says Working, with measured execution time.
- [x] On completion, show **Worked for ...** above the answer. The work trace remains available for inspection.
- [x] Consume native reasoning chunks as emitted. Render in modest batches; preserve the user's expansion choice and scroll position.
- [x] Keep normal answer text separate and allow it to stream in the conversation as before.
- [x] Use a small textual state indicator. The earlier orbital core, particle effects and animated loading panel are superseded.
- [x] Make no paid API calls during development or acceptance tests for this change.

## Appearance and interaction specification

The left sidebar is approximately 250 pixels wide on desktop. It contains the AXIOM identity, project selector, conversation list and compact creation controls. Projectless chats remain supported. Titles are plain text, not executable HTML.

The main column uses a dark charcoal background, warm burgundy selected surfaces and the exact #7A1C1C accent for the main Send action. Pale rose highlights provide readable secondary accents on dark backgrounds; a dark brand color is not used as small text against another dark surface. The chat uses available height rather than a small fixed 440-pixel box. Native message scrolling keeps the composer accessible and respects reading older messages.

The composer contains the message field, next-message model, Send and contextual Stop/Resume actions. Sending during an active run queues another request. Work cannot be resumed while cancellation is still draining. Recovery information is expressed in ordinary language, with technical detail available in Activity.

### Compact layout revision — 8 November 2026

Following the user's screenshot review, the header is a single 30-pixel desktop row with the chat title and project beside each other. The bottom composer starts with one text line and a compact controls row, targeting roughly one third of its previous height. It remains in the main column's flex layout, flush with the bottom, so it does not overlay the scrolling conversation. Longer Shift+Enter drafts can grow to four lines; touch controls retain accessible minimum sizes.

The model picker has a fixed 150-pixel footprint instead of growing across the controls row. Status shares that row, leaving space for later upload controls without adding disconnected buttons now. **Enter submits; Shift+Enter adds a line.** Both Enter and Send use the existing submission handler and durable submission identity. Native Gradio textbox behavior supplies the shortcut without an additional keyboard listener.

Each run's work trace belongs beside that run's answer, not in a single global panel that changes identity when another request starts. Reasoning is the content the configured provider actually exposes. Graph state updates, tool requests and tool receipts are events; they are not invented reasoning text. No stream can show provider characters before they arrive.

The right sidebar shows the selected run's captured model, state, outcome and recorded usage, with advanced diagnostics collapsed. Later file access, approvals, MCP integrations, memory and code changes retain their owning phases; this UI does not advertise disconnected capabilities.

## Implementation plan and ownership

1. **Preserve the execution boundary.** Keep app-owned workers, durable IDs, native checkpointing, submission deduplication and SDK cancellation. The UI observes and controls those existing services.
2. **Project work evidence.** Read native reasoning chunks separately from answer text. Associate entries with run and native message/tool IDs, preserving order and distinct tool cycles. Store only presentation trace records in run outcome metadata, outside conversation sources and derived memory. Never send this UI trace back as a second model history.
3. **Record timing honestly.** Measure active execution segments, excluding queue time and process downtime. Save timing at natural SDK update boundaries and finalization. Mark uncertain crash tails rather than treating downtime as work.
4. **Use native presentation.** Use Gradio sidebars, selectors and Chatbot thought-message metadata for expandable work rows. Keep normal answer rendering and native sanitization. Use stable component IDs for local CSS.
5. **Keep rendering economical.** Reuse the existing half-second polling and stale-response guards. Avoid extra requests per token, artificial typewriter effects, remote fonts, canvas animation, a frontend framework or a second streaming system. Skip unchanged message projections where possible.
6. **Verify real boundaries.** Run coded cases for native chunks, SQLite persistence, Stop/Resume and Gradio request processing with offline model fixtures. Leave browser inspection, responsive layout and container acceptance to the user; list the steps and expected results explicitly.

### Files

- `src/axiom/app.py`: native workspace layout, UI projection, callbacks and application resource lifespan.
- `src/axiom/ui.css`: local burgundy design tokens and responsive styling.
- `src/axiom/runtime.py`: reasoning/activity projection and measured timing over the existing SDK stream.
- `tests/test_runtime.py`: offline native SDK work-trace, ordering, timing, recovery and cancellation checks.
- `tests/test_app.py`: Gradio transport, native thought metadata, selection guards and presentation tests.
- `tests/ui_preview.py`: isolated offline browser acceptance fixture; never loads project credentials or invokes a provider.

Refer to the AARHA codebase for visual or workflow context where needed. Reuse concepts selectively; retain AXIOM's simpler module boundaries and native SDK types.

## Acceptance checklist

- [x] Project/chat navigation, creation and durable chat URLs work through coded Gradio request-processing tests.
- [ ] Theme assets are packaged and present in the maintained application container.
- [x] Coded projection tests separate reasoning from normal answer text and associate it with the correct run.
- [x] Coded SDK/SQLite tests reopen completed traces and answers without another model call. Container recreation remains a user check.
- [x] Multiple model/tool cycles retain distinct observed events without duplicating reasoning or answers in coded cases.
- [x] Stop, queued work, Resume and captured model selection preserve the existing invariants in coded cases.
- [x] Cancellation in progress cannot enable premature Resume in coded cases.
- [x] Coded projection tests keep later queued trace positions stable and reject stale chat/selector responses.
- [ ] Actual expansion choice and scroll position remain stable in the browser across polling and queued requests.
- [ ] Desktop and narrow layouts remain usable; native keyboard controls and visible focus remain available.
- [x] Native sanitization is enabled, custom HTML tags are disabled and tool text uses safe code fences. Browser adversarial-input checks remain manual.
- [x] Final focused coded cases: **32 passed**; Ruff check and formatting passed. No browser automation is part of this completion gate.
- [ ] The user completes broader regression/container checks and visual acceptance from the manual checklist.
- [x] No paid API calls were made while implementing or checking this UI change.

## Evidence

The implementation uses the existing dependencies and schema. Reasoning deltas remain native SDK data; their display receipts are saved under `run.outcome.work_trace`, outside exact conversation sources and derived memory. Trace persistence happens at model/tool update boundaries and finalization, not once per token. Each run reserves stable user/trace/answer presentation rows so earlier answer updates cannot remount a later queued trace.

The earlier automated run passed `69` cases, with one platform-specific skip and two live cases explicitly deselected. That was before the final small label/style refinements; it is historical evidence rather than final visual acceptance. The current focused run passed **32** coded cases in `tests/test_app.py` and `tests/test_runtime.py`; exact results are recorded in [compatibility evidence](compatibility.md#ui-refinement--8-november-2026).

On 8 November the user assigned browser/UI and other manual checks to themselves. No further browser checks or container startup were performed after that instruction. Docker Desktop's Linux engine was unavailable during the completion audit; no container test result is claimed for the final UI revision.

Completed work recorded before this UI change may lack work-trace receipts and timing. Its retained answers still display; the UI does not invent historical reasoning or durations. During a process crash, the uncheckpointed tail of a partial trace can be lost. Recorded timing is marked incomplete instead of counting process downtime as work.
