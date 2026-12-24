/**
 * Mini Cochise 0.6.2 API client + shared types.
 * Field names follow docs/0.6.2-api-contract.md (0.6.1 / 0.6.0 / 0.5.0 compatible).
 */

export type SessionMode = "mock" | "live";
export type PermissionMode = "qa" | "sandbox" | "full";
export type ReasoningEffort = "auto" | "low" | "medium" | "high";
export type SessionStatus =
  | "pending"
  | "running"
  | "stopping"
  | "completed"
  | "failed"
  | "stopped";
export type ThemeName =
  | "obsidian"
  | "amber"
  | "mint"
  | "mono-light"
  | "mono-dark";
export type ApiStyle = "openai" | "litellm";
export type GraphNodeType =
  | "asset"
  | "host"
  | "port"
  | "service"
  | "endpoint"
  | "finding"
  | "evidence"
  | "kb";

/* ------------------------------------------------------------------ */
/* Projects                                                            */
/* ------------------------------------------------------------------ */

export interface RoePolicy {
  require_confirmation: boolean;
  confirm_tools: string[];
  notes: string;
}

export interface MemoryItem {
  id: string;
  text: string;
  tags: string[];
  source_session_id?: string | null;
  created_at: string;
}

export interface Project {
  id: string;
  name: string;
  description: string;
  target_url: string;
  scope: string[];
  instructions: string;
  roe: RoePolicy;
  created_at: string;
  updated_at: string;
  session_count: number;
  last_session_id: string | null;
  memory_count: number;
  /* 0.6.2 additions (older backends omit them) */
  budget_tokens?: number;
  budget_cost?: number;
  usage?: ProjectUsage;
}

/** 0.6.2: cumulative usage across all sessions of a project. */
export interface ProjectUsage {
  total_tokens: number;
  total_cost: number;
  session_count: number;
  running_sessions?: number;
}

export interface ProjectDetail extends Project {
  memory: MemoryItem[];
}

export interface ProjectCreateInput {
  name: string;
  description?: string;
  target_url?: string;
  scope?: string[];
  instructions?: string;
  roe?: RoePolicy;
  budget_tokens?: number;
  budget_cost?: number;
}

export interface ProjectUpdateInput {
  name?: string;
  description?: string;
  target_url?: string;
  scope?: string[];
  instructions?: string;
  roe?: RoePolicy;
  budget_tokens?: number;
  budget_cost?: number;
}

/* ------------------------------------------------------------------ */
/* Sessions                                                            */
/* ------------------------------------------------------------------ */

export interface ApiEvent {
  id: string | null;
  ts: string;
  run_id: string;
  task_id: string;
  event: string;
  agent?: string | null;
  model?: string | null;
  prompt_tokens?: number | null;
  completion_tokens?: number | null;
  cost?: number | null;
  duration_ms?: number | null;
  tool?: string | null;
  args_summary?: string | null;
  result_summary?: string | null;
  before_tokens?: number | null;
  after_tokens?: number | null;
  content?: string | null;
  message?: string | null;
}

export interface ChatMessage {
  id: string;
  role: "user" | "assistant" | "system";
  content: string;
  ts: string;
  kind?: "chat" | "notice" | "final";
}

export interface ApprovalItem {
  id: string;
  tool: string;
  args_summary: string;
  ts: string;
  status: "pending" | "allowed" | "denied";
  reason?: string;
  /* 0.6.3: MCP tool approval context (present for MCP tool calls). */
  server_id?: string;
  server_name?: string;
  mcp_tool?: string;
  risk?: McpRisk;
  approval_policy?: McpApproval;
  transport?: McpTransport;
}

export interface ReviewState {
  status: "pending" | "confirmed" | "false_positive" | "needs_retest";
  notes: string;
  tags: string[];
  updated_at?: string;
}

export interface SessionRecord {
  id: string;
  task_id: string;
  task_title: string;
  mode: SessionMode;
  status: SessionStatus;
  custom?: boolean;
  target?: string | null;
  created_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  success: boolean;
  stop_reason: string;
  summary: string;
  error: string;
  steps_used: number;
  tool_calls: number;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  cost: number;
  duration_s: number;
  event_count: number;
  events?: ApiEvent[];
  /* 0.5.0 additions */
  project_id?: string | null;
  project_name?: string | null;
  instructions?: string;
  scope?: string[];
  messages?: ChatMessage[];
  approvals?: ApprovalItem[];
  review?: ReviewState;
  report_available?: boolean;
  parent_session_id?: string | null;
  /* 0.6.0 additions */
  title?: string | null;
  display_title?: string;
  pinned?: boolean;
  archived?: boolean;
  forked_from?: string | null;
  updated_at?: string | null;
  team_enabled?: boolean;
  reasoning_effort?: ReasoningEffort;
  /* 0.6.1 additions */
  permission_mode?: PermissionMode;
  roe?: RoePolicy;
  /* 0.6.2 additions */
  skills?: string[];
}

