import { Cpu, RefreshCw, ShieldCheck, X } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { errorMessage, request } from "./api";
import type { SystemStatus } from "./api";

export function SystemDrawer({ onClose }: { onClose: () => void }) {
  const [status, setStatus] = useState<SystemStatus | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const res = await request<SystemStatus>("/system/status");
      setStatus(res);
    } catch (reason) {
      setError(errorMessage(reason));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const diag = status?.diagnostics;
  const sandbox = status?.sandbox;

  return (
    <aside className="inspector-drawer" aria-label="System health and capabilities">
      <header className="inspector-header">
        <div className="inspector-title">
          <Cpu size={15} />
          <h2>System Status</h2>
          {diag?.status && (
            <span className={`status-pill ${diag.status === "ok" ? "is-ok" : "is-err"}`}>
              {diag.status}
            </span>
          )}
        </div>
        <div className="inspector-actions">
          <button type="button" className="icon-button" aria-label="Refresh system status" title="Refresh" onClick={() => void load()}>
            <RefreshCw size={14} className={loading ? "spin" : ""} />
          </button>
          <button type="button" className="icon-button" aria-label="Close system status" onClick={onClose}>
            <X size={16} />
          </button>
        </div>
      </header>

      <div className="inspector-body">
        {error && <p className="field-error" role="alert">{error}</p>}

        {status && (
          <>
            <section className="sys-card">
              <div className="sys-card-head">
                <span>[CORE] RUNTIME</span>
                <span className="status-pill is-ok">Phase {diag?.phase ?? 7}</span>
              </div>
              <dl className="sys-kv">
                <dt>Version</dt><dd>{diag?.version ?? "0.1.0"}</dd>
                <dt>Python / OS</dt><dd>{diag?.python} · {diag?.platform}</dd>
                <dt>Active Runs</dt><dd>{status.active_runs}</dd>
                <dt>Provider Key</dt>
                <dd className={diag?.credential?.present ? "is-ok-text" : "is-warn-text"}>
                  {diag?.credential?.environment_variable} ({diag?.credential?.present ? "present" : "missing"})
                </dd>
              </dl>
            </section>

            <section className="sys-card">
              <div className="sys-card-head">
                <span>[SANDBOX] DOCKER VERIFIER</span>
                <span className={`status-pill ${sandbox?.available ? "is-ok" : sandbox?.configured ? "is-warn" : ""}`}>
                  {sandbox?.available ? "online" : sandbox?.configured ? sandbox.reason : "disabled"}
                </span>
              </div>
              {sandbox?.configured && (
                <ul className="sys-list">
                  {Object.entries(sandbox.images).map(([name, imageId]) => (
                    <li key={name}>
                      <code>{name}</code>
                      <span className={imageId ? "is-ok-text" : "is-err-text"}>
                        {imageId ? imageId.slice(0, 19) : "missing"}
                      </span>
                    </li>
                  ))}
                  {!Object.keys(sandbox.images).length && (
                    <li><span className="muted">No images reported ({sandbox.reason})</span></li>
                  )}
                </ul>
              )}
            </section>

            <section className="sys-card">
              <div className="sys-card-head">
                <span>[CAPABILITIES]</span>
              </div>
              <dl className="sys-kv">
                <dt>Windows Connector</dt>
                <dd className={status.windows_connector.configured ? "is-ok-text" : "muted"}>
                  {status.windows_connector.configured ? "configured" : "disabled"}
                </dd>
                <dt>Derived Memory</dt>
                <dd className={status.memory.enabled ? "is-ok-text" : "muted"}>
                  {status.memory.enabled ? `enabled (${status.memory.extraction_model})` : "disabled"}
                </dd>
              </dl>
            </section>

            <section className="sys-card">
              <div className="sys-card-head">
                <span>[MODELS]</span>
              </div>
              <ul className="sys-list">
                {(diag?.models ?? []).map((m) => (
                  <li key={m.key}>
                    <span>{m.label}</span>
                    <span className={`status-pill ${m.supports_vision ? "is-ok" : ""}`}>
                      {m.supports_vision ? "vision + text" : "text only"}
                    </span>
                  </li>
                ))}
              </ul>
            </section>

            <section className="sys-card">
              <div className="sys-card-head">
                <span>[MCP SERVERS]</span>
              </div>
              <ul className="sys-list">
                {status.mcp_servers.map((srv) => (
                  <li key={srv.key}>
                    <code>mcp-{srv.key}</code>
                    <span className={srv.enabled ? "is-ok-text" : "muted"}>
                      {srv.enabled ? `${srv.tool_count} tools · ${srv.transport}` : "disabled"}
                    </span>
                  </li>
                ))}
              </ul>
            </section>

            <details className="sys-diagnostics">
              <summary><ShieldCheck size={13} /> Sanitized Diagnostics JSON</summary>
              <pre>{JSON.stringify(diag, null, 2)}</pre>
            </details>
          </>
        )}
      </div>
    </aside>
  );
}
