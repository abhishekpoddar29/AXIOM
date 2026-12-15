import {
  Activity, FolderPlus, Menu, MessageSquare, MoreHorizontal, Plus, Terminal, Trash2, X,
} from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, chatPath, errorMessage, projectPath, request, send } from "./api";
import type { Chat, FolderChoice, Project, Run, Workspace } from "./api";
import { Composer } from "./Composer";
import { Conversation, elapsed } from "./Conversation";
import { FolderField } from "./FolderField";
import { SandboxDrawer } from "./SandboxDrawer";
import { useChatStream } from "./useChatStream";
import { WorkspaceAccess } from "./WorkspaceAccess";

const readChat = () => new URL(window.location.href).searchParams.get("chat");
const wideLayout = () => window.matchMedia("(min-width: 761px)").matches;
const idleChats: Chat[] = [];
const statuses: Record<string, string> = {
  queued: "Queued", running: "Working", stopping: "Stopping", completed: "Worked",
  paused: "Awaiting review", interrupted: "Interrupted", cancelled: "Stopped", failed: "Failed",
};
type DeleteTarget = { kind: "chat"; item: Chat } | { kind: "project"; item: Project };

export function App() {
  const [workspace, setWorkspace] = useState<Workspace | null>(null);
  const [workspaceVersion, setWorkspaceVersion] = useState(0);
  const [projectId, setProjectId] = useState<string | null>(null);
  const [chatId, setChatId] = useState(readChat);
  const [chatList, setChatList] = useState<{ projectId: string | null; chats: Chat[] } | null>(null);
  const [listVersion, setListVersion] = useState(0);
  const [sidebar, setSidebar] = useState(wideLayout);
  const [activity, setActivity] = useState(false);
  const [sandboxOpen, setSandboxOpen] = useState(false);
  const [creation, setCreation] = useState<"project" | "chat" | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<DeleteTarget | null>(null);
  const [chatMenu, setChatMenu] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [model, setModel] = useState("");
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [windowsTasks, setWindowsTasks] = useState<Record<string, boolean>>({});
  const [sending, setSending] = useState<ReadonlySet<string>>(new Set());
  const currentChat = useRef(chatId);
  const currentProject = useRef(projectId);
  const pending = useRef(new Set<string>());
  const submissions = useRef(new Map<string, {
    text: string; model: string; windowsTask: boolean; id: string;
  }>());
  const runCommands = useRef(new Set<string>());
  const deletingProject = useRef<string | null>(null);
  const removedProjects = useRef(new Set<string>());
  const removedChats = useRef(new Set<string>());

  const openChat = useCallback((id: string | null, replace = false) => {
    if (currentChat.current === id) return;
    currentChat.current = id;
    const url = new URL(window.location.href);
    if (id) url.searchParams.set("chat", id);
    else url.searchParams.delete("chat");
    if (replace) window.history.replaceState(null, "", url);
    else window.history.pushState(null, "", url);
    setChatId(id);
    setChatMenu(null);
    setError("");
  }, []);

  const clearChatDrafts = useCallback((ids: string[]) => {
    for (const id of ids) {
      removedChats.current.add(id);
      submissions.current.delete(id);
    }
    setDrafts((drafts) => {
      const remaining = { ...drafts };
      for (const id of ids) delete remaining[id];
      return remaining;
    });
    setWindowsTasks((tasks) => {
      const remaining = { ...tasks };
      for (const id of ids) delete remaining[id];
      return remaining;
    });
  }, []);

  const forgetChat = useCallback((id: string) => {
    if (currentChat.current === id) openChat(null, true);
    setChatList((list) => list && { ...list, chats: list.chats.filter((chat) => chat.id !== id) });
    clearChatDrafts([id]);
    setListVersion((version) => version + 1);
  }, [clearChatDrafts, openChat]);

  const forgetProject = useCallback((id: string) => {
    removedProjects.current.add(id);
    setWorkspace((current) => current && {
      ...current,
      projects: current.projects.filter((project) => project.id !== id),
    });
    setChatList((list) => list?.projectId === id ? null : list);
    if (currentProject.current === id) {
      currentProject.current = null;
      setProjectId(null);
      openChat(null, true);
      setCreation(null);
      setChatMenu(null);
    }
  }, [openChat]);

  const onStreamDeleted = useCallback((id: string) => {
    forgetChat(id);
    if (!deletingProject.current) setWorkspaceVersion((version) => version + 1);
  }, [forgetChat]);
  const session = useChatStream(chatId, onStreamDeleted);
  const snapshot = session?.snapshot ?? null;
  const sandbox = session?.live?.sandbox ?? snapshot?.sandbox ?? null;
  const showSandboxButton = Boolean(sandbox || workspace?.sandbox_enabled);
  const project = workspace?.projects.find((item) => item.id === projectId);
  const active = snapshot?.active_run_id ?? null;
  const currentRunId = active ?? snapshot?.resume_run_id;
  const currentRun = snapshot?.runs.find((run) => run.id === currentRunId);
  const queued = snapshot?.runs.filter((run) => run.status === "queued").length ?? 0;
  const status = session?.live?.work_trace.label
    ?? currentRun?.work_trace.label
    ?? statuses[snapshot?.status ?? ""]
    ?? (chatId && !session?.connected ? "Connecting" : "Ready");

  useEffect(() => {
    const onHistory = () => {
      currentChat.current = readChat();
      setChatId(currentChat.current);
      setChatMenu(null);
      setError("");
    };
    window.addEventListener("popstate", onHistory);
    return () => window.removeEventListener("popstate", onHistory);
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void request<Workspace>("/workspace", { signal: controller.signal })
      .then((result) => {
        if (controller.signal.aborted) return;
        setWorkspace({
          ...result,
          projects: result.projects.filter((project) => !removedProjects.current.has(project.id)),
        });
        setModel((current) => result.models.some((item) => item.key === current) ? current : result.default_model);
      })
      .catch((reason: unknown) => {
        if (!controller.signal.aborted) setError(errorMessage(reason));
      });
    return () => controller.abort();
  }, [workspaceVersion]);

  const openedProject = snapshot?.chat.project_id;
  useEffect(() => {
    if (openedProject === undefined || (openedProject && removedProjects.current.has(openedProject))) return;
    currentProject.current = openedProject;
    setProjectId(openedProject);
  }, [openedProject]);

  useEffect(() => {
    const controller = new AbortController();
    const query = projectId ? `?project_id=${encodeURIComponent(projectId)}` : "";
    void request<Chat[]>("/chats" + query, { signal: controller.signal })
      .then((chats) => {
        if (!controller.signal.aborted && currentProject.current === projectId) {
          setChatList({ projectId, chats: chats.filter((chat) => !removedChats.current.has(chat.id)) });
        }
      })
      .catch((reason: unknown) => {
        if (controller.signal.aborted || currentProject.current !== projectId) return;
        if (projectId && reason instanceof ApiError && reason.status === 404) {
          // A local deletion may fence the project before its purge is acknowledged.
          // Leave the confirmation open so cleanup errors can be retried.
          if (deletingProject.current !== projectId) {
            forgetProject(projectId);
            setWorkspaceVersion((version) => version + 1);
          }
          return;
        }
        setError(errorMessage(reason));
      });
    return () => controller.abort();
  }, [projectId, listVersion, forgetProject]);

  function closeDelete() {
    if (deletingProject.current) {
      deletingProject.current = null;
      setListVersion((version) => version + 1);
    }
    setDeleteTarget(null);
  }

  function completeDelete(target: DeleteTarget) {
    if (target.kind === "chat") {
      forgetChat(target.item.id);
    } else {
      const id = target.item.id;
      const ids = chatList?.projectId === id ? chatList.chats.map((chat) => chat.id) : [];
      if (snapshot?.chat.project_id === id) ids.push(snapshot.chat.id);
      clearChatDrafts(ids);
      forgetProject(id);
      setWorkspaceVersion((version) => version + 1);
    }
    closeDelete();
  }

  function chooseProject(id: string | null) {
    if (currentProject.current === id) return;
    currentProject.current = id;
    setProjectId(id);
    openChat(null);
    setCreation(null);
    setChatMenu(null);
  }

  async function create(name: string, folder: FolderChoice | null) {
    if (creation === "project") {
      const created = await send<Project>("/projects", {
        name,
        ...(folder && { mount_id: folder.mount_id, folder: folder.folder }),
      });
      setWorkspace((current) => current && { ...current, projects: [...current.projects, created] });
      chooseProject(created.id);
    } else {
      const selectedProject = currentProject.current;
      const selectedChat = currentChat.current;
      const created = await send<Chat>("/chats", { project_id: selectedProject, title: name });
      setListVersion((version) => version + 1);
      if (currentProject.current === selectedProject && currentChat.current === selectedChat) {
        openChat(created.id);
        if (!wideLayout()) setSidebar(false);
      }
    }
    setCreation(null);
  }

  async function submit() {
    const id = currentChat.current;
    if (!id || pending.current.has(id) || !model) return;
    const draft = drafts[id] ?? "";
    const text = draft.trim();
    if (!text) return;
    const windowsTask = !!workspace?.windows_tasks && !!windowsTasks[id];
    let attempt = submissions.current.get(id);
    if (!attempt || attempt.text !== text || attempt.model !== model || attempt.windowsTask !== windowsTask) {
      attempt = { text, model, windowsTask, id: crypto.randomUUID() };
      submissions.current.set(id, attempt);
    }
    pending.current.add(id);
    setSending(new Set(pending.current));
    setError("");
    try {
      await send(`${chatPath(id)}/messages`, {
        text, model_key: model, submission_id: attempt.id, windows_task: windowsTask,
      });
      submissions.current.delete(id);
      setDrafts((current) => current[id] === draft ? { ...current, [id]: "" } : current);
    } catch (reason) {
      if (currentChat.current === id) setError(errorMessage(reason));
    } finally {
      pending.current.delete(id);
      setSending(new Set(pending.current));
    }
  }

  async function control(runId: string | null, command: "stop" | "resume") {
    const id = currentChat.current;
    if (!id || !runId || runCommands.current.has(runId)) return;
    runCommands.current.add(runId);
    setError("");
    try {
      await send(`${chatPath(id)}/runs/${encodeURIComponent(runId)}/${command}`, {});
    } catch (reason) {
      if (currentChat.current === id) setError(errorMessage(reason));
    } finally {
      runCommands.current.delete(runId);
    }
  }

  const chats = chatList && chatList.projectId === projectId ? chatList.chats : idleChats;
  return (
    <div className="app-shell">
      {sidebar && (
        <>
          <button className="nav-backdrop" aria-label="Close sidebar" onClick={() => setSidebar(false)} />
          <aside className="project-sidebar" aria-label="Projects and chats">
            <header className="brand-lockup">
              <img src="/assets/axiom.svg" alt="" width="34" height="34" />
              <div><strong>AXIOM</strong><small>AGENT WORKSPACE</small></div>
              <button className="icon-button" aria-label="Hide sidebar" onClick={() => setSidebar(false)}>
                <X size={17} />
              </button>
            </header>
            <div className="project-selector">
              <div className="project-selector-heading">
                <label htmlFor="project">Project</label>
                {project && (
                  <button
                    type="button"
                    className="project-delete"
                    onClick={() => {
                      deletingProject.current = project.id;
                      setDeleteTarget({ kind: "project", item: project });
                    }}
                  ><Trash2 size={13} /> Delete project</button>
                )}
              </div>
              <div>
                <select
                  id="project"
                  value={projectId ?? ""}
                  disabled={!workspace}
                  onChange={(event) => chooseProject(event.target.value || null)}
                >
                  <option value="">Personal chats</option>
                  {workspace?.projects.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
                </select>
                <button
                  type="button"
                  className="icon-button"
                  aria-label="New project"
                  title="New project"
                  disabled={!workspace}
                  onClick={() => setCreation(creation === "project" ? null : "project")}
                >
                  <FolderPlus size={17} />
                </button>
              </div>
            </div>
            {creation === "project" && (
              <NameForm
                key="project"
                label="Project name"
                allowFolder
                onCreate={create}
                onCancel={() => setCreation(null)}
              />
            )}
            {projectId && workspace && (
              <WorkspaceAccess
                key={projectId}
                projectId={projectId}
                mounts={workspace.mounts}
                snapshotBinding={snapshot?.chat.project_id === projectId ? snapshot.project_binding : undefined}
              />
            )}
            <div className="chat-list-heading">
              <span>CONVERSATIONS</span>
              <button
                type="button"
                className="icon-button"
                aria-label="New chat"
                title="New chat"
                disabled={!workspace}
                onClick={() => setCreation(creation === "chat" ? null : "chat")}
              ><Plus size={17} /></button>
            </div>
            {creation === "chat" && <NameForm key="chat" label="Chat title" onCreate={create} onCancel={() => setCreation(null)} />}
            <nav className="chat-list" aria-label="Conversations">
              {chats.map((chat) => (
                <div className={`chat-row ${chat.id === chatId ? "selected" : ""}`} key={chat.id}>
                  <button
                    type="button"
                    className="chat-open"
                    aria-current={chat.id === chatId ? "page" : undefined}
                    title={chat.title}
                    onClick={() => { openChat(chat.id); if (!wideLayout()) setSidebar(false); }}
                  ><MessageSquare size={14} /><span>{chat.title}</span></button>
                  <button
                    type="button"
                    className="icon-button chat-options"
                    aria-label={`Options for ${chat.title}`}
                    aria-expanded={chatMenu === chat.id}
                    onClick={() => setChatMenu(chatMenu === chat.id ? null : chat.id)}
                  ><MoreHorizontal size={16} /></button>
                  {chatMenu === chat.id && (
                    <button
                      type="button"
                      className="chat-delete"
                      onClick={() => { setDeleteTarget({ kind: "chat", item: chat }); setChatMenu(null); }}
                    ><Trash2 size={14} /> Delete chat</button>
                  )}
                </div>
              ))}
              {!chats.length && <p className="sidebar-empty">No conversations yet.</p>}
            </nav>
          </aside>
        </>
      )}
      <main className="workspace-main">
        <header className="deck-heading">
          {!sidebar && (
            <button type="button" className="icon-button" aria-label="Show sidebar" onClick={() => setSidebar(true)}>
              <Menu size={18} />
            </button>
          )}
          <div className="heading-title">
            <h1>{snapshot?.chat.title ?? "Workspace"}</h1>
            <span>{project?.name ?? "Personal chats"}</span>
          </div>
          {chatId && (
            <span className={`connection-pill ${session?.connected ? "is-online" : ""}`}>
              {session?.connected ? "Local / online" : "Connecting"}
            </span>
          )}
          {chatId && showSandboxButton && (
            <button
              type="button"
              className={`sandbox-toggle ${sandbox?.streaming ? "is-streaming" : sandbox?.active ? "is-live" : ""}`}
              aria-label={sandboxOpen ? "Close sandbox inspector" : "Open sandbox inspector"}
              aria-pressed={sandboxOpen}
              title={
                sandbox?.streaming
                  ? `Sandbox live: ${sandbox.stage}`
                  : "Live Sandbox Inspector"
              }
              onClick={() => {
                setSandboxOpen((open) => {
                  const next = !open;
                  if (next) setActivity(false);
                  return next;
                });
              }}
            >
              <Terminal size={14} />
              <span>{sandbox?.streaming ? "Sandbox · Live" : "Sandbox"}</span>
            </button>
          )}
          <button
            type="button"
            className="icon-button"
            aria-label={activity ? "Close activity" : "Show activity"}
            aria-pressed={activity}
            title="Activity"
            onClick={() => {
              setActivity((open) => {
                const next = !open;
                if (next) setSandboxOpen(false);
                return next;
              });
            }}
          ><Activity size={17} /></button>
        </header>
        <div className="conversation-deck">
          <Conversation key={chatId ?? "empty"} snapshot={snapshot} live={session?.live ?? null} opening={!!chatId && !snapshot} />
          {chatId && (
            <Composer
              draft={drafts[chatId] ?? ""}
              models={workspace?.models ?? []}
              model={model}
              sending={sending.has(chatId)}
              disabled={!snapshot || !model}
              active={!!active}
              canResume={snapshot?.can_resume ?? false}
              windowsTask={workspace?.windows_tasks ? !!windowsTasks[chatId] : undefined}
              status={queued ? `${status} · ${queued} queued` : status}
              onDraft={(draft) => setDrafts((current) => ({ ...current, [chatId]: draft }))}
              onModel={setModel}
              onWindowsTask={(enabled) => setWindowsTasks((tasks) => ({ ...tasks, [chatId]: enabled }))}
              onSend={() => void submit()}
              onStop={() => void control(active, "stop")}
              onResume={() => void control(snapshot?.resume_run_id ?? null, "resume")}
            />
          )}
        </div>
      </main>
      {sandboxOpen && <SandboxDrawer sandbox={sandbox} onClose={() => setSandboxOpen(false)} />}
      {activity && <ActivityPanel runs={snapshot?.runs ?? []} onClose={() => setActivity(false)} />}
      {error && (
        <div className="notice-banner" role="alert">
          <span>{error}</span>
          <button type="button" className="icon-button" aria-label="Dismiss notice" onClick={() => setError("")}><X size={16} /></button>
        </div>
      )}
      {deleteTarget && (
        <DeleteDialog
          target={deleteTarget}
          onClose={closeDelete}
          onDeleted={() => completeDelete(deleteTarget)}
        />
      )}
    </div>
  );
}

function NameForm({
  label, allowFolder = false, onCreate, onCancel,
}: {
  label: string;
  allowFolder?: boolean;
  onCreate: (name: string, folder: FolderChoice | null) => Promise<void>;
  onCancel: () => void;
}) {
  const [value, setValue] = useState("");
  const [folder, setFolder] = useState<FolderChoice | null>(null);
  const [picking, setPicking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  return (
    <form className="name-form" onSubmit={async (event) => {
      event.preventDefault();
      if (busy || picking || !value.trim()) return;
      setBusy(true);
      setError("");
      try { await onCreate(value.trim(), folder); }
      catch (reason) { setError(errorMessage(reason)); }
      finally { setBusy(false); }
    }}>
      <label>{label}<input autoFocus value={value} onChange={(event) => setValue(event.target.value)} required /></label>
      {allowFolder && (
        <FolderField
          label="Folder (optional)"
          value={folder}
          disabled={busy}
          onChange={setFolder}
          onPickingChange={setPicking}
        />
      )}
      {folder && <small className="muted">Folder starts in Discussion only. Change its mode under Project access.</small>}
      <div>
        <button type="button" disabled={busy || picking} onClick={onCancel}>Cancel</button>
        <button type="submit" className="button-primary" disabled={busy || picking || !value.trim()}>
          {busy ? "Creating…" : "Create"}
        </button>
      </div>
      {error && <p className="field-error" role="alert">{error}</p>}
    </form>
  );
}

function ActivityPanel({ runs, onClose }: { runs: Run[]; onClose: () => void }) {
  return (
    <aside className="activity-panel" aria-label="Activity">
      <header><h2>Activity</h2><button className="icon-button" aria-label="Close activity" onClick={onClose}><X size={17} /></button></header>
      {!runs.length && <p className="muted">Run activity appears here.</p>}
      {[...runs].reverse().map((run) => (
        <details key={run.id} className="activity-item">
          <summary>{run.model_label} · {run.work_trace.label}</summary>
          <dl>
            <dt>Duration</dt><dd>
              {run.work_trace.started_at || (run.work_trace.elapsed_ms ?? 0) > 0
                ? elapsed(run.work_trace.elapsed_ms)
                : "Unrecorded"}
            </dd>
            <dt>Tokens</dt><dd>{run.usage.total_tokens ?? "Pending"}</dd>
            <dt>File effects</dt><dd>{run.outcome.workspace_effects?.length ?? 0}</dd>
          </dl>
          {run.outcome.message && <p>{run.outcome.message}</p>}
        </details>
      ))}
    </aside>
  );
}

function DeleteDialog({
  target, onClose, onDeleted,
}: {
  target: DeleteTarget;
  onClose: () => void;
  onDeleted: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const title = target.kind === "project" ? target.item.name : target.item.title;
  useEffect(() => {
    const element = dialog.current;
    element?.showModal();
    return () => element?.close();
  }, []);
  return (
    <dialog
      ref={dialog}
      className="delete-confirm"
      aria-labelledby="delete-heading"
      onCancel={(event) => { event.preventDefault(); if (!busy) onClose(); }}
    >
      <h2 id="delete-heading">Delete this {target.kind}?</h2>
      <p><strong>{title}</strong></p>
      <p>
        {target.kind === "project"
          ? "This permanently removes the project, all its chats, and their message and run history from AXIOM. Files in the host folder stay on disk."
          : "This removes the conversation and its run history. Saved project files belong to the project."}
      </p>
      {error && <p className="field-error" role="alert">{error}</p>}
      <form onSubmit={async (event) => {
        event.preventDefault();
        if (busy) return;
        setBusy(true);
        setError("");
        try {
          const path = target.kind === "project" ? projectPath(target.item.id) : chatPath(target.item.id);
          await request(path, { method: "DELETE" });
          onDeleted();
        } catch (reason) {
          setError(errorMessage(reason));
          setBusy(false);
        }
      }}>
        <button type="button" autoFocus disabled={busy} onClick={onClose}>Cancel</button>
        <button type="submit" className="button-danger" disabled={busy}>
          {busy ? "Deleting…" : `Delete ${target.kind}`}
        </button>
      </form>
    </dialog>
  );
}
