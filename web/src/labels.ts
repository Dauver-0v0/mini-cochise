/**
 * Central UI label maps for Mini Cochise 0.6.4.
 * Backend field / enum values stay English; only UI copy is mapped here.
 */
import type {
  McpApproval,
  McpRisk,
  PermissionMode,
  SessionRecord,
  ToolInfo,
} from "./api";
import { sessionStatusLabel } from "./components/ui";

/* ------------------------------------------------------------------ */
/* Permission modes                                                    */
/* ------------------------------------------------------------------ */

export const DEFAULT_PERMISSION_MODE: PermissionMode = "sandbox";

export interface PermissionMeta {
  label: string;
  badge: string;
  /** Short explanation shown on cards / tooltips. */
  description: string;
  hint: string;
  tone: "qa" | "sandbox" | "full";
}

export const PERMISSION_MODE_META: Record<PermissionMode, PermissionMeta> = {
  qa: {
    label: "仅问答",
    badge: "仅问答 · 只读",
    description: "只读，不调用工具",
    hint: "只读取项目、历史会话、报告与资产记录来回答问题；不调用工具，也不访问目标。",
    tone: "qa",
  },
  sandbox: {
    label: "沙箱",
    badge: "沙箱 · 需审批",
    description: "默认，高风险工具需审批",
    hint: "在项目范围内执行已启用工具；run_shell 与外部插件等高风险工具会先弹出审批卡片。",
    tone: "sandbox",
  },
  full: {
    label: "完全权限",
    badge: "完全权限 · 自动执行",
    description: "跳过审批，仍受 scope/白名单/容器隔离约束",
    hint: "自动执行已启用工具，不再逐次请求审批；仍受项目检测范围、工具白名单与容器隔离约束。",
    tone: "full",
  },
};

export function normalizePermissionMode(value: unknown): PermissionMode | null {
  return value === "qa" || value === "sandbox" || value === "full" ? value : null;
}

/**
 * Reads the session's current permission mode (non-QA sessions may switch
 * between sandbox and full while running). Legacy sessions without the field
 * fall back to the contract rule: roe.require_confirmation -> sandbox,
 * otherwise full; when no snapshot exists default to sandbox.
 */
export function sessionPermissionMode(
  session:
    | Pick<SessionRecord, "permission_mode" | "roe">
    | null
    | undefined,
): PermissionMode {
  const explicit = normalizePermissionMode(session?.permission_mode);
  if (explicit) return explicit;
  const roe = session?.roe;
  if (roe && typeof roe.require_confirmation === "boolean") {
    return roe.require_confirmation ? "sandbox" : "full";
  }
  return DEFAULT_PERMISSION_MODE;
}

export function isQaSession(
  session: Pick<SessionRecord, "permission_mode" | "roe"> | null | undefined,
): boolean {
  return sessionPermissionMode(session) === "qa";
}

export function sessionStateLabel(
  session: Pick<SessionRecord, "status" | "permission_mode" | "roe">,
): string {
  return isQaSession(session) ? "问答会话" : sessionStatusLabel(session.status);
}

/* ------------------------------------------------------------------ */
/* Session / run results                                               */
/* ------------------------------------------------------------------ */

const STOP_REASON_LABELS: Record<string, string> = {
  completed: "已完成",
  success: "已完成",
  agent_finished: "Agent 已完成",
  verifier_accepted: "验证通过",
  max_steps: "达到步数上限",
  max_total_steps: "达到步数上限",
  max_tokens: "达到 Token 上限",
  max_seconds: "达到时长上限",
  max_planner_rounds: "达到规划轮数上限",
  timeout: "达到时长上限",
  budget_exhausted: "预算耗尽",
  stopped: "已停止",
  planning_loop: "规划循环结束",
  stagnation: "进展停滞",
  llm_error: "模型调用失败",
  config_error: "配置错误",
  runner_error: "运行器错误",
  format_error: "输出格式错误",
};

export function stopReasonLabel(reason?: string | null): string {
  const raw = (reason ?? "").trim();
  if (!raw) return "";
  return STOP_REASON_LABELS[raw] ?? raw;
}

/* ------------------------------------------------------------------ */
/* Tools                                                               */
/* ------------------------------------------------------------------ */

