import { useState } from "react";
import {
  ArrowUpRight,
  Check,
  Copy,
  CreditCard,
  KeyRound,
  RefreshCw,
  Sparkles,
  Terminal,
  Trash2,
  User,
  X,
} from "lucide-react";
import { errorMessage, request, send } from "./api";
import type { AccountBudget, AccountStatus } from "./api";

function Meter({ label, budget }: { label: string; budget: AccountBudget }) {
  const remainingPct = Math.max(0, Math.round(100 - budget.percent_used));
  const warn = budget.percent_used >= 85;
  return (
    <div className="account-meter">
      <div className="account-meter-head">
        <span>{label}</span>
        <strong>
          {budget.used_credits.toFixed(0)} / {budget.limit_credits.toFixed(0)} cr
        </strong>
      </div>
      <div className="account-meter-track" role="progressbar" aria-valuenow={budget.percent_used} aria-valuemin={0} aria-valuemax={100}>
        <div
          className={`account-meter-fill ${warn ? "is-warn" : ""}`}
          style={{ width: `${Math.min(100, Math.max(0, budget.percent_used))}%` }}
        />
      </div>
      <div className="account-meter-foot">
        <span>{remainingPct}% remaining</span>
        <span>${budget.used_usd.toFixed(2)} / ${budget.limit_usd.toFixed(2)}</span>
      </div>
    </div>
  );
}

