import {
  Activity,
  Brain,
  Cpu,
  FolderKanban,
  FolderPlus,
  Menu,
  MessageSquare,
  MoreHorizontal,
  Plus,
  Search,
  Terminal,
  Trash2,
  User,
  X,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError, chatPath, errorMessage, projectPath, request, send } from "./api";
import type { AccountStatus, AttachmentDraft, Chat, FolderChoice, Project, Run, Workspace } from "./api";
import { AccountDrawer } from "./AccountDrawer";
import { Composer } from "./Composer";
import { Conversation, elapsed } from "./Conversation";
import { FolderField } from "./FolderField";
import { MemoryDrawer } from "./MemoryDrawer";
import { SandboxDrawer } from "./SandboxDrawer";
import { SystemDrawer } from "./SystemDrawer";
import { useChatStream } from "./useChatStream";
import { WorkspaceAccess } from "./WorkspaceAccess";

const readChat = () => new URL(window.location.href).searchParams.get("chat");
const wideLayout = () => window.matchMedia("(min-width: 761px)").matches;
const idleChats: Chat[] = [];
const statuses: Record<string, string> = {
  queued: "Queued", running: "Working", stopping: "Stopping", completed: "Ready",
  paused: "Awaiting review", interrupted: "Interrupted", cancelled: "Stopped", failed: "Failed",
};
type DeleteTarget = { kind: "chat"; item: Chat } | { kind: "project"; item: Project };
type InspectorTab = null | "activity" | "memory" | "sandbox" | "system" | "account";
type SidebarMode = "personal" | "projects";

function formatCompactTokens(total: number | undefined) {
  if (!total) return null;
  return total >= 1000 ? `${(total / 1000).toFixed(1)}k tok` : `${total} tok`;
}

