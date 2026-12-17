import { Brain, RefreshCw, Search, X } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { chatPath, errorMessage, projectMemoryPath, request } from "./api";
import type { MemoryItem, MemoryResponse } from "./api";

type KindFilter = "" | "decision" | "preference" | "outcome";

function statusClass(status: string) {
  if (status === "accepted" || status === "active" || status === "completed") return "is-ok";
  if (status === "rejected" || status === "failed") return "is-err";
  if (status === "superseded" || status === "proposed") return "is-warn";
  return "";
}

export function MemoryDrawer({
  projectId,
  projectName,
  chatId,
  onClose,
}: {
  projectId: string | null;
  projectName?: string;
  chatId: string | null;
  onClose: () => void;
}) {
  const [data, setData] = useState<MemoryResponse | null>(null);
  const [query, setQuery] = useState("");
  const [kind, setKind] = useState<KindFilter>("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [sourceCache, setSourceCache] = useState<Record<string, { text?: string; error?: string; loading?: boolean }>>({});

  const load = useCallback(async () => {
    if (!projectId) {
      setData(null);
      return;
    }
    setLoading(true);
    setError("");
    try {
      const params = new URLSearchParams();
      if (query.trim()) params.set("query", query.trim());
      if (kind) params.set("kind", kind);
      params.set("limit", "20");
      const suffix = params.toString() ? `?${params.toString()}` : "";
      const res = await request<MemoryResponse>(projectMemoryPath(projectId) + suffix);
      setData(res);
    } catch (reason) {
      setError(errorMessage(reason));
    } finally {
      setLoading(false);
    }
  }, [projectId, query, kind]);

  useEffect(() => {
    const timer = window.setTimeout(() => void load(), query ? 220 : 0);
    return () => window.clearTimeout(timer);
  }, [load, query]);

  async function inspectSource(sourceId: string) {
    if (!chatId || sourceCache[sourceId]?.text || sourceCache[sourceId]?.loading) return;
    setSourceCache((prev) => ({ ...prev, [sourceId]: { loading: true } }));
    try {
      const res = await request<{ content?: string; text?: string }>(
        `${chatPath(chatId)}/sources/${encodeURIComponent(sourceId)}`,
      );
      setSourceCache((prev) => ({
        ...prev,
        [sourceId]: { text: res.content ?? res.text ?? "No content returned." },
      }));
    } catch (reason) {
      setSourceCache((prev) => ({ ...prev, [sourceId]: { error: errorMessage(reason) } }));
    }
  }

  return (
    <aside className="inspector-drawer" aria-label="Project memory inspector">
      <header className="inspector-header">
        <div className="inspector-title">
          <Brain size={15} />
          <h2>Project Memory</h2>
          {data?.status && (
            <span className={`status-pill ${data.status.enabled ? (data.status.pending ? "is-warn" : "is-ok") : ""}`}>
              {data.status.enabled ? data.status.status : "disabled"}
            </span>
          )}
        </div>
        <div className="inspector-actions">
          <button type="button" className="icon-button" aria-label="Refresh memory" title="Refresh" onClick={() => void load()}>
            <RefreshCw size={14} className={loading ? "spin" : ""} />
          </button>
          <button type="button" className="icon-button" aria-label="Close memory inspector" onClick={onClose}>
            <X size={16} />
          </button>
        </div>
      </header>

      {!projectId ? (
        <div className="inspector-empty">
          <Brain size={26} />
          <p>Select a project to inspect its cross-chat LangMem decisions, preferences, and outcomes.</p>
        </div>
      ) : (
        <div className="inspector-body">
          <div className="telemetry-strip">
            <span className="telemetry-chip">{projectName ?? "Project"}</span>
            <span className="telemetry-chip">records: {data?.status.record_count ?? 0}</span>
            <span className="telemetry-chip">pub_seq: {data?.status.publication_seq ?? 0}</span>
            <span className="telemetry-chip">cursor: {data?.status.cursor_seq ?? 0}</span>
          </div>

          <div className="memory-controls">
            <div className="search-field">
              <Search size={13} />
              <input
                type="search"
                value={query}
                placeholder="Search decisions, preferences, outcomes…"
                aria-label="Search project memory"
                onChange={(event) => setQuery(event.target.value)}
              />
            </div>
            <div className="filter-pills" role="tablist" aria-label="Filter memory kind">
              {([
                ["", "All"],
                ["decision", "Decisions"],
                ["preference", "Prefs"],
                ["outcome", "Outcomes"],
              ] as const).map(([value, label]) => (
                <button
                  key={value || "all"}
                  type="button"
                  role="tab"
                  aria-selected={kind === value}
                  className={kind === value ? "is-active" : ""}
                  onClick={() => setKind(value)}
                >
                  {label}
                </button>
              ))}
            </div>
          </div>

          {error && <p className="field-error" role="alert">{error}</p>}
          {data?.status.last_error && (
            <p className="field-error" role="alert">Worker error: {data.status.last_error}</p>
          )}

          {!loading && !(data?.items.length) ? (
            <div className="inspector-empty">
              <p>
                {data?.status.enabled
                  ? "No extracted project memory items match this filter yet."
                  : "Derived memory is currently disabled in config. Set AXIOM_MEMORY_ENABLED=true to enable."}
              </p>
            </div>
          ) : (
            <ul className="memory-list">
              {(data?.items ?? []).map((item: MemoryItem, index: number) => {
                const key = item.id ?? item.record_id ?? `${item.kind}-${index}`;
                const body = item.content ?? item.summary ?? "";
                return (
                <li key={key} className="memory-card">
                  <div className="memory-card-head">
                    <span className="memory-kind">{item.kind}</span>
                    <span className={`status-pill ${statusClass(item.status)}`}>{item.status}</span>
                  </div>
                  <p className="memory-summary">{body}</p>
                  {item.detail && <p className="memory-detail">{item.detail}</p>}
                  {!!item.source_ids?.length && (
                    <div className="memory-sources">
                      {item.source_ids.map((sid) => {
                        const cached = sourceCache[sid];
                        return (
                          <details
                            key={sid}
                            className="citation-chip"
                            onToggle={(e) => {
                              if (e.currentTarget.open) void inspectSource(sid);
                            }}
                          >
                            <summary>{sid}</summary>
                            {cached?.loading && <small>Loading verbatim source…</small>}
                            {cached?.error && <small className="field-error">{cached.error}</small>}
                            {cached?.text && <pre>{cached.text}</pre>}
                            {!chatId && !cached && <small>Open a chat in this project to inspect source text.</small>}
                          </details>
                        );
                      })}
                    </div>
                  )}
                </li>
                );
              })}
            </ul>
          )}
        </div>
      )}
    </aside>
  );
}
