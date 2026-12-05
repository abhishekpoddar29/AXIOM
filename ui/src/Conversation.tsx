import { AlertTriangle, Check, ChevronDown, Clock3, Radio } from "lucide-react";
import { memo, useLayoutEffect, useMemo, useRef, useState } from "react";
import { MessageContent } from "./MessageContent";
import { ReviewCard } from "./ReviewCard";
import { chatPath, errorMessage, screenshotPath, send } from "./api";
import type { Effect, Live, Message, Review, Run, Snapshot, WorkTrace } from "./api";

export function elapsed(value: number | null | undefined) {
  if (value == null) return "";
  const seconds = Math.floor(value / 1000);
  const minutes = Math.floor(seconds / 60);
  return minutes ? `${minutes}m ${seconds % 60}s` : `${seconds}s`;
}

function ExecutionTrace({ trace }: { trace: WorkTrace }) {
  const [expanded, setExpanded] = useState(false);
  const measured = trace.started_at || (trace.elapsed_ms ?? 0) > 0;
  const time = measured ? elapsed(trace.elapsed_ms) : "";
  const Icon = trace.status === "completed" ? Check : trace.status === "failed" ? AlertTriangle : Radio;
  return (
    <details className="execution-trace" onToggle={(event) => setExpanded(event.currentTarget.open)}>
      <summary className="trace-summary">
        <Icon className="trace-state-icon" size={14} />
        <span>{trace.label}{time && ` for ${time}`}{trace.timing_incomplete && " · partial timing"}</span>
        <ChevronDown size={15} />
      </summary>
      {expanded && <div className="trace-details">
        {trace.entries.length ? (
          <ol>
            {trace.entries.map((entry) => (
              <li key={entry.id}>
                <span className="trace-node">{entry.kind.replaceAll("_", " ")}</span>
                <span className="trace-text">{entry.text ?? entry.status}</span>
              </li>
            ))}
          </ol>
        ) : (
          <p>{trace.status === "completed" ? "No activity details were recorded." : "Waiting for activity from AXIOM."}</p>
        )}
      </div>}
    </details>
  );
}

export function FileEffects({ effects }: { effects: Effect[] }) {
  return (
    <ul className="file-effects">
      {effects.map((effect) => (
        <li key={effect.operation_id}>
          <strong>{effect.status}</strong>
          <code>{effect.path}</code>
          {effect.receipt.reference_revision != null && (
            <span>Reference revision {effect.receipt.reference_revision}</span>
          )}
          {effect.receipt.digest && <small>SHA-256 {effect.receipt.digest}</small>}
          {(effect.receipt.binding_error || effect.receipt.error) && (
            <small className="field-error">{effect.receipt.binding_error ?? effect.receipt.error}</small>
          )}
        </li>
      ))}
    </ul>
  );
}

function SourceActions({
  chatId, message, sourceId, revision,
}: { chatId: string; message: Message; sourceId: string; revision: number }) {
  const [draft, setDraft] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function change(replacement: string | null) {
    setError("");
    setBusy(true);
    try {
      await send(chatPath(chatId) + "/sources/" + encodeURIComponent(sourceId), {
        revision, replacement,
      }, "PATCH");
      setDraft(null);
    } catch (cause) {
      setError(errorMessage(cause));
    } finally {
      setBusy(false);
    }
  }
  return (
    <details className="message-source">
      <summary>Source</summary>
      <code>{sourceId}</code>
      {draft !== null && <textarea
        aria-label="Archived user message"
        value={draft}
        onChange={(event) => setDraft(event.target.value)}
      />}
      <div>
        {draft !== null ? <>
          <button disabled={busy || !draft.trim()} onClick={() => void change(draft)}>Save edit</button>
          <button disabled={busy} onClick={() => setDraft(null)}>Cancel</button>
        </> : <>
          {message.role === "user" && <button disabled={busy} onClick={() => setDraft(message.content)}>Edit text</button>}
          <button disabled={busy} onClick={() => {
            if (window.confirm("Delete this archived message? Related unfinished work will stop.")) {
              void change(null);
            }
          }}>Delete source</button>
        </>}
      </div>
      {draft !== null && <p>Saving resets related working context and stops unfinished work.</p>}
      {error && <p role="alert" className="field-error">{error}</p>}
    </details>
  );
}

