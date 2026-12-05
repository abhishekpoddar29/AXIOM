"""Gradio presentation over the application-owned durable chat runtime."""

from __future__ import annotations

import json
import re
from contextlib import asynccontextmanager
from html import escape
from pathlib import Path
from typing import Any
from uuid import uuid4

import gradio as gr
from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from axiom.config import Settings
from axiom.diagnostics import build_report


def _theme() -> gr.themes.Base:
    """A local theme: no downloaded fonts, stylesheets, or theme dependency."""
    burgundy = gr.themes.colors.Color(
        name="axiom-burgundy",
        c50="#fff5f3",
        c100="#f9e4e1",
        c200="#edc6c1",
        c300="#dca09a",
        c400="#be706a",
        c500="#9e4843",
        c600="#8b2e2b",
        c700="#7A1C1C",
        c800="#641919",
        c900="#4b1717",
        c950="#2a0d0d",
    )
    return gr.themes.Base(
        primary_hue=burgundy,
        secondary_hue=gr.themes.colors.zinc,
        neutral_hue=gr.themes.colors.zinc,
        font=["Inter", "ui-sans-serif", "system-ui", "sans-serif"],
        font_mono=["ui-monospace", "SFMono-Regular", "Consolas", "monospace"],
    ).set(
        body_background_fill="#111011",
        body_background_fill_dark="#111011",
        body_text_color="#eee9e6",
        body_text_color_dark="#eee9e6",
        body_text_color_subdued="#a79e9a",
        body_text_color_subdued_dark="#a79e9a",
        background_fill_primary="#191718",
        background_fill_primary_dark="#191718",
        background_fill_secondary="#211d1e",
        background_fill_secondary_dark="#211d1e",
        block_background_fill="#191718",
        block_background_fill_dark="#191718",
        block_border_color="#332d2e",
        block_border_color_dark="#332d2e",
        input_background_fill="#211d1e",
        input_background_fill_dark="#211d1e",
        input_border_color="#3a3132",
        input_border_color_dark="#3a3132",
        button_primary_background_fill="#7A1C1C",
        button_primary_background_fill_dark="#7A1C1C",
        button_primary_background_fill_hover="#923030",
        button_primary_background_fill_hover_dark="#923030",
        button_primary_text_color="#fff5f0",
        button_primary_text_color_dark="#fff5f0",
        button_secondary_background_fill="#292325",
        button_secondary_background_fill_dark="#292325",
        button_secondary_text_color="#ded5d1",
        button_secondary_text_color_dark="#ded5d1",
        border_color_primary="#332d2e",
        border_color_primary_dark="#332d2e",
    )


def _plain_markdown(value: Any) -> str:
    return re.sub(r"([\\`*_{}\[\]()#+.!|>~-])", r"\\\1", escape(str(value)))


def _trace_message(trace: dict) -> dict:
    """Project native reasoning and factual tool events into a native thought."""
    parts = []
    for entry in trace.get("entries", []):
        text = str(entry.get("text") or "")
        kind = entry.get("kind")
        if kind == "reasoning":
            parts.append(f"**Reasoning**\n\n{text}")
        elif kind in {"tool_call", "tool_result"}:
            name = _plain_markdown(entry.get("name") or "Tool")
            label = "Tool request" if kind == "tool_call" else "Tool result"
            # Provider/tool text cannot terminate the code fence we construct.
            fence = "`" * max(3, max((len(x) + 1 for x in re.findall(r"`+", text)), default=3))
            parts.append(f"**{label} · {name}**\n\n{fence}text\n{text}\n{fence}")
        elif text:
            parts.append(_plain_markdown(text))
    pending = trace.get("status") in {"queued", "running", "stopping", "cancelling"}
    label = str(trace.get("label") or ("Working" if pending else "Worked"))
    elapsed = int(max(0, trace.get("elapsed_ms", 0)) / 1000)
    has_timing = bool(trace.get("started_at")) or trace.get("elapsed_ms", 0) > 0
    minutes, seconds = divmod(elapsed, 60)
    duration = f"{minutes}m {seconds:02d}s" if minutes else f"{seconds}s"
    if trace.get("timing_incomplete"):
        label = f"{label} · {duration} recorded"
    elif label == "Worked" and has_timing:
        label = f"Worked for {duration}"
    elif trace.get("status") != "queued" and has_timing:
        label = f"{label} · {duration}"
    metadata = {
        "id": trace["id"],
        "title": label,
        "status": "pending" if pending else "done",
    }
    return {
        "role": "assistant",
        "metadata": metadata,
        "content": "\n\n".join(parts)
        or (
            "Waiting to start."
            if trace.get("status") == "queued"
            else "Waiting for the model."
            if pending
            else "No reasoning or tool activity was recorded."
        ),
    }


def _conversation_messages(view: dict) -> list[dict]:
    """Reserve three native rows per run, preserving index-owned thought state."""
    messages = view.get("messages", [])
    run_ids = view.get("message_run_ids", [])
    traces = {trace["run_id"]: trace for trace in view.get("work_traces", [])}
    if not traces or len(run_ids) != len(messages):
        return [{"role": message["role"], "content": message["content"]} for message in messages]
    content = {run_id: {"user": [], "assistant": []} for run_id in traces}
    unassigned = []
    for index, message in enumerate(messages):
        run_id = run_ids[index]
        if run_id in content and message["role"] in content[run_id]:
            content[run_id][message["role"]].append(message["content"])
        else:
            unassigned.append({"role": message["role"], "content": message["content"]})
    projected = []
    for run_id, trace in traces.items():
        # Phase 1 is text only. Each public message is included once, in order;
        # SDK tool cycles must not insert new native message components ahead
        # of a later queued run's thought. Empty answer rows reserve that slot.
        projected.extend(
            [
                {"role": "user", "content": "\n\n".join(content[run_id]["user"])},
                _trace_message(trace),
                {"role": "assistant", "content": "\n\n".join(content[run_id]["assistant"])},
            ]
        )
    return [*projected, *unassigned]


