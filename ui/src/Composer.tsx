import { ArrowUp, Monitor, RotateCcw, Square } from "lucide-react";
import type { Workspace } from "./api";

type Props = {
  draft: string;
  models: Workspace["models"];
  model: string;
  sending: boolean;
  disabled: boolean;
  active: boolean;
  canResume: boolean;
  status: string;
  windowsTask?: boolean;
  onDraft: (draft: string) => void;
  onModel: (model: string) => void;
  onWindowsTask: (enabled: boolean) => void;
  onSend: () => void;
  onStop: () => void;
  onResume: () => void;
};

export function Composer(props: Props) {
  return (
    <form
      className="composer-shell"
      onSubmit={(event) => {
        event.preventDefault();
        if (!props.disabled && !props.sending && props.draft.trim()) props.onSend();
      }}
    >
      <textarea
        id="axiom-message"
        aria-label="Message AXIOM"
        rows={Math.min(4, props.draft.split("\n").length)}
        value={props.draft}
        disabled={props.disabled}
        placeholder={props.active ? "Queue a follow-up…" : "Give AXIOM a thought…"}
        onChange={(event) => props.onDraft(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
            event.preventDefault();
            event.currentTarget.form?.requestSubmit();
          }
        }}
      />
      <div className="composer-controls">
        <select
          aria-label="Model for next message"
          value={props.model}
          disabled={props.disabled}
          onChange={(event) => props.onModel(event.target.value)}
        >
          {props.models.map((model) => (
            <option key={model.key} value={model.key}>{model.label}</option>
          ))}
        </select>
        {props.windowsTask !== undefined && (
          <button
            type="button"
            className="windows-task"
            aria-pressed={props.windowsTask}
            title="Allow Windows app actions for the submitted task"
            disabled={props.disabled || props.sending}
            onClick={() => props.onWindowsTask(!props.windowsTask)}
          >
            <Monitor size={14} /> Windows task
          </button>
        )}
        <span className="composer-hint" title="Enter sends · Shift + Enter adds a line">
          {props.sending ? "Sending…" : props.status}
        </span>
        {props.active && (
          <button type="button" className="stop-action" onClick={props.onStop}>
            <Square size={13} /> Stop
          </button>
        )}
        {props.canResume && (
          <button type="button" onClick={props.onResume}><RotateCcw size={13} /> Resume</button>
        )}
        <button
          type="submit"
          className="composer-action send-action"
          aria-label={props.active ? "Queue message" : "Send message"}
          title={props.active ? "Queue message" : "Send message"}
          disabled={props.disabled || props.sending || !props.draft.trim()}
        >
          <ArrowUp size={18} />
        </button>
      </div>
    </form>
  );
}
