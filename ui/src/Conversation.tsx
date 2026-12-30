import {
  AlertTriangle,
  Check,
  ChevronDown,
  FileCheck2,
  FileCode2,
  Images,
  ShieldCheck,
  Terminal,
} from "lucide-react";
import { memo, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { PointerEvent as ReactPointerEvent } from "react";
import { MessageContent } from "./MessageContent";
import { ReviewCard } from "./ReviewCard";
import { CandidateCommitCard } from "./SandboxDrawer";
import { attachmentPath, chatPath, errorMessage, screenshotPath, send } from "./api";
import type {
  Effect,
  Live,
  Message,
  Review,
  Run,
  RunAttachment,
  SandboxState,
  Screenshot,
  Snapshot,
  WorkTrace,
} from "./api";

export function elapsed(value: number | null | undefined) {
  if (value == null) return "";
  const seconds = Math.floor(value / 1000);
  const minutes = Math.floor(seconds / 60);
  return minutes ? `${minutes}m ${seconds % 60}s` : `${seconds}s`;
}

function liveElapsed(value: number | null | undefined) {
  if (value == null || value < 0) return "";
  const seconds = value / 1000;
  if (seconds < 60) return `${seconds.toFixed(1)}s`;
  const mins = Math.floor(seconds / 60);
  return `${mins}m ${Math.floor(seconds % 60)}s`;
}

function formatTokens(n: number | undefined) {
  if (!n) return "";
  return n >= 1000 ? `${(n / 1000).toFixed(1)}k tok` : `${n} tok`;
}

function trackSpotlight(event: ReactPointerEvent<HTMLElement>) {
  const rect = event.currentTarget.getBoundingClientRect();
  event.currentTarget.style.setProperty("--mx", `${event.clientX - rect.left}px`);
  event.currentTarget.style.setProperty("--my", `${event.clientY - rect.top}px`);
}

function buildStreamBufferSteps(trace: WorkTrace, sandbox: SandboxState | null): string[] {
  const steps: string[] = [];
  const pushUnique = (label: string) => {
    const clean = label.trim();
    if (clean && steps[steps.length - 1] !== clean) steps.push(clean);
  };

  for (const entry of trace.entries) {
    const name = entry.name?.trim();
    const mcpServer = entry.mcp?.server?.trim();
    if (entry.kind === "reasoning") {
      pushUnique("Reasoning");
    } else if (entry.kind === "tool_call") {
      if (mcpServer) {
        const shortTool = name?.replace(`mcp-${mcpServer}_`, "") ?? "call";
        pushUnique(`MCP ${mcpServer}: ${shortTool}`);
      } else if (name?.startsWith("mcp-")) {
        const [srv, ...rest] = name.slice(4).split("_");
        pushUnique(`MCP ${srv}: ${rest.join("_") || "active"}`);
      } else if (name) {
        pushUnique(`Calling tool: ${name}`);
      } else {
        pushUnique("Calling tool");
      }
    } else if (entry.kind === "tool_result") {
      if (mcpServer) {
        pushUnique(`MCP ${mcpServer} active`);
      } else if (name) {
        pushUnique(`Tool ${name} ready`);
      }
    } else if (entry.kind) {
      pushUnique(entry.kind.replaceAll("_", " "));
    }
  }

  if (sandbox?.streaming) {
    const stageLabel = sandbox.stage ? sandbox.stage.replaceAll("_", " ") : "running";
    pushUnique(`Sandbox ${stageLabel}`);
  } else if (sandbox?.preview?.reachable && trace.status === "running") {
    pushUnique("Preview live");
  }

  if (!steps.length) {
    if (trace.status === "queued") return ["Queued · waiting for runtime"];
    if (trace.status === "stopping") return ["Stopping active execution"];
    return ["Reasoning · initializing"];
  }
  return steps.slice(-3);
}

function ExecutionTrace({
  trace,
  modelLabel,
  tokens,
  sandbox,
}: {
  trace: WorkTrace;
  modelLabel?: string;
  tokens?: number;
  sandbox?: SandboxState | null;
}) {
  const [expanded, setExpanded] = useState(false);
  const isActive = trace.status === "running" || trace.status === "queued" || trace.status === "stopping";
  const [nowMs, setNowMs] = useState(() => Date.now());

  useEffect(() => {
    if (!isActive) return;
    setNowMs(Date.now());
    const timer = window.setInterval(() => setNowMs(Date.now()), 250);
    return () => window.clearInterval(timer);
  }, [isActive]);

  const liveMs = useMemo(() => {
    if (isActive && trace.started_at) {
      const parsed = Date.parse(trace.started_at);
      if (!Number.isNaN(parsed)) return Math.max(0, nowMs - parsed);
    }
    return trace.elapsed_ms ?? null;
  }, [isActive, trace.started_at, trace.elapsed_ms, nowMs]);

  const measured = Boolean(trace.started_at) || (trace.elapsed_ms ?? 0) > 0;
  const settledTime = measured ? elapsed(trace.elapsed_ms) : "";
  const activeTime = liveElapsed(liveMs);
  const tok = formatTokens(tokens);
  const streamSteps = isActive ? buildStreamBufferSteps(trace, sandbox ?? null) : [];
  const isFailed = trace.status === "failed";

  return (
    <details
      className={`execution-trace liquid-glass ${isActive ? "is-streaming border-beam" : ""} ${isFailed ? "is-failed" : ""}`}
      onToggle={(event) => setExpanded(event.currentTarget.open)}
    >
      <summary className="trace-summary">
        {isActive ? (
          <span className="stream-dot" aria-hidden="true" />
        ) : isFailed ? (
          <AlertTriangle className="trace-state-icon is-err-text" size={14} />
        ) : (
          <Check className="trace-state-icon" size={14} />
        )}

        {isActive ? (
          <span className="stream-buffer-line" aria-live="polite">
            {streamSteps.map((step, idx) => (
              <span key={`${step}-${idx}`} className="stream-step">
                {idx > 0 && <span className="stream-sep" aria-hidden="true">›</span>}
                <span className={idx === streamSteps.length - 1 ? "stream-step-current" : "stream-step-prev"}>
                  {step}
                </span>
              </span>
            ))}
            {activeTime && (
              <>
                <span className="stream-dot-sep" aria-hidden="true">·</span>
                <span className="stream-elapsed">{activeTime}</span>
              </>
            )}
          </span>
        ) : (
          <span className="trace-settled-line">
            {trace.label}
            {settledTime && ` · ${settledTime}`}
            {modelLabel && ` · ${modelLabel}`}
            {tok && ` · ${tok}`}
            {trace.timing_incomplete && " · partial"}
          </span>
        )}
        <ChevronDown className="trace-chevron" size={14} />
      </summary>
      {expanded && (
        <div className="trace-details">
          {trace.entries.length ? (
            <ol>
              {trace.entries.map((entry) => (
                <li key={entry.id}>
                  <span className="trace-node">
                    {entry.name ? `${entry.kind.replaceAll("_", " ")} · ${entry.name}` : entry.kind.replaceAll("_", " ")}
                  </span>
                  <span className="trace-text">{entry.text ?? entry.status}</span>
                </li>
              ))}
            </ol>
          ) : (
            <p>
              {trace.status === "completed"
                ? "No activity details were recorded."
                : "Waiting for activity from AXIOM."}
            </p>
          )}
        </div>
      )}
    </details>
  );
}

function ScreenshotsPanel({
  chatId,
  runId,
  screenshots,
}: {
  chatId: string;
  runId: string;
  screenshots: Screenshot[];
}) {
  const [expanded, setExpanded] = useState(false);
  if (!screenshots.length) return null;
  const count = screenshots.length;
  return (
    <details
      className="turn-drawer liquid-glass"
      onToggle={(event) => setExpanded(event.currentTarget.open)}
    >
      <summary className="turn-drawer-summary">
        <Images className="turn-drawer-icon" size={14} />
        <span className="turn-drawer-label">
          Preview screenshots · {count} {count === 1 ? "image" : "images"}
        </span>
        <ChevronDown className="trace-chevron" size={14} />
      </summary>
      {expanded && (
        <div className="turn-drawer-body">
          <div className="screenshot-grid">
            {screenshots.map((artifact) => {
              const url = screenshotPath(chatId, runId, artifact.id);
              const rawName = "window_title" in artifact ? artifact.window_title : artifact.page_url;
              const shortName = rawName.split("/").pop() || rawName;
              const label = "window_title" in artifact
                ? `Windows · ${shortName}`
                : shortName;
              return (
                <figure className="browser-screenshot-tile" key={artifact.id}>
                  <a
                    href={url}
                    target="_blank"
                    rel="noreferrer"
                    aria-label={`Open full-size ${rawName}`}
                    title={rawName}
                  >
                    <img src={url} alt={label} loading="lazy" decoding="async" />
                  </a>
                  <figcaption title={rawName}>{label}</figcaption>
                </figure>
              );
            })}
          </div>
        </div>
      )}
    </details>
  );
}

export function FileEffects({ effects }: { effects: Effect[] }) {
  const [expanded, setExpanded] = useState(false);
  if (!effects.length) return null;
  const failed = effects.filter(
    (e) => e.status === "failed" || e.status === "unknown" || e.receipt.binding_error || e.receipt.error,
  ).length;
  const verified = effects.length - failed;
  return (
    <details
      className={`turn-drawer liquid-glass ${failed ? "has-errors" : ""}`}
      onToggle={(event) => setExpanded(event.currentTarget.open)}
    >
      <summary className="turn-drawer-summary">
        <FileCheck2 className={`turn-drawer-icon ${failed ? "is-warn-text" : "is-ok-text"}`} size={14} />
        <span className="turn-drawer-label">
          File changes · {effects.length} {effects.length === 1 ? "file" : "files"}
          {verified > 0 && ` · ${verified} verified`}
          {failed > 0 && ` · ${failed} need attention`}
        </span>
        <ChevronDown className="trace-chevron" size={14} />
      </summary>
      {expanded && (
        <div className="turn-drawer-body">
          <ul className="file-effects">
            {effects.map((effect) => (
              <li
                key={effect.operation_id}
                className={
                  effect.status === "failed" || effect.receipt.binding_error || effect.receipt.error
                    ? "is-err"
                    : ""
                }
              >
                <strong>{effect.status}</strong>
                <code>{effect.path}</code>
                {effect.receipt.reference_revision != null && (
                  <span>Ref rev {effect.receipt.reference_revision}</span>
                )}
                {effect.receipt.digest && <small>SHA-256 {effect.receipt.digest.slice(0, 16)}</small>}
                {(effect.receipt.binding_error || effect.receipt.error) && (
                  <small className="field-error">
                    {effect.receipt.binding_error ?? effect.receipt.error}
                  </small>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}
    </details>
  );
}

function RunAttachments({ chatId, attachments }: { chatId: string; attachments: RunAttachment[] }) {
  if (!attachments.length) return null;
  return (
    <div className="user-attachments">
      {attachments.map((att) => {
        const url = attachmentPath(chatId, att.id);
        return att.kind === "image" ? (
          <a
            key={att.id}
            className="user-attachment-image"
            href={url}
            target="_blank"
            rel="noreferrer"
            title={`${att.name} · SHA-256 ${att.sha256.slice(0, 12)}`}
          >
            <img src={url} alt={att.name} loading="lazy" decoding="async" />
            <span>{att.name}</span>
          </a>
        ) : (
          <a
            key={att.id}
            className="user-attachment-file"
            href={url}
            target="_blank"
            rel="noreferrer"
            title={`SHA-256 ${att.sha256.slice(0, 12)}`}
          >
            <FileCode2 size={13} />
            <span>{att.name}</span>
            <small>{att.bytes < 1024 ? `${att.bytes} B` : `${(att.bytes / 1024).toFixed(1)} KB`}</small>
          </a>
        );
      })}
    </div>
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
      {draft !== null && (
        <textarea
          aria-label="Archived user message"
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
        />
      )}
      <div>
        {draft !== null ? (
          <>
            <button disabled={busy || !draft.trim()} onClick={() => void change(draft)}>Save edit</button>
            <button disabled={busy} onClick={() => setDraft(null)}>Cancel</button>
          </>
        ) : (
          <>
            {message.role === "user" && (
              <button disabled={busy} onClick={() => setDraft(message.content)}>Edit text</button>
            )}
            <button
              disabled={busy}
              onClick={() => {
                if (window.confirm("Delete this archived message? Related unfinished work will stop.")) {
                  void change(null);
                }
              }}
            >
              Delete source
            </button>
          </>
        )}
      </div>
      {draft !== null && <p>Saving resets related working context and stops unfinished work.</p>}
      {error && <p role="alert" className="field-error">{error}</p>}
    </details>
  );
}

function ChatMessage({
  chatId,
  message,
  attachments,
}: {
  chatId: string;
  message: Message;
  attachments?: RunAttachment[];
}) {
  const actions = message.source_id && message.revision !== undefined && (
    <SourceActions
      key={message.revision}
      chatId={chatId}
      message={message}
      sourceId={message.source_id}
      revision={message.revision}
    />
  );
  return message.role === "user" ? (
    <div className="message message-user liquid-glass spotlight-card" onPointerMove={trackSpotlight}>
      <span>You</span>
      {attachments && <RunAttachments chatId={chatId} attachments={attachments} />}
      <p>{message.content}</p>
      {actions}
    </div>
  ) : (
    <div className="message message-axiom liquid-glass spotlight-card" onPointerMove={trackSpotlight}>
      <span>AXIOM</span>
      <MessageContent content={message.content} />
      {actions}
    </div>
  );
}

const empty: Message[] = [];
const Turn = memo(function Turn({
  chatId,
  run,
  messages,
  live,
  review,
  sandbox,
  onOpenAccount,
}: {
  chatId: string;
  run: Run;
  messages: Message[];
  live: Live | null;
  review: Review | null;
  sandbox: SandboxState | null;
  onOpenAccount?: () => void;
}) {
  const trace = live?.work_trace ?? run.work_trace;
  const userMessages = messages.filter((message) => message.role === "user");
  const assistantMessages = messages.filter((message) => message.role === "assistant");
  return (
    <article className="exchange">
      {userMessages.map((message, index) => (
        <ChatMessage
          key={message.source_id ?? index}
          chatId={chatId}
          message={message}
          attachments={index === 0 ? run.attachments : undefined}
        />
      ))}
      <ExecutionTrace
        trace={trace}
        modelLabel={run.model_label}
        tokens={run.usage?.total_tokens}
        sandbox={live ? sandbox : null}
      />
      {assistantMessages.map((message, index) => (
        <ChatMessage key={message.source_id ?? index} chatId={chatId} message={message} />
      ))}
      {live?.text && <ChatMessage chatId={chatId} message={{ role: "assistant", content: live.text }} />}
      {!!run.screenshots?.length && (
        <ScreenshotsPanel chatId={chatId} runId={run.id} screenshots={run.screenshots} />
      )}
      {review && <ReviewCard key={review.review_token} chatId={chatId} review={review} />}
      {run.outcome.message && ["failed", "interrupted", "cancelled"].includes(run.status) && (
        run.outcome.provider_status === 402 ? (
          <div className="run-error is-quota">
            <AlertTriangle size={15} />
            <div className="run-error-body">
              <span>{run.outcome.message}</span>
              {onOpenAccount && (
                <button type="button" className="quota-action-btn" onClick={onOpenAccount}>
                  Open Account & Upgrade
                </button>
              )}
            </div>
          </div>
        ) : (
          <div className="run-error">
            <AlertTriangle size={15} />
            <span>{run.outcome.message}</span>
          </div>
        )
      )}
      {!!run.outcome.workspace_effects?.length && (
        <FileEffects effects={run.outcome.workspace_effects} />
      )}
    </article>
  );
});

export function Conversation({
  snapshot,
  live,
  sandbox,
  opening,
  onOpenAccount,
}: {
  snapshot: Snapshot | null;
  live: Live | null;
  sandbox?: SandboxState | null;
  opening: boolean;
  onOpenAccount?: () => void;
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
          <span className="empty-kicker liquid-glass">
            <Terminal size={13} /> {opening ? "CONNECTING TO RUNTIME" : "CORE SYSTEMS ONLINE · STANDING BY"}
          </span>
          <h2>{opening ? "Opening workspace session…" : "AXIOM Workspace"}</h2>
          <p>
            {snapshot
              ? "Paste screenshots, attach source files, or start a verified coding run."
              : opening
                ? "Synchronizing chat history, project bindings, and sandbox state."
                : "Select a project or create a conversation from the explorer."}
          </p>
          {snapshot && (
            <div className="empty-hints">
              <div className="liquid-glass spotlight-card" onPointerMove={trackSpotlight}>
                <ShieldCheck size={14} /><span>Isolated Docker build + Playwright GUI verification</span>
              </div>
              <div className="liquid-glass spotlight-card" onPointerMove={trackSpotlight}>
                <FileCode2 size={14} /><span>Paste images or drop code files directly into the floating dock</span>
              </div>
              <div className="liquid-glass spotlight-card" onPointerMove={trackSpotlight}>
                <Terminal size={14} /><span>Press Ctrl+K to filter chats · Esc to close inspector drawers</span>
              </div>
            </div>
          )}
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
              sandbox={sandbox ?? null}
              onOpenAccount={onOpenAccount}
            />
          ))}
          {sandbox && !snapshot.active_run_id && !snapshot.pending_review && (
            <CandidateCommitCard
              chatId={snapshot.chat.id}
              sandbox={sandbox}
              disabled={Boolean(snapshot.active_run_id)}
            />
          )}
        </div>
      )}
    </div>
  );
}