export interface SessionCreateInput {
  task_id?: string;
  mode: SessionMode;
  project_id?: string;
  target_url?: string;
  instructions?: string;
  scope?: string[];
  allowed_tools?: string[];
  max_steps?: number;
  title?: string;
  team_enabled?: boolean;
  reasoning_effort?: ReasoningEffort;
  /** 0.6.1: defaults to "sandbox" on the backend when omitted. */
  permission_mode?: PermissionMode;
  /** 0.6.2: selected skill ids (enabled skills only). */
  skill_ids?: string[];
}

export interface SessionPatch {
  title?: string | null;
  pinned?: boolean;
  archived?: boolean;
  team_enabled?: boolean;
  reasoning_effort?: ReasoningEffort;
  /**
   * 0.6.3: live policy updates. `qa` is read-only and cannot be switched in
   * place; `sandbox` <-> `full` may be toggled at any time (including while
   * the session is running) and takes effect immediately.
   */
  permission_mode?: PermissionMode;
  /** 0.6.3: editable per-session detection scope (trimmed, deduplicated). */
  scope?: string[];
}

export interface ForkSessionInput {
  content: string;
  title?: string;
}

export interface MessageResponse {
  queued: boolean;
  follow_up: boolean;
  /** 0.6.1: read-only answer returned by qa sessions. */
  answer?: string;
  message?: ChatMessage;
  session: SessionRecord;
}

export interface ReviewPatch {
  status?: ReviewState["status"];
  notes?: string;
  tags?: string[];
}

export interface AskResponse {
  answer: string;
  model?: string;
  used_model: boolean;
}

/* 0.6.3 exploit console (operator-issued commands) */
export interface ConsoleExecInput {
  command: string;
  timeout_s?: number;
  host_id?: string;
}

export interface ControlHost {
  id: string;
  name: string;
  kind: "attacker" | "remote";
  transport: "container" | "http_shell";
  address: string;
  status: string;
  controlled: boolean;
  root: string;
  node_id?: string | null;
  url?: string;
  request_target?: string;
  capabilities?: string[];
  last_ok_at?: string | null;
  last_error?: string;
}

export interface ControlHostCreateInput {
  name: string;
  url: string;
  request_target: string;
  root?: string;
  node_id?: string | null;
}

export interface ControlFileEntry {
  name: string;
  path: string;
  type: "dir" | "file" | "link" | "other";
  size: number;
  mode: string;
  modified: number;
}

export interface ControlFileList {
  host_id: string;
  path: string;
  entries: ControlFileEntry[];
  truncated: boolean;
}

export interface ControlFileContent {
  host_id?: string;
  path: string;
  size: number;
  read_bytes: number;
  truncated: boolean;
  encoding: "utf-8" | "base64";
  content: string;
}

export interface ConsoleExecResult {
  ok: boolean;
  tool: string;
  command: string;
  exit_code: number | null;
  stdout: string;
  stderr: string;
  truncated: boolean;
  error: string | null;
  duration_ms: number;
  permission_mode: PermissionMode;
  event_ids: { call?: string | null; result?: string | null };
  events?: ApiEvent[];
  tool_calls?: number;
  host?: ControlHost;
  transport?: string;
}

/* ------------------------------------------------------------------ */
/* Graph / Report                                                      */
/* ------------------------------------------------------------------ */

export interface GraphCommand {
  label: string;
  prompt: string;
}

export interface GraphNode {
  id: string;
  type: GraphNodeType;
  label: string;
  meta?: unknown;
  details?: string;
  evidence_ids?: string[];
  commands?: GraphCommand[];
}

export interface GraphEdge {
  source: string;
  target: string;
  relation: string;
}

export interface Graph {
  nodes: GraphNode[];
  edges: GraphEdge[];
  stats: Record<string, number>;
}

export interface ReportStats {
  steps: number;
  tool_calls: number;
  events: number;
  assets: number;
  findings: number;
  tokens: number;
  duration_s: number;
}

export interface ReportAttackChainItem {
  order: number;
  stage: string;
  phase: string;
  title: string;
  summary: string;
  tool: string;
  where: string;
  evidence: string[];
}

export interface ReportReproductionStep {
  step: number;
  stage: string;
  title: string;
  goal: string;
  where: string;
  command: string;
  command_kind: "shell" | "http" | "tool";
  expected: string;
  evidence: string[];
  tool: string;
}

export interface Report {
  session_id: string;
  project_id?: string | null;
  title: string;
  generated_at: string;
  markdown: string;
  stats: ReportStats;
  findings: string[];
  attack_chain?: ReportAttackChainItem[];
  reproduction_steps?: ReportReproductionStep[];
}

/* ------------------------------------------------------------------ */
/* Settings / providers                                                */
/* ------------------------------------------------------------------ */