export function App() {
  const [workspace, setWorkspace] = useState<Workspace | null>(null);
  const [workspaceVersion, setWorkspaceVersion] = useState(0);
  const [sidebarMode, setSidebarMode] = useState<SidebarMode>("personal");
  const [projectId, setProjectId] = useState<string | null>(null);
  const [chatId, setChatId] = useState(readChat);
  const [chatList, setChatList] = useState<{ projectId: string | null; chats: Chat[] } | null>(null);
  const [chatFilter, setChatFilter] = useState("");
  const [listVersion, setListVersion] = useState(0);
  const [sidebar, setSidebar] = useState(wideLayout);
  const [inspector, setInspector] = useState<InspectorTab>(null);
  const [account, setAccount] = useState<AccountStatus | null>(null);
  const [accountLoading, setAccountLoading] = useState(false);
  const [accountError, setAccountError] = useState("");
  const [creation, setCreation] = useState<"project" | "chat" | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<DeleteTarget | null>(null);
  const [chatMenu, setChatMenu] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [model, setModel] = useState("");
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [attachmentsByChat, setAttachmentsByChat] = useState<Record<string, AttachmentDraft[]>>({});
  const [windowsTasks, setWindowsTasks] = useState<Record<string, boolean>>({});
  const [sending, setSending] = useState<ReadonlySet<string>>(new Set());
  const searchRef = useRef<HTMLInputElement>(null);
  const currentChat = useRef(chatId);
  const currentProject = useRef(projectId);
  const lastProjectId = useRef<string | null>(null);
  const projectsRef = useRef<Project[]>([]);
  const pending = useRef(new Set<string>());
  const submissions = useRef(new Map<string, {
    text: string; model: string; windowsTask: boolean; attachSig: string; id: string;
  }>());
  const runCommands = useRef(new Set<string>());
  const deletingProject = useRef<string | null>(null);
  const removedProjects = useRef(new Set<string>());
  const removedChats = useRef(new Set<string>());

  const toggleInspector = useCallback((tab: Exclude<InspectorTab, null>) => {
    setInspector((current) => (current === tab ? null : tab));
  }, []);

  const loadAccount = useCallback(async () => {
    setAccountLoading(true);
    setAccountError("");
    try {
      const res = await request<AccountStatus>("/account");
      setAccount(res);
    } catch (reason) {
      setAccountError(errorMessage(reason));
    } finally {
      setAccountLoading(false);
    }
  }, []);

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
    setDrafts((current) => {
      const remaining = { ...current };
      for (const id of ids) delete remaining[id];
      return remaining;
    });
    setAttachmentsByChat((current) => {
      const remaining = { ...current };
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
    if (lastProjectId.current === id) lastProjectId.current = null;
    const remaining = projectsRef.current.filter((project) => project.id !== id);
    projectsRef.current = remaining;
    const nextProject = remaining[0]?.id ?? null;
    setWorkspace((current) => current && { ...current, projects: remaining });
    setChatList((list) => list?.projectId === id ? null : list);
    if (currentProject.current === id) {
      currentProject.current = nextProject;
      if (nextProject) lastProjectId.current = nextProject;
      setProjectId(nextProject);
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
  const totalTokensLabel = formatCompactTokens(snapshot?.usage?.total_tokens);
  const status = session?.live?.work_trace.label
    ?? currentRun?.work_trace.label
    ?? statuses[snapshot?.status ?? ""]
    ?? (chatId && !session?.connected ? "Reconnecting…" : "Ready");

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && inspector !== null && !deleteTarget) {
        setInspector(null);
      } else if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        setSidebar(true);
        window.setTimeout(() => searchRef.current?.focus(), 30);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [inspector, deleteTarget]);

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
        const visibleProjects = result.projects.filter((item) => !removedProjects.current.has(item.id));
        projectsRef.current = visibleProjects;
        setWorkspace({
          ...result,
          projects: visibleProjects,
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
    if (openedProject) lastProjectId.current = openedProject;
    setProjectId(openedProject);
    setSidebarMode(openedProject ? "projects" : "personal");
  }, [openedProject]);

  useEffect(() => {
    void loadAccount();
  }, [loadAccount]);

  const snapshotStatus = snapshot?.status;
  useEffect(() => {
    if (snapshotStatus === "completed" || snapshotStatus === "failed") {
      void loadAccount();
    }
  }, [snapshotStatus, loadAccount]);

  useEffect(() => {
    if (sidebarMode === "projects" && !projectId) {
      setChatList(null);
      return;
    }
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
          if (deletingProject.current !== projectId) {
            forgetProject(projectId);
            setWorkspaceVersion((version) => version + 1);
          }
          return;
        }
        setError(errorMessage(reason));
      });
    return () => controller.abort();
  }, [sidebarMode, projectId, listVersion, forgetProject]);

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
    if (id) {
      lastProjectId.current = id;
      setSidebarMode("projects");
    }
    if (currentProject.current === id) return;
    currentProject.current = id;
    setProjectId(id);
    openChat(null);
    setCreation(null);
    setChatMenu(null);
  }

  function switchSidebarMode(next: SidebarMode) {
    if (next === sidebarMode) return;
    setSidebarMode(next);
    setChatFilter("");
    setCreation(null);
    setChatMenu(null);
    if (next === "personal") {
      if (currentProject.current !== null) {
        currentProject.current = null;
        setProjectId(null);
        openChat(null);
      }
      return;
    }
    const projects = workspace?.projects ?? [];
    const preferred =
      (lastProjectId.current && projects.some((p) => p.id === lastProjectId.current)
        ? lastProjectId.current
        : projects[0]?.id) ?? null;
    if (currentProject.current !== preferred) {
      currentProject.current = preferred;
      if (preferred) lastProjectId.current = preferred;
      setProjectId(preferred);
      openChat(null);
    }
  }

  async function create(name: string, folder: FolderChoice | null) {
    if (creation === "project") {
      const created = await send<Project>("/projects", {
        name,
        ...(folder && { mount_id: folder.mount_id, folder: folder.folder }),
      });
      projectsRef.current = [...projectsRef.current, created];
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
    const pendingAttachments = attachmentsByChat[id] ?? [];
    if (!text && !pendingAttachments.length) return;
    const windowsTask = !!workspace?.windows_tasks && !!windowsTasks[id];
    const attachSig = pendingAttachments.map((a) => `${a.id}:${a.bytes}`).join(",");
    let attempt = submissions.current.get(id);
    if (
      !attempt
      || attempt.text !== text
      || attempt.model !== model
      || attempt.windowsTask !== windowsTask
      || attempt.attachSig !== attachSig
    ) {
      attempt = { text, model, windowsTask, attachSig, id: crypto.randomUUID() };
      submissions.current.set(id, attempt);
    }
    pending.current.add(id);
    setSending(new Set(pending.current));
    setError("");
    try {
      await send(`${chatPath(id)}/messages`, {
        text,
        model_key: model,
        submission_id: attempt.id,
        windows_task: windowsTask,
        attachments: pendingAttachments.map((item) => ({
          name: item.name,
          kind: item.kind,
          mime_type: item.mime_type,
          ...(item.kind === "image" ? { data_b64: item.data_b64 } : { content: item.content }),
        })),
      });
      submissions.current.delete(id);
      setDrafts((current) => current[id] === draft ? { ...current, [id]: "" } : current);
      setAttachmentsByChat((current) => ({ ...current, [id]: [] }));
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

  const allChats = chatList && chatList.projectId === projectId ? chatList.chats : idleChats;
  const chats = useMemo(() => {
    const q = chatFilter.trim().toLowerCase();
    return q ? allChats.filter((chat) => chat.title.toLowerCase().includes(q)) : allChats;
  }, [allChats, chatFilter]);

  return (
    <div className="app-shell">
      {sidebar && (
        <>
          <button className="nav-backdrop" aria-label="Close sidebar" onClick={() => setSidebar(false)} />
          <aside className="project-sidebar liquid-glass" aria-label="Projects and chats">
            <header className="brand-lockup">
              <img className="brand-logo" src="/assets/axiom.svg?v=2" alt="AXIOM" width="34" height="34" />
              <div><strong>AXIOM</strong><small>IDE WORKSPACE</small></div>
              <button className="icon-button" aria-label="Hide sidebar" onClick={() => setSidebar(false)}>
                <X size={16} />
              </button>
            </header>

            <div className="sidebar-mode-switch" role="tablist" aria-label="Workspace scope">
              <button
                type="button"
                role="tab"
                aria-selected={sidebarMode === "personal"}
                className={`mode-tab ${sidebarMode === "personal" ? "is-active" : ""}`}
                onClick={() => switchSidebarMode("personal")}
              >
                <MessageSquare size={13} />
                <span>Personal</span>
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={sidebarMode === "projects"}
                className={`mode-tab ${sidebarMode === "projects" ? "is-active" : ""}`}
                onClick={() => switchSidebarMode("projects")}
              >
                <FolderKanban size={13} />
                <span>Projects</span>
                {workspace && workspace.projects.length > 0 && (
                  <small className="mode-count">{workspace.projects.length}</small>
                )}
              </button>
            </div>

            {sidebarMode === "projects" && (
              <>
                <div className="project-selector">
                  <div className="project-selector-heading">
                    <label htmlFor="project">ACTIVE PROJECT</label>
                    {project && (
                      <button
                        type="button"
                        className="project-delete"
                        onClick={() => {
                          deletingProject.current = project.id;
                          setDeleteTarget({ kind: "project", item: project });
                        }}
                      >
                        <Trash2 size={12} /> Delete
                      </button>
                    )}
                  </div>
                  <div>
                    <select
                      id="project"
                      value={projectId ?? ""}
                      disabled={!workspace || !workspace.projects.length}
                      onChange={(event) => chooseProject(event.target.value || null)}
                    >
                      {!workspace?.projects.length ? (
                        <option value="">No projects yet</option>
                      ) : (
                        workspace.projects.map((item) => (
                          <option key={item.id} value={item.id}>{item.name}</option>
                        ))
                      )}
                    </select>
                    <button
                      type="button"
                      className="icon-button"
                      aria-label="New project"
                      title="New project"
                      disabled={!workspace}
                      onClick={() => setCreation(creation === "project" ? null : "project")}
                    >
                      <FolderPlus size={16} />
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

                {!projectId && workspace && creation !== "project" && (
                  <div className="projects-empty-card">
                    <p>Create a project to attach a local folder, shared memory, and Docker sandboxes.</p>
                    <button
                      type="button"
                      className="button-primary"
                      onClick={() => setCreation("project")}
                    >
                      <FolderPlus size={14} /> New project
                    </button>
                  </div>
                )}
              </>
            )}

            {(sidebarMode === "personal" || projectId) && (
              <>
                <div className="chat-list-heading">
                  <span>{sidebarMode === "personal" ? "PERSONAL CHATS" : "PROJECT CHATS"}</span>
                  <button
                    type="button"
                    className="icon-button"
                    aria-label="New chat"
                    title={sidebarMode === "personal" ? "New personal chat" : "New project chat"}
                    disabled={!workspace}
                    onClick={() => setCreation(creation === "chat" ? null : "chat")}
                  >
                    <Plus size={16} />
                  </button>
                </div>

                {creation === "chat" && (
                  <NameForm key="chat" label="Chat title" onCreate={create} onCancel={() => setCreation(null)} />
                )}

                {allChats.length > 3 && (
                  <div className="search-field sidebar-search">
                    <Search size={13} />
                    <input
                      ref={searchRef}
                      type="search"
                      value={chatFilter}
                      placeholder="Filter chats (Ctrl+K)"
                      aria-label="Filter conversations"
                      onChange={(event) => setChatFilter(event.target.value)}
                    />
                  </div>
                )}
              </>
            )}

            <nav className="chat-list" aria-label="Conversations">
              {(sidebarMode === "personal" || projectId) && chats.map((chat) => (
                <div className={`chat-row ${chat.id === chatId ? "selected" : ""}`} key={chat.id}>
                  <button
                    type="button"
                    className="chat-open"
                    aria-current={chat.id === chatId ? "page" : undefined}
                    title={chat.title}
                    onClick={() => { openChat(chat.id); if (!wideLayout()) setSidebar(false); }}
                  >
                    <MessageSquare size={13} />
                    <span>{chat.title}</span>
                  </button>
                  <button
                    type="button"
                    className="icon-button chat-options"
                    aria-label={`Options for ${chat.title}`}
                    aria-expanded={chatMenu === chat.id}
                    onClick={() => setChatMenu(chatMenu === chat.id ? null : chat.id)}
                  >
                    <MoreHorizontal size={15} />
                  </button>
                  {chatMenu === chat.id && (
                    <button
                      type="button"
                      className="chat-delete"
                      onClick={() => { setDeleteTarget({ kind: "chat", item: chat }); setChatMenu(null); }}
                    >
                      <Trash2 size={13} /> Delete chat
                    </button>
                  )}
                </div>
              ))}
              {(sidebarMode === "personal" || projectId) && !chats.length && (
                <p className="sidebar-empty">
                  {chatFilter
                    ? "No matching conversations."
                    : sidebarMode === "personal"
                      ? "No personal chats yet."
                      : "No chats in this project yet."}
                </p>
              )}
            </nav>

            <footer className="sidebar-footer">
              <button
                type="button"
                className={`sidebar-account-card ${inspector === "account" ? "is-active" : ""}`}
                aria-label="Account and usage details"
                aria-pressed={inspector === "account"}
                onClick={() => {
                  const opening = inspector !== "account";
                  toggleInspector("account");
                  if (opening) void loadAccount();
                }}
              >
                <div className="sidebar-account-top">
                  <span className="sidebar-account-avatar" aria-hidden="true">
                    {account?.handle ? account.handle[0].toUpperCase() : <User size={13} />}
                  </span>
                  <div className="sidebar-account-meta">
                    <strong className="sidebar-account-name">
                      {account?.handle
                        ? `@${account.handle}`
                        : account?.email ?? (account?.mode === "byok" ? "BYOK Key" : "Local Account")}
                    </strong>
                    <small className="sidebar-account-sub">
                      {account?.daily
                        ? `${Math.max(0, Math.round(100 - account.daily.percent_used))}% daily credits left`
                        : account?.mode === "byok"
                          ? "Own API key · Unlimited"
                          : "Direct local mode"}
                    </small>
                  </div>
                  <span
                    className={`sidebar-plan-badge ${account?.plan === "pro" ? "is-pro" : account?.plan === "free" ? "is-free" : ""}`}
                  >
                    {account?.plan_label ?? "Local"}
                  </span>
                </div>
                {account?.daily && (
                  <div className="sidebar-account-bar" aria-hidden="true">
                    <div
                      className={`sidebar-account-bar-fill ${account.daily.percent_used >= 85 ? "is-warn" : ""}`}
                      style={{ width: `${Math.min(100, Math.max(0, account.daily.percent_used))}%` }}
                    />
                  </div>
                )}
              </button>

              <button
                type="button"
                className={`sidebar-status-btn ${inspector === "system" ? "is-active" : ""}`}
                onClick={() => toggleInspector("system")}
              >
                <Cpu size={13} />
                <span>System & Diagnostics</span>
                <span className="status-dot is-ok" />
              </button>
            </footer>
          </aside>
        </>
      )}

      <main className="workspace-main">
        <header className="deck-heading liquid-glass">
          {!sidebar && (
            <button type="button" className="icon-button" aria-label="Show sidebar" onClick={() => setSidebar(true)}>
              <Menu size={17} />
            </button>
          )}
          <div className="heading-title">
            <span className={`heading-scope ${sidebarMode === "projects" ? "is-project" : "is-personal"}`}>
              {project ? `Project · ${project.name}` : sidebarMode === "projects" ? "Projects" : "Personal"}
            </span>
            <span className="heading-sep">/</span>
            <h1>{snapshot?.chat.title ?? "Workspace"}</h1>
          </div>

          {totalTokensLabel && (
            <span className="telemetry-chip header-tokens" title="Total conversation tokens">
              {totalTokensLabel}
            </span>
          )}

          {chatId && (
            <span className={`connection-pill ${session?.connected ? "is-online" : "is-reconnecting"}`}>
              {session?.connected ? "LINKED" : "RECONNECTING"}
            </span>
          )}

          <div className="inspector-rail" role="toolbar" aria-label="Workspace inspectors">
            {chatId && showSandboxButton && (
              <button
                type="button"
                className={`rail-btn sandbox-toggle ${inspector === "sandbox" ? "is-active" : ""} ${sandbox?.streaming ? "is-streaming" : sandbox?.active ? "is-live" : ""}`}
                aria-label={inspector === "sandbox" ? "Close sandbox inspector" : "Open sandbox inspector"}
                aria-pressed={inspector === "sandbox"}
                title={sandbox?.streaming ? `Sandbox live: ${sandbox.stage}` : "Live Sandbox Inspector"}
                onClick={() => toggleInspector("sandbox")}
              >
                <Terminal size={13} />
                <span>{sandbox?.streaming ? "Sandbox · Live" : "Sandbox"}</span>
              </button>
            )}

            {projectId && (
              <button
                type="button"
                className={`rail-btn ${inspector === "memory" ? "is-active" : ""}`}
                aria-label={inspector === "memory" ? "Close project memory" : "Open project memory"}
                aria-pressed={inspector === "memory"}
                title="Project Knowledge (LangMem)"
                onClick={() => toggleInspector("memory")}
              >
                <Brain size={13} />
                <span>Memory</span>
                {snapshot?.memory_status && snapshot.memory_status.record_count > 0 && (
                  <small className="rail-count">{snapshot.memory_status.record_count}</small>
                )}
              </button>
            )}

            <button
              type="button"
              className={`rail-btn ${inspector === "activity" ? "is-active" : ""}`}
              aria-label={inspector === "activity" ? "Close activity" : "Show activity"}
              aria-pressed={inspector === "activity"}
              title="Run Activity"
              onClick={() => toggleInspector("activity")}
            >
              <Activity size={13} />
              <span>Activity</span>
            </button>

            <button
              type="button"
              className={`icon-button rail-icon ${inspector === "system" ? "is-active" : ""}`}
              aria-label={inspector === "system" ? "Close system status" : "System status"}
              aria-pressed={inspector === "system"}
              title="System Health & Capabilities"
              onClick={() => toggleInspector("system")}
            >
              <Cpu size={15} />
            </button>
          </div>
        </header>

        <div className="conversation-deck">
          <Conversation
            key={chatId ?? "empty"}
            snapshot={snapshot}
            live={session?.live ?? null}
            sandbox={sandbox}
            opening={!!chatId && !snapshot}
            onOpenAccount={() => setInspector("account")}
          />
          {chatId && (
            <Composer
              draft={drafts[chatId] ?? ""}
              attachments={attachmentsByChat[chatId] ?? []}
              models={workspace?.models ?? []}
              model={model}
              sending={sending.has(chatId)}
              disabled={!snapshot || !model}
              active={!!active}
              canResume={snapshot?.can_resume ?? false}
              windowsTask={workspace?.windows_tasks ? !!windowsTasks[chatId] : undefined}
              status={queued ? `${status} · ${queued} queued` : status}
              onDraft={(draft) => setDrafts((current) => ({ ...current, [chatId]: draft }))}
              onAttachments={(next) => setAttachmentsByChat((current) => ({ ...current, [chatId]: next }))}
              onModel={setModel}
              onWindowsTask={(enabled) => setWindowsTasks((tasks) => ({ ...tasks, [chatId]: enabled }))}
              onSend={() => void submit()}
              onStop={() => void control(active, "stop")}
              onResume={() => void control(snapshot?.resume_run_id ?? null, "resume")}
            />
          )}
        </div>
      </main>

      {inspector === "sandbox" && (
        <SandboxDrawer
          chatId={chatId}
          sandbox={sandbox}
          disabled={Boolean(snapshot?.active_run_id)}
          onClose={() => setInspector(null)}
        />
      )}
      {inspector === "memory" && (
        <MemoryDrawer
          projectId={projectId}
          projectName={project?.name}
          chatId={chatId}
          onClose={() => setInspector(null)}
        />
      )}
      {inspector === "activity" && (
        <ActivityPanel runs={snapshot?.runs ?? []} onClose={() => setInspector(null)} />
      )}
      {inspector === "system" && (
        <SystemDrawer onClose={() => setInspector(null)} />
      )}
      {inspector === "account" && (
        <AccountDrawer
          account={account}
          loading={accountLoading}
          error={accountError}
          onAccountChange={setAccount}
          onRefresh={() => void loadAccount()}
          onClose={() => setInspector(null)}
        />
      )}

      {error && (
        <div className="notice-banner" role="alert">
          <span>{error}</span>
          <button type="button" className="icon-button" aria-label="Dismiss notice" onClick={() => setError("")}>
            <X size={15} />
          </button>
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
    <form
      className="name-form"
      onSubmit={async (event) => {
        event.preventDefault();
        if (busy || picking || !value.trim()) return;
        setBusy(true);
        setError("");
        try { await onCreate(value.trim(), folder); }
        catch (reason) { setError(errorMessage(reason)); }
        finally { setBusy(false); }
      }}
    >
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
    <aside className="inspector-drawer activity-panel" aria-label="Activity">
      <header className="inspector-header">
        <div className="inspector-title">
          <Activity size={15} />
          <h2>Run Activity</h2>
        </div>
        <button className="icon-button" aria-label="Close activity" onClick={onClose}>
          <X size={16} />
        </button>
      </header>
      <div className="inspector-body">
        {!runs.length && <p className="muted">Run activity appears here.</p>}
        {[...runs].reverse().map((run) => (
          <details key={run.id} className="activity-item">
            <summary>
              <span>{run.model_label}</span>
              <small>{run.work_trace.label}</small>
            </summary>
            <dl>
              <dt>Status</dt><dd>{run.status}</dd>
              <dt>Duration</dt><dd>
                {run.work_trace.started_at || (run.work_trace.elapsed_ms ?? 0) > 0
                  ? elapsed(run.work_trace.elapsed_ms)
                  : "Unrecorded"}
              </dd>
              <dt>Tokens</dt><dd>{run.usage.total_tokens ?? "Pending"}</dd>
              <dt>Attachments</dt><dd>{run.attachments?.length ?? 0}</dd>
              <dt>File effects</dt><dd>{run.outcome.workspace_effects?.length ?? 0}</dd>
            </dl>
            {run.outcome.message && <p>{run.outcome.message}</p>}
          </details>
        ))}
      </div>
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
      <form
        onSubmit={async (event) => {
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
        }}
      >
        <button type="button" autoFocus disabled={busy} onClick={onClose}>Cancel</button>
        <button type="submit" className="button-danger" disabled={busy}>
          {busy ? "Deleting…" : `Delete ${target.kind}`}
        </button>
      </form>
    </dialog>
  );
}