const TOOL_LABELS: Record<string, string> = {
  run_shell: "执行命令",
  read_file: "读取文件",
  http_request: "发送 HTTP 请求",
  submit_proof: "提交验证结果",
  control_file_list: "浏览受控目录",
  control_file_read: "读取受控文件",
  control_file_upload: "上传/写入受控文件",
  control_file_mkdir: "新建受控目录",
  control_file_delete: "删除受控文件",
  control_file_rename: "重命名受控文件",
};

export function toolDisplayName(name?: string | null): string {
  const raw = (name ?? "").trim();
  if (!raw) return "工具";
  return TOOL_LABELS[raw] ?? raw;
}

const TOOL_CATEGORY_LABELS: Record<string, string> = {
  shell: "命令执行",
  file: "文件",
  http: "网络请求",
  verify: "结果验证",
  verification: "结果验证",
  external: "外部插件",
};

export function toolCategoryLabel(category?: string | null): string {
  const raw = (category ?? "").trim();
  if (!raw) return "—";
  return TOOL_CATEGORY_LABELS[raw.toLowerCase()] ?? raw;
}

const TOOL_HEALTH_LABELS: Record<string, string> = {
  ready: "就绪",
  ok: "就绪",
  healthy: "就绪",
  degraded: "降级",
  unavailable: "不可用",
  error: "不可用",
  failed: "不可用",
  unknown: "未知",
};

export function toolHealthLabel(health?: string | null): string {
  const raw = (health ?? "").trim();
  if (!raw) return "未知";
  return TOOL_HEALTH_LABELS[raw.toLowerCase()] ?? raw;
}

export function toolHealthTone(health?: string | null): "ok" | "warn" | "bad" {
  const key = (health ?? "").trim().toLowerCase();
  if (key === "ready" || key === "ok" || key === "healthy") return "ok";
  if (key === "degraded") return "warn";
  return "bad";
}

export function toolSourceLabel(source?: string | null): string {
  const raw = (source ?? "").trim();
  if (!raw) return "—";
  if (raw === "builtin" || raw.startsWith("builtin:")) return "内置";
  if (raw === "external" || raw.startsWith("external:")) return "外部插件";
  return raw;
}

const EXTERNAL_STATUS_LABELS: Record<string, string> = {
  metadata_only: "仅元数据",
  building: "构建中",
  ready: "已就绪",
  needs_adapter: "需要适配器",
  failed: "失败",
};

export function externalStatusLabel(status?: string | null): string {
  const raw = (status ?? "").trim();
  if (!raw) return "未知";
  return EXTERNAL_STATUS_LABELS[raw] ?? raw;
}

export function externalStatusTone(
  status?: string | null,
): "ok" | "warn" | "bad" {
  if (status === "ready") return "ok";
  if (status === "failed" || status === "needs_adapter") return "bad";
  return "warn";
}

const ADAPTER_LABELS: Record<string, string> = {
  go_cli: "Go 命令行适配器",
  python_cli: "Python 命令行适配器",
  node_cli: "Node 命令行适配器",
  dockerfile: "Dockerfile 构建适配器",
  http_api: "HTTP API 适配器",
  prebuilt_image: "预构建镜像适配器",
};

export function adapterLabel(adapter?: string | null): string {
  const raw = (adapter ?? "").trim();
  if (!raw) return "—";
  return ADAPTER_LABELS[raw] ?? raw;
}

const NETWORK_LABELS: Record<string, string> = {
  none: "无外网",
  "attacker->target": "仅攻击机 → 目标",
  "target->internet": "目标可访问外网",
  internet: "可访问外网",
  egress: "可访问外网",
  outbound: "可访问外网",
  isolated: "隔离网络",
};

export function networkLabel(network?: string | null): string {
  const raw = (network ?? "").trim();
  if (!raw) return "—";
  return NETWORK_LABELS[raw] ?? raw;
}

const CAPABILITY_LABELS: Record<string, string> = {
  "web-fuzzing": "Web 目录模糊测试",
  fuzzing: "模糊测试",
  "directory-brute": "目录爆破",
  "content-discovery": "内容发现",
  scanning: "扫描",
  http: "HTTP",
  proxy: "代理",
  dns: "DNS",
  subdomain: "子域名枚举",
  vulnerability: "漏洞检测",
  recon: "侦察",
};