export function AccountDrawer({
  account,
  loading,
  error,
  onAccountChange,
  onRefresh,
  onClose,
}: {
  account: AccountStatus | null;
  loading: boolean;
  error: string;
  onAccountChange: (next: AccountStatus) => void;
  onRefresh: () => void;
  onClose: () => void;
}) {
  const [byokInput, setByokInput] = useState("");
  const [byokBusy, setByokBusy] = useState(false);
  const [byokError, setByokError] = useState("");
  const [byokSaved, setByokSaved] = useState("");
  const [copiedUpdate, setCopiedUpdate] = useState(false);

  const planClass =
    account?.plan === "pro"
      ? "is-ok"
      : account?.plan === "free"
        ? "is-warn"
        : "";
  const identity =
    account?.handle
      ? `@${account.handle}`
      : account?.email ?? (account?.mode === "byok" ? "Bring Your Own Key" : "Local Workstation");

  async function saveByok() {
    const trimmed = byokInput.trim();
    if (!trimmed || byokBusy) return;
    setByokBusy(true);
    setByokError("");
    setByokSaved("");
    try {
      const updated = await send<AccountStatus>("/account/byok", { api_key: trimmed }, "PUT");
      onAccountChange(updated);
      setByokInput("");
      setByokSaved("Saved locally. Active on your next message.");
    } catch (reason) {
      setByokError(errorMessage(reason));
    } finally {
      setByokBusy(false);
    }
  }

  async function clearByok() {
    if (byokBusy) return;
    setByokBusy(true);
    setByokError("");
    setByokSaved("");
    try {
      const updated = await request<AccountStatus>("/account/byok", { method: "DELETE" });
      onAccountChange(updated);
      setByokSaved("BYOK key removed.");
    } catch (reason) {
      setByokError(errorMessage(reason));
    } finally {
      setByokBusy(false);
    }
  }

  async function copyUpdateCmd() {
    try {
      await navigator.clipboard.writeText("axiom update");
      setCopiedUpdate(true);
      window.setTimeout(() => setCopiedUpdate(false), 1800);
    } catch {
      setCopiedUpdate(false);
    }
  }

  return (
    <aside className="inspector-drawer" aria-label="Account and usage details">
      <header className="inspector-header">
        <div className="inspector-title">
          <User size={15} />
          <h2>Account & Usage</h2>
          {account && <span className={`status-pill ${planClass}`}>{account.plan_label}</span>}
        </div>
        <div className="inspector-actions">
          <button
            type="button"
            className="icon-button"
            aria-label="Refresh account status"
            title="Refresh"
            onClick={onRefresh}
          >
            <RefreshCw size={14} className={loading ? "spin" : ""} />
          </button>
          <button type="button" className="icon-button" aria-label="Close account details" onClick={onClose}>
            <X size={16} />
          </button>
        </div>
      </header>

      <div className="inspector-body">
        {(error || account?.error) && (
          <p className="field-error" role="alert">{error || account?.error}</p>
        )}

        {account?.update?.available && (
          <section className="sys-card account-update-card">
            <div className="sys-card-head">
              <span>[UPDATE] NEW VERSION AVAILABLE</span>
              {account.update.latest_tag && (
                <span className="status-pill is-ok">{account.update.latest_tag}</span>
              )}
            </div>
            <p className="muted">
              Run <code>axiom update</code> in your PC terminal to pull the latest AXIOM build.
            </p>
          </section>
        )}

        {account && (
          <>
            <section className="sys-card">
              <div className="sys-card-head">
                <span>[IDENTITY] SESSION</span>
                <span className={`status-pill ${account.credential_present ? "is-ok" : "is-err"}`}>
                  {account.credential_present ? "Key ready" : "No key"}
                </span>
              </div>
              <dl className="sys-grid">
                <dt>Account</dt>
                <dd>{identity}</dd>
                {account.email && account.handle && (
                  <>
                    <dt>Email</dt>
                    <dd>{account.email}</dd>
                  </>
                )}
                <dt>Mode</dt>
                <dd>{account.mode}</dd>
                <dt>Provider</dt>
                <dd className="account-url" title={account.api_base}>{account.api_base}</dd>
                <dt>Models</dt>
                <dd>{account.models_allowed.join(", ")}</dd>
              </dl>
            </section>

            {(account.daily || account.monthly) ? (
              <section className="sys-card">
                <div className="sys-card-head">
                  <span>[QUOTA] HOSTED CREDITS</span>
                  <span className="muted">100 cr = $1.00</span>
                </div>
                <div className="account-meters">
                  {account.daily && <Meter label="Daily credits" budget={account.daily} />}
                  {account.monthly && <Meter label="Monthly credits" budget={account.monthly} />}
                </div>
              </section>
            ) : (
              <section className="sys-card">
                <div className="sys-card-head">
                  <span>[QUOTA] DIRECT USAGE</span>
                  <span className="status-pill is-ok">Unlimited</span>
                </div>
                <p className="muted">
                  {account.mode === "byok"
                    ? "Using your own provider API key via BYOK mode. No AXIOM gateway caps apply."
                    : "Running directly against your local provider key. Files, memory, and sandboxes stay 100% local."}
                </p>
              </section>
            )}

            {(account.upgrade_url || account.billing_portal_url) && (
              <section className="sys-card account-actions-card">
                <div className="sys-card-head">
                  <span>[BILLING] PLAN ACTIONS</span>
                </div>
                <div className="account-actions">
                  {account.upgrade_url && account.plan !== "pro" && (
                    <a
                      className="account-cta-primary"
                      href={account.upgrade_url}
                      target="_blank"
                      rel="noreferrer"
                    >
                      <Sparkles size={14} />
                      <span>Upgrade to AXIOM Pro ($9/mo)</span>
                      <ArrowUpRight size={13} />
                    </a>
                  )}
                  {account.billing_portal_url && (
                    <a
                      className="account-cta-secondary"
                      href={account.billing_portal_url}
                      target="_blank"
                      rel="noreferrer"
                    >
                      <CreditCard size={14} />
                      <span>Manage Billing & Invoices</span>
                      <ArrowUpRight size={13} />
                    </a>
                  )}
                </div>
              </section>
            )}

            <section className="sys-card">
              <div className="sys-card-head">
                <span>[BYOK] BRING YOUR OWN KEY</span>
                <KeyRound size={12} />
              </div>
              {account.byok_configured && (
                <div className="byok-active-row">
                  <code>{account.byok_masked ?? "••••"}</code>
                  <button
                    type="button"
                    className="byok-clear-btn"
                    disabled={byokBusy}
                    onClick={() => void clearByok()}
                  >
                    <Trash2 size={12} /> Remove
                  </button>
                </div>
              )}
              <form
                className="byok-form"
                onSubmit={(event) => {
                  event.preventDefault();
                  void saveByok();
                }}
              >
                <input
                  type="password"
                  autoComplete="off"
                  spellCheck={false}
                  placeholder={account.byok_configured ? "Replace DeepSeek API key…" : "Paste DeepSeek API key (sk-…)"}
                  aria-label="DeepSeek API key"
                  value={byokInput}
                  disabled={byokBusy}
                  onChange={(event) => setByokInput(event.target.value)}
                />
                <button
                  type="submit"
                  className="button-primary"
                  disabled={byokBusy || byokInput.trim().length < 12}
                >
                  {byokBusy ? "Saving…" : "Save"}
                </button>
              </form>
              <p className="muted byok-note">
                Stored locally in <code>/data/credentials/</code> (0600, excluded from backups) and takes effect on your next message. For OS Keyring encryption, run <code>axiom config --byok</code>.
              </p>
              {byokSaved && <p className="byok-saved">{byokSaved}</p>}
              {byokError && <p className="field-error" role="alert">{byokError}</p>}
            </section>

            <section className="sys-card">
              <div className="sys-card-head">
                <span>[UPDATE] PC TERMINAL</span>
                <Terminal size={12} />
              </div>
              <div className="update-cmd-row">
                <code>axiom update</code>
                <button
                  type="button"
                  className="copy-cmd-btn"
                  onClick={() => void copyUpdateCmd()}
                >
                  {copiedUpdate ? <><Check size={12} /> Copied</> : <><Copy size={12} /> Copy</>}
                </button>
              </div>
              <p className="muted byok-note">
                Run in your PC terminal (PowerShell / Terminal). AXIOM cannot self-update containers for security.
              </p>
            </section>
          </>
        )}
      </div>
    </aside>
  );
}
