import {
  CheckCircle2,
  ExternalLink,
  FileCode2,
  Film,
  Globe,
  Loader2,
  Maximize2,
  Minimize2,
  RefreshCw,
  ShieldCheck,
  Terminal,
  X,
  XCircle,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import type { SandboxState } from "./api";

type Tab = "live" | "frames" | "preview" | "files";

function shortDigest(value: string | null | undefined) {
  return value ? value.slice(0, 12) : "—";
}

function statusBadge(sandbox: SandboxState | null) {
  if (!sandbox) return { label: "Idle", cls: "is-idle" };
  if (sandbox.streaming) return { label: "Streaming", cls: "is-streaming" };
  if (sandbox.preview?.reachable) return { label: "Preview live", cls: "is-ok" };
  if (sandbox.status === "passed" || sandbox.status === "applied") {
    return { label: sandbox.status === "applied" ? "Applied" : "Verified", cls: "is-ok" };
  }
  if (sandbox.status === "failed") return { label: "Failed", cls: "is-err" };
  if (sandbox.status === "open") return { label: "Open", cls: "is-open" };
  if (sandbox.status === "discarded") return { label: "Discarded", cls: "is-idle" };
  return { label: sandbox.status, cls: "is-idle" };
}

export function SandboxDrawer({
  sandbox,
  onClose,
}: {
  sandbox: SandboxState | null;
  onClose: () => void;
}) {
  const [tab, setTab] = useState<Tab>("live");
  const [expanded, setExpanded] = useState(false);
  const [selectedFrame, setSelectedFrame] = useState<string | null>(null);
  const [previewKey, setPreviewKey] = useState(0);
  const [previewDraft, setPreviewDraft] = useState("");
  const [previewUrl, setPreviewUrl] = useState("");
  const [previewError, setPreviewError] = useState("");
  const terminalRef = useRef<HTMLPreElement>(null);

  const frames = sandbox?.frames ?? [];
  const diff = sandbox?.diff ?? { created: [], updated: [], deleted: [] };
  const diffCount = diff.created.length + diff.updated.length + diff.deleted.length;
  const badge = statusBadge(sandbox);
  const serverPreviewUrl = sandbox?.preview?.host_url ?? "";

  useEffect(() => {
    setPreviewDraft(serverPreviewUrl);
    setPreviewUrl(serverPreviewUrl);
    setPreviewError("");
  }, [serverPreviewUrl]);

  function navigatePreview(raw: string) {
    if (!serverPreviewUrl) return;
    const trimmed = raw.trim();
    if (!trimmed) {
      setPreviewDraft(serverPreviewUrl);
      setPreviewUrl(serverPreviewUrl);
      setPreviewError("");
      setPreviewKey((k) => k + 1);
      return;
    }
    try {
      const base = new URL(serverPreviewUrl);
      const next = trimmed.startsWith("/") ? new URL(trimmed, base.origin) : new URL(trimmed);
      if (next.origin !== base.origin) {
        setPreviewError(`Stay on preview origin ${base.origin} (enter a /path or query).`);
        return;
      }
      setPreviewError("");
      setPreviewDraft(next.href);
      setPreviewUrl(next.href);
      setPreviewKey((k) => k + 1);
    } catch {
      setPreviewError("Enter a valid /path or loopback preview URL.");
    }
  }

  // Auto-scroll live backend terminal as new stdout/stderr chunks arrive.
  useEffect(() => {
    const el = terminalRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [sandbox?.logs, tab]);

  // Follow the latest incoming frame automatically while streaming unless user picked one.
  const activeFrame =
    frames.find((frame) => frame.id === selectedFrame)
    ?? (frames.length ? frames[frames.length - 1] : null);

  useEffect(() => {
    if (sandbox?.streaming && frames.length) {
      setSelectedFrame(frames[frames.length - 1].id);
    }
  }, [sandbox?.streaming, frames.length]); // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <aside
      className={`sandbox-panel ${expanded ? "is-expanded" : ""}`}
      aria-label="Live Sandbox Inspector"
    >
      <header className="sandbox-header">
        <div className="sandbox-title">
          <Terminal size={16} />
          <h2>Sandbox Inspector</h2>
          <span className={`sandbox-pill ${badge.cls}`}>{badge.label}</span>
        </div>
        <div className="sandbox-header-actions">
          <button
            type="button"
            className="icon-button"
            aria-label={expanded ? "Compact sandbox view" : "Expand sandbox view"}
            title={expanded ? "Compact" : "Expand"}
            onClick={() => setExpanded((v) => !v)}
          >
            {expanded ? <Minimize2 size={15} /> : <Maximize2 size={15} />}
          </button>
          <button
            type="button"
            className="icon-button"
            aria-label="Close sandbox inspector"
            onClick={onClose}
          >
            <X size={17} />
          </button>
        </div>
      </header>

      {!sandbox ? (
        <div className="sandbox-empty">
          <ShieldCheck size={28} />
          <p>No active sandbox session in this chat yet.</p>
          <small className="muted">
            When AXIOM opens a candidate workspace and starts SHA-256 tar streaming into Docker,
            live stages, backend logs, GUI keyframes, file diffs, and live previews appear here.
          </small>
        </div>
      ) : (
        <>
          <div className="sandbox-meta">
            {sandbox.candidate_id && (
              <span className="sandbox-chip" title="Candidate ID">
                {sandbox.candidate_id}
              </span>
            )}
            {sandbox.image && <span className="sandbox-chip">{sandbox.image}</span>}
            {sandbox.network_mode && (
              <span className="sandbox-chip">
                {sandbox.network_mode === "offline" ? "--network none" : "network: deps"}
              </span>
            )}
            <span className="sandbox-chip">--read-only</span>
            {sandbox.candidate_digest && (
              <span
                className="sandbox-chip is-digest"
                title={`Candidate SHA-256: ${sandbox.candidate_digest}`}
              >
                SHA {shortDigest(sandbox.candidate_digest)}
              </span>
            )}
            {sandbox.file_count > 0 && (
              <span className="sandbox-chip">{sandbox.file_count} files</span>
            )}
            {sandbox.archive_bytes > 0 && (
              <span className="sandbox-chip">
                {Math.max(1, Math.round(sandbox.archive_bytes / 1024))} KiB tar
              </span>
            )}
          </div>

          <nav className="sandbox-tabs" aria-label="Sandbox views">
            <button
              type="button"
              className={tab === "live" ? "is-active" : ""}
              onClick={() => setTab("live")}
            >
              <Terminal size={13} /> Live
            </button>
            <button
              type="button"
              className={tab === "frames" ? "is-active" : ""}
              onClick={() => setTab("frames")}
            >
              <Film size={13} /> GUI{frames.length ? ` (${frames.length})` : ""}
            </button>
            <button
              type="button"
              className={tab === "preview" ? "is-active" : ""}
              onClick={() => setTab("preview")}
            >
              <Globe size={13} /> Preview{sandbox.preview?.reachable ? " ●" : ""}
            </button>
            <button
              type="button"
              className={tab === "files" ? "is-active" : ""}
              onClick={() => setTab("files")}
            >
              <FileCode2 size={13} /> Diff{diffCount ? ` (${diffCount})` : ""}
            </button>
          </nav>

          <div className="sandbox-body">
            {tab === "live" && (
              <div className="sandbox-section">
                {sandbox.stages.length > 0 && (
                  <ol className="sandbox-stages">
                    {sandbox.stages.map((item, idx) => (
                      <li key={`${item.stage}-${idx}`} className={`stage-${item.status}`}>
                        <span className="stage-icon">
                          {item.status === "running" ? (
                            <Loader2 size={13} className="spin" />
                          ) : item.status === "failed" ? (
                            <XCircle size={13} />
                          ) : (
                            <CheckCircle2 size={13} />
                          )}
                        </span>
                        <div className="stage-copy">
                          <strong>{item.label}</strong>
                          {item.detail && <small>{item.detail}</small>}
                        </div>
                      </li>
                    ))}
                  </ol>
                )}

                <div className="sandbox-terminal-wrap">
                  <div className="sandbox-terminal-head">
                    <span>
                      {sandbox.layer ? `Layer ${sandbox.layer === "gui" ? "2 · GUI" : "1 · Logic"}` : "Terminal"}
                    </span>
                    {sandbox.exit_code !== null && (
                      <span className={sandbox.exit_code === 0 ? "is-ok" : "is-err"}>
                        exit {sandbox.exit_code}
                        {sandbox.duration_ms !== null ? ` · ${(sandbox.duration_ms / 1000).toFixed(1)}s` : ""}
                      </span>
                    )}
                  </div>
                  <pre ref={terminalRef} className="sandbox-terminal">
                    {sandbox.logs || "Waiting for container output…"}
                  </pre>
                </div>

                {sandbox.checks.length > 0 && (
                  <div className="sandbox-checks">
                    <h3>Recorded Check Receipts</h3>
                    <ul>
                      {sandbox.checks.map((check) => (
                        <li key={check.id} className={check.passed ? "is-ok" : "is-err"}>
                          <div>
                            <strong>{check.layer === "gui" ? "L2 GUI" : "L1 Logic"}</strong>
                            <code>{check.command}</code>
                          </div>
                          <small>
                            exit {check.exit_code ?? "?"} · {(check.duration_ms / 1000).toFixed(1)}s ·
                            SHA {shortDigest(check.settled_digest)}
                            {check.keyframe_count > 0 ? ` · ${check.keyframe_count} frames` : ""}
                          </small>
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
              </div>
            )}

            {tab === "frames" && (
              <div className="sandbox-section">
                {!activeFrame ? (
                  <p className="muted">
                    No GUI keyframes captured yet. When Layer 2 Playwright GUI verification runs
                    with <code>collect_keyframes=true</code>, frames stream live here.
                  </p>
                ) : (
                  <>
                    <figure className="sandbox-stage-frame">
                      <img src={activeFrame.url} alt={activeFrame.name} />
                      <figcaption>
                        <strong>{activeFrame.name}</strong>
                        <span>SHA {shortDigest(activeFrame.sha256)}</span>
                        <a href={activeFrame.url} target="_blank" rel="noreferrer">
                          <ExternalLink size={12} /> Full size
                        </a>
                      </figcaption>
                    </figure>
                    <div className="sandbox-filmstrip" role="list" aria-label="Captured keyframes">
                      {frames.map((frame) => (
                        <button
                          key={frame.id}
                          type="button"
                          className={`filmstrip-item ${activeFrame.id === frame.id ? "is-selected" : ""}`}
                          onClick={() => setSelectedFrame(frame.id)}
                          title={`${frame.name} (${shortDigest(frame.sha256)})`}
                        >
                          <img src={frame.url} alt={frame.name} />
                          <span>{frame.name}</span>
                        </button>
                      ))}
                    </div>
                  </>
                )}
              </div>
            )}

            {tab === "preview" && (
              <div className="sandbox-section sandbox-preview-wrap">
                {!sandbox.preview ? (
                  <p className="muted">
                    No live loopback preview server is running right now. When AXIOM starts
                    <code> preview_candidate</code>, you can interact with the built app right here.
                  </p>
                ) : (
                  <>
                    <form
                      className="sandbox-preview-bar"
                      onSubmit={(event) => {
                        event.preventDefault();
                        navigatePreview(previewDraft);
                      }}
                    >
                      <input
                        type="text"
                        aria-label="Preview URL or path"
                        value={previewDraft}
                        onChange={(event) => setPreviewDraft(event.target.value)}
                        placeholder="/tetris.html?seed=23"
                      />
                      <button
                        type="submit"
                        className="icon-button"
                        title="Go / Reload preview"
                        aria-label="Go or reload preview"
                      >
                        <RefreshCw size={14} />
                      </button>
                      <a
                        className="preview-open-link"
                        href={previewUrl || sandbox.preview.host_url}
                        target="_blank"
                        rel="noreferrer"
                      >
                        <ExternalLink size={13} /> Open tab
                      </a>
                    </form>
                    {previewError && <p className="field-error">{previewError}</p>}
                    {!sandbox.preview.reachable && sandbox.preview.hint && (
                      <p className="sandbox-preview-hint">{sandbox.preview.hint}</p>
                    )}
                    <iframe
                      key={`${previewUrl || sandbox.preview.host_url}-${previewKey}`}
                      className="sandbox-preview-frame"
                      src={previewUrl || sandbox.preview.host_url}
                      title="Candidate live preview"
                      sandbox="allow-scripts allow-same-origin allow-forms"
                    />
                  </>
                )}
              </div>
            )}

            {tab === "files" && (
              <div className="sandbox-section">
                <div className="sandbox-digest-box">
                  <div>
                    <small className="muted">Current /workspace/ SHA-256</small>
                    <code>{sandbox.candidate_digest ?? "—"}</code>
                  </div>
                  <div>
                    <small className="muted">Last verified SHA-256</small>
                    <code>{sandbox.verified_digest ?? "Not verified yet"}</code>
                  </div>
                </div>
                {diffCount === 0 ? (
                  <p className="muted">No source differences between /workspace/ and /project/.</p>
                ) : (
                  <ul className="sandbox-diff-list">
                    {diff.created.map((path) => (
                      <li key={`c:${path}`} className="diff-created">
                        <span>+</span> <code>{path}</code>
                      </li>
                    ))}
                    {diff.updated.map((path) => (
                      <li key={`u:${path}`} className="diff-updated">
                        <span>~</span> <code>{path}</code>
                      </li>
                    ))}
                    {diff.deleted.map((path) => (
                      <li key={`d:${path}`} className="diff-deleted">
                        <span>-</span> <code>{path}</code>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            )}
          </div>
        </>
      )}
    </aside>
  );
}