def _usage_markdown(usage: dict) -> str:
    if not usage:
        return "No usage has been recorded for this work."
    names = {
        "input_tokens": "Input tokens",
        "output_tokens": "Output tokens",
        "total_tokens": "Total tokens",
        "cached_tokens": "Cached tokens",
        "cost": "Cost",
        "cost_usd": "Cost (USD)",
    }
    rows = []
    for key, value in usage.items():
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            rows.append(
                f"| {names.get(key, _plain_markdown(key.replace('_', ' ').title()))} | {value:,} |"
            )
    return (
        "| Usage | Recorded |\n| :-- | --: |\n" + "\n".join(rows)
        if rows
        else "Usage details are not available yet."
    )


def _review_defaults(pending: dict | None) -> dict:
    """Display checkpoint-owned requests; browser drafts never become authority."""
    if not pending:
        return {"requests": [], "decisions": [], "can_approve": False, "can_reject": False}
    decisions, configs = {}, []
    for interrupt in pending.get("interrupts", []):
        actions = interrupt.get("action_requests", [])
        policies = {item["action_name"]: item for item in interrupt.get("review_configs", [])}
        configs.extend(policies.get(action["name"], {}) for action in actions)
        decisions[interrupt["id"]] = {"decisions": [{"type": "approve"} for _ in actions]}
    can_decide = bool(pending.get("can_decide"))
    return {
        "requests": pending.get("interrupts", []),
        "decisions": decisions,
        "can_approve": can_decide
        and bool(configs)
        and all("approve" in config.get("allowed_decisions", []) for config in configs),
        "can_reject": bool(pending.get("can_reject", can_decide))
        and bool(configs)
        and all("reject" in config.get("allowed_decisions", []) for config in configs),
    }


def _review_decisions(pending: dict, kind: str, edited: str = "") -> dict:
    """Validate the displayed batch shape; runtime rechecks its current authority."""
    interrupts = pending.get("interrupts", [])
    if kind == "edit":
        try:
            decisions = json.loads(edited)
        except (ValueError, TypeError):
            raise gr.Error("Enter valid JSON decisions.", print_exception=False) from None
    else:
        decisions = {
            interrupt["id"]: {
                "decisions": [{"type": kind} for _ in interrupt.get("action_requests", [])]
            }
            for interrupt in interrupts
        }
    if not isinstance(decisions, dict) or set(decisions) != {item["id"] for item in interrupts}:
        raise gr.Error("Decisions must match the displayed interrupt IDs.", print_exception=False)
    for interrupt in interrupts:
        response = decisions[interrupt["id"]]
        batch = response.get("decisions") if isinstance(response, dict) else None
        actions = interrupt.get("action_requests", [])
        policies = {item["action_name"]: item for item in interrupt.get("review_configs", [])}
        if not isinstance(batch, list) or len(batch) != len(actions):
            raise gr.Error(
                "Provide one decision per displayed action, in order.", print_exception=False
            )
        for action, decision in zip(actions, batch, strict=True):
            policy = policies.get(action["name"], {})
            decision_type = decision.get("type") if isinstance(decision, dict) else None
            if (
                not isinstance(decision_type, str)
                or decision_type
                not in {
                    "approve",
                    "edit",
                    "reject",
                }
                or decision_type not in policy.get("allowed_decisions", [])
            ):
                raise gr.Error(
                    "That decision is not allowed for this action.", print_exception=False
                )
            if decision_type == "edit":
                replacement = decision.get("edited_action")
                if (
                    not isinstance(replacement, dict)
                    or replacement.get("name") != action["name"]
                    or not isinstance(replacement.get("args"), dict)
                ):
                    raise gr.Error(
                        "Edit arguments while keeping the original tool name.",
                        print_exception=False,
                    )
    return decisions


def _request_js(parameters: str, values: str, *, selection: bool = False) -> str:
    """Attach browser-local ordering, without making it a durable identity."""
    return f"""({parameters}) => {{
        const state = window.__axiomUI ??= {{next: 0, applied: 0}};
        const stamp = ++state.next;
        {"state.selectionToken = stamp; state.pendingSelection = stamp;" if selection else ""}
        return {values};
    }}"""