function ChatMessage({ chatId, message }: { chatId: string; message: Message }) {
  const actions = message.source_id && message.revision !== undefined && (
    <SourceActions key={message.revision} chatId={chatId} message={message}
      sourceId={message.source_id} revision={message.revision} />
  );
  return message.role === "user" ? (
    <div className="message message-user"><span>You</span><p>{message.content}</p>{actions}</div>
  ) : (
    <div className="message message-axiom"><span>AXIOM</span><MessageContent content={message.content} />{actions}</div>
  );
}

const empty: Message[] = [];
const Turn = memo(function Turn({
  chatId,
  run,
  messages,
  live,
  review,
}: {
  chatId: string;
  run: Run;
  messages: Message[];
  live: Live | null;
  review: Review | null;
}) {
  const trace = live?.work_trace ?? run.work_trace;
  return (
    <article className="exchange">
      {messages.filter((message) => message.role === "user").map((message, index) => (
        <ChatMessage key={message.source_id ?? index} chatId={chatId} message={message} />
      ))}
      <ExecutionTrace trace={trace} />
      {messages.filter((message) => message.role === "assistant").map((message, index) => (
        <ChatMessage key={message.source_id ?? index} chatId={chatId} message={message} />
      ))}
      {live?.text && <ChatMessage chatId={chatId} message={{ role: "assistant", content: live.text }} />}
      {run.screenshots?.map((artifact) => {
        const url = screenshotPath(chatId, run.id, artifact.id);
        const label = "window_title" in artifact
          ? `Windows screenshot · ${artifact.window_title}`
          : `Browser screenshot · ${artifact.page_url}`;
        return (
          <figure className="browser-screenshot" key={artifact.id}>
            <a href={url} target="_blank" rel="noreferrer" aria-label={`Open full-size ${label}`}>
              <img src={url} alt={label} loading="lazy" decoding="async" />
            </a>
            <figcaption>{label}</figcaption>
          </figure>
        );
      })}
      {review && <ReviewCard key={review.review_token} chatId={chatId} review={review} />}
      {run.outcome.message && ["failed", "interrupted", "cancelled"].includes(run.status) && (
        <div className="run-error"><AlertTriangle size={15} /><span>{run.outcome.message}</span></div>
      )}
      {!!run.outcome.workspace_effects?.length && <FileEffects effects={run.outcome.workspace_effects} />}
    </article>
  );
});

export function Conversation({
  snapshot,
  live,
  opening,
}: {
  snapshot: Snapshot | null;
  live: Live | null;
  opening: boolean;
}) {
  const scroller = useRef<HTMLDivElement>(null);
  const following = useRef(true);
  const byRun = useMemo(() => {
    const grouped = new Map<string, Message[]>();
    snapshot?.messages.forEach((message, index) => {
      const id = snapshot.message_run_ids[index];
      const messages = grouped.get(id) ?? [];
      messages.push(message);
      grouped.set(id, messages);
    });
    return grouped;
  }, [snapshot]);
  useLayoutEffect(() => {
    const element = scroller.current;
    if (element && following.current) element.scrollTop = element.scrollHeight;
  }, [snapshot, live]);

  return (
    <div
      className="conversation-scroll"
      ref={scroller}
      onScroll={(event) => {
        const element = event.currentTarget;
        following.current = element.scrollHeight - element.scrollTop - element.clientHeight < 90;
      }}
    >
      {!snapshot?.runs.length ? (
        <div className="conversation-empty">
          <span><Clock3 size={15} /> {opening ? "Connecting" : "AXIOM WORKSPACE"}</span>
          <h2>{opening ? "Opening your conversation…" : "Think out loud."}</h2>
          <p>{snapshot ? "Write a message to get started." : opening ? "Loading the chat and run state." : "Create a chat or choose one from the sidebar."}</p>
        </div>
      ) : (
        <div className="conversation-stream">
          {snapshot.runs.map((run) => (
            <Turn
              key={run.id}
              chatId={snapshot.chat.id}
              run={run}
              messages={byRun.get(run.id) ?? empty}
              live={live?.run_id === run.id ? live : null}
              review={snapshot.pending_review?.run_id === run.id ? snapshot.pending_review : null}
            />
          ))}
        </div>
      )}
    </div>
  );
}