export interface Provider {
  id: string;
  name: string;
  base_url: string;
  api_style: ApiStyle;
  api_key_set: boolean;
  api_key_hint: string;
  models: string[];
  default_model: string;
  created_at: string;
  updated_at: string;
}

export interface ProviderInput {
  name?: string;
  base_url?: string;
  api_key?: string;
  models?: string[];
  api_style?: ApiStyle;
  default_model?: string;
}

export interface ProviderTestResult {
  ok: boolean;
  model: string;
  latency_ms: number;
  message: string;
}

export interface RoleAssignment {
  provider_id: string | null;
  model: string | null;
}

export interface RoleMap {
  planner: RoleAssignment;
  executor: RoleAssignment;
  compressor: RoleAssignment;
}

export interface Budgets {
  max_planner_rounds: number;
  max_executor_steps: number;
  max_total_steps: number;
  max_run_tokens: number;
  max_run_seconds: number;
  compression_token_threshold?: number;
  compression_interval_rounds?: number;
}

export interface Settings {
  default_mode: SessionMode;
  models: Record<string, string | null>;
  live_configured: boolean;
  api_key_configured: boolean;
  mock_available: boolean;
  budgets: Budgets;
  cache_enabled: boolean;
  theme: ThemeName;
  settings_source?: string;
  config_source?: string;
  api_version: string;
  providers: Provider[];
  roles: RoleMap;
  font_scale: number;
  approval_default: boolean;
  disabled_builtin_tools?: string[];
  data_dir?: string;
  data_dir_resolved?: string;
  data_dir_source?: string;
}

export interface SettingsPatch {
  cache_enabled?: boolean;
  theme?: ThemeName;
  default_mode?: SessionMode;
  roles?: RoleMap;
  budgets?: Budgets;
  font_scale?: number;
  approval_default?: boolean;
  disabled_builtin_tools?: string[];
}

/* ------------------------------------------------------------------ */
/* Storage                                                             */
/* ------------------------------------------------------------------ */

export type StorageSource = "env" | "config" | "default";

export interface StorageInfo {
  /** Currently running (import-time) data directory. */
  data_dir: string;
  resolved_path: string;
  default_path: string;
  source: StorageSource;
  config_path: string;
  executable: string;
  restart_required: boolean;
  /* 0.6.1 pending (configured, effective after restart) view */
  pending_data_dir?: string;
  pending_resolved_path?: string;
  pending_source?: StorageSource;
  /* 0.6.2 project-scoped layout + legacy migration info */
  layout?: string;
  migration?: StorageMigrationInfo;
}

/** 0.6.2: `GET /api/storage` migration summary. */
export interface StorageMigrationInfo {
  available: boolean;
  legacy_projects: number;
  legacy_sessions: number;
  legacy_logs: number;
  legacy_reports: number;
}

export interface StorageMigrateInput {
  dry_run?: boolean;
  mode?: "copy" | "move";
}

/**
 * 0.6.2: `POST /api/storage/migrate` result. The backend may report the
 * per-category results either as counts or as lists (paths/entries); the UI
 * normalizes both shapes.
 */
export interface StorageMigrateResult {
  dry_run: boolean;
  mode: "copy" | "move" | string;
  copied: number | string[] | Array<Record<string, unknown>>;
  skipped: number | string[] | Array<Record<string, unknown>>;
  conflicts: number | string[] | Array<Record<string, unknown>>;
  errors: number | string[] | Array<Record<string, unknown>>;
  scanned?: number;
  restart_required?: boolean;
  message?: string;
}

export interface StorageUpdateResult {
  data_dir: string;
  resolved_path: string;
  source: StorageSource;
  config_path: string;
  restart_required: boolean;
  message: string;
  pending_data_dir?: string;
  pending_resolved_path?: string;
  pending_source?: StorageSource;
}

/* ------------------------------------------------------------------ */
/* Legacy data surfaces                                                */
/* ------------------------------------------------------------------ */

export interface ToolInfo {
  name: string;
  description: string;
  category: string;
  enabled: boolean;
  timeout_s: number | null;
  health: string;
  health_detail: string;
  source: string;
}

export interface AssetInfo {
  asset_id: string;
  name: string;
  host: string;
  ports: number[];
  services: string[];
  technologies: string[];
  endpoints: string[];
  findings: string[];
  evidence_ids: string[];
  scope: string[];
  source: string;
  details: string;
  tags: string[];
  observation_count: number;
  first_seen: string;
  last_seen: string;
}

export interface ExternalTool {
  id: string;
  name: string;
  repo_url: string;
  commit: string;
  license: string;
  adapter_type: string;
  capabilities: string[];
  entrypoint: string;
  args_schema: Record<string, unknown>;
  healthcheck: string;
  network: string;
  timeout_s: number;
  status: "metadata_only" | "building" | "ready" | "needs_adapter" | "failed";
  enabled: boolean;
  healthcheck_passed: boolean;
  ready_to_enable: boolean;
  error: string;
  clone_path: string;
  language: string;
  default_branch: string;
  healthcheck_output: string;
  log_path: string;
}