# Polls do not own model execution. Reject late replies for an old selection.
_APPLY_VIEW_JS = """(view, project, chat, draft, submission) => {
    const skip = () => ({__type__: "update"});
    const state = window.__axiomUI ??= {next: 0, applied: 0};
    const result = Array.from({length: 32}, skip);
    if (view?.ack_submission_id && view.ack_submission_id === submission) {
        result[9] = view.next_submission_id;
        if (state.pendingSubmission?.identity === submission) state.pendingSubmission = null;
        if ((view.chat_id || "") === (chat || "") && draft === view.submitted_text)
            result[8] = "";
    }
    if (!view) return result;
    if (view.selectors) {
        if (view.token !== state.selectionToken ||
            (state.pendingSelection !== view.token && view.token < state.applied)) return result;
        state.pendingSelection = null;
        project = view.project_id || "";
        chat = view.chat_id || "";
        result[10] = {__type__: "update", value: project};
        if (view.selectors.projects) result[10].choices = view.selectors.projects;
        result[11] = {__type__: "update", value: chat || null};
        if (view.selectors.chats) result[11].choices = view.selectors.chats;
        result[12] = {__type__: "update", active: true, value: 0.5};
        if (!submission) result[9] = view.initial_submission_id;
    } else if (state.pendingSelection || (view.chat_id || "") !== (chat || "") ||
        (view.project_id || "") !== (project || "") || view.token < state.applied) {
        return result;
    }
    state.applied = view.token;
    const url = new URL(window.location.href);
    if (chat) url.searchParams.set("chat", chat);
    else url.searchParams.delete("chat");
    window.history.replaceState(null, "", url);
    const projected = [view.messages, view.status, view.usage_markdown, view.active_run_id,
        view.resume_run_id, {__type__: "update", interactive: !!chat},
        {__type__: "update", interactive: view.can_stop, visible: view.can_stop},
        {__type__: "update", interactive: view.can_resume, visible: view.can_resume}];
    projected.forEach((value, index) => result[index] = value);
    if (state.pendingSubmission?.chat === chat) result[1] = 'Working…';
    result[13] = view.chat_title;
    result[14] = view.project_label;
    result[15] = view.run_detail;
    result[16] = {__type__: "update", choices: view.run_choices, value: view.selected_run_id || null};
    if (view.selectors && (state.bindingProject !== project || view.binding_selection)) {
        result[17] = {__type__: "update", value: view.binding_mount_id || '', interactive: !!project};
        result[18] = {__type__: "update", value: view.binding_mode || 'discussion', interactive: !!project};
        result[21] = view.binding_revision || 0;
        state.bindingProject = project;
    }
    result[19] = view.binding_detail;
    result[20] = {__type__: "update", interactive: !!project};
    const review = view.pending_review;
    const reviewKey = `${chat || ''}:${review?.review_token || ''}`;
    result[22] = {__type__: "update", visible: !!review};
    result[23] = view.review_context;
    result[24] = view.review_requests;
    result[26] = {__type__: "update", interactive: view.can_approve};
    result[27] = {__type__: "update", interactive: view.can_reject};
    result[28] = {__type__: "update", interactive: !!review?.can_decide};
    if (state.reviewKey !== reviewKey) {
        state.reviewKey = reviewKey;
        result[25] = view.review_defaults;
        result[29] = review?.run_id || '';
        result[30] = review?.review_token || '';
        result[31] = view.review_decision_id;
    }
    return result;
}"""


async def _attempt(awaitable, message: str):
    """Report failures without exposing provider or storage exception details."""
    try:
        return await awaitable
    except gr.Error:
        raise
    except Exception:
        raise gr.Error(message, print_exception=False) from None


