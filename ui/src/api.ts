export type Project = { id: string; name: string };
export type Chat = { id: string; title: string; project_id: string | null };
export type Mode = "discussion" | "readonly" | "edit" | "review";
export type Mount = { id: string; host_path: string; container_path: string };
export type FolderChoice = { mount_id: string; folder: string; host_path?: string };
export type WorkspaceModel = { key: string; label: string; supports_vision?: boolean };
export type Workspace = {
  projects: Project[];
  models: WorkspaceModel[];
  mounts: Mount[];
  default_model: string;
  windows_connector?: boolean;
  windows_tasks?: boolean;
  memory_enabled?: boolean;
  sandbox_enabled?: boolean;
};
export type Binding = {
  mount_id: string | null;
  folder?: string | null;
  revision: number;
  mode: Mode;
  host_path?: string;
  container_path?: string;
  revoked?: boolean;
  error?: string;
};
type DecisionType = "approve" | "reject" | "edit";
export type Decision =
  | { type: "approve" | "reject" }
  | { type: "edit"; edited_action: { name: string; args: Record<string, unknown> } };
export type Decisions = Record<string, { decisions: Decision[] }>;
export type Action = { name: string; args: Record<string, unknown>; description?: string };
export type Review = {
  run_id: string;
  review_token: string;
  interrupts: {
    id: string;
    action_requests: Action[];
    review_configs: { action_name: string; allowed_decisions: DecisionType[] }[];
  }[];
  captured_model_label: string;
  mode: Mode;
  mount_id: string | null;
  binding_revision: number;
  can_decide: boolean;
  can_reject: boolean;
  disabled_reason?: string;
  browser_target?: { page_url: string; before_count: number };
  desktop_target?: { app: string; window_title: string; control: string; handoff_seconds: number };
  windows_targets?: Record<string, { target: string; resolved_args: Record<string, unknown> }>;
};
export type WorkTraceEntry = {
  id: string;
  kind: string;
  name?: string;
  text?: string;
  status?: string;
  mcp?: {
    server?: string;
    status?: string;
    stage?: string;
  };
};
export type WorkTrace = {
  id: string;
  status: string;
  label: string;
  started_at?: string | null;
  elapsed_ms?: number | null;
  timing_incomplete?: boolean;
  entries: WorkTraceEntry[];
};
export type Effect = {
  operation_id: string;
  kind: string;
  status: string;
  path: string | null;
  receipt: {
    digest?: string;
    binding_error?: string;
    reference_revision?: number;
    error?: string;
  };
};
export type Usage = { input_tokens?: number; output_tokens?: number; total_tokens?: number };
export type Screenshot = { id: string } & (
  { page_url: string } | { window_title: string }
);
export type AttachmentDraft = {
  id: string;
  name: string;
  kind: "image" | "text";
  mime_type: string;
  bytes: number;
  data_b64?: string;
  content?: string;
  preview_url?: string;
};
export type RunAttachment = {
  id: string;
  name: string;
  kind: "image" | "text";
  mime_type: string;
  bytes: number;
  sha256: string;
};
export type Run = {
  id: string;
  status: string;
  model_key: string;
  model_label: string;
  work_trace: WorkTrace;
  usage: Usage;
  screenshots?: Screenshot[];
  attachments?: RunAttachment[];
  outcome: {
    reason?: string;
    message?: string;
    error_type?: string;
    provider_status?: number;
    workspace_effects?: Effect[];
  };
};
export type Message = {
  role: "user" | "assistant";
  content: string;
  source_id?: string;
  revision?: number;
};
export type SandboxStage = {
  stage: string;
  label: string;
  status: "running" | "done" | "failed";
  detail?: string;
  at?: string;
};
export type SandboxFrame = {
  id: string;
  name: string;
  sha256: string;
  url: string;
};
export type SandboxDiff = {
  created: string[];
  updated: string[];
  deleted: string[];
};
export type SandboxPreview = {
  host_url: string;
  reachable: boolean;
  port: number;
  command: string;
  hint?: string | null;
};
export type SandboxCheckSummary = {
  id: string;
  layer: string;
  command: string;
  passed: boolean;
  exit_code: number | null;
  duration_ms: number;
  settled_digest: string;
  network_mode: string;
  image: string;
  keyframe_count: number;
};
export type SandboxState = {
  candidate_id: string | null;
  status: string;
  active: boolean;
  streaming: boolean;
  stage: string;
  stages: SandboxStage[];
  image: string | null;
  layer: string | null;
  network_mode: string | null;
  command: string | null;
  candidate_digest: string | null;
  verified_digest: string | null;
  can_apply?: boolean;
  file_count: number;
  archive_bytes: number;
  exit_code: number | null;
  duration_ms: number | null;
  logs: string;
  frames: SandboxFrame[];
  diff: SandboxDiff;
  preview: SandboxPreview | null;
  checks: SandboxCheckSummary[];
  updated_at?: string;
};
export type MemoryStatus = {
  enabled: boolean;
  status: string;
  pending: boolean;
  cursor_seq: number;
  publication_seq: number;
  record_count: number;
  last_error?: string | null;
  updated_at?: string | null;
};
export type MemoryItem = {
  id?: string;
  record_id?: string;
  kind: string;
  status: string;
  content?: string;
  summary?: string;
  detail?: string;
  source_ids: string[];
  supersedes?: string | null;
  created_at?: string;
};
export type MemoryResponse = {
  status: MemoryStatus;
  items: MemoryItem[];
  next_cursor?: string | null;
};
export type AccountBudget = {
  used_usd: number;
  limit_usd: number;
  used_credits: number;
  limit_credits: number;
  percent_used: number;
  resets_at?: string | null;
};
export type AccountStatus = {
  mode: "local" | "byok" | "hosted" | string;
  plan: string;
  plan_label: string;
  handle: string | null;
  email: string | null;
  credential_present: boolean;
  byok_configured?: boolean;
  byok_masked?: string | null;
  api_base: string;
  models_allowed: string[];
  daily: AccountBudget | null;
  monthly: AccountBudget | null;
  upgrade_url: string | null;
  billing_portal_url: string | null;
  update: {
    available: boolean;
    latest_tag?: string | null;
    min_cli_version?: string | null;
  } | null;
  gateway_reachable: boolean | null;
  error: string | null;
};
export type SystemStatus = {
  active_runs: number;
  sandbox: {
    configured: boolean;
    available: boolean;
    reason: string;
    images: Record<string, string | null>;
  };
  windows_connector: {
    configured: boolean;
    url: string | null;
  };
  memory: {
    enabled: boolean;
    extraction_model: string;
    semantic_index: boolean;
  };
  mcp_servers: {
    key: string;
    enabled: boolean;
    transport: string;
    tool_count: number;
  }[];
  diagnostics: {
    application?: string;
    version?: string;
    phase?: number;
    status?: string;
    python?: string;
    platform?: string;
    credential?: { environment_variable: string; present: boolean };
    models?: { key: string; label: string; model: string; supports_vision: boolean }[];
    checks?: Record<string, { status: string; [key: string]: unknown }>;
    features?: Record<string, string>;
  };
};
export type Snapshot = {
  chat: Chat;
  messages: Message[];
  message_run_ids: string[];
  runs: Run[];
  status: string;
  active_run_id: string | null;
  resume_run_id: string | null;
  can_resume: boolean;
  project_binding: Binding | null;
  pending_review: Review | null;
  usage?: Usage;
  memory_status?: MemoryStatus | null;
  sandbox?: SandboxState | null;
};
export type Live = {
  run_id: string;
  text: string;
  work_trace: WorkTrace;
  sandbox?: SandboxState | null;
};