export interface ToolToggleResult {
  id: string;
  kind: "builtin" | "external";
  enabled: boolean;
  manifest?: ExternalTool;
}

/* 0.6.1 tool classification */

export interface UnsupportedToolCategory {
  id: string;
  label: string;
  reason: string;
}

export type AgentToolItem = string | Record<string, unknown>;

export type McpTransport = "stdio" | "http";
export type McpRuntime = "container" | "host";
export type McpRisk = "read" | "active" | "exploit";
export type McpApproval = "inherit" | "always" | "never";
export type McpConnectionState =
  | "starting"
  | "ready"
  | "error"
  | "restarting"
  | "stopped";

/** 0.6.3: aggregated connection state for a server's persistent connections. */
export interface McpConnection {
  state: McpConnectionState;
  restarts: number;
  last_error: string;
  latency_ms: number | null;
  active_connections: number;
}

export interface McpToolInfo {
  name: string;
  /** 0.6.3: registered full name `mcp__<server_id>__<sanitized tool>`. */
  full_name?: string;
  description?: string;
  input_schema?: Record<string, unknown> | null;
  /* 0.6.3 per-tool policy (older backends omit these). */
  enabled?: boolean;
  risk?: McpRisk;
  approval?: McpApproval;
}

/** 0.6.3: public view of an MCP server (`GET /api/mcp/servers`). */
export interface McpServer {
  id: string;
  name: string;
  transport?: McpTransport;
  runtime?: McpRuntime;
  command: string;
  args: string[];
  env_keys: string[];
  url?: string;
  header_keys?: string[];
  image?: string | null;
  enabled: boolean;
  timeout_s: number;
  status: "ready" | "failed" | "unknown" | string;
  last_error: string;
  protocol_version?: string;
  server_info?: Record<string, unknown> | null;
  connection?: McpConnection;
  tools: McpToolInfo[];
  created_at?: string | null;
  updated_at?: string | null;
}

/**
 * `POST /api/mcp/servers` / `PUT /api/mcp/servers/{id}` payload.
 * On update, omit `env` / `headers` to keep the stored values; pass `{}` to clear them.
 * 0.6.3 adds `transport`, `runtime`, `url`, `headers` and `image`.
 */
export interface McpServerInput {
  name?: string;
  transport?: McpTransport;
  runtime?: McpRuntime;
  command?: string;
  args?: string[];
  env?: Record<string, string>;
  url?: string;
  headers?: Record<string, string>;
  image?: string | null;
  timeout_s?: number;
  enabled?: boolean;
}

export interface McpToolPolicyPatch {
  enabled?: boolean;
  risk?: McpRisk;
  approval?: McpApproval;
}

export interface McpTemplate {
  id: string;
  name: string;
  description: string;
  config: Record<string, unknown>;
}

export interface McpImportInput {
  mcpServers: Record<string, unknown>;
  runtime?: McpRuntime;
  timeout_s?: number;
  probe?: boolean;
  enabled?: boolean;
}

export interface McpImportError {
  name: string;
  error: string;
}

export interface McpImportResult {
  servers: McpServer[];
  errors: McpImportError[];
}

export interface McpLogs {
  server_id: string;
  connection: McpConnection;
  stderr: string;
  logs: string[];
}