def _build_chat_ui(app: FastAPI, settings: Settings) -> gr.Blocks:
    with gr.Blocks(title="AXIOM", analytics_enabled=False, fill_height=True) as ui:
        with gr.Sidebar(label="Projects and chats", width=250, open=True, elem_id="axiom-nav"):
            gr.Markdown("# AXIOM\nAgent workspace", elem_id="axiom-brand")
            projects = gr.Dropdown(
                label="Project",
                choices=[("Personal chats", "")],
                value="",
                elem_id="axiom-projects",
                container=False,
            )
            with gr.Accordion("New project", open=False, elem_id="axiom-create-project"):
                project_name = gr.Textbox(label="Project name", placeholder="Name your project")
                new_project = gr.Button("Create project", size="sm")
            with gr.Accordion("Project access", open=False, elem_id="axiom-project-access"):
                workspace_mount = gr.Dropdown(
                    label="Configured folder",
                    choices=[
                        ("No folder", ""),
                        *[
                            (f"{mount.id} · {mount.host_path}", mount.id)
                            for mount in settings.project_mounts
                        ],
                    ],
                    value="",
                    interactive=False,
                    elem_id="axiom-workspace-mount",
                )
                workspace_mode = gr.Radio(
                    label="Project access",
                    choices=[
                        ("Discussion only", "discussion"),
                        ("Read files", "readonly"),
                        ("Edit files", "edit"),
                        ("Review writes", "review"),
                    ],
                    value="discussion",
                    interactive=False,
                    elem_id="axiom-workspace-mode",
                )
                binding_detail = gr.Textbox(
                    label="Current binding",
                    interactive=False,
                    lines=3,
                    value="Select a project to configure access.",
                    elem_id="axiom-binding-detail",
                )
                configure_access = gr.Button(
                    "Apply project access",
                    interactive=False,
                    size="sm",
                    elem_id="axiom-apply-access",
                )
            with gr.Accordion("New chat", open=False, elem_id="axiom-create-chat"):
                chat_title = gr.Textbox(label="Chat title", placeholder="New chat")
                new_chat = gr.Button("Create chat", variant="primary", size="sm")
            chats = gr.Radio(
                label="Conversations",
                choices=[],
                value=None,
                elem_id="axiom-chats",
                container=False,
            )
        with gr.Sidebar(
            label="Activity", position="right", width=300, open=False, elem_id="axiom-activity"
        ):
            gr.Markdown("### Activity\nRecorded work for this conversation.")
            selected_run = gr.Dropdown(
                label="Work", choices=[], value=None, elem_id="axiom-run-select"
            )
            run_detail = gr.Textbox(
                label="Details", interactive=False, lines=5, elem_id="axiom-run-detail"
            )
            usage = gr.Markdown("No usage has been recorded yet.", elem_id="axiom-usage")
            with gr.Accordion("Advanced diagnostics", open=False, elem_id="axiom-diagnostics"):
                gr.JSON(value=getattr(app.state, "diagnostics", {}), label="Local diagnostics")
        with gr.Column(elem_id="axiom-main", scale=1):
            with gr.Row(elem_id="axiom-header", equal_height=False):
                heading = gr.Textbox(
                    label="Chat title",
                    value="A new conversation",
                    show_label=False,
                    interactive=False,
                    container=False,
                    lines=1,
                    max_lines=1,
                    scale=3,
                    min_width=0,
                    elem_id="axiom-chat-title",
                )
                project_label = gr.Textbox(
                    label="Selected project",
                    value="Personal chats",
                    show_label=False,
                    interactive=False,
                    container=False,
                    lines=1,
                    max_lines=1,
                    scale=1,
                    min_width=0,
                    elem_id="axiom-project-label",
                )
            conversation = gr.Chatbot(
                label="Conversation",
                show_label=False,
                container=False,
                height=None,
                min_height=0,
                scale=1,
                layout="panel",
                buttons=["copy"],
                feedback_options=[],
                group_consecutive_messages=False,
                sanitize_html=True,
                allow_tags=False,
                placeholder="## What would you like to work on?\nSelect a conversation, or create one in the sidebar.",
                elem_id="axiom-conversation",
            )
            with gr.Accordion(
                "Review pending actions", open=True, visible=False, elem_id="axiom-review"
            ) as review_panel:
                review_context = gr.Textbox(
                    label="Captured request",
                    interactive=False,
                    lines=2,
                    max_lines=3,
                    elem_id="axiom-review-context",
                )
                review_requests = gr.JSON(
                    value=[], label="Actual pending SDK actions", max_height=160
                )
                with gr.Accordion("Edit decisions", open=False):
                    gr.Markdown(
                        "Edit the JSON decisions under each interrupt ID. To edit an action, use "
                        '`{"type":"edit","edited_action":{"name":"original_tool","args":{...}}}`. '
                        "Keep the original tool name and action order."
                    )
                    review_editor = gr.Code(
                        value="[]",
                        language="json",
                        label="Native decisions",
                        interactive=True,
                        lines=5,
                        max_lines=8,
                        elem_id="axiom-review-editor",
                    )
                    apply_review = gr.Button("Apply edited decisions", interactive=False, size="sm")
                with gr.Row():
                    approve_review = gr.Button(
                        "Approve all", interactive=False, variant="primary", size="sm"
                    )
                    reject_review = gr.Button("Reject all", interactive=False, size="sm")
            with gr.Column(elem_id="axiom-composer"):
                prompt = gr.Textbox(
                    label="Message",
                    show_label=False,
                    placeholder="Write a message…",
                    # Native Enter submits; Shift+Enter keeps multiline drafting.
                    lines=1,
                    max_lines=4,
                    container=False,
                    elem_id="axiom-prompt",
                )
                with gr.Row(elem_id="axiom-composer-actions", equal_height=False):
                    model = gr.Dropdown(
                        label="Next message",
                        show_label=False,
                        choices=[(item.label, key) for key, item in settings.models.items()],
                        value=settings.default_model,
                        container=False,
                        scale=0,
                        min_width=150,
                        elem_id="axiom-model",
                    )
                    windows_task = gr.Checkbox(
                        label="Windows task",
                        value=False,
                        visible=any(
                            server.key == "windows" and server.enabled for server in settings.mcp_servers
                        ),
                        container=False,
                        scale=0,
                        min_width=110,
                    )
                    status = gr.Textbox(
                        label="Work status",
                        value="Ready when you are.",
                        show_label=False,
                        interactive=False,
                        lines=1,
                        max_lines=1,
                        container=False,
                        scale=1,
                        min_width=0,
                        elem_id="axiom-status",
                    )
                    resume = gr.Button(
                        "Resume",
                        interactive=False,
                        visible=False,
                        scale=0,
                        min_width=72,
                        elem_id="axiom-resume",
                    )
                    stop = gr.Button(
                        "Stop",
                        interactive=False,
                        visible=False,
                        scale=0,
                        min_width=64,
                        elem_id="axiom-stop",
                    )
                    send = gr.Button(
                        "Send",
                        variant="primary",
                        interactive=False,
                        scale=0,
                        min_width=72,
                        elem_id="axiom-send",
                    )
        payload = gr.JSON(visible=False)
        # Keep the request UUID in the browser: a lost acknowledgement must not
        # rotate server-side gr.State and turn a retry into another submission.
        submission_id = gr.Textbox(value="", visible=False)
        active_run_id = gr.Textbox(value="", visible=False)
        resume_run_id = gr.Textbox(value="", visible=False)
        locator = gr.Textbox(value="", visible=False)
        request_token = gr.Number(value=0, precision=0, visible=False)
        binding_revision = gr.Number(value=0, precision=0, visible=False)
        review_run_id = gr.Textbox(value="", visible=False)
        review_token = gr.Textbox(value="", visible=False)
        review_decision_id = gr.Textbox(value="", visible=False)
        poll = gr.Timer(0.5, active=False)

        def runtime():
            service = getattr(app.state, "runtime", None)
            if service is None:
                raise gr.Error(
                    "Chat is unavailable. Check the setup diagnostics.", print_exception=False
                )
            return service

        async def checked_chat(project_id: str | None, chat_id: str | None):
            if not chat_id:
                return None
            chat = await runtime().store.get_chat(chat_id)
            if chat is None or chat.project_id != (project_id or None):
                raise gr.Error("This chat is not in the selected project.", print_exception=False)
            return chat

        async def snapshot(
            project_id: str | None,
            chat_id: str | None,
            token: int,
            selected_run_id: str | None = None,
        ) -> dict:
            chat = await checked_chat(project_id, chat_id)
            view = (
                await runtime().view(chat.id)
                if chat
                else {
                    "messages": [],
                    "runs": [],
                    "status": "Create or select a chat to begin.",
                    "usage": {},
                    "active_run_id": None,
                    "resume_run_id": None,
                }
            )
            rows = view["runs"]
            active = view.get("active_run_id") or ""
            interrupted = view.get("resume_run_id") or ""
            pending_run = (view.get("pending_review") or {}).get("run_id") or ""
            selected = next((row for row in rows if row["id"] == selected_run_id), None)
            current = next(
                (row for row in rows if row["id"] == (active or interrupted or pending_run)), None
            )
            current = current or (rows[-1] if rows else None)
            selected = selected or current
            queued = sum(row["status"] == "queued" for row in rows)
            label = str(view.get("status") or "Ready").capitalize()
            if current:
                trace = current.get("work_trace") or {}
                label = trace.get("label") or label
                label += f" · {current.get('model_label', current.get('model_key', ''))}"
            if queued:
                label += f" · {queued} queued"
            if current and current["status"] in {"interrupted", "failed"}:
                outcome = current.get("outcome") or {}
                if outcome.get("message"):
                    label += f" · {outcome['message']}"
                elif outcome.get("error_type"):
                    label += f" · Error: {outcome['error_type']}"
            lines = []
            if selected:
                lines.append(selected.get("model_label", selected.get("model_key", "")))
                lines.append(f"Status: {selected['status']}")
                outcome = selected.get("outcome") or {}
                if outcome.get("reason"):
                    lines.append(str(outcome["reason"]))
                if outcome.get("message"):
                    lines.append(str(outcome["message"]))
                if outcome.get("error_type"):
                    lines.append(f"Error: {outcome['error_type']}")
                if selected["status"] == "paused":
                    lines.append("This action is waiting for its recorded review decision.")
                for effect in outcome.get("workspace_effects", []):
                    lines.append(f"{effect['status'].capitalize()} · {effect['path']}")
                    receipt = effect.get("receipt") or {}
                    if receipt.get("digest"):
                        lines.append(f"SHA-256 {receipt['digest']}")
                    if receipt.get("binding_error"):
                        lines.append(receipt["binding_error"])
            project = await runtime().store.get_project(project_id) if project_id else None
            binding = view.get("project_binding")
            if project_id and "project_binding" not in view:
                binding = await runtime().workspace_binding(project_id)
            pending = view.get("pending_review")
            review = _review_defaults(pending)
            if binding:
                binding_text = (
                    f"{binding.get('host_path', '')}\n{binding.get('container_path', '')}\n"
                    f"{binding.get('mode', 'discussion')} · revision {binding.get('revision', 0)}"
                    + (" · revoked" if binding.get("revoked") else "")
                )
                if binding.get("error"):
                    binding_text += f"\n{binding['error']}"
            else:
                binding_text = (
                    "No project folder is bound. Discussion only."
                    if project
                    else "Select a project to configure access."
                )
            review_context_text = ""
            if pending:
                review_context_text = (
                    f"{pending.get('captured_model_label', '')} · {pending.get('mode', '')} · "
                    f"{pending.get('mount_id') or 'Internal scratch'}\n"
                    f"Run {pending['run_id']} · binding revision {pending.get('binding_revision', 0)}"
                )
                if pending.get("disabled_reason"):
                    review_context_text += f"\n{pending['disabled_reason']}"
                desktop = pending.get("desktop_target")
                if desktop:
                    review_context_text += (
                        f"\n{desktop['app']} · {desktop['window_title']} · {desktop['control']}"
                    )
                    if pending.get("can_decide"):
                        review_context_text += (
                            f"\nLeave the desktop idle after approving. AXIOM waits up to "
                            f"{desktop['handoff_seconds']} seconds before restoring the editor."
                        )
                for target in pending.get("windows_targets", {}).values():
                    review_context_text += f"\nWindows · {target['target']}"
                    if target['resolved_args']:
                        review_context_text += f"\n{json.dumps(target['resolved_args'], ensure_ascii=False)}"
            recorded_usage = selected.get("usage", {}) if selected else {}
            active_row = next((row for row in rows if row["id"] == active), None)
            return {
                "chat_id": chat.id if chat else "",
                "project_id": project_id or "",
                "token": token,
                # Client-only outputs require Gradio's normalized message shape.
                "messages": conversation.postprocess(_conversation_messages(view)).model_dump(),
                "status": label,
                "usage": recorded_usage,
                "usage_markdown": _usage_markdown(recorded_usage),
                "chat_title": chat.title if chat else "A new conversation",
                "project_label": project.name if project else "Personal chats",
                "run_detail": "\n".join(lines) or "No work has been submitted yet.",
                "selected_run_id": selected["id"] if selected else "",
                "run_choices": [
                    (
                        f"{index + 1} · {row.get('model_label', row.get('model_key', ''))} · {row['status']}",
                        row["id"],
                    )
                    for index, row in enumerate(rows)
                ],
                "binding_mount_id": binding.get("mount_id") if binding else "",
                "binding_mode": binding.get("mode", "discussion") if binding else "discussion",
                "binding_revision": binding.get("revision", 0) if binding else 0,
                "binding_detail": binding_text,
                "pending_review": pending,
                "review_context": review_context_text,
                "review_requests": review["requests"],
                "review_defaults": json.dumps(review["decisions"], indent=2, ensure_ascii=False),
                "review_decision_id": str(uuid4()),
                "can_approve": review["can_approve"],
                "can_reject": review["can_reject"],
                "active_run_id": active,
                "resume_run_id": interrupted,
                "can_stop": bool(
                    active_row
                    and active_row["status"] in {"running", "queued"}
                    and (active_row.get("work_trace") or {}).get("status") != "stopping"
                    and (active_row.get("outcome") or {}).get("reason") != "cancel_requested"
                    and view.get("status") not in {"stopping", "cancelling"}
                ),
                "can_resume": view.get(
                    "can_resume",
                    any(
                        row["id"] == interrupted and row["status"] == "interrupted" for row in rows
                    ),
                ),
            }

        def selection_view(view: dict, *, binding_selection=False, **choices) -> dict:
            return {
                **view,
                "selectors": choices,
                "initial_submission_id": str(uuid4()),
                "binding_selection": binding_selection,
            }

        async def load_workspace(chat_locator: str, token: int):
            service = runtime()
            project_rows = await service.store.list_projects()
            selected = await service.store.get_chat(chat_locator) if chat_locator else None
            project_id = selected.project_id if selected else None
            chat_rows = await service.store.list_chats(project_id)
            if selected is None and chat_rows:
                selected = chat_rows[0]
            selected_id = selected.id if selected else None
            return selection_view(
                await snapshot(project_id, selected_id, token),
                binding_selection=True,
                projects=[("No project", ""), *[(p.name, p.id) for p in project_rows]],
                chats=[(c.title, c.id) for c in chat_rows],
            )

        async def select_project(project_id: str | None, token: int):
            service = runtime()
            if project_id and await service.store.get_project(project_id) is None:
                raise gr.Error("Project not found. Reload the project list.", print_exception=False)
            rows = await service.store.list_chats(project_id or None)
            selected_id = rows[0].id if rows else None
            return selection_view(
                await snapshot(project_id, selected_id, token),
                binding_selection=True,
                chats=[(c.title, c.id) for c in rows],
            )

        async def create_project(name: str, token: int):
            if not name.strip():
                raise gr.Error("Enter a project name.", print_exception=False)
            service = runtime()
            project = await _attempt(
                service.store.create_project(name.strip()), "The project could not be created."
            )
            rows = await service.store.list_projects()
            return selection_view(
                await snapshot(project.id, None, token),
                binding_selection=True,
                projects=[("No project", ""), *[(p.name, p.id) for p in rows]],
                chats=[],
            )

        async def create_chat(project_id: str | None, title: str, token: int):
            service = runtime()
            chat = await _attempt(
                service.store.create_chat(project_id or None, title.strip() or "New chat"),
                "The chat could not be created.",
            )
            rows = await service.store.list_chats(project_id or None)
            return selection_view(
                await snapshot(project_id, chat.id, token),
                chats=[(c.title, c.id) for c in rows],
            )

        async def configure_workspace(project_id, chat_id, mount_id, mode, revision, token):
            service = runtime()
            if not project_id or await service.store.get_project(project_id) is None:
                raise gr.Error("Select a project before configuring access.", print_exception=False)
            await checked_chat(project_id, chat_id)
            if mount_id and (
                not isinstance(mount_id, str)
                or mount_id not in {mount.id for mount in settings.project_mounts}
            ):
                raise gr.Error("Choose a configured project folder.", print_exception=False)
            if not isinstance(mode, str) or mode not in {
                "discussion",
                "readonly",
                "edit",
                "review",
            }:
                raise gr.Error("Choose a supported project access mode.", print_exception=False)
            if (
                not isinstance(revision, (int, float))
                or isinstance(revision, bool)
                or int(revision) != revision
                or revision < 0
            ):
                raise gr.Error(
                    "Reload the current project binding before applying access.",
                    print_exception=False,
                )
            await _attempt(
                service.configure_workspace(project_id, mount_id or None, mode, int(revision)),
                "Project access could not be changed. Select the project again to refresh its binding.",
            )
            return selection_view(
                await snapshot(project_id, chat_id, token), binding_selection=True
            )

        async def refresh(
            project_id: str | None,
            chat_id: str | None,
            token: int,
            selected_run_id: str | None = None,
        ):
            # Selection and polling may overlap. Never expose a foreign chat or
            # turn a transient old selector pair into a stream of error dialogs.
            if chat_id:
                chat = await runtime().store.get_chat(chat_id)
                if chat is None or chat.project_id != (project_id or None):
                    chat_id = None
            return await _attempt(
                snapshot(project_id, chat_id, token, selected_run_id),
                "The conversation could not be refreshed. Reload or select it again.",
            )

        async def select_chat(project_id: str | None, chat_id: str | None, token: int):
            return selection_view(await refresh(project_id, chat_id, token))

        async def select_run(project_id, chat_id, run_id, token):
            chat = await checked_chat(project_id, chat_id)
            rows = await runtime().store.list_runs(chat.id) if chat else []
            if run_id and not any(row.id == run_id for row in rows):
                raise gr.Error("That work does not belong to this chat.", print_exception=False)
            return selection_view(await snapshot(project_id, chat_id, token, run_id))

        async def submit_message(
            project_id, chat_id, text, model_key, identity, token, desktop=False
        ):
            chat = await checked_chat(project_id, chat_id)
            if chat is None or not text.strip() or not identity:
                raise gr.Error("Select a chat and enter a message.", print_exception=False)
            service = runtime()
            await _attempt(
                service.submit(chat.id, text, model_key, identity, windows_task=True)
                if desktop is True else service.submit(chat.id, text, model_key, identity),
                "The message was not accepted. Retry the same draft.",
            )
            view = await _attempt(
                snapshot(project_id, chat.id, token),
                "The acknowledgement could not be loaded. Retry the same draft.",
            )
            return {
                **view,
                "ack_submission_id": identity,
                "submitted_text": text,
                "next_submission_id": str(uuid4()),
            }

        async def change_run(project_id, chat_id, run_id, token, *, resume_work=False):
            chat = await checked_chat(project_id, chat_id)
            if chat is None or not run_id:
                raise gr.Error("Select the work to stop or resume.", print_exception=False)
            service = runtime()
            runs = await service.store.list_runs(chat.id)
            run = next((item for item in runs if item.id == run_id), None)
            if run is None:
                raise gr.Error("That work does not belong to this chat.", print_exception=False)
            if resume_work and run.status != "interrupted":
                raise gr.Error("Only interrupted work can be resumed here.", print_exception=False)
            operation = service.resume(run_id) if resume_work else service.stop(run_id)
            await _attempt(
                operation,
                "The work could not be resumed."
                if resume_work
                else "The stop request could not be delivered.",
            )
            return await snapshot(project_id, chat.id, token)

        async def stop_run(project_id, chat_id, run_id, token):
            return await change_run(project_id, chat_id, run_id, token)

        async def resume_run(project_id, chat_id, run_id, token):
            return await change_run(project_id, chat_id, run_id, token, resume_work=True)

        async def review_action(
            project_id, chat_id, run_id, identity, decision_id, token, *, kind, edited=""
        ):
            chat = await checked_chat(project_id, chat_id)
            if chat is None or not run_id or not identity or not decision_id:
                raise gr.Error("Select the recorded pending review.", print_exception=False)
            service = runtime()
            rows = await service.store.list_runs(chat.id)
            if not any(row.id == run_id for row in rows):
                raise gr.Error("That work does not belong to this chat.", print_exception=False)
            current = (await service.view(chat.id)).get("pending_review")
            if (
                not current
                or current.get("run_id") != run_id
                or current.get("review_token") != identity
            ):
                raise gr.Error(
                    "This review changed. Refresh before deciding.", print_exception=False
                )
            can_decide = current.get("can_decide")
            if kind == "reject":
                can_decide = current.get("can_reject", can_decide)
            if not can_decide:
                raise gr.Error(
                    "This review cannot be decided yet. Check its current status.",
                    print_exception=False,
                )
            decisions = _review_decisions(current, kind, edited)
            await _attempt(
                service.decide(run_id, identity, decisions, decision_id=decision_id),
                "The decision could not be accepted. Refresh the recorded review before retrying.",
            )
            return await snapshot(project_id, chat.id, token)

        async def approve_pending(project_id, chat_id, run_id, identity, decision_id, token):
            return await review_action(
                project_id, chat_id, run_id, identity, decision_id, token, kind="approve"
            )

        async def reject_pending(project_id, chat_id, run_id, identity, decision_id, token):
            return await review_action(
                project_id, chat_id, run_id, identity, decision_id, token, kind="reject"
            )

        async def edit_pending(project_id, chat_id, run_id, identity, decision_id, token, edited):
            return await review_action(
                project_id,
                chat_id,
                run_id,
                identity,
                decision_id,
                token,
                kind="edit",
                edited=edited,
            )

        view_outputs = [
            conversation,
            status,
            usage,
            active_run_id,
            resume_run_id,
            send,
            stop,
            resume,
            prompt,
            submission_id,
            projects,
            chats,
            poll,
            heading,
            project_label,
            run_detail,
            selected_run,
            workspace_mount,
            workspace_mode,
            binding_detail,
            configure_access,
            binding_revision,
            review_panel,
            review_context,
            review_requests,
            review_editor,
            approve_review,
            reject_review,
            apply_review,
            review_run_id,
            review_token,
            review_decision_id,
        ]

        def project_view(event, *, selection=False):
            event.success(
                fn=None,
                inputs=[payload, projects, chats, prompt, submission_id],
                outputs=view_outputs,
                js=_APPLY_VIEW_JS,
                queue=False,
            )
            if selection:
                event.failure(
                    fn=None,
                    inputs=[],
                    outputs=[],
                    queue=False,
                    js="() => { if (window.__axiomUI) window.__axiomUI.pendingSelection = null; return []; }",
                )

        options: dict[str, Any] = {
            "queue": False,
            # Choices are projected in the browser after stale-response checks.
            # Validate durable IDs in the callbacks/Store, rather than against
            # Gradio's initial server-side Dropdown choices.
            "preprocess": False,
            "show_progress": "hidden",
            "api_visibility": "private",
        }
        loaded = ui.load(
            load_workspace,
            inputs=[locator, request_token],
            outputs=payload,
            js=_request_js(
                "_locator, _token",
                "[new URLSearchParams(window.location.search).get('chat') || '', stamp]",
                selection=True,
            ),
            **options,
        )
        project_view(loaded, selection=True)
        project_view(
            projects.input(
                select_project,
                [projects, request_token],
                payload,
                js=_request_js("project, _token", "[project, stamp]", selection=True),
                **options,
            ),
            selection=True,
        )
        project_view(
            chats.input(
                select_chat,
                [projects, chats, request_token],
                payload,
                js=_request_js("project, chat, _token", "[project, chat, stamp]", selection=True),
                **options,
            ),
            selection=True,
        )
        project_view(
            selected_run.input(
                select_run,
                [projects, chats, selected_run, request_token],
                payload,
                js=_request_js(
                    "project, chat, run, _token", "[project, chat, run, stamp]", selection=True
                ),
                **options,
            ),
            selection=True,
        )
        project_view(
            new_project.click(
                create_project,
                [project_name, request_token],
                payload,
                js=_request_js("name, _token", "[name, stamp]", selection=True),
                **options,
            ),
            selection=True,
        )
        project_view(
            new_chat.click(
                create_chat,
                [projects, chat_title, request_token],
                payload,
                js=_request_js("project, title, _token", "[project, title, stamp]", selection=True),
                **options,
            ),
            selection=True,
        )
        project_view(
            configure_access.click(
                configure_workspace,
                [projects, chats, workspace_mount, workspace_mode, binding_revision, request_token],
                payload,
                js=_request_js(
                    "project, chat, mount, mode, revision, _token",
                    "[project, chat, mount, mode, revision, stamp]",
                    selection=True,
                ),
                **options,
            ),
            selection=True,
        )
        submit_inputs = [projects, chats, prompt, model, submission_id, request_token, windows_task]
        submit_js = _request_js(
            "project, chat, text, model, identity, _token, desktop",
            "[project, chat, text, model, identity, stamp, desktop]",
        )
        optimistic = gr.on(
            [send.click, prompt.submit],
            fn=None,
            inputs=[chats, prompt, submission_id],
            outputs=status,
            queue=False,
            js="""(chat, text, identity) => {
                if (!chat || !text.trim() || !identity) return {__type__: 'update'};
                const state = window.__axiomUI ??= {next: 0, applied: 0};
                state.pendingSubmission = {chat, identity};
                return 'Working…';
            }""",
        )
        submitted = optimistic.then(
            submit_message,
            submit_inputs,
            payload,
            js=submit_js,
            **options,
        )
        project_view(submitted)
        submitted.failure(
            fn=None,
            inputs=[chats, submission_id],
            outputs=status,
            queue=False,
            js="""(chat, identity) => {
                const state = window.__axiomUI;
                if (!state?.pendingSubmission || state.pendingSubmission.chat !== chat ||
                    state.pendingSubmission.identity !== identity) return {__type__: 'update'};
                state.pendingSubmission = null;
                return 'Unable to confirm. Retry the same draft.';
            }""",
        )
        for button, handler, identity in [
            (stop, stop_run, active_run_id),
            (resume, resume_run, resume_run_id),
        ]:
            project_view(
                button.click(
                    handler,
                    [projects, chats, identity, request_token],
                    payload,
                    js=_request_js(
                        "project, chat, identity, _token", "[project, chat, identity, stamp]"
                    ),
                    **options,
                )
            )
        review_inputs = [
            projects,
            chats,
            review_run_id,
            review_token,
            review_decision_id,
            request_token,
        ]
        for button, handler in [(approve_review, approve_pending), (reject_review, reject_pending)]:
            project_view(
                button.click(
                    handler,
                    review_inputs,
                    payload,
                    js=_request_js(
                        "project, chat, run, identity, decision, _token",
                        "[project, chat, run, identity, decision, stamp]",
                    ),
                    **options,
                )
            )
        project_view(
            apply_review.click(
                edit_pending,
                [*review_inputs, review_editor],
                payload,
                js=_request_js(
                    "project, chat, run, identity, decision, _token, edited",
                    "[project, chat, run, identity, decision, stamp, edited]",
                ),
                **options,
            )
        )
        project_view(
            poll.tick(
                refresh,
                [projects, chats, request_token, selected_run],
                payload,
                js=_request_js("project, chat, _token, run", "[project, chat, stamp, run]"),
                trigger_mode="once",
                **options,
            )
        )
    return ui