export const API = "/api/v1";
export const chatPath = (id: string) => `/chats/${encodeURIComponent(id)}`;
export const screenshotPath = (chatId: string, runId: string, id: string) =>
  `${API}${chatPath(chatId)}/runs/${encodeURIComponent(runId)}/screenshots/${encodeURIComponent(id)}`;
export const attachmentPath = (chatId: string, id: string) =>
  `${API}${chatPath(chatId)}/attachments/${encodeURIComponent(id)}`;
export const projectPath = (id: string) => `/projects/${encodeURIComponent(id)}`;
export const projectWorkspacePath = (id: string) => `${projectPath(id)}/workspace`;
export const projectMemoryPath = (id: string) => `${projectPath(id)}/memory`;

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

export async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await fetch(API + path, { cache: "no-store", ...options });
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new ApiError(
      response.status,
      typeof body?.detail === "string" ? body.detail : `AXIOM returned HTTP ${response.status}.`,
    );
  }
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}

export function send<T>(path: string, body: object, method = "POST", signal?: AbortSignal) {
  return request<T>(path, {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal,
  });
}

export function applyCandidate(chatId: string) {
  return request<{ candidate_id: string; status: string; verified_digest: string }>(
    `${chatPath(chatId)}/candidate/apply`,
    { method: "POST" },
  );
}

export function discardCandidate(chatId: string) {
  return request<{ candidate_id: string; discarded: boolean }>(
    `${chatPath(chatId)}/candidate/discard`,
    { method: "POST" },
  );
}

export function errorMessage(error: unknown) {
  return error instanceof Error ? error.message : "The request could not be completed.";
}