/** 0.6.2: skill record (`GET /api/skills`). */
export interface Skill {
  id: string;
  name: string;
  description: string;
  instructions: string;
  tags: string[];
  enabled: boolean;
  builtin: boolean;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface SkillInput {
  name?: string;
  description?: string;
  instructions?: string;
  tags?: string[];
}

export interface ToolsResponse {
  tools: ToolInfo[];
  external_tools?: ExternalTool[];
  planner_tools?: Array<Record<string, unknown>>;
  groups?: {
    builtin?: ToolInfo[];
    plugins?: ExternalTool[];
    /** 0.6.2: MCP server public views. */
    mcp?: McpServer[];
  };
  unsupported?: UnsupportedToolCategory[];
  agent_tools?: AgentToolItem[];
}

export interface OnboardingJob {
  id: string;
  repo_url: string;
  owner: string;
  repo: string;
  status: "queued" | "running" | "completed" | "failed";
  stage: string;
  progress: number;
  elapsed_s: number;
  logs: string[];
  error: string;
  manifest: ExternalTool | null;
  tool_id: string | null;
  started_at: string | null;
  finished_at: string | null;
}

/** 0.6.3: candidate returned by natural-language GitHub plugin discovery. */
export interface GitHubToolCandidate {
  id: string | number;
  name: string;
  full_name: string;
  repo_url: string;
  description: string;
  stars: number;
  forks: number;
  language: string;
  license: string;
  default_branch: string;
  updated_at: string;
  pushed_at: string;
  topics: string[];
  archived: boolean;
  adapter_hint: string;
  compatibility: string;
  compatibility_label: string;
  match_reason: string;
  already_installed: boolean;
  existing_tool_id: string | null;
}

/** 0.6.3: response of `POST /api/tools/discover-github`. */
export interface GitHubToolSearchResult {
  query: string;
  search_query: string;
  keywords: string[];
  total_count: number;
  candidates: GitHubToolCandidate[];
}

/** 0.6.3: a pending/decided plugin install request awaiting approval. */
export interface PluginInstallRequest {
  id: string;
  repo_url: string;
  full_name: string;
  query: string;
  reason: string;
  source: string;
  status: string;
  job_id: string | null;
  created_at: string;
  decided_at: string | null;
  error: string;
  /** Optional: echoed when the request originated from an Agent session. */
  session_id?: string | null;
}

export interface PluginInstallRequestInput {
  repo_url: string;
  query?: string;
  reason?: string;
  source?: string;
  session_id?: string;
}

export interface AssetGraphNode {
  id: string;
  type: string;
  label: string;
  meta: unknown;
  details?: string;
  evidence_ids?: string[];
}

export interface AssetGraphEdge {
  source: string;
  target: string;
  relation: string;
}

export interface AssetGraph {
  asset_id: string;
  nodes: AssetGraphNode[];
  edges: AssetGraphEdge[];
  evidence_total: number;
}

export interface RecordItem {
  id: string;
  kind: string;
  task_id: string;
  system?: string;
  mode?: string;
  status: string;
  success: boolean;
  stop_reason: string;
  final_result: string;
  jsonl_path: string;
  event_count: number;
  created_at?: string | null;
}

export interface RecordsResponse {
  sessions: RecordItem[];
  traces: RecordItem[];
  files: Array<Record<string, unknown>>;
}

export interface FailureInfo {
  id: string;
  run_id: string;
  task_id: string;
  system: string;
  failure_type: string;
  stop_reason: string;
  reason: string;
  retry_suggestion: string;
  replay_url: string;
  log_file: string;
}

export interface KnowledgeFact {
  id: string;
  fact_id: string;
  task_id: string;
  run_id: string;
  type: string;
  value: string;
  confidence: number;
  source: string;
  evidence_event: string;
  tags: string[];
}

export interface KnowledgeResponse {
  notes: KnowledgeFact[];
  total: number;
  query: string;
}

/* ------------------------------------------------------------------ */
/* Transport                                                           */
/* ------------------------------------------------------------------ */

export class ApiError extends Error {
  status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

function extractDetail(payload: unknown): string | null {
  if (!payload || typeof payload !== "object") return null;
  const detail = (payload as { detail?: unknown }).detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    const parts = detail
      .map((item) => {
        if (item && typeof item === "object" && "msg" in item) {
          const record = item as { msg?: unknown; loc?: unknown };
          const loc = Array.isArray(record.loc) ? `${record.loc.join(".")}: ` : "";
          return `${loc}${String(record.msg ?? "")}`;
        }
        return String(item);
      })
      .filter(Boolean);
    return parts.length ? parts.join("；") : null;
  }
  if (detail !== undefined && detail !== null) return JSON.stringify(detail);
  return null;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, {
      ...init,
      headers: {
        Accept: "application/json",
        "Content-Type": "application/json",
        ...(init?.headers ?? {}),
      },
    });
  } catch {
    throw new ApiError("连接后端服务失败，请确认服务已启动", 0);
  }
  if (!response.ok) {
    let detail = `${response.status} ${response.statusText || "请求失败"}`;
    try {
      const payload = (await response.json()) as unknown;
      const extracted = extractDetail(payload);
      if (extracted) detail = extracted;
    } catch {
      /* keep HTTP status text when the body is not JSON */
    }
    throw new ApiError(detail, response.status);
  }
  if (response.status === 204) return undefined as T;
  const text = await response.text();
  if (!text) return undefined as T;
  try {
    return JSON.parse(text) as T;
  } catch {
    return text as unknown as T;
  }
}

function enc(value: string): string {
  return encodeURIComponent(value);
}

export type SseState = "connecting" | "live" | "reconnecting" | "ended" | "error";