export function capabilityLabel(capability?: string | null): string {
  const raw = (capability ?? "").trim();
  if (!raw) return "";
  return CAPABILITY_LABELS[raw.toLowerCase()] ?? raw;
}

const ONBOARDING_STAGE_LABELS: Record<string, string> = {
  queued: "排队中",
  fetching: "拉取代码",
  cloning: "克隆仓库",
  detecting: "识别项目",
  building: "构建",
  healthcheck: "健康检查",
  ready: "就绪",
  completed: "已完成",
  failed: "失败",
};

export function onboardingStageLabel(stage?: string | null): string {
  const raw = (stage ?? "").trim();
  if (!raw) return "—";
  return ONBOARDING_STAGE_LABELS[raw] ?? raw;
}

const JOB_STATUS_LABELS: Record<string, string> = {
  queued: "排队中",
  running: "进行中",
  completed: "已完成",
  failed: "失败",
};

export function jobStatusLabel(status?: string | null): string {
  const raw = (status ?? "").trim();
  if (!raw) return "—";
  return JOB_STATUS_LABELS[raw] ?? raw;
}

/** Normalizes the `agent_tools` entries and older tool lists. */
export function agentToolId(entry: unknown): string | null {
  if (typeof entry === "string") return entry.trim() || null;
  if (!entry || typeof entry !== "object") return null;
  const record = entry as Record<string, unknown>;
  for (const key of ["name", "id", "tool", "tool_name", "key"]) {
    const value = record[key];
    if (typeof value === "string" && value.trim()) return value.trim();
  }
  return null;
}

export function agentToolKind(
  id: string,
  builtin: ToolInfo[],
  plugins: Array<{ id: string; name: string }>,
): "builtin" | "plugin" | "mcp" {
  if (id.startsWith("mcp__")) return "mcp";
  if (builtin.some((tool) => tool.name === id)) return "builtin";
  if (plugins.some((tool) => tool.id === id || tool.name === id)) return "plugin";
  return "plugin";
}

export function agentToolKindLabel(kind: "builtin" | "plugin" | "mcp"): string {
  return kind === "builtin" ? "内置" : kind === "mcp" ? "MCP" : "插件";
}

/* ------------------------------------------------------------------ */
/* 0.6.2 MCP servers / skills                                          */
/* ------------------------------------------------------------------ */

const MCP_STATUS_LABELS: Record<string, string> = {
  ready: "就绪",
  failed: "失败",
  unknown: "未知",
};

export function mcpStatusLabel(status?: string | null): string {
  const raw = (status ?? "").trim();
  if (!raw) return "未知";
  return MCP_STATUS_LABELS[raw.toLowerCase()] ?? raw;
}

export function mcpStatusTone(status?: string | null): "ok" | "warn" | "bad" {
  const key = (status ?? "").trim().toLowerCase();
  if (key === "ready") return "ok";
  if (key === "failed") return "bad";
  return "warn";
}

/** Only `[A-Za-z0-9_-]` survives; everything else becomes `_`. */
export function sanitizeMcpPart(value: string): string {
  return value.replace(/[^A-Za-z0-9_-]/g, "_");
}

/**
 * Registered MCP tool name: `mcp__<sanitized server_id>__<sanitized tool_name>`.
 * If the backend already returned the composed name in `tools[].name`, keep it.
 */
export function mcpToolFullName(serverId: string, toolName: string): string {
  const prefix = `mcp__${sanitizeMcpPart(serverId)}__`;
  if (toolName.startsWith(prefix)) return toolName;
  return `${prefix}${sanitizeMcpPart(toolName)}`;
}

/* ------------------------------------------------------------------ */
/* 0.6.3 MCP transport / runtime / risk / approval / connection        */
/* ------------------------------------------------------------------ */

export type PillTone = "ok" | "warn" | "bad" | "accent" | "";

/** Maps a tone returned by the helpers below to a pill modifier class. */
export function pillToneClass(tone?: PillTone | string | null): string {
  return tone ? `pill--${tone}` : "";
}

const MCP_TRANSPORT_LABELS: Record<string, string> = {
  stdio: "stdio",
  http: "HTTP",
};

export function mcpTransportLabel(transport?: string | null): string {
  const raw = (transport ?? "").trim();
  if (!raw) return "stdio";
  return MCP_TRANSPORT_LABELS[raw.toLowerCase()] ?? raw;
}

