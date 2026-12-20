export type SessionMode = "mock" | "live";
export type SessionStatus =
  | "pending"
  | "running"
  | "stopping"
  | "completed"
  | "failed"
  | "stopped";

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
}

export interface ApiSettings {
  default_mode: SessionMode;
  models: Record<string, string | null>;
  live_configured: boolean;
  api_key_configured: boolean;
  mock_available: boolean;
  api_version: string;
  budgets: {
    max_planner_rounds: number;
    max_executor_steps: number;
    max_total_steps: number;
    max_run_tokens: number;
    max_run_seconds: number;
    compression_token_threshold: number;
    compression_interval_rounds: number;
  };
  cache_enabled: boolean;
  theme: "obsidian" | "amber" | "mint";
  settings_source?: string;
  config_source?: string;
}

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

export interface AssetGraphNode {
  id: string;
  type: string;
  label: string;
  meta: unknown;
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

interface ApiErrorPayload {
  detail?: string;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers ?? {}),
    },
  });
  if (!response.ok) {
    let detail = `${response.status} ${response.statusText}`;
    try {
      const payload = (await response.json()) as ApiErrorPayload;
      if (payload.detail) detail = payload.detail;
    } catch {
      // Keep the HTTP status text when the body is not JSON.
    }
    throw new Error(detail);
  }
  return (await response.json()) as T;
}

export const api = {
  createSession: (
    taskId: string,
    mode: SessionMode,
    custom?: {
      target_url: string;
      instructions?: string;
      scope?: string[];
      allowed_tools?: string[];
      max_steps?: number;
    },
  ) =>
    request<SessionRecord>("/api/sessions", {
      method: "POST",
      body: JSON.stringify({ task_id: taskId, mode, ...custom }),
    }),
  getSession: (sessionId: string) =>
    request<SessionRecord>(`/api/sessions/${encodeURIComponent(sessionId)}`),
  listSessions: () =>
    request<{ sessions: SessionRecord[] }>("/api/sessions"),
  stopSession: (sessionId: string) =>
    request<SessionRecord>(
      `/api/sessions/${encodeURIComponent(sessionId)}/stop`,
      { method: "POST" },
    ),
  retrySession: (sessionId: string) =>
    request<SessionRecord>(
      `/api/sessions/${encodeURIComponent(sessionId)}/retry`,
      { method: "POST" },
    ),
  getSettings: () => request<ApiSettings>("/api/settings"),
  updateSettings: (patch: {
    cache_enabled?: boolean;
    theme?: ApiSettings["theme"];
  }) =>
    request<ApiSettings>("/api/settings", {
      method: "PUT",
      body: JSON.stringify(patch),
    }),
  getTools: () => request<{ tools: ToolInfo[] }>("/api/tools"),
  getToolsWithExternal: () =>
    request<{
      tools: ToolInfo[];
      external_tools: ExternalTool[];
      planner_tools: Array<Record<string, unknown>>;
    }>("/api/tools"),
  onboardTool: (repoUrl: string) =>
    request<{ job_id: string; status: string }>("/api/tools/from-github", {
      method: "POST",
      body: JSON.stringify({ repo_url: repoUrl }),
    }),
  getOnboarding: (jobId: string) =>
    request<OnboardingJob>(`/api/tools/onboarding/${encodeURIComponent(jobId)}`),
  retryToolOnboarding: (jobId: string) =>
    request<{ job_id: string; status: string }>(
      `/api/tools/onboarding/${encodeURIComponent(jobId)}/retry`,
      { method: "POST" },
    ),
  enableTool: (toolId: string) =>
    request<ExternalTool>(`/api/tools/${encodeURIComponent(toolId)}/enable`, {
      method: "POST",
    }),
  getAssets: () => request<{ assets: AssetInfo[] }>("/api/assets"),
  getAssetGraph: (assetId: string) =>
    request<AssetGraph>(`/api/assets/${encodeURIComponent(assetId)}/graph`),
  getArtifacts: () =>
    request<{ artifacts: Array<Record<string, unknown>> }>("/api/artifacts"),
  getRecords: () => request<RecordsResponse>("/api/records"),
  recordsExportUrl: "/api/records/export",
  getFailures: () => request<{ failures: FailureInfo[] }>("/api/failures"),
  getKnowledge: (query = "") =>
    request<KnowledgeResponse>(
      `/api/knowledge${query.trim() ? `?q=${encodeURIComponent(query.trim())}` : ""}`,
    ),
  eventsUrl: (sessionId: string) =>
    `/api/sessions/${encodeURIComponent(sessionId)}/events`,
};
