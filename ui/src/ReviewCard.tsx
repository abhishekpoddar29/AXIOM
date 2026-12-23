import { Check, PencilLine, ShieldAlert, X } from "lucide-react";
import { useRef, useState } from "react";
import { chatPath, errorMessage, send } from "./api";
import type { Action, Decisions, Review } from "./api";

type Choice = "approve" | "edit" | "reject";

function choices(review: Review, interrupt: Review["interrupts"][number], action: Action) {
  return (
    interrupt.review_configs.find((config) => config.action_name === action.name)
      ?.allowed_decisions ?? []
  ).filter((type) => (type === "reject" ? review.can_reject : review.can_decide));
}

export function ReviewCard({ chatId, review }: { chatId: string; review: Review }) {
  const [editing, setEditing] = useState(false);
  const [drafts, setDrafts] = useState<Record<string, { type: Choice; text: string }>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const pending = useRef(false);
  const decision = useRef({ id: "", payload: "" });
  const desktop = review.desktop_target;
  const windows = review.windows_targets ?? {};
  const hasWindowsActions = Object.keys(windows).length > 0;
  const allAllowed = (type: Choice) =>
    review.interrupts.every((interrupt) =>
      interrupt.action_requests.every((action) => choices(review, interrupt, action).includes(type)),
    );

  async function submit(batchChoice?: "approve" | "reject") {
    if (pending.current) return;
    setError("");
    const decisions: Decisions = {};
    try {
      for (const interrupt of review.interrupts) {
        decisions[interrupt.id] = {
          decisions: interrupt.action_requests.map((action, index) => {
            const draft = drafts[`${interrupt.id}:${index}`];
            const allowed = choices(review, interrupt, action);
            const type = batchChoice ?? draft?.type ?? allowed[0];
            if (!type || !allowed.includes(type)) {
              throw new Error("Choose an allowed decision for every action.");
            }
            if (type !== "edit") return { type };
            const parsed: unknown = draft ? JSON.parse(draft.text) : action.args;
            if (parsed === null || typeof parsed !== "object" || Array.isArray(parsed)) {
              throw new Error("Edited arguments must be a JSON object.");
            }
            return {
              type: "edit",
              edited_action: { name: action.name, args: parsed as Record<string, unknown> },
            };
          }),
        };
      }
      const payload = JSON.stringify(decisions);
      if (decision.current.payload !== payload) {
        decision.current = { payload, id: crypto.randomUUID() };
      }
      pending.current = true;
      setBusy(true);
      await send(`${chatPath(chatId)}/runs/${encodeURIComponent(review.run_id)}/decisions`, {
        review_token: review.review_token,
        decision_id: decision.current.id,
        decisions,
      });
    } catch (reason) {
      setError(reason instanceof SyntaxError ? "Edited arguments must be valid JSON." : errorMessage(reason));
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }

  return (
    <section className="interaction-card approval-card" aria-label="Approval required">
      <div className="approval-heading">
        <ShieldAlert size={19} />
        <div>
          <span className="interaction-kicker">DELIBERATE APPROVAL</span>
          <h3>Review pending actions</h3>
        </div>
        <span className="risk-badge">{review.captured_model_label}</span>
      </div>
      {(review.browser_target || (!desktop && !hasWindowsActions)) && (
        <p className="review-scope">
          {review.browser_target
            ? `Preview · ${review.browser_target.page_url} · Current submissions ${review.browser_target.before_count}`
            : `${review.mount_id ?? "Project"} · Access revision ${review.binding_revision}`}
        </p>
      )}
      {desktop && (
        <p className="review-scope">{desktop.app} · {desktop.window_title} · {desktop.control}</p>
      )}
      {desktop && review.can_decide && (
        <p className="review-scope">
          Leave the desktop idle after approving. AXIOM waits up to {desktop.handoff_seconds} seconds before restoring the editor.
        </p>
      )}
      {hasWindowsActions && review.can_decide && (
        <p className="review-scope">Leave the desktop idle after approving while AXIOM rechecks the Windows target.</p>
      )}
      {review.disabled_reason && <p className="field-error">{review.disabled_reason}</p>}
      {review.interrupts.flatMap((interrupt) =>
        interrupt.action_requests.map((action, index) => {
          const key = `${interrupt.id}:${index}`;
          const target = windows[key];
          const args = action.name === "type_notepad_text" && typeof action.args.text === "string"
            ? action.args.text : JSON.stringify({ ...action.args, ...target?.resolved_args }, null, 2);
          const allowed = choices(review, interrupt, action);
          const draft = drafts[key] ?? { type: allowed[0], text: args };
          const type = allowed.includes(draft.type) ? draft.type : allowed[0];
          return (
            <div className="approval-item" key={key}>
              <div className="approval-item-title">
                <code>{action.name}</code>
                {editing && allowed.length > 0 && (
                  <select
                    aria-label={`Decision for ${action.name}`}
                    value={type}
                    disabled={busy}
                    onChange={(event) => setDrafts((current) => ({
                      ...current,
                      [key]: { ...draft, type: event.target.value as Choice },
                    }))}
                  >
                    {allowed.map((choice) => <option key={choice} value={choice}>{choice}</option>)}
                  </select>
                )}
              </div>
              {action.description && <p className="review-scope">{action.description}</p>}
              {target && <p className="review-scope">Windows · {target.target}</p>}
              {editing && type === "edit" ? (
                <div className="approval-editor">
                  <textarea
                    aria-label={`Edited arguments for ${action.name}`}
                    value={draft.text}
                    disabled={busy}
                    spellCheck={false}
                    onChange={(event) => setDrafts((current) => ({
                      ...current,
                      [key]: { type: "edit", text: event.target.value },
                    }))}
                  />
                </div>
              ) : (
                <pre className="argument-preview">{args}</pre>
              )}
            </div>
          );
        }),
      )}
      {error && <p className="field-error" role="alert">{error}</p>}
      <div className="approval-actions">
        {allAllowed("reject") && (
          <button type="button" className="button-reject" disabled={busy} onClick={() => void submit("reject")}>
            <X size={14} /> Reject all
          </button>
        )}
        {editing ? (
          <>
            <button type="button" disabled={busy} onClick={() => setEditing(false)}>Cancel edits</button>
            <button type="button" className="button-primary" disabled={busy || !review.can_decide} onClick={() => void submit()}>
              Apply decisions
            </button>
          </>
        ) : (
          <>
            {review.can_decide && (
              <button type="button" disabled={busy} onClick={() => setEditing(true)}>
                <PencilLine size={14} /> Edit decisions
              </button>
            )}
            {allAllowed("approve") && (
              <button type="button" className="button-primary" disabled={busy} onClick={() => void submit("approve")}>
                <Check size={14} /> Approve all
              </button>
            )}
          </>
        )}
      </div>
    </section>
  );
}