export function mcpTransportTone(transport?: string | null): PillTone {
  return (transport ?? "").trim().toLowerCase() === "http" ? "accent" : "";
}

const MCP_RUNTIME_LABELS: Record<string, string> = {
  container: "容器",
  host: "宿主机",
};

export function mcpRuntimeLabel(runtime?: string | null): string {
  const raw = (runtime ?? "").trim();
  if (!raw) return "容器";
  return MCP_RUNTIME_LABELS[raw.toLowerCase()] ?? raw;
}

export function mcpRuntimeTone(runtime?: string | null): PillTone {
  const key = (runtime ?? "").trim().toLowerCase();
  if (!key || key === "container") return "ok";
  if (key === "host") return "warn";
  return "";
}

const MCP_RISK_LABELS: Record<McpRisk, string> = {
  read: "只读",
  active: "主动",
  exploit: "利用",
};

export function mcpRiskLabel(risk?: string | null): string {
  const raw = (risk ?? "").trim();
  if (!raw) return "未设置";
  return MCP_RISK_LABELS[raw.toLowerCase() as McpRisk] ?? raw;
}

export function mcpRiskTone(risk?: string | null): PillTone {
  const key = (risk ?? "").trim().toLowerCase();
  if (key === "read") return "ok";
  if (key === "active") return "warn";
  if (key === "exploit") return "bad";
  return "";
}

export const MCP_RISK_OPTIONS: ReadonlyArray<{
  value: McpRisk;
  label: string;
  hint: string;
}> = [
  { value: "read", label: "只读 · read", hint: "只读类工具；inherit 策略下自动允许" },
  { value: "active", label: "主动 · active", hint: "产生交互或状态变化；inherit 策略下需审批" },
  { value: "exploit", label: "利用 · exploit", hint: "高风险利用类工具；inherit 策略下需审批" },
];

const MCP_APPROVAL_LABELS: Record<McpApproval, string> = {
  inherit: "继承风险",
  always: "总是审批",
  never: "从不审批",
};

export function mcpApprovalLabel(approval?: string | null): string {
  const raw = (approval ?? "").trim();
  if (!raw) return "继承风险";
  return MCP_APPROVAL_LABELS[raw.toLowerCase() as McpApproval] ?? raw;
}

export function mcpApprovalTone(approval?: string | null): PillTone {
  const key = (approval ?? "").trim().toLowerCase();
  if (key === "always") return "warn";
  if (key === "never") return "accent";
  return "";
}

export const MCP_APPROVAL_OPTIONS: ReadonlyArray<{
  value: McpApproval;
  label: string;
  hint: string;
}> = [
  { value: "inherit", label: "继承风险 · inherit", hint: "read 自动允许；active / exploit 需审批" },
  { value: "always", label: "总是审批 · always", hint: "沙箱模式下每次调用都需要人工审批" },
  { value: "never", label: "从不审批 · never", hint: "沙箱模式下也直接允许（仍受 scope / 白名单 / 容器边界约束）" },
];

const MCP_CONNECTION_LABELS: Record<string, string> = {
  starting: "连接中",
  ready: "已连接",
  error: "连接错误",
  restarting: "重连中",
  stopped: "未连接",
};

export function mcpConnectionLabel(state?: string | null): string {
  const raw = (state ?? "").trim();
  if (!raw) return "未连接";
  return MCP_CONNECTION_LABELS[raw.toLowerCase()] ?? raw;
}

export function mcpConnectionTone(state?: string | null): PillTone {
  const key = (state ?? "").trim().toLowerCase();
  if (key === "ready") return "ok";
  if (key === "starting" || key === "restarting") return "warn";
  if (key === "error") return "bad";
  return "";
}

/* ------------------------------------------------------------------ */
/* Team roles                                                          */
/* ------------------------------------------------------------------ */

const TEAM_ROLE_LABELS: Record<string, string> = {
  scout: "侦察员 · 侦察面",
  pentester: "渗透测试员 · 利用与漏洞假设",
  reviewer: "复核员 · 证据与风险复核",
};

export function teamRoleLabel(role?: string | null): string {
  const value = (role ?? "").trim();
  if (!value) return "团队成员";
  const key = value.toLowerCase();
  return TEAM_ROLE_LABELS[key] ?? value;
}

export const TEAM_ROLE_PILL = "侦察员 / 渗透测试员 / 复核员";