export const api = {
  /* ---------------- projects ---------------- */
  listProjects: () => request<{ projects: Project[] }>("/api/projects"),
  createProject: (input: ProjectCreateInput) =>
    request<Project>("/api/projects", {
      method: "POST",
      body: JSON.stringify(input),
    }),
  getProject: (projectId: string) =>
    request<ProjectDetail>(`/api/projects/${enc(projectId)}`),
  updateProject: (projectId: string, patch: ProjectUpdateInput) =>
    request<Project>(`/api/projects/${enc(projectId)}`, {
      method: "PUT",
      body: JSON.stringify(patch),
    }),
  deleteProject: (projectId: string, deleteData = false) =>
    request<{
      deleted: boolean;
      moved_to?: string;
      deleted_sessions?: string[];
    }>(
      `/api/projects/${enc(projectId)}${deleteData ? "?delete_data=true" : ""}`,
      { method: "DELETE" },
    ),
  listProjectSessions: (projectId: string) =>
    request<{ sessions: SessionRecord[] }>(
      `/api/projects/${enc(projectId)}/sessions`,
    ),
  addProjectMemory: (projectId: string, body: { text: string; tags?: string[] }) =>
    request<MemoryItem>(`/api/projects/${enc(projectId)}/memory`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  deleteProjectMemory: (projectId: string, memoryId: string) =>
    request<{ deleted: boolean }>(
      `/api/projects/${enc(projectId)}/memory/${enc(memoryId)}`,
      { method: "DELETE" },
    ),
  getProjectGraph: (projectId: string) =>
    request<Graph>(`/api/projects/${enc(projectId)}/graph`),

  /* ---------------- sessions ---------------- */
  createSession: (input: SessionCreateInput) =>
    request<SessionRecord>("/api/sessions", {
      method: "POST",
      body: JSON.stringify(input),
    }),
  patchSession: (sessionId: string, patch: SessionPatch) =>
    request<SessionRecord>(`/api/sessions/${enc(sessionId)}`, {
      method: "PATCH",
      body: JSON.stringify(patch),
    }),
  forkSession: (sessionId: string, input: ForkSessionInput) =>
    request<SessionRecord>(`/api/sessions/${enc(sessionId)}/fork`, {
      method: "POST",
      body: JSON.stringify(input),
    }),
  getSession: (sessionId: string) =>
    request<SessionRecord>(`/api/sessions/${enc(sessionId)}`),
  deleteSession: (sessionId: string) =>
    request<{ deleted: boolean; id?: string }>(
      `/api/sessions/${enc(sessionId)}`,
      { method: "DELETE" },
    ),
  listSessions: (projectId?: string) =>
    request<{ sessions: SessionRecord[] }>(
      `/api/sessions${
        projectId ? `?project_id=${enc(projectId)}` : ""
      }`,
    ),
  stopSession: (sessionId: string) =>
    request<SessionRecord>(`/api/sessions/${enc(sessionId)}/stop`, {
      method: "POST",
    }),
  retrySession: (sessionId: string) =>
    request<SessionRecord>(`/api/sessions/${enc(sessionId)}/retry`, {
      method: "POST",
    }),
  sendMessage: (sessionId: string, content: string) =>
    request<MessageResponse>(`/api/sessions/${enc(sessionId)}/message`, {
      method: "POST",
      body: JSON.stringify({ content }),
    }),
  consoleExec: (sessionId: string, input: ConsoleExecInput) =>
    request<ConsoleExecResult>(`/api/sessions/${enc(sessionId)}/console/exec`, {
      method: "POST",
      body: JSON.stringify(input),
    }),
  /* ---------------- multi-host control terminals ---------------- */
  listControlHosts: (sessionId: string) =>
    request<{ hosts: ControlHost[] }>(
      `/api/sessions/${enc(sessionId)}/control/hosts`,
    ),
  registerControlHost: (sessionId: string, input: ControlHostCreateInput) =>
    request<{ host: ControlHost; hosts: ControlHost[] }>(
      `/api/sessions/${enc(sessionId)}/control/hosts`,
      { method: "POST", body: JSON.stringify(input) },
    ),
  deleteControlHost: (sessionId: string, hostId: string) =>
    request<{ deleted: boolean; id: string }>(
      `/api/sessions/${enc(sessionId)}/control/hosts/${enc(hostId)}`,
      { method: "DELETE" },
    ),
  listControlFiles: (sessionId: string, hostId: string, path?: string) =>
    request<ControlFileList>(
      `/api/sessions/${enc(sessionId)}/control/hosts/${enc(hostId)}/files${
        path ? `?path=${enc(path)}` : ""
      }`,
    ),
  readControlFile: (
    sessionId: string,
    hostId: string,
    path: string,
    maxBytes = 512 * 1024,
  ) =>
    request<ControlFileContent>(
      `/api/sessions/${enc(sessionId)}/control/hosts/${enc(hostId)}/files/content?path=${enc(path)}&max_bytes=${maxBytes}`,
    ),
  uploadControlFile: (
    sessionId: string,
    hostId: string,
    input: { path: string; content_base64: string; overwrite?: boolean },
  ) =>
    request<{ host_id: string; path: string; size: number }>(
      `/api/sessions/${enc(sessionId)}/control/hosts/${enc(hostId)}/files/upload`,
      { method: "POST", body: JSON.stringify(input) },
    ),
  mkdirControl: (sessionId: string, hostId: string, path: string) =>
    request<{ host_id: string; path: string }>(
      `/api/sessions/${enc(sessionId)}/control/hosts/${enc(hostId)}/files/mkdir`,
      { method: "POST", body: JSON.stringify({ path }) },
    ),
  deleteControlFile: (sessionId: string, hostId: string, path: string) =>
    request<{ host_id: string; path: string; deleted: boolean }>(
      `/api/sessions/${enc(sessionId)}/control/hosts/${enc(hostId)}/files/delete`,
      { method: "POST", body: JSON.stringify({ path }) },
    ),
  renameControlFile: (
    sessionId: string,
    hostId: string,
    path: string,
    newPath: string,
  ) =>
    request<{ host_id: string; path: string; new_path: string; renamed: boolean }>(
      `/api/sessions/${enc(sessionId)}/control/hosts/${enc(hostId)}/files/rename`,
      { method: "POST", body: JSON.stringify({ path, new_path: newPath }) },
    ),
  getSessionGraph: (sessionId: string) =>
    request<Graph>(`/api/sessions/${enc(sessionId)}/graph`),
  getSessionReport: (sessionId: string) =>
    request<Report>(`/api/sessions/${enc(sessionId)}/report`),
  reportMdUrl: (sessionId: string) =>
    `/api/sessions/${enc(sessionId)}/report.md`,
  updateReview: (sessionId: string, patch: ReviewPatch) =>
    request<{ review: ReviewState }>(`/api/sessions/${enc(sessionId)}/review`, {
      method: "PUT",
      body: JSON.stringify(patch),
    }),
  askReport: (sessionId: string, question: string) =>
    request<AskResponse>(`/api/sessions/${enc(sessionId)}/ask`, {
      method: "POST",
      body: JSON.stringify({ question }),
    }),
  getApprovals: (sessionId: string) =>
    request<{ approvals: ApprovalItem[] }>(
      `/api/sessions/${enc(sessionId)}/approvals`,
    ),
  decideApproval: (
    sessionId: string,
    approvalId: string,
    body: { decision: "allow" | "deny"; reason?: string },
  ) =>
    request<ApprovalItem>(
      `/api/sessions/${enc(sessionId)}/approvals/${enc(approvalId)}`,
      { method: "POST", body: JSON.stringify(body) },
    ),
  eventsUrl: (sessionId: string) =>
    `/api/sessions/${enc(sessionId)}/events`,

  /* ---------------- settings / providers ---------------- */
  getSettings: () => request<Settings>("/api/settings"),
  updateSettings: (patch: SettingsPatch) =>
    request<Settings>("/api/settings", {
      method: "PUT",
      body: JSON.stringify(patch),
    }),
  listProviders: () => request<{ providers: Provider[] }>("/api/providers"),
  createProvider: (input: ProviderInput) =>
    request<Provider>("/api/providers", {
      method: "POST",
      body: JSON.stringify(input),
    }),
  updateProvider: (providerId: string, patch: ProviderInput) =>
    request<Provider>(`/api/providers/${enc(providerId)}`, {
      method: "PUT",
      body: JSON.stringify(patch),
    }),
  deleteProvider: (providerId: string) =>
    request<{ deleted: boolean }>(`/api/providers/${enc(providerId)}`, {
      method: "DELETE",
    }),
  testProvider: (providerId: string, model?: string) =>
    request<ProviderTestResult>(`/api/providers/${enc(providerId)}/test`, {
      method: "POST",
      body: JSON.stringify(model ? { model } : {}),
    }),

  /* ---------------- storage ---------------- */
  getStorage: () => request<StorageInfo>("/api/storage"),
  updateStorage: (dataDir: string) =>
    request<StorageUpdateResult>("/api/storage", {
      method: "PUT",
      body: JSON.stringify({ data_dir: dataDir }),
    }),
  migrateStorage: (options: StorageMigrateInput = {}) =>
    request<StorageMigrateResult>("/api/storage/migrate", {
      method: "POST",
      body: JSON.stringify({
        dry_run: options.dry_run ?? true,
        mode: options.mode ?? "copy",
      }),
    }),

  /* ---------------- skills (0.6.2) ---------------- */
  listSkills: () => request<{ skills: Skill[] }>("/api/skills"),
  createSkill: (input: SkillInput) =>
    request<Skill>("/api/skills", {
      method: "POST",
      body: JSON.stringify(input),
    }),
  updateSkill: (skillId: string, patch: SkillInput) =>
    request<Skill>(`/api/skills/${enc(skillId)}`, {
      method: "PUT",
      body: JSON.stringify(patch),
    }),
  deleteSkill: (skillId: string) =>
    request<{ deleted: boolean }>(`/api/skills/${enc(skillId)}`, {
      method: "DELETE",
    }),
  toggleSkill: (skillId: string, enabled: boolean) =>
    request<Skill>(`/api/skills/${enc(skillId)}/toggle`, {
      method: "POST",
      body: JSON.stringify({ enabled }),
    }),

  /* ---------------- MCP servers (0.6.2) ---------------- */
  listMcpServers: () =>
    request<{ servers: McpServer[] }>("/api/mcp/servers"),
  createMcpServer: (input: McpServerInput) =>
    request<McpServer>("/api/mcp/servers", {
      method: "POST",
      body: JSON.stringify(input),
    }),
  updateMcpServer: (serverId: string, patch: McpServerInput) =>
    request<McpServer>(`/api/mcp/servers/${enc(serverId)}`, {
      method: "PUT",
      body: JSON.stringify(patch),
    }),
  deleteMcpServer: (serverId: string) =>
    request<{ deleted: boolean }>(`/api/mcp/servers/${enc(serverId)}`, {
      method: "DELETE",
    }),
  toggleMcpServer: (serverId: string, enabled: boolean) =>
    request<McpServer>(`/api/mcp/servers/${enc(serverId)}/toggle`, {
      method: "POST",
      body: JSON.stringify({ enabled }),
    }),
  refreshMcpServer: (serverId: string) =>
    request<McpServer>(`/api/mcp/servers/${enc(serverId)}/refresh`, {
      method: "POST",
    }),
  updateMcpToolPolicy: (
    serverId: string,
    toolName: string,
    patch: McpToolPolicyPatch,
  ) =>
    request<McpServer>(
      `/api/mcp/servers/${enc(serverId)}/tools/${enc(toolName)}`,
      {
        method: "PUT",
        body: JSON.stringify(patch),
      },
    ),
  getMcpLogs: (serverId: string, limit = 200) =>
    request<McpLogs>(
      `/api/mcp/servers/${enc(serverId)}/logs?limit=${enc(String(limit))}`,
    ),
  listMcpTemplates: () =>
    request<{ templates: McpTemplate[] }>("/api/mcp/templates"),
  importMcpServers: (input: McpImportInput) =>
    request<McpImportResult>("/api/mcp/import", {
      method: "POST",
      body: JSON.stringify(input),
    }),

  /* ---------------- tools ---------------- */
  getToolsWithExternal: () =>
    request<ToolsResponse>("/api/tools"),
  onboardTool: (repoUrl: string) =>
    request<{ job_id: string; status: string }>("/api/tools/from-github", {
      method: "POST",
      body: JSON.stringify({ repo_url: repoUrl }),
    }),
  getOnboarding: (jobId: string) =>
    request<OnboardingJob>(`/api/tools/onboarding/${enc(jobId)}`),
  listOnboardingJobs: () =>
    request<{ jobs: OnboardingJob[] }>("/api/tools/onboarding"),
  retryToolOnboarding: (jobId: string) =>
    request<{ job_id: string; status: string }>(
      `/api/tools/onboarding/${enc(jobId)}/retry`,
      { method: "POST" },
    ),
  discoverGitHubTools: (input: { query: string; limit?: number }) =>
    request<GitHubToolSearchResult>("/api/tools/discover-github", {
      method: "POST",
      body: JSON.stringify(input),
    }),
  listPluginInstallRequests: () =>
    request<{ requests: PluginInstallRequest[] }>(
      "/api/tools/install-requests",
    ),
  createPluginInstallRequest: (input: PluginInstallRequestInput) =>
    request<PluginInstallRequest>("/api/tools/install-requests", {
      method: "POST",
      body: JSON.stringify(input),
    }),
  approvePluginInstallRequest: (requestId: string) =>
    request<PluginInstallRequest>(
      `/api/tools/install-requests/${enc(requestId)}/approve`,
      { method: "POST" },
    ),
  rejectPluginInstallRequest: (requestId: string, reason?: string) =>
    request<PluginInstallRequest>(
      `/api/tools/install-requests/${enc(requestId)}/reject`,
      {
        method: "POST",
        body: JSON.stringify(reason ? { reason } : {}),
      },
    ),
  enableTool: (toolId: string) =>
    request<ExternalTool>(`/api/tools/${enc(toolId)}/enable`, {
      method: "POST",
    }),
  toggleTool: (toolId: string, enabled: boolean) =>
    request<ToolToggleResult>(`/api/tools/${enc(toolId)}/toggle`, {
      method: "POST",
      body: JSON.stringify({ enabled }),
    }),
  deleteTool: (toolId: string) =>
    request<{ deleted: boolean }>(`/api/tools/${enc(toolId)}`, {
      method: "DELETE",
    }),

  /* ---------------- legacy data ---------------- */
  getAssets: () => request<{ assets: AssetInfo[] }>("/api/assets"),
  getAssetGraph: (assetId: string) =>
    request<AssetGraph>(`/api/assets/${enc(assetId)}/graph`),
  getRecords: () => request<RecordsResponse>("/api/records"),
  recordsExportUrl: "/api/records/export",
  getFailures: () => request<{ failures: FailureInfo[] }>("/api/failures"),
  getKnowledge: (query = "") =>
    request<KnowledgeResponse>(
      `/api/knowledge${query.trim() ? `?q=${enc(query.trim())}` : ""}`,
    ),
  replayUrl: (runId: string) => `/api/replay/${enc(runId)}`,
};