def create_app(
    settings: Settings, *, model_factory=None, frontend_dir: Path | None = None
) -> FastAPI:
    """Construct presentation now and own runtime resources during server lifespan."""
    report = build_report(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.diagnostics = report
        app.state.runtime = None
        if report["status"] != "ok":
            yield
            return
        from axiom.runtime import Runtime

        # A competing data-directory owner must fail clearly instead of becoming
        # another writer or being hidden as an ordinary degraded capability.
        async with Runtime.open(settings, model_factory=model_factory) as service:
            app.state.runtime = service
            try:
                yield
            finally:
                app.state.runtime = None

    app = FastAPI(title=settings.name, lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.runtime = None
    app.state.diagnostics = report

    @app.get("/healthz")
    async def healthz() -> JSONResponse:
        ready = report["status"] == "ok" and app.state.runtime is not None
        return JSONResponse(
            {"status": "ok" if ready else "failed", "application": settings.name, "phase": 2},
            status_code=200 if ready else 503,
        )

    @app.get("/diagnostics")
    async def diagnostics() -> dict:
        return report

    if report["status"] == "ok":
        from axiom.api import register_api

        register_api(app, settings)
    if report["status"] == "ok" and frontend_dir is not None:
        app.mount("/assets", StaticFiles(directory=frontend_dir / "assets"), name="ui-assets")

        @app.get("/")
        async def workspace() -> FileResponse:
            return FileResponse(
                frontend_dir / "index.html",
                headers={"Cache-Control": "no-store", "X-Frame-Options": "SAMEORIGIN"},
            )

        return app

    if report["status"] == "ok":
        ui = _build_chat_ui(app, settings)
    else:
        with gr.Blocks(title="AXIOM · Setup", analytics_enabled=False) as ui:
            gr.Markdown(
                "# AXIOM\nSetup needs attention. Review the diagnostics before starting chat."
            )
        with ui:
            with gr.Accordion("Setup diagnostics", open=True, elem_id="axiom-diagnostics"):
                gr.JSON(value=report, label="Sanitized local diagnostics")
    app.state.ui = ui
    return gr.mount_gradio_app(
        app,
        ui,
        path="/",
        mcp_server=False,
        run_history=False,
        show_error=False,
        theme=_theme(),
        css=Path(__file__).with_name("ui.css").read_text(encoding="utf-8"),
        js="() => { document.documentElement.classList.add('dark'); document.body.classList.add('dark'); }",
        footer_links=[],
    )
